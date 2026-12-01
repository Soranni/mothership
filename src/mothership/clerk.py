"""The clerk: everything between the watch and an agent run. It runs in the watch's own process,
right after each pass, and each time it:

1. notices the run that started (a claim file) or never did;
2. takes in the result of the one run it marked running, and only once that run's unit is
   inactive, so no process of the run is left to write anything (an Engineer run's, once the
   sealed test run has said its verdict on the patch, or clearly never will). The result is the
   runner's own line in the ran file (runner.result_of), never a file the run wrote; the claim and
   the patch in results/ are written by the sandbox user and read with safefile (no FIFO, no link,
   its owner, not older than its job, a size cap). All of it is checked against the role's form and
   the ledger, its free text redacted before it is stored. Then results/ and the case file are emptied;
3. writes the mode, the caps and the spending where `status` and the ship page read them;
4. follows the fixes' pull requests (fixes.follow: merged, closed, or merged by itself where a
   ship allows it);
5. decides the next job from what the watch recorded in `wakes` and the fixes asked for, inside
   the budget, prepares its case file and a copy of the code, and writes the job to the queue.

One run at a time on the whole machine. The clerk never starts a run: the run's own unit looks
for a job every minute. A stop file halts all of it. If anything a run left cannot be removed the
clerk fails closed: it makes the stop file, says so once, and queues nothing until the owner looks.
"""

import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from . import budget, casefile, clock, crew, fixes, forms, ledger, mirror, patches, report, runner, safefile, shipyard, tell, tester, text

FREE_TEXT = ("summary", "cause", "needs", "reason", "unsure")
MODES = ("lookout", "full")
NAME = {"lookout": "Lookout", "engineer": "Engineer", "gunner": "Gunner"}      # said with the article: "the Lookout"
TOOL_PATH = re.compile(r"^(?:case|code)(?:/[\w.@+-]{1,80}){0,12}$")


@dataclass
class Ctx:
    db: object
    out: object
    cfg: dict
    home: Path
    now: float

    place = property(lambda self: self.out.place)
    zone = property(lambda self: self.cfg["timezone"])
    on = property(lambda self: self.cfg["mode"] in MODES)


def ship_of(ctx: Ctx, name: str) -> dict | None:
    return next((s for s in ctx.cfg["ships"] if s["name"] == name), None)


def job_of(row) -> dict:
    try:
        value = json.loads(row["result"] or "{}")
        return value.get("job", {}) if isinstance(value, dict) and isinstance(value.get("job"), dict) else {}
    except (ValueError, TypeError):
        return {}


def say(ctx: Ctx, message: str, level: int = 2) -> None:
    """A message of the clerk's own to the owner: an event, and the notifiers."""
    label = tell.deliver(ctx.db, ctx.out, message, level, ctx.now)
    ledger.event(ctx.db, "crew", f"{message.splitlines()[0][:150]} [{label}]"[:200], at=ctx.now)


# ---------------------------------------------------------------- stopping, and what a run left behind

def stopped(place) -> bool:
    return place.stop.exists()


def stop(db, place, why: str, now: float) -> None:
    place.stop.touch()
    ledger.set_meta(db, "stopped", "1")
    ledger.event(db, "crew", f"The crew is stopped: {why}"[:200], at=now)


def start(db, place, now: float) -> None:
    place.stop.unlink(missing_ok=True)
    for key, value in (("stopped", "0"), ("closed_said", "0"), ("paused_until", "0")):
        ledger.set_meta(db, key, value)
    ledger.event(db, "crew", "The crew may go on: started by the owner", at=now)


def wipe(folder: Path) -> bool:
    """Everything in the folder goes. True when it is empty afterwards. Never raises: a wipe that
    fails must not undo a run's own record (the caller fails closed instead)."""
    try:
        if not folder.is_dir():
            return False
        for f in list(folder.iterdir()):
            try:
                if f.is_dir() and not f.is_symlink():
                    shutil.rmtree(f, ignore_errors=True)
                else:
                    f.unlink(missing_ok=True)
            except OSError:
                pass
        return not any(folder.iterdir())
    except OSError:
        return False


def clean(ctx: Ctx) -> bool:
    """Wipes results/ (what a run left may only ever be read for the run it was taken for) and the
    case files, or stops the crew when something stays behind. True when both are empty."""
    cases = wipe(ctx.place.cases) or not ctx.place.cases.exists()
    if wipe(ctx.place.results) and cases:
        forget_verdicts(ctx.place.tested)
        if ledger.get_meta(ctx.db, "closed_said") == "1":
            ledger.set_meta(ctx.db, "closed_said", "0")
        return True
    try:
        ctx.place.stop.touch()
    except OSError:
        pass
    ledger.set_meta(ctx.db, "stopped", "1")
    if ledger.get_meta(ctx.db, "closed_said") != "1":       # said once, not every minute the folder stays as it is
        ledger.set_meta(ctx.db, "closed_said", "1")
        say(ctx, f"The crew is stopped: a run left something in {ctx.place.results} that could not be removed.\n"
                 f"Look at that folder, empty it (sudo rm -r what is there), then: ./mothership start", 1)
    return False


def forget_verdicts(path: Path) -> None:
    """The sealed test run's verdicts, emptied with results/: each names a run and a patch that
    are gone. Only a plain file of the owner's is touched."""
    try:
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_size:
            os.truncate(path, 0)
    except OSError:
        pass


def tidy_queue(ctx: Ctx) -> None:
    """A job file lives only while its run is queued or running: the runner starts whatever job it
    finds without a claim or a result beside it, so a finished run's file left here would run
    again every minute, outside the ledger and the budget."""
    if not ctx.place.queue.is_dir():
        return
    live = {str(r["id"]) for r in ctx.db.execute("select id from runs where state in ('queued', 'running')")}
    for f in ctx.place.queue.iterdir():
        if f.suffix != ".json" or f.stem not in live:
            f.unlink(missing_ok=True)


# ---------------------------------------------------------------- runs that started, never began, or ended

def sweep(ctx: Ctx) -> None:
    for r in ctx.db.execute("select * from runs where state = 'queued'").fetchall():
        claim = ctx.place.results / f"{r['id']}.claim"
        if safefile.read(claim, 200, ctx.out.crew_uid(), since=r["created"])[0] is not None and ctx.out.crew_uid() is not None:
            ctx.db.execute("update runs set state = 'running', started = ? where id = ?", (ctx.now, r["id"]))
            ledger.event(ctx.db, "run-start", f"The {NAME.get(r['role'], r['role'])} started on {r['ship']}", ship=r["ship"],
                         incident=r["incident_id"], run=r["id"], at=ctx.now)
        elif ctx.now - r["created"] > crew.STALE_QUEUED:
            fail(ctx, r, "nobody started it (is the run's timer on? ./mothership doctor)")
            (ctx.place.queue / f"{r['id']}.json").unlink(missing_ok=True)


def take_results(ctx: Ctx) -> None:
    tidy_queue(ctx)
    if not ctx.place.results.is_dir():
        return
    active = ctx.db.execute("select * from runs where state in ('queued', 'running')").fetchall()
    if not active:
        clean(ctx)
        return
    for r in active:
        if r["state"] != "running" or ctx.out.unit_active(crew.unit(r["role"])):
            continue
        tests = sealed_tests(ctx, r) if r["role"] == "engineer" else {}
        if tests is None:
            continue                    # the sealed test run is going, or about to start
        data = runner.result_of(ctx.place.ran, r["id"])
        why = "" if data is not None else "no result from the runner"
        if isinstance(data, dict) and r["role"] == "engineer" and data.get("patch") is True:
            raw, _ = safefile.read(ctx.place.results / f"{r['id']}.patch", patches.MAX_BYTES, ctx.out.crew_uid(), since=r["created"])
            if raw is None or hashlib.sha256(raw).hexdigest() != data.get("patch_sha256"):
                data.update(patch=False, ok=False, output=None, error="the patch file is not the one the runner wrote")
        if isinstance(data, dict) and r["role"] == "engineer":
            data["tests"] = tests       # the sealed unit's word on the patch, never what the run wrote
            ctx.db.execute("delete from meta where key = ?", (f"tests_wait:{r['id']}",))
        ctx.db.execute("savepoint take")
        try:
            take_result(ctx, r, data, why)
            ctx.db.execute("release take")
        except Exception as ex:  # the run is still recorded as failed, whatever broke on the way
            ctx.db.execute("rollback to take")
            ctx.db.execute("release take")
            charge(ctx, r, None)
            fail(ctx, r, f"the clerk broke on it: {type(ex).__name__}")
        (ctx.place.queue / f"{r['id']}.json").unlink(missing_ok=True)   # before the claim goes, see tidy_queue
        clean(ctx)
    tidy_queue(ctx)


TEST_GRACE = 180    # seconds the sealed test unit may take to start once the Engineer's unit has stopped


def sealed_tests(ctx: Ctx, row) -> dict | None:
    """The sealed test run's verdict on an Engineer run's patch ({"ran", "ok", "why", "sha256"}),
    {} when there is nothing to test, None while it may still come. systemd starts that unit when
    the Engineer's has stopped; its verdict counts only for this run and this very patch, and one
    that never comes (the unit failed, or never started) is a test that did not run."""
    job = job_of(row)
    raw, _ = safefile.read(ctx.place.results / f"{row['id']}.patch", patches.MAX_BYTES, ctx.out.crew_uid(), since=row["created"])
    if raw is None or not job.get("test"):
        return {}
    sha = hashlib.sha256(raw).hexdigest()
    found = tester.verdict(ctx.place.tested, row["id"], sha)
    if found is not None:
        return found
    if ctx.out.unit_active(crew.TEST_UNIT):
        return None
    key = f"tests_wait:{row['id']}"
    try:
        since = float(ledger.get_meta(ctx.db, key, "0") or 0)
    except ValueError:
        since = 0.0
    if not since:
        ledger.set_meta(ctx.db, key, str(ctx.now))
        return None
    if ctx.now - since < TEST_GRACE:
        return None
    return {"ran": False, "ok": False, "why": "the sealed test run left no verdict", "sha256": sha}


def _number(value, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return 0
    return min(max(value, low), high)


SETUP_GRACE = 180   # seconds: a run that failed before its agent started ends within this of its start
# What the runner says when it stops before the agent starts, besides «setup …» (runner.do_run).
# On the test bed (26 Nov) two Engineer runs refused for want of bubblewrap were charged $2.00 each,
# which used up the day's budget though the model was never called.
BEFORE_AGENT = ("no case file", "no copy of the code", "bubblewrap does not work in this sandbox")


def setup_failure(row, data: dict | None, now: float) -> bool:
    """The runner says the agent never started (the copy of the code or the agent program failed),
    and the clerk's own clock agrees: the run ended within SETUP_GRACE of being made. A shell role
    could write such a result itself, but only after its agent started, and then the clerk's
    timing bounds what it could have spent. (First real Engineer run: two such failures were
    charged two whole limits and used both tries.)"""
    error = str(data.get("error", "")) if isinstance(data, dict) else ""
    return (isinstance(data, dict) and data.get("agent") is False and (error.startswith("setup ") or error in BEFORE_AGENT)
            and _number(data.get("turns"), 0, 10000) == 0 and now - (row["started"] or row["created"]) <= SETUP_GRACE)


def charge(ctx: Ctx, row, data: dict | None) -> float:
    """Records what the run cost, its turns and its model; returns the cost. Cost is the run's own
    word. A run that died, timed out or said it cost nothing is charged its whole limit: an
    investigation that vanishes must not be a free one. A role with a shell could write its own
    result, so it is charged its whole limit always, a refusal included."""
    job = job_of(row)
    ceiling = float(_number(job.get("max_usd"), runner.USD[0], 10.0)) or runner.ROLES.get(row["role"], {}).get("max_usd", runner.USD[1])
    shell = "Bash" in runner.ROLES.get(row["role"], {}).get("tools", ())
    cost, turns, model = 0.0, 0, row["model"]
    if data is not None:
        cost = round(float(_number(data.get("cost_usd"), 0, 100)), 4)
        turns = int(_number(data.get("turns"), 0, 10000))
        if isinstance(data.get("model"), str) and runner.MODEL.match(data["model"]):
            model = data["model"]
    if data is not None and data.get("run") == row["id"] and setup_failure(row, data, ctx.now):
        cost = 0.0      # the agent never started: nothing was spent
    elif data is not None and data.get("refused") is True and data.get("run") == row["id"] and not shell:
        cost = 0.0      # turned away before any work was done: nothing was spent, so nothing is counted
    elif data is None or cost <= 0 or data.get("error") == "timeout" or shell:
        cost = max(cost, ceiling)
    ctx.db.execute("update runs set ended = ?, turns = ?, cost_usd = ?, model = ?, started = coalesce(started, ?) where id = ?",
                   (ctx.now, turns, cost, model, ctx.now, row["id"]))
    return cost


def scrub(value, key: str = ""):
    """Every free-text field of a checked form, redacted as the watch redacts before it is stored anywhere."""
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    if isinstance(value, str) and key in FREE_TEXT:
        return text.clip(value, 600)
    return value


def check_form(ctx: Ctx, row, job: dict, output):
    check = forms.FORMS.get(row["role"])
    if check is None:
        return None, "no form for this role"
    incidents = job.get("incidents", [])
    samples = {inc: [r[0] for r in ctx.db.execute("select line from samples where incident_id = ?", (inc,))] for inc in incidents}
    root = (ctx.place.mirror / str(job.get("mirror") or "_none")).resolve()

    def exists(p: str) -> bool:
        target = (root / p).resolve()
        return target.is_relative_to(root) and target.is_file()
    return check(output, incidents, samples, exists)


def record_steps(ctx: Ctx, row, data: dict) -> None:
    """The run's tool steps as `tool` events: a tool of the role's and the path of a file that
    exists in the case file or the code, or the tool alone. Nothing a tool was asked or answered is kept."""
    tools = runner.ROLES.get(row["role"], {}).get("tools", ())
    found = data.get("steps") if isinstance(data.get("steps"), list) else []
    for step in found[:runner.STEPS]:
        if isinstance(step, dict) and step.get("tool") in tools:
            where = step.get("path") if isinstance(step.get("path"), str) and TOOL_PATH.match(step["path"]) else ""
            base = {"case": ctx.place.cases / str(row["id"]), "code": ctx.place.mirror / row["ship"]}.get(where.partition("/")[0])
            if ".." in where.split("/") or base is None or not (base / where.partition("/")[2]).exists():
                where = ""              # only a file that is really there is named: a path cannot be used to spell a message
            ledger.event(ctx.db, "tool", f"{step['tool']} {where}".strip(), ship=row["ship"], incident=row["incident_id"],
                         run=row["id"], at=ctx.now)


def take_result(ctx: Ctx, row, data: dict | None, why: str) -> None:
    job = job_of(row)
    cost = charge(ctx, row, data)
    if data is None:
        return fail(ctx, row, f"result {why}")
    if data.get("run") != row["id"]:
        return fail(ctx, row, "result names another run")
    record_steps(ctx, row, data)
    if setup_failure(row, data, ctx.now):
        why = "the agent did not start: " + re.sub(r"[^a-z0-9 :_-]", "", str(data.get("error", "")).lower())[:80]
        fail(ctx, row, why)
        f = fixes.get(ctx.db, row["incident_id"]) if row["role"] in crew.FIXERS and row["incident_id"] else None
        if f is not None:   # not retried by itself (the same cause would fail again): back to the owner, nothing spent
            fixes.stop(ctx, f, "stopped", f"the {NAME.get(row['role'], row['role'])} could not start ({why}); nothing was spent. "
                                          f"./mothership fix {row['incident_id']} tries again")
        return
    if data.get("refused") is True:
        return refused(ctx, row)
    if data.get("ok") is True or _number(data.get("cost_usd"), 0, 100) > 0:
        answered(ctx)       # the model was reached (a run that never started proves nothing about the limit)
    if data.get("ok") is not True:
        error = re.sub(r"[^a-z0-9 _-]", "", str(data.get("error") if isinstance(data.get("error"), str) else "").lower())[:60]
        if error == "credential refused":
            no_entry(ctx)
        if error == "the credential in the result":     # the runner found the model credential, maybe encoded
            stop(ctx.db, ctx.place, "a run wrote the model credential into its result", ctx.now)
            say(ctx, f"The crew is stopped: the {NAME.get(row['role'], row['role'])} wrote your Claude credential (as it is, or "
                     f"encoded) into its answer or its patch. The runner kept nothing of it. Read the case (./mothership incident "
                     f"{row['incident_id']}), replace the credential (./mothership claude), then ./mothership start", 1)
        return fail(ctx, row, "the run did not finish: " + error)
    hits = patches.secrets_in(json.dumps(data.get("output"), ensure_ascii=False), shipyard.known_secrets(ctx.home, ctx.cfg))
    if hits:
        if "Bash" in runner.ROLES.get(row["role"], {}).get("tools", ()):
            stop(ctx.db, ctx.place, "a run with a shell wrote a credential into its answer", ctx.now)
            say(ctx, f"The crew is stopped: the {NAME.get(row['role'], row['role'])}'s answer held {hits[0]}. Nothing of it was "
                     f"stored or sent. Read the case (./mothership incident {row['incident_id']}), replace the credential if it is "
                     f"yours (./mothership claude), then ./mothership start", 1)
        return fail(ctx, row, "its answer held " + ", ".join(hits[:3]))
    form, why = check_form(ctx, row, job, data.get("output"))
    if form is None:
        return fail(ctx, row, f"form refused: {why}")
    form = scrub(form)
    kept = {"job": job, "form": form}
    if row["role"] == "engineer":
        kept.update(patch=data.get("patch") is True, scrub=data.get("scrub") is True)
    ctx.db.execute("update runs set state = 'done', result = ? where id = ?", (json.dumps(kept, ensure_ascii=False), row["id"]))
    ledger.event(ctx.db, "run-end", f"The {NAME.get(row['role'], row['role'])} finished on {row['ship']} (${cost:.2f})",
                 ship=row["ship"], incident=row["incident_id"], run=row["id"], at=ctx.now)
    if row["role"] == "engineer":
        fixes.engineer_done(ctx, row, job, form, data)
    elif row["role"] == "gunner":
        fixes.gunner_done(ctx, row, job, form)
    else:
        report.done(ctx.db, ctx.out, ctx.cfg, row, form, cost, ctx.now)


def fail(ctx: Ctx, row, why: str) -> None:
    job = job_of(row)
    ctx.db.execute("update runs set state = 'failed', ended = coalesce(ended, ?), result = ? where id = ?",
                   (ctx.now, json.dumps({"job": job, "error": why[:300]}), row["id"]))
    ledger.event(ctx.db, "run-end", f"The {NAME.get(row['role'], row['role'])} failed on {row['ship']}: {why}", ship=row["ship"],
                 incident=row["incident_id"], run=row["id"], at=ctx.now)
    if row["role"] in crew.FIXERS:
        fixes.failed(ctx, row, job)
    else:
        put_back(ctx, job.get("incidents", []))


def put_back(ctx: Ctx, incidents: list) -> None:
    for inc in incidents:
        if isinstance(inc, int):
            ctx.db.execute("update incidents set state = 'open', holder = '', updated = ? where id = ? and state = 'investigating'",
                           (ctx.now, inc))


REFUSED_WAIT = (1, 2, 4, 8, 12)      # hours until the next try, by how many refusals in a row; then 12 each time


def answered(ctx: Ctx) -> None:
    """A run got through to the model. After a string of refusals that is news: the crew is back."""
    try:
        was = int(ledger.get_meta(ctx.db, "refused_in_a_row", "0") or 0)
    except ValueError:
        was = 0
    if was:
        ledger.set_meta(ctx.db, "refused_in_a_row", "0")
        say(ctx, f"The crew is back: your Claude answers again (after {was} refused run{'' if was == 1 else 's'}).", 3)


def refused(ctx: Ctx, row) -> None:
    """The subscription's or the key's limit said no. A weekly limit can last days, so each refusal
    in a row waits longer before the next try, and the owner is told when it starts, not at every
    try. (On the first ship the Lookout asked every hour for a day: nine refusals, nine messages.)"""
    try:
        in_a_row = int(ledger.get_meta(ctx.db, "refused_in_a_row", "0") or 0) + 1
    except ValueError:
        in_a_row = 1
    ledger.set_meta(ctx.db, "refused_in_a_row", str(in_a_row))
    hours = REFUSED_WAIT[min(in_a_row, len(REFUSED_WAIT)) - 1]
    until = clock.local(ctx.now, ctx.zone).replace(minute=0, second=0, microsecond=0).timestamp() + hours * 3600
    ctx.db.execute("update runs set state = 'refused', result = ? where id = ?",
                   (json.dumps({"job": job_of(row), "error": "refused by the limit"}), row["id"]))
    ledger.event(ctx.db, "run-end", f"The {NAME.get(row['role'], row['role'])} was refused: the limit of the subscription or "
                                    f"the key is reached", ship=row["ship"], incident=row["incident_id"], run=row["id"], at=ctx.now)
    put_back(ctx, job_of(row).get("incidents", []))
    ledger.set_meta(ctx.db, "paused_until", str(until))
    if in_a_row == 1:
        say(ctx, f"The crew is pausing: the limit of your Claude subscription or key is reached. It tries again at "
                 f"{clock.short(until, ctx.now, ctx.zone)}, then less and less often (at most every 12 hours), and says "
                 f"when it is back. A refused run is not counted against your budget.")


def no_entry(ctx: Ctx) -> None:
    """The credential was refused. Trying again every time something happens would only cost: wait for the owner."""
    ledger.set_meta(ctx.db, "paused_until", str(ctx.now + 7 * 86400))
    say(ctx, "The crew is pausing: the model API refused the credential (expired, revoked or mistyped).\n"
             "Connect it again: ./mothership claude")


# ---------------------------------------------------------------- what the page and `status` read

def write_meta(ctx: Ctx) -> None:
    caps = crew.caps(ctx.cfg)
    day, week = budget.spent(ctx.db, ctx.now, ctx.zone)
    since = ledger.get_meta(ctx.db, "lookout_since")
    if ctx.on and not since:
        since = str(ctx.now)        # what the watch recorded before the Lookout was on is history, not a queue
    for key, value in (("mode", ctx.cfg["mode"]), ("stopped", "1" if stopped(ctx.place) else "0"),
                       ("day_usd", caps["day_usd"]), ("week_usd", caps["week_usd"]),
                       ("spent_day", round(day, 4)), ("spent_week", round(week, 4)), ("lookout_since", since if ctx.on else "")):
        ledger.set_meta(ctx.db, key, str(value))


# ---------------------------------------------------------------- the next job

def last_looked(ctx: Ctx) -> dict:
    seen = {}
    for r in ctx.db.execute("select * from runs where role = 'lookout' and state != 'refused' and created >= ?", (ctx.now - 30 * 86400,)):
        for inc in job_of(r).get("incidents", []):
            seen[inc] = max(seen.get(inc, 0), r["created"])
    return seen


RELOOK = 7 * 86400         # a case with a verdict is not looked at again for this long …
RELOOK_GROWTH = 10         # … unless it has happened this many times more often since (and at least 50 times more)


def settled(ctx: Ctx, i, seen: dict) -> bool:
    """The Lookout has given its verdict on this incident lately and nothing about it has changed
    much: looking again would cost a run and send the owner the same report. (On the first ship
    one shop's bot challenge was investigated three times in two days, word for word.) An S1 is
    never settled, nor a case the Lookout could not decide."""
    if not i["class"] or i["level"] == 1:
        return False
    last = seen.get(i["id"], 0)
    if not last or ctx.now - last > RELOOK:
        return False
    try:
        then = int(ledger.get_meta(ctx.db, f"looked:{i['id']}", "0") or 0)
    except ValueError:
        then = 0
    return not (then and i["count"] >= max(then * RELOOK_GROWTH, then + 50))


def pending(ctx: Ctx, actions: tuple, levels: tuple) -> list:
    """The incidents the watch woke the Lookout for since it was turned on, and since its last look at each."""
    seen = last_looked(ctx)
    try:
        since = float(ledger.get_meta(ctx.db, "lookout_since") or ctx.now)
    except ValueError:
        since = ctx.now
    rows = ctx.db.execute(
        f"select i.*, max(w.at) as woke from incidents i join wakes w on w.incident_id = i.id "
        f"where w.at >= ? and w.action in ({','.join('?' * len(actions))}) and i.state in ('open', 'reported') "
        f"and i.level in ({','.join('?' * len(levels))}) group by i.id order by i.level, i.first_seen",
        (since, *actions, *levels)).fetchall()
    return [r for r in rows if r["woke"] > seen.get(r["id"], 0) and ship_of(ctx, r["ship"]) and not settled(ctx, r, seen)]


def ready(ctx: Ctx) -> bool:
    """Whether a job may be queued at all now."""
    if not ctx.on or stopped(ctx.place) or not ctx.place.results.is_dir() or ctx.out.crew_uid() is None:
        return False
    try:
        if float(ledger.get_meta(ctx.db, "paused_until", "0") or 0) > ctx.now:
            return False
    except ValueError:
        pass
    return ctx.db.execute("select 1 from runs where state in ('queued', 'running')").fetchone() is None


# The S1 investigations one ship may have in a day. An S1 may use the whole day, the reserve
# included; log lines an attacker writes (a critical word, new text each time) must not be able to
# spend it all on one ship and leave a real S1 elsewhere without a Lookout (outside review, 26 Nov).
S1_RUNS_PER_SHIP = 4


def s1_runs_today(ctx: Ctx, ship: str) -> int:
    return ctx.db.execute("select count(*) from runs r join incidents i on i.id = r.incident_id where r.role = 'lookout' "
                          "and r.ship = ? and i.level = 1 and r.created >= ?",
                          (ship, budget.day_start(ctx.now, ctx.zone))).fetchone()[0]


def decide(ctx: Ctx) -> int | None:
    if not ready(ctx):
        return None
    for i in pending(ctx, ("alarm", "lookout"), (1, 2)):
        if i["level"] == 1 and s1_runs_today(ctx, i["ship"]) >= S1_RUNS_PER_SHIP:
            continue
        if budget.allows(ctx.db, ctx.cfg, ctx.now, i["level"] == 1):
            return queue(ctx, "lookout", i["ship"], [i["id"]])
    if ctx.cfg["mode"] == "full":
        fixes.auto(ctx)
        found = fixes.next_job(ctx, lambda: budget.allows(ctx.db, ctx.cfg, ctx.now, False))
        if found:
            return queue(ctx, found[0], found[1], [found[2]])
    if not budget.is_night(ctx.now, ctx.zone) and budget.allows(ctx.db, ctx.cfg, ctx.now, False):
        batches: dict[str, list] = {}
        for i in pending(ctx, ("batch",), (3,)):
            batches.setdefault(i["ship"], []).append(i["id"])
        for ship, ids in batches.items():
            last = ctx.db.execute("select max(created) from runs where role = 'lookout' and ship = ? and state != 'refused' "
                                  "and result like '%\"batch\": true%'", (ship,)).fetchone()[0]
            if not last or ctx.now - last >= crew.BATCH_EVERY:
                return queue(ctx, "lookout", ship, ids[:crew.BATCH_MAX], batch=True)
    return None


def queue(ctx: Ctx, role: str, ship_name: str, incidents: list, batch: bool = False, drill: bool = False) -> int | None:
    """One job: the run's row, its case file, a fresh copy of the code, and the job file last, so
    a run never starts on half of it."""
    if not clean(ctx):      # nothing a past run left may be read as this one's; if it stays, no job
        return None
    ship = ship_of(ctx, ship_name)
    if role == "engineer":
        # A run with a shell reads whatever the sandbox's group may: of the copies of the code, only
        # its own ship's is left (another ship's comes back with that ship's next job).
        if not mirror.only(ctx.place, ship_name):
            fixes.stop(ctx, fixes.get(ctx.db, incidents[0]), "stopped", "another ship's copy of the code could not be removed")
            return None
    name, head, why = mirror.refresh(ctx.out, ctx.place, ctx.home, ship)
    extra = {}
    if role in crew.FIXERS:
        extra = fixes.job_extra(ctx, role, incidents[0], ship, head)
        if extra is None:
            fixes.stop(ctx, fixes.get(ctx.db, incidents[0]), "stopped", f"there is no copy of the code to fix ({why})")
            return None
    cur = ctx.db.execute("insert into runs (role, incident_id, ship, state, created, model) values (?, ?, ?, 'queued', ?, ?)",
                         (role, incidents[0], ship_name, ctx.now, ctx.cfg["crew"]["model"]))
    run = cur.lastrowid
    job = {"run": run, "role": role, "ship": ship_name, "incidents": incidents, "created": ctx.now, "mirror": name,
           "model": ctx.cfg["crew"]["model"], "max_usd": crew.run_usd(ctx.cfg, role), **extra}
    if batch:
        job["batch"] = True
    if drill:
        job["drill"] = True
    ctx.db.execute("update runs set result = ? where id = ?", (json.dumps({"job": job}, ensure_ascii=False), run))
    try:
        case = casefile.build(ctx.db, ctx.out, ctx.cfg, ctx.place, run, ship, incidents, ctx.now, head, why)
        if role in crew.FIXERS:
            folder = casefile.folder(case / "fix")
            for file, lines in fixes.case_files(ctx, role, incidents[0], job).items():
                casefile.put(folder, file, lines)
        group = os.stat(ctx.place.cases).st_gid
        casefile.check_group(case, group)
        if name:
            casefile.check_group(ctx.place.mirror / name, os.stat(ctx.place.mirror).st_gid)
        tmp = ctx.place.queue / f".{run}.tmp"
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o640)
        with os.fdopen(fd, "w") as f:
            os.fchmod(fd, 0o640)        # the folder's group (the sandbox user's) reads it, nobody else
            f.write(json.dumps(job, ensure_ascii=False))
        tmp.replace(ctx.place.queue / f"{run}.json")
    except Exception:
        wipe(ctx.place.cases)
        raise                           # the caller rolls the run's row back: no job, no run
    for inc in incidents:
        if role in crew.FIXERS:
            fixes.queued(ctx, role, inc, run)
        else:
            ledger.set_state(ctx.db, inc, "investigating", ctx.now, role)
    ledger.event(ctx.db, "crew", f"The {NAME.get(role, role)} gets " + (f"incident #{incidents[0]}" if len(incidents) == 1 else
                 f"{len(incidents)} small incidents") + f" on {ship_name}", ship=ship_name, incident=incidents[0], run=run, at=ctx.now)
    return run


# ---------------------------------------------------------------- after each pass

def follow(ctx: Ctx) -> None:
    fixes.follow(ctx)


STEPS = (sweep, take_results, follow, write_meta, decide)


def tick(home: Path, db, out, cfg: dict) -> None:
    """The clerk's minute. A broken step is said and never stops the others, or the watch."""
    ctx = Ctx(db, out, cfg, Path(home), out.now())
    # What the clerk writes for a run (the job, the case, the copy of the code) is read by the
    # sandbox's group: never more open than that, never less, whatever umask the watch started with.
    os.umask(0o027)
    for step in STEPS:
        try:
            step(ctx)
            db.commit()
        except Exception as ex:
            db.rollback()
            out.warn(f"the clerk, {step.__name__.replace('_', ' ')}: {ex.__class__.__name__}")
