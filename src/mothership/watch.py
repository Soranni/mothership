"""The watch: one pass over every ship, with no AI anywhere.

For every ship it reads the new log lines of its containers, units and files, their health, and
its 5xx answers; turns problems into incidents (one per fingerprint, counted), levels them by the
table in levels.py, records what it would wake, and sends the S1 alarm to the notifiers.

Log text is evidence, never instruction: it is stored redacted and cut in `samples`, a redacted
title goes on the incident, and an event's text is always our own words. The one thing a
notification quotes from a log is the incident's title, made harmless first (text.plain).

Everything outside the ledger goes through Outside, so the tests run without Docker. One ship or
source failing is said on stderr (and kept for `status`), and the rest go on.
"""

import fcntl
import json
import time
from pathlib import Path

from . import clerk, gather, ledger, levels, outside, restart, sources, summary, tell, text
from .gather import Gathered
from .outside import Outside

NEW_PER_PASS = 5           # new log incidents per ship per pass; the rest fold into one
ALARMS_PER_HOUR = 3        # alarms across all ships; the rest are held back and summed up hourly
KEEP_DAYS = 30             # events and wakes
KEEP_HOURLY_DAYS = 14      # hourly counts
KEEP_QUIET_DAYS = 90       # a quiet incident nobody ran on, with its samples: a flood of lines must not grow the ledger for ever
QUIET_AFTER = 24 * 3600    # a small incident (S3, S4) without a line this long closes itself
QUIET_PER_PASS = 200       # … at most this many in one pass
TWIN_FRESH = 3600          # a test copy's incident is «the same as on the app» while that one was seen this recently
KNOWN_BY_STATE = {"noise": "noise", "closed": "fixed"}
WHAT = {"web": "many 5xx answers to users", "error": "errors in the log", "warning": "many warnings in the log"}


# ---------------------------------------------------------------- settling an incident

def times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def alarm_text(ship: dict, g: Gathered, incident: int, first: float, count: int, cfg: dict, now: float) -> str:
    """The S1 alarm: our own words, the names from the config and numbers. The one thing taken
    from a log is the incident's title, on a line of its own, made harmless and marked as a quote."""
    if g.what in ("down", "unhealthy") and g.kind in ("container", "unit"):
        what = f"{g.kind} {g.source} is {'down' if g.what == 'down' else 'unhealthy'}"
    elif g.kind == "alert":
        what = "an alert says it is down" if g.what == "down" else "an alert came in"
    elif g.what == "error" and g.critical:
        what = "errors in the log that hold one of its critical words"
    else:
        what = WHAT[g.what]
    lines = [f"ALARM S1 – {ship['name']}: {what}. {tell.since(first, now, cfg['timezone'])}, {times(count)}. Incident #{incident}."]
    if g.kind in ("log", "alert"):
        lines.append(tell.quoted(g.title))
    lines.append(f"More: ./mothership incident {incident}")
    return "\n".join(lines)


def settle(db, cfg: dict, ship: dict, g: Gathered, now: float) -> tuple | None:
    """Writes the incident, its counts and its level; returns the S1 alarm to send once committed."""
    app = ship["name"]
    row = db.execute("select * from incidents where ship = ? and fingerprint = ?", (app, g.fingerprint)).fetchone()
    if row is None:
        known = "new"
        incident = db.execute(
            "insert into incidents (ship, fingerprint, kind, title, level, state, first_seen, last_seen, count, updated) "
            "values (?, ?, ?, ?, 4, ?, ?, ?, ?, ?)",
            (app, g.fingerprint, g.kind, g.title, "noise" if g.noise else "open", g.first, g.last, g.count, now)).lastrowid
        before, by, first, count = None, "rule", g.first, g.count
    else:
        incident, before, by = row["id"], row["level"], row["level_by"]
        known = KNOWN_BY_STATE.get(row["state"], "known")
        first, count = row["first_seen"], row["count"] + g.count
        db.execute("update incidents set last_seen = max(last_seen, ?), count = ?, updated = ? where id = ?",
                   (g.last, count, now, incident))
        if row["state"] in ("closed", "quiet"):   # back again: from a fix it is a regression, from quiet just open
            ledger.set_state(db, incident, "open", now)
            by = "rule"                           # … and whatever the Lookout once made of it, the table levels it anew

    for hour, n in g.hours.items():
        db.execute("insert into hourly (incident_id, hour, n) values (?, ?, ?) "
                   "on conflict(incident_id, hour) do update set n = n + excluded.n", (incident, hour, n))
    have = db.execute("select count(*) from samples where incident_id = ?", (incident,)).fetchone()[0]
    fresh = g.samples[:max(0, ledger.SAMPLES - have)]
    if not fresh and g.samples:          # full: the newest line replaces the newest stored one
        db.execute("delete from samples where rowid = (select max(rowid) from samples where incident_id = ?)", (incident,))
        fresh = g.samples[-1:]
    db.executemany("insert into samples (incident_id, ts, source, line) values (?, ?, ?, ?)",
                   [(incident, at, source[-120:], line) for at, source, line in fresh])   # a long path keeps its end

    in_5m, in_15m = gather.bump_window(db, f"rate:{incident}", g.minutes, now)
    seen = levels.Seen(g.what, ship["weight"], known=known, noise=g.noise, critical=g.critical,
                       in_5m=in_5m, in_15m=in_15m, unhealthy_for=g.unhealthy_for,
                       refused=g.kind == "log" and g.refused is True)
    level, why = levels.level(seen)
    if g.twin and level < 4:
        # The same trouble on the ship this one is a test copy of: one thing to look at, not two.
        same = db.execute(f"select id from incidents where ship = ? and fingerprint = ? and last_seen > ? "
                          f"and {ledger.LIVE}", (ship["copy_of"], g.twin, now - TWIN_FRESH)).fetchone()
        if same:
            level, why = 4, f"the same as #{same[0]} on {ship['copy_of']}"
    if by == "lookout" and before is not None and level > 1:
        # The Lookout looked and set another level: it holds while the incident stays open. Not
        # against an S1: what the table calls S1 is S1, whatever a run once said.
        level, why = before, "level set by the Lookout"
    else:
        by = "rule"
    db.execute("update incidents set level = ?, level_by = ? where id = ?", (level, by, incident))

    if row is None:
        ledger.event(db, "incident", f"New incident #{incident} ({g.kind}), S{level}", ship=app, incident=incident, at=now)
    elif before != level:
        ledger.event(db, "level", f"Incident #{incident}: S{before} → S{level}", ship=app, incident=incident, at=now)

    last_alarm, last_lookout, last_batch = db.execute(
        "select max(case when action = 'alarm' then at end), max(case when action in ('alarm', 'lookout') then at end), "
        "max(case when action = 'batch' then at end) from wakes where incident_id = ?", (incident,)).fetchone()
    act, reason = levels.action(level, now=now, muted=g.muted, last_alarm=last_alarm,
                                last_lookout=last_lookout, last_batch=last_batch)
    # The table of what each level wakes is kept from the first day. In watch mode there is no
    # Lookout to wake: "lookout" and "batch" are what would have been handed to it.
    if act != "none" or row is None or before != level:
        db.execute("insert into wakes (incident_id, at, level, action, reason) values (?, ?, ?, ?, ?)",
                   (incident, now, level, act, f"{why}; {reason}"[:200]))
    if act == "alarm":
        return app, incident, alarm_text(ship, g, incident, first, count, cfg, now)
    return None


def fold(db, ship: str, gathered: dict[str, Gathered]) -> None:
    """At most NEW_PER_PASS new log incidents per ship per pass: a flood of lines that each differ
    in a word must not grow the ledger (or the alarms) without bound. The rest become one incident."""
    new = [g for g in gathered.values() if g.kind == "log" and db.execute(
        "select 1 from incidents where ship = ? and fingerprint = ?", (ship, g.fingerprint)).fetchone() is None]
    if len(new) <= NEW_PER_PASS:
        return
    new.sort(key=lambda g: (g.what != "error", g.first))
    rest = new[NEW_PER_PASS:]
    fp = text.fingerprint(ship, "many new errors at once", own=True)
    many = Gathered(fp, "log", "warning", "Many new, different error lines at once", rest[0].source)
    many.noise = False      # the fold is never noise: a later burst of new errors must always show
    many.refused = False    # … nor a refusal, whatever the lines folded into it were
    for g in rest:
        del gathered[g.fingerprint]
        many.what = "error" if g.what == "error" else many.what
        many.critical = many.critical or g.critical
        many.count += g.count
        many.first = g.first if not many.first else min(many.first, g.first)
        many.last = max(many.last, g.last)
        many.hours.update(g.hours)
        many.minutes.update(g.minutes)
        many.muted = many.muted and g.muted
        many.samples = (many.samples + g.samples[:1])[:ledger.SAMPLES]
    gathered[fp] = many


# ---------------------------------------------------------------- one pass

def said(error: Exception) -> str:
    """An error for stderr and `status`: its kind, and its text only when the text is our own."""
    own = isinstance(error, (outside.Timeout, OSError)) and str(error)
    return f"{error.__class__.__name__}: {error}"[:160] if own else error.__class__.__name__


def read_source(db, out: Outside, ship: dict, kind: str, name: str, muted: bool, rows: list, now: float, into: dict) -> None:
    """One container, unit or file pattern: its new lines, as records, gathered."""
    app = ship["name"]
    if kind == "files":
        for path, key, lines, capped, skipped in sources.file_lines(db, out, app, name, now):
            if skipped:
                ledger.event(db, "skipped", f"Log lines in {path[-120:]} skipped: {skipped // 1_000_000} MB unread, "
                                            f"reading jumped ahead to now", ship=app, at=now)
            gather.logs(ship, name, path, sources.take(db, out, app, key, path, lines, capped, now, None), muted, rows, into)
        return
    read = sources.docker_lines if kind == "docker" else sources.journal_lines
    lines, capped = read(db, out, name, now)
    jump = f"{sources.docker_stamp(now - sources.LAG_KEEP)} 0" if kind == "docker" else f"t:{now - sources.LAG_KEEP:.0f}"
    found = sources.take(db, out, app, f"logs:{kind}:{name}", name, lines, capped, now, jump)
    gather.logs(ship, name, name, found, muted, rows, into)


def watch_ship(db, out: Outside, cfg: dict, ship: dict, web: list, rows: list, now: float) -> tuple[list, list]:
    """Gathers and settles one ship; returns the alarms to send and the containers to start after
    the commit. A command that does not answer fails the whole ship (rolled back, cursors kept)."""
    app = ship["name"]
    gathered: dict[str, Gathered] = {}
    try:
        docker = gather.container_states(out, ship["docker"]) if ship["docker"] else {}
    except Exception as e:
        out.warn(f"{app}: docker inspect failed: {said(e)}")
        docker = None
    for kind in ("docker", "journald", "files"):
        for name in ship[kind]:
            try:
                started = (docker or {}).get(name, {}).get("started") if kind == "docker" else None
                read_source(db, out, ship, kind, name, bool(started and now - started < gather.START_MUTE), rows, now, gathered)
                ledger.drop_cursor(db, f"slow:{app}:{name}")
            except outside.Timeout as e:
                # One slow source fails alone: the others and the health check still run. Before,
                # a log too big to read in time rolled the whole ship back on every pass, down and
                # unhealthy containers included, with no word but a line in status (outside review).
                out.warn(f"{app}/{name}: {said(e)}")
                slow(db, out, app, name, now)
            except Exception as e:
                out.warn(f"{app}/{name}: {said(e)}")
    start = []
    if docker is not None and ship["docker"]:
        start = gather.health(db, out, ship, "container", ship["docker"], docker, now, gathered)
    if ship["journald"]:
        units = gather.unit_states(out, ship["journald"])
        gather.health(db, out, ship, "unit", list(units), units, now, gathered)
    gather.web(db, ship, web, now, gathered)
    fold(db, app, gathered)
    alarms = [settle(db, cfg, ship, g, now) for g in gathered.values()]
    return [a for a in alarms if a], [(ship, name, (docker or {}).get(name, {})) for name in start]


SLOW_PASSES = 3     # a source too slow this many passes in a row is said to the owner, once


def slow(db, out: Outside, app: str, name: str, now: float) -> None:
    key = f"slow:{app}:{name}"
    n = int(ledger.get_cursor(db, key) or 0) + 1
    ledger.set_cursor(db, key, str(n), now)
    if n == SLOW_PASSES:
        tell.deliver(db, out, f"{app}: the watch cannot read {name} in time ({n} passes in a row). Its errors are not "
                              f"seen until that is put right: ./mothership doctor", 2, now)


def send_alarms(db, out: Outside, alarms: list[tuple], now: float) -> None:
    """After the commit, so a killed pass or a failed commit never sends the same alarm twice. At
    most ALARMS_PER_HOUR across the ships; the rest are counted and summed up in one message an hour."""
    try:
        recent = [t for t in json.loads(ledger.get_cursor(db, "alarms:sent") or "[]") if now - t < 3600]
        held, summed = (json.loads(ledger.get_cursor(db, "alarms:held") or "[0, 0]") + [0, 0])[:2]
    except (ValueError, TypeError):
        recent, held, summed = [], 0, 0
    for app, incident, message in alarms:
        row = db.execute("select kind from incidents where id = ?", (incident,)).fetchone()
        if row is not None and row["kind"] in ("container", "unit"):
            # What the watch saw itself (a container or service down or unhealthy) is never held back,
            # nor counted: log lines an attacker writes must not be able to use up the hour's alarms
            # and silence a real outage (outside review, 26 Nov).
            label = tell.deliver(db, out, message, 1, now)
        elif len(recent) < ALARMS_PER_HOUR:
            recent.append(now)
            label = tell.deliver(db, out, message, 1, now)
        else:
            held += 1
            label = "held back (too many alarms this hour)"
        ledger.event(db, "alarm", f"S1 alarm for #{incident} {label}", ship=app, incident=incident, at=now)
    if held and now - summed >= 3600:
        alarms_held = "S1 alarm" if held == 1 else "S1 alarms"
        tell.deliver(db, out, f"ALARM: {held} more {alarms_held} held back (more than {ALARMS_PER_HOUR} an hour). "
                              f"All of them: ./mothership status", 1, now)
        ledger.event(db, "alarm", f"{held} {alarms_held} held back, summed up in one message", at=now)
        held, summed = 0, now
    ledger.set_cursor(db, "alarms:sent", json.dumps(recent), now)
    ledger.set_cursor(db, "alarms:held", json.dumps([held, summed]), now)
    db.commit()


def close_quiet(db, now: float) -> None:
    """A small incident with no line for a day closes itself: it stays in the ledger as «quiet»,
    the event says so, and the same line later opens it again. S1 and S2 never do."""
    rows = db.execute("select id, ship from incidents where level >= 3 and state in ('open', 'reported') and holder = '' "
                      "and last_seen < ? order by last_seen limit ?", (now - QUIET_AFTER, QUIET_PER_PASS)).fetchall()
    for row in rows:
        ledger.set_state(db, row["id"], "quiet", now)
        ledger.event(db, "quiet", "closed by itself: quiet for 24 hours", ship=row["ship"], incident=row["id"], at=now)


def prune(db, now: float) -> None:
    """Old rows go: events and wakes after KEEP_DAYS, hourly counts after KEEP_HOURLY_DAYS, and
    the place in a log file that has not been there for a week."""
    db.execute("delete from events where at < ?", (now - KEEP_DAYS * 86400,))
    db.execute("delete from wakes where at < ?", (now - KEEP_DAYS * 86400,))
    db.execute("delete from hourly where hour < ?", (int((now - KEEP_HOURLY_DAYS * 86400) // 3600),))
    db.execute("delete from cursors where (source like 'rate:%' or source like 'web5xx:%') and updated < ?",
               (now - gather.WINDOW * 60,))
    db.execute("delete from cursors where source like 'file:%' and updated < ?", (now - 7 * 86400,))
    # Quiet incidents not seen for KEEP_QUIET_DAYS, that no run or fix was about. One closed as fixed
    # or ignored stays: that is what the watch remembers them by.
    old = ("select id from incidents where state = 'quiet' and class = '' and last_seen < ? and id not in (select incident_id from runs "
           "where incident_id is not null) and id not in (select incident_id from fixes) limit 5000")
    cut = (now - KEEP_QUIET_DAYS * 86400,)
    for table in ("samples", "hourly", "wakes"):
        db.execute(f"delete from {table} where incident_id in ({old})", cut)
    db.execute(f"delete from incidents where id in ({old})", cut)


def watch(db, out: Outside, cfg: dict) -> None:
    """One pass. What could not be read is kept (a few lines of our own words) for `status`."""
    now = out.now()
    out.trouble.clear()
    walk(db, out, cfg, now)
    ledger.set_meta(db, "trouble", "\n".join(t[:110] for t in out.trouble[:4]))
    ledger.set_meta(db, "watch_at", f"{now:.0f}")   # the pass was walked: `status` shows it, and sees when it stops
    db.commit()


def walk(db, out: Outside, cfg: dict, now: float) -> None:
    try:
        rows = db.execute("select ship, kind, pattern from noise").fetchall()
    except Exception as e:
        out.warn(f"noise rules unreadable: {e.__class__.__name__}")
        rows = []
    web = sources.read_web(db, out, cfg["ships"], now)
    db.commit()
    alarms, start = [], []
    for ship in cfg["ships"]:
        try:
            found, down = watch_ship(db, out, cfg, ship, web.get(ship["name"], []), rows, now)
            db.commit()
            alarms += found
            start += down
        except Exception as e:
            db.rollback()
            out.warn(f"{ship['name']}: {said(e)}")
    for what, step in (("alarms", lambda: send_alarms(db, out, alarms, now)),
                       ("restarts", lambda: [restart.start(db, out, s["name"], name, state, now) for s, name, state in start]),
                       ("closing quiet incidents", lambda: close_quiet(db, now)),
                       ("the morning summary", lambda: summary.morning(db, out, cfg, now)),
                       ("pruning", lambda: prune(db, now))):
        try:
            step()
            db.commit()
        except Exception as e:
            db.rollback()
            out.warn(f"{what}: {said(e)}")


def lock(path: Path, wait: float = 0):
    """The one lock a pass holds. None when another pass has it (after waiting up to `wait` seconds)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(path, "a")
    until = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= until:
                handle.close()
                return None
            time.sleep(0.1)


def once(folder: Path, cfg: dict, out: Outside) -> int:
    """One pass: 0 when it was walked (or another pass is going), 1 when it could not be."""
    held = lock(folder / "watch.lock")
    if held is None:
        out.warn("the last pass is still going; skipping this one")
        return 0
    try:
        db = ledger.connect(folder / "ledger.db")
        try:
            watch(db, out, cfg)
            clerk.tick(folder, db, out, cfg)        # the crew's minute, after the watch's, under the same lock
        finally:
            db.close()
    except Exception as e:
        out.warn(f"the pass failed: {said(e)}")
        return 1
    finally:
        held.close()
    return 0
