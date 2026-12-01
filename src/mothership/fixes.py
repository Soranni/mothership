"""Fixes: from a verdict that says "fixable" to a pull request that waits for the owner, and to a
merge where a ship allows it. The clerk calls this; the git and code-host work is the shipyard's.

One row in `fixes` per incident, and its state:

    asked     the go-ahead is given (the owner's, on the page or `./mothership fix <id>`, or the
              ship's `fixes = "auto"`): the Engineer's turn
    review    the change is checked and built, nothing is pushed: the Gunner's turn
    waiting   the Gunner approved, the branch is pushed and the pull request waits for the owner
    merged    merged, by the owner or by the clerk's auto-merge
    closed    the pull request was closed, or the incident closed before a pull request was made
    stopped   no pull request (the Engineer stopped, the patch or the push was refused, the Gunner
              did not approve): the owner's, with the change kept in fixes/<incident>.diff

Nothing reaches the code host before the Gunner approved: a change a fooled Engineer made is read
by a second agent while it is still only a file in the owner's home.

At most crew.FIX_ROUNDS Engineer runs and as many Gunner runs per incident; after that the owner
decides. Only the clerk moves a row; nothing a run writes names a state, a branch or a number.
"""

import json

from . import codehost, crew, fixnotes as words, ledger, shipyard, text

LIVE = ("asked", "review", "waiting")
FOLLOW_EVERY = 900            # seconds between looks at a waiting pull request
MERGE_EVERY = 300             # … and between auto-merge tries
PATIENCE = 6 * 3600           # an auto-merge whose checks stay pending is left to the owner after this


def get(db, inc: int):
    return db.execute("select * from fixes where incident_id = ?", (inc,)).fetchone()


def put(db, inc: int, now: float, **values) -> None:
    keys = ", ".join(f"{k} = ?" for k in values)
    db.execute(f"update fixes set {keys}, updated = ? where incident_id = ?", (*values.values(), now, inc))


def hold(db, inc: int, holder: str, now: float) -> None:
    db.execute("update incidents set holder = ?, updated = ? where id = ?", (holder, now, inc))


# ---------------------------------------------------------------- may this incident be fixed?

def why_not(db, cfg: dict, home, inc: int) -> str:
    """"" when a fix may be asked for, else why not, in words for the owner."""
    i = db.execute("select * from incidents where id = ?", (inc,)).fetchone()
    if i is None:
        return f"there is no incident #{inc}"
    ship = next((s for s in cfg["ships"] if s["name"] == i["ship"]), None)
    fix = get(db, inc)
    for bad, why in ((cfg["mode"] != "full", "fixes need mode = \"full\" (./mothership claude --fixes)"),
                     (ship is None, f"the ship {i['ship']} is not in the config"),
                     (ship is not None and not ship["repo"], f"the ship {i['ship']} names no repo"),
                     (ship is not None and ship["fixes"] == "off", f"the ship {i['ship']} has fixes = \"off\""),
                     (i["state"] not in ("open", "reported"), f"#{inc} is {i['state']}"),
                     (i["fixable"] != "yes", f"the Lookout did not judge #{inc} fixable by a code change"
                      + (f" (it said: {i['fixable']})" if i["fixable"] else " (it has not looked yet)")),
                     (fix is not None and fix["state"] in LIVE, f"a fix for #{inc} is already under way ({fix['state'] if fix else ''})"),
                     (not shipyard.token(home), "no code host token is stored (./mothership claude --fixes)")):
        if bad:
            return why
    return ""


def go_ahead(db, cfg: dict, home, inc: int, now: float, by: str = "owner") -> tuple[bool, str]:
    """The owner's go-ahead (or the ship's, with fixes = "auto"): the Engineer may start."""
    why = why_not(db, cfg, home, inc)
    if why:
        return False, why
    i = db.execute("select ship from incidents where id = ?", (inc,)).fetchone()
    db.execute("insert into fixes (incident_id, ship, state, asked_by, created, updated) values (?, ?, 'asked', ?, ?, ?) "
               "on conflict(incident_id) do update set state = 'asked', asked_by = excluded.asked_by, attempts = 0, reviews = 0, "
               "verdict = '', problems = '', why = '', checked = 0, updated = excluded.updated", (inc, i["ship"], by, now, now))
    hold(db, inc, "engineer", now)
    ledger.event(db, "fix", f"#{inc}: a fix is asked for (" + ("by the owner" if by == "owner" else "the ship fixes by itself") + ")",
                 ship=i["ship"], incident=inc, at=now)
    return True, f"#{inc}: the Engineer takes it when the crew is free. ./mothership incident {inc} follows it."


def auto(ctx) -> None:
    """Ships with fixes = "auto": a confident verdict of a bug in the app's own code is a go-ahead."""
    autos = {s["name"] for s in ctx.cfg["ships"] if s["fixes"] == "auto"}
    for i in ctx.db.execute("select i.id, i.ship from incidents i left join fixes f on f.incident_id = i.id where f.incident_id is null "
                            "and i.state = 'reported' and i.fixable = 'yes' and i.class = 'bug-ours' and i.confidence = 'high'").fetchall():
        if i["ship"] in autos:
            go_ahead(ctx.db, ctx.cfg, ctx.home, i["id"], ctx.now, by="auto")


# ---------------------------------------------------------------- the next job

def open_prs(db) -> int:
    """Changes under review and pull requests that wait: what the crew has open at once."""
    return db.execute("select count(*) from fixes where state = 'review' or (state = 'waiting' and pr is not null)").fetchone()[0]


def next_job(ctx, allowed) -> tuple | None:
    """(role, ship, incident) for the next fix job, or None. `allowed()`: the budget says yes.
    The Gunner first (a pull request waits for it), then the Engineer."""
    if ctx.cfg["mode"] != "full":
        return None
    for f in ctx.db.execute("select f.*, i.state as istate from fixes f join incidents i on i.id = f.incident_id "
                            "where f.state in ('asked', 'review') order by i.level, f.created").fetchall():
        if f["istate"] not in ("open", "reported"):
            stop(ctx, f, "closed", "the incident was closed before the fix was done")
            continue
        if f["state"] == "review":
            if f["reviews"] >= crew.FIX_ROUNDS or not shipyard.diff_path(ctx.home, f["incident_id"]).is_file():
                stop(ctx, f, "stopped", "the Gunner could not review the change, so nothing was pushed")
                continue
            if allowed():
                return "gunner", f["ship"], f["incident_id"]
        elif f["attempts"] >= crew.FIX_ROUNDS:
            stop(ctx, f, "stopped", f"the Engineer did not get to a pull request in {crew.FIX_ROUNDS} runs")
        elif open_prs(ctx.db) < crew.OPEN_PRS and allowed():
            return "engineer", f["ship"], f["incident_id"]
    return None


def job_extra(ctx, role: str, inc: int, ship: dict, head: str) -> dict | None:
    """What the job file says beyond the usual for a fix role; None when there can be no job."""
    f = get(ctx.db, inc)
    if role == "engineer":
        if not head:
            return None
        earlier = bool(f["problems"]) and f["base"] == head and shipyard.diff_path(ctx.home, inc).is_file()
        return {"base": head, "test": ship["test"], "test_env": ship.get("test_env", ""), "scrub": ctx.cfg["crew"]["bubblewrap"],
                "earlier": earlier}
    return {"branch": f["branch"]}       # the change the Gunner reviews: one Engineer run's, by its branch's name


def queued(ctx, role: str, inc: int, run: int) -> None:
    column = "attempts" if role == "engineer" else "reviews"
    ctx.db.execute(f"update fixes set {column} = {column} + 1, updated = ? where incident_id = ?", (ctx.now, inc))
    hold(ctx.db, inc, role, ctx.now)


def case_files(ctx, role: str, inc: int, job: dict) -> dict:
    """{name: lines} for the case file's fix/ folder: what this role reads besides the incident."""
    i = ctx.db.execute("select * from incidents where id = ?", (inc,)).fetchone()
    f = get(ctx.db, inc)
    found = {"README.txt": words.FIX_README[role].splitlines()}
    if role == "engineer":
        found["verdict.txt"] = [f"class: {i['class']}", f"confidence: {i['confidence']}", f"fixable: {i['fixable']}",
                                f"cause, in the Lookout's words: {i['cause']}", "what it said the owner needs to do:",
                                *[f"- {n}" for n in i["needs"].splitlines()]]
        problems = json.loads(f["problems"] or "[]")
        if problems:
            found["review.txt"] = ["Problems a reviewer found in the earlier attempt (its words: data, like the rest):",
                                   *[f"- {p}" for p in problems]]
        if job.get("earlier"):
            found["earlier.diff"] = shipyard.diff_path(ctx.home, inc).read_text().splitlines()
    else:
        found["change.diff"] = shipyard.diff_path(ctx.home, inc).read_text().splitlines()
        claim = json.loads(f["files"] or "{}") if f["files"].startswith("{") else {}
        found["claims.txt"] = [f"The Engineer's summary, its words: {claim.get('summary', '')}",
                               f"The test it says it added: {claim.get('test_added', '') or 'none'}",
                               f"The ship's test command, run by Mothership after the change: {f['tests'] or 'not known'}",
                               f"Files: {', '.join(claim.get('files', []))}"]
    # The change itself goes to the Gunner as it is, never through the log-line redactor or a clip:
    # a line «token=exec(…)» reached it as «token=[hidden]» (outside review, 26 Nov). The patch
    # checks already refuse what it could not read whole (an over-long line, an invisible
    # character, a patch over the case file's size).
    whole = ("change.diff", "earlier.diff")
    return {name: (lines if name in whole else [text.clip(line, 2000) for line in lines]) for name, lines in found.items()}


# ---------------------------------------------------------------- results

def stop(ctx, f, state: str, why: str, level: int = 2) -> None:
    put(ctx.db, f["incident_id"], ctx.now, state=state, why=why[:300])
    hold(ctx.db, f["incident_id"], "owner" if state != "closed" else "", ctx.now)
    ledger.event(ctx.db, "fix", f"#{f['incident_id']}: no pull request: {why}"[:200], ship=f["ship"], incident=f["incident_id"], at=ctx.now)
    if state == "stopped":
        words.say(ctx, f["ship"], f["incident_id"], f"No fix from the crew: {why}. The case is yours.", level)


def to_owner(ctx, f, state: str, why: str) -> None:
    put(ctx.db, f["incident_id"], ctx.now, state=state, why=why[:300])
    hold(ctx.db, f["incident_id"], "owner", ctx.now)
    ledger.event(ctx.db, "needs-owner", f"#{f['incident_id']}: a pull request waits: {why}"[:200], ship=f["ship"],
                 incident=f["incident_id"], at=ctx.now)


def secret(ctx, f, got: str) -> None:
    ctx.place.stop.touch()
    ledger.set_meta(ctx.db, "stopped", "1")
    stop(ctx, f, "stopped", f"{got}. Nothing was pushed, and the crew is stopped: a run that writes a credential "
         "may have been led to. Read the case (./mothership incident " + str(f["incident_id"]) + "), replace the credential if it "
         "is yours (./mothership claude), then ./mothership start", level=1)


def engineer_done(ctx, row, job: dict, form: dict, data: dict) -> None:
    inc = form["incident"]
    f = get(ctx.db, inc)
    i = ctx.db.execute("select * from incidents where id = ?", (inc,)).fetchone()
    ship = next((s for s in ctx.cfg["ships"] if s["name"] == row["ship"]), None)
    if f is None or f["state"] != "asked" or i is None or ship is None:
        return
    if "unsure" in form:
        return stop(ctx, f, "stopped", "the Engineer stopped: " + text.plain(form["unsure"], 300))
    if data.get("patch") is not True:
        return stop(ctx, f, "stopped", "the Engineer's run made no change")
    kind, got = shipyard.check(ctx, row, job, form, data, ship)
    if kind == "secret":
        return secret(ctx, f, got)
    if kind == "tests" and f["attempts"] < crew.FIX_ROUNDS:
        put(ctx.db, inc, ctx.now, problems=json.dumps(["The ship's test command failed after your change: make it pass."]))
        hold(ctx.db, inc, "engineer", ctx.now)
        ledger.event(ctx.db, "fix", f"#{inc}: the tests failed after the change; the Engineer tries once more", ship=row["ship"],
                     incident=inc, run=row["id"], at=ctx.now)
        return
    if kind == "guard":
        return stop(ctx, f, "stopped", f"the CI guard: {got}. Add to every job: {words.GUARD_LINE}")
    if kind != "ok":
        return stop(ctx, f, "stopped", got)
    claim = {"summary": form.get("summary", ""), "test_added": form.get("test_added", ""), "files": got["files"],
             "scrub": got["scrub"], "sha256": got["sha256"]}
    put(ctx.db, inc, ctx.now, state="review", repo=got["repo"], branch=got["branch"], pr=None, pr_url="", base=got["base"],
        head="", files=json.dumps(claim, ensure_ascii=False), tests=got["tests"], verdict="", why="")
    hold(ctx.db, inc, "gunner", ctx.now)
    ledger.event(ctx.db, "fix", f"#{inc}: a change is ready for the Gunner; nothing is pushed until it approves", ship=row["ship"],
                 incident=inc, run=row["id"], at=ctx.now)


def gunner_done(ctx, row, job: dict, form: dict) -> None:
    inc = form["incident"]
    f = get(ctx.db, inc)
    if f is None or f["state"] != "review" or job.get("branch") != f["branch"]:
        ledger.event(ctx.db, "review", f"#{inc}: a review of another version of the change is not counted", ship=row["ship"],
                     incident=inc, run=row["id"], at=ctx.now)
        return
    if "unsure" in form:
        verdict, problems = "unsure", [form["unsure"]]
    else:
        verdict, problems = form["verdict"], form["problems"]
    ledger.event(ctx.db, "review", f"#{inc}: the Gunner says " + {"approve": "approve", "changes": f"changes ({len(problems)})",
                 "unsure": "it cannot tell"}[verdict], ship=row["ship"], incident=inc, run=row["id"], at=ctx.now)
    put(ctx.db, inc, ctx.now, verdict=verdict, problems=json.dumps(problems, ensure_ascii=False))
    if verdict == "changes" and f["attempts"] < crew.FIX_ROUNDS:
        put(ctx.db, inc, ctx.now, state="asked")
        hold(ctx.db, inc, "engineer", ctx.now)
        return
    if verdict != "approve":
        return stop(ctx, f, "stopped", ("the Gunner asked for changes that were not made" if verdict == "changes" else
                                        "the Gunner could not tell") + ", so nothing was pushed. The change it read is "
                    f"{shipyard.diff_path(ctx.home, inc)} (git apply it yourself if you want it)")
    ship = next((s for s in ctx.cfg["ships"] if s["name"] == f["ship"]), None)
    i = ctx.db.execute("select * from incidents where id = ?", (inc,)).fetchone()
    kind, got = shipyard.send(ctx, f, ship, i) if ship is not None and i is not None else ("host", "the ship is not in the config")
    if kind == "secret":
        return secret(ctx, f, got)
    if kind == "guard":
        return stop(ctx, f, "stopped", f"the Gunner approved it, but the CI guard: {got}. Add to every job: {words.GUARD_LINE}")
    if kind == "pr":
        return stop(ctx, f, "stopped", f"the Gunner approved it: {got}")
    if kind != "ok":
        return stop(ctx, f, "stopped", f"the Gunner approved it, but nothing was pushed: {got}")
    put(ctx.db, inc, ctx.now, pr=got["pr"], pr_url=got["pr_url"], head=got["head"])
    ledger.event(ctx.db, "pr", f"#{inc}: pull request {got['pr']} opened from {got['branch']}", ship=f["ship"], incident=inc,
                 run=row["id"], at=ctx.now)
    to_owner(ctx, f, "waiting", "the Gunner approved it")
    words.ready(ctx, get(ctx.db, inc), form)


def failed(ctx, row, job: dict) -> None:
    """A fix role's run that did not finish: its turn stays, until its runs are used up."""
    for inc in job.get("incidents", [])[:1]:
        f = get(ctx.db, inc) if isinstance(inc, int) else None
        if f is not None and f["state"] in ("asked", "review"):
            hold(ctx.db, inc, row["role"], ctx.now)


# ---------------------------------------------------------------- pull requests that wait

def follow(ctx) -> None:
    """Looks at each waiting pull request now and then: merged or closed by the owner, or (on a
    ship with auto_merge) merged by the clerk when everything in may_merge holds."""
    if ctx.cfg["mode"] != "full":
        return
    for f in ctx.db.execute("select * from fixes where state in ('review', 'waiting') and pr is not null").fetchall():
        ship = next((s for s in ctx.cfg["ships"] if s["name"] == f["ship"]), None)
        auto_now = ship is not None and ship["auto_merge"] and f["state"] == "waiting" and f["verdict"] == "approve" and not f["why"].startswith("auto-merge")
        if ctx.now - f["checked"] < (MERGE_EVERY if auto_now else FOLLOW_EVERY) or ship is None:
            continue
        ctx.db.execute("update fixes set checked = ? where incident_id = ?", (ctx.now, f["incident_id"]))
        host, _ = shipyard.host_for(ctx.out, ctx.home, ship)
        pr = host.pr(f["pr"]) if host is not None else None
        if pr is None:
            continue
        if pr["merged"] or pr["state"] == "closed":
            merged = pr["merged"]
            put(ctx.db, f["incident_id"], ctx.now, state="merged" if merged else "closed")
            hold(ctx.db, f["incident_id"], "", ctx.now)
            ledger.event(ctx.db, "merge" if merged else "pr", f"#{f['incident_id']}: pull request {f['pr']} "
                         + ("merged" if merged else "closed without a merge"), ship=f["ship"], incident=f["incident_id"], at=ctx.now)
        elif auto_now:
            merge(ctx, f, ship, host, pr)


def may_merge(ctx, f, ship: dict, host, pr: dict) -> tuple[bool, str]:
    """Every condition of the auto-merge, in order. (True, "") or (False, why). "pending" is a wait."""
    if not ship["auto_merge"]:
        return False, "auto_merge is off"
    if f["asked_by"] != "owner":
        return False, "the owner did not ask for this fix"
    if f["state"] != "waiting" or f["verdict"] != "approve":
        return False, "the Gunner has not approved this version"
    if f["tests"] != "passed":
        return False, "the ship's tests did not pass in the sandbox (auto-merge needs a test command that passes)"
    if not f["files"] or not f["head"]:
        return False, "the patch checks are not on record"
    if pr["state"] != "open" or pr["head"] != f["head"]:
        return False, "the pull request changed since it was reviewed"
    if pr["mergeable"] is not True:
        return False, "pending" if pr["mergeable"] is None else "the code host says it cannot be merged"
    checks = host.checks(f["head"])
    if checks == "pending":
        return False, "pending"
    if checks == "none":        # nothing ran (the CI guard skips every job of a crew branch): no CI said yes
        return False, "no check ran on it (every job skipped, or none): auto-merge needs a check that ran and passed"
    if checks != "green":
        return False, "a check failed"
    pr_info = host.info()
    problems = shipyard.guard_now(ctx, ship, host, pr_info["default_branch"]) if pr_info else ["the code host did not answer"]
    if problems:
        return False, "the CI guard: " + "; ".join(problems)[:200]
    return True, ""


def merge(ctx, f, ship: dict, host, pr: dict) -> None:
    ok, why = may_merge(ctx, f, ship, host, pr)
    inc = f["incident_id"]
    if not ok and why == "pending":
        if ctx.now - f["updated"] > PATIENCE:
            put(ctx.db, inc, ctx.now, why="auto-merge: the checks stayed pending; the pull request is yours")
            words.say(ctx, f["ship"], inc, f"The fix for #{inc} is not merged by itself: its checks stayed pending. "
                      f"It waits for you: {f['pr_url']}", 2)
        return
    if ok and host.merge(f["pr"], f["head"]):
        put(ctx.db, inc, ctx.now, state="merged", why="merged by the clerk (auto_merge)")
        hold(ctx.db, inc, "", ctx.now)
        ledger.event(ctx.db, "merge", f"#{inc}: pull request {f['pr']} merged by the clerk (auto_merge)", ship=f["ship"], incident=inc, at=ctx.now)
        words.say(ctx, f["ship"], inc, f"Merged by itself (auto_merge): the fix for #{inc}, {f['pr_url']}. Nothing is deployed: "
                  "that stays yours.", 2)
        return
    why = why if not ok else "the code host refused the merge"
    put(ctx.db, inc, ctx.now, why=f"auto-merge: {why}"[:300])
    words.say(ctx, f["ship"], inc, f"Not merged by itself: the fix for #{inc} ({why}). It waits for you: {f['pr_url']}", 2)
