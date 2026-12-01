"""What the ship page draws, as plain dicts made from the ledger, the config and the Probe.

    state()     the whole picture: ships, open incidents, what waits for the owner, the watch,
                the notifiers, this machine, and the crew when there is one
    events()    the ledger's events after an id, at most EVENTS_MAX
    incident()  one incident's case: its evidence lines, its counts per hour, what was done

The ledger is opened read-only. The crew's part of it (a `runs` table, more columns on incidents,
budget keys in `meta`) is being built: every read here takes a missing table or column as "no crew
yet" and goes on. Everything that leaves is cut and of a known type: the page is told nothing it
could mistake for markup or for a key of its own.
"""

import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs, quote

from . import config, status

ROLES = ("lookout", "engineer", "gunner")               # the crew the page draws
CREW_KINDS = ("run-start", "run-end", "tool", "verdict", "needs-owner", "fix", "pr", "review", "merge")
OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z")
REPO = re.compile(r"^(?!\.\.?\Z)[A-Za-z0-9._-]{1,100}\Z")
OPEN_STATES = ("open", "investigating", "reported")
CLOSED_STATES = ("quiet", "closed", "noise")
META_KEYS = ("mode", "stopped", "day_usd", "week_usd", "spent_day", "spent_week")
USAGE = (("day", 86400), ("week", 7 * 86400), ("month", 30 * 86400), ("all", None))
BUSY_TIMEOUT = 2           # seconds to wait for a pass that is writing; then this poll says the ledger is busy
RUN_STALE = 3600           # a run that started longer ago and never ended is dead
EVENTS_MAX = 200
INCIDENTS_MAX = 50
CLOSED_DAYS, CLOSED_MAX = 7, 60
STEPS = 8                  # the newest tool events of a run, shown as its steps
NUMBER = re.compile(r"[0-9]{1,15}")


def text(value, limit: int) -> str:
    """A string from the ledger, cut: never trusted to be a string, or to be short."""
    return "" if value is None else str(value)[:limit]


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else None


def moment(value) -> float | None:
    """A Unix time kept as text in `meta`, or None (also for NaN and infinity)."""
    try:
        at = float(value)
    except (TypeError, ValueError):
        return None
    return at if 0 < at < 1e11 else None


# ---------------------------------------------------------------- the ledger, read-only

class Busy(Exception):
    """A pass is writing right now: the caller says so instead of showing an empty ship."""


def open_ledger(path: Path):
    """The ledger read-only, or None when there is none yet (no pass has run)."""
    if not Path(path).is_file():
        return None
    db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=BUSY_TIMEOUT)
    db.row_factory = sqlite3.Row
    return db


def rows(db, sql: str, args=()) -> list:
    """The rows, or none when the table or column is not there (the crew's part comes later).
    A locked ledger is not "nothing there": it raises Busy."""
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        code = getattr(e, "sqlite_errorcode", None)
        if (code is not None and code & 0xFF in (5, 6)) or "locked" in str(e) or "busy" in str(e):
            raise Busy() from e
        return []
    except sqlite3.Error:
        return []


def col(r, key):
    """A column of a row, or None when this ledger has no such column."""
    return r[key] if key in r.keys() else None


def one(db, sql: str, args=()):
    found = rows(db, sql, args)
    return found[0][0] if found else None


def needs(value) -> list:
    """The Lookout's "needs": a JSON list of strings, or lines of text."""
    raw = text(value, 2000)
    try:
        items = json.loads(raw)
    except ValueError:
        items = raw.splitlines()
    if not isinstance(items, list):
        items = [items]
    return [text(i, 160) for i in items if i not in (None, "")][:5]


def incident_row(r) -> dict:
    return {"id": number(r["id"]), "ship": text(r["ship"], 32), "level": number(r["level"]), "state": text(r["state"], 20),
            "kind": text(r["kind"], 12), "title": text(r["title"], 200), "count": number(r["count"]),
            "first_seen": number(r["first_seen"]), "last_seen": number(r["last_seen"]),
            "class": text(col(r, "class"), 30), "confidence": text(col(r, "confidence"), 12),
            "cause": text(col(r, "cause"), 400), "fixable": text(col(r, "fixable"), 10), "needs": needs(col(r, "needs"))}


# ---------------------------------------------------------------- the crew (when the ledger has one)

def has_crew(db, cfg: dict | None) -> bool:
    """A crew is connected: the mode says so, or a run has been made. (The tables alone say
    nothing: every ledger has them, also one that only ever watched.)"""
    if (cfg or {}).get("mode") in ("lookout", "full"):
        return True
    return bool(rows(db, "select 1 from runs limit 1"))


def event_role(db, r) -> str:
    """Who an event is about: its own `role` when the ledger keeps one, else whoever ran on that incident."""
    role = col(r, "role")
    if role is None and col(r, "run_id") is not None:
        # The run the event names: the newest run on the incident would call every line of a fix
        # the Gunner's, the Lookout's and the Engineer's too (seen on the test bed, 26 Nov).
        role = one(db, "select role from runs where id = ?", (r["run_id"],))
    if role is None and r["kind"] in CREW_KINDS and r["incident_id"] is not None:
        role = one(db, "select role from runs where incident_id = ? and role in (%s) order by id desc limit 1" % ",".join("?" * len(ROLES)),
                   (r["incident_id"], *ROLES))
    return role if role in ROLES else ""


def crew(db, now: float) -> dict:
    """Per role: the run it is on now (or None: asleep), its newest steps, and its last runs."""
    out = {}
    for role in ROLES:
        run = None
        for r in rows(db, "select id, incident_id, ship, state, coalesce(started, created) as started, turns, cost_usd "
                          "from runs where role = ? and state in ('queued', 'running') and ended is null "
                          "and coalesce(started, created) > ? order by id desc limit 1", (role, now - RUN_STALE)):
            steps = rows(db, "select id, at, text from events where kind = 'tool' and incident_id is ? and at >= ? "
                             "order by id desc limit ?", (r["incident_id"], (number(r["started"]) or 0) - 1, STEPS))
            run = {"id": number(r["id"]), "incident": number(r["incident_id"]), "ship": text(r["ship"], 32),
                   "state": text(r["state"], 20), "started": number(r["started"]), "turns": number(r["turns"]),
                   "cost_usd": number(r["cost_usd"]),
                   "steps": [{"at": number(s["at"]), "text": text(s["text"], 200)} for s in reversed(steps)]}
        last = [{"id": number(r["id"]), "ship": text(r["ship"], 32), "incident": number(r["incident_id"]),
                 "state": text(r["state"], 20), "ended": number(r["ended"]), "turns": number(r["turns"]),
                 "cost_usd": number(r["cost_usd"])}
                for r in rows(db, "select id, ship, incident_id, state, ended, turns, cost_usd from runs "
                                  "where role = ? and ended is not null order by id desc limit 3", (role,))]
        out[role] = {"run": run, "last": last}
    return out


def budget(db, cfg: dict) -> dict:
    """What the crew may spend and has spent: the ledger's own numbers, the config's limits until it has them."""
    meta = {r[0]: r[1] for r in rows(db, "select key, value from meta where key in (%s)" % ",".join("?" * len(META_KEYS)), META_KEYS)}
    out = {"mode": text(meta.get("mode"), 20), "stopped": str(meta.get("stopped", "")).lower() in ("1", "true", "yes")}
    for key in ("day_usd", "week_usd", "spent_day", "spent_week"):
        try:
            out[key] = round(float(meta[key]), 4)
        except (KeyError, TypeError, ValueError):
            out[key] = number((cfg or {}).get("budget", {}).get(key)) if key.endswith("_usd") else 0.0
    day, spent = out["day_usd"], out["spent_day"]
    out["left_pct"] = round(max(0.0, min(100.0, 100 * (day - (spent or 0)) / day))) if day and day > 0 else None
    return out


def usage(db, now: float) -> list:
    """What the runs were counted at, per role, for the last 24 hours, 7 days, 30 days and in all."""
    out = []
    for key, span in USAGE:
        found = rows(db, "select role, count(*), sum(cost_usd) from runs where coalesce(ended, created) > ? group by role",
                     (now - span if span else 0,))
        roles = {r[0]: {"runs": number(r[1]) or 0, "usd": round(float(number(r[2]) or 0), 4)} for r in found if r[0] in ROLES}
        out.append({"key": key, "runs": sum(v["runs"] for v in roles.values()),
                    "usd": round(sum(v["usd"] for v in roles.values()), 4), "roles": roles})
    return out


# ---------------------------------------------------------------- the ledger's part of the state

def closed(db, now: float) -> list:
    """What left the open list in the last week, newest first, and which way it went: closed by
    the owner, closed by itself, fixed, or ignored. Any of them can be opened again."""
    out = []
    for r in rows(db, "select * from incidents where state in ('quiet', 'closed', 'noise') and updated > ? "
                      "order by updated desc limit ?", (now - CLOSED_DAYS * 86400, CLOSED_MAX)):
        i = incident_row(r)
        at = number(r["updated"]) or 0
        itself = rows(db, "select 1 from events where incident_id = ? and kind in ('quiet', 'recovered') and at >= ? limit 1",
                      (i["id"], at - 120))
        i["closed_at"] = at
        i["how"] = {"closed": "fixed", "noise": "ignored"}.get(i["state"]) or ("itself" if itself else "owner")
        out.append(i)
    return out


def notifiers(db, cfg: dict | None) -> list:
    out = []
    for name in (cfg or {}).get("notify", {}):
        try:
            h = json.loads(one(db, "select value from meta where key = ?", (f"notify:{name}",)) or "{}")
            ok, failed, why = moment(h.get("ok")), moment(h.get("failed")), text(h.get("why"), 80)
        except (ValueError, AttributeError):
            ok, failed, why = None, None, ""
        out.append({"name": text(name, 12), "ok": ok, "failed": failed, "why": why if (failed or 0) > (ok or 0) else "",
                    "state": "bad" if (failed or 0) > (ok or 0) else "ok" if ok else "off"})
    return out


def ledger_view(db, cfg: dict | None, now: float) -> dict:
    db.execute("select count(*) from sqlite_master").fetchone()      # raises if the file is not a database at all
    incidents = [incident_row(r) for r in rows(
        db, "select * from incidents where state in (%s) order by level, last_seen desc limit ?" % ",".join("?" * len(OPEN_STATES)),
        (*OPEN_STATES, INCIDENTS_MAX))]
    fixes_on = (cfg or {}).get("mode") == "full"
    found = {r["incident_id"]: r for r in rows(db, "select incident_id, state, repo, pr, verdict from fixes")}
    ships = {s["name"]: s for s in (cfg or {}).get("ships", [])}
    for i in incidents:
        f = found.get(i["id"])
        ship = ships.get(i["ship"], {})
        i["fix"] = text(f["state"], 12) if f is not None else ""
        i["can_fix"] = bool(fixes_on and i["fixable"] == "yes" and i["state"] in ("open", "reported") and ship.get("repo")
                            and ship.get("fixes") != "off" and i["fix"] not in ("asked", "review", "waiting"))
        owner, _, name = text(f["repo"] if f is not None else "", 140).partition("/")
        i["pr"] = ({"owner": owner, "repo": name, "number": number(f["pr"]), "verdict": text(f["verdict"], 10)}
                   if f is not None and number(f["pr"]) and OWNER.match(owner) and REPO.match(name) else None)
    # What only the owner can end: an S1 or S2 never closes itself, a report says what it needs, a pull request waits.
    waiting = [dict(i, why="pr" if i["fix"] == "waiting" and i["pr"] else "report" if i["state"] == "reported" else "look")
               for i in incidents if (i["fix"] == "waiting" and i["pr"]) or (i["state"] == "open" and (i["level"] or 4) <= 2)
               or (i["state"] == "reported" and (i["needs"] or (i["level"] or 4) <= 2))]
    said = rows(db, "select at, text from events where kind in ('alarm', 'summary') order by id desc limit 1")
    restarted = rows(db, "select at, text from events where kind = 'restart' order by id desc limit 1")
    alert = rows(db, "select count(*), max(last_seen), sum(state = 'open') from incidents where kind = 'alert'")
    out = {"incidents": incidents, "waiting": waiting, "closed": closed(db, now),
           "watch_at": moment(one(db, "select value from meta where key = 'watch_at'")),
           "trouble": [text(t, 120) for t in text(one(db, "select value from meta where key = 'trouble'"), 600).splitlines() if t][:4],
           "notifiers": notifiers(db, cfg),
           "last_message": {"at": number(said[0]["at"]), "text": text(said[0]["text"], 200)} if said else None,
           "last_event": one(db, "select max(id) from events") or 0,
           "record": {"incidents": one(db, "select count(*) from incidents") or 0, "events": one(db, "select count(*) from events") or 0,
                      "noise": one(db, "select count(*) from noise") or 0, "since": number(one(db, "select min(first_seen) from incidents"))},
           "alerts": {"total": alert[0][0] or 0, "last": number(alert[0][1]), "open": alert[0][2] or 0} if alert else None,
           "restarts": {"day": one(db, "select count(*) from events where kind = 'restart' and at > ?", (now - 86400,)) or 0,
                        "last": {"at": number(restarted[0]["at"]), "text": text(restarted[0]["text"], 200)} if restarted else None},
           "crew_installed": False, "crew": {}, "budget": None, "usage": [], "stopped": False}
    if has_crew(db, cfg):
        b = budget(db, cfg)
        out.update(crew_installed=True, crew=crew(db, now), budget=b, usage=usage(db, now), stopped=b["stopped"])
    return out


# ---------------------------------------------------------------- the ships

def ship_view(ship: dict, seen: dict) -> dict:
    """One ship as the page draws it: its state is what its containers and units are doing, never
    its incidents (those are drawn on it as heat and marks)."""
    boxes = [dict(b) for b in seen.get("sources", [])] or [
        {"name": n, "kind": k, "status": "", "health": "", "state": "off"}
        for k, key in (("container", "docker"), ("unit", "journald"), ("file", "files")) for n in ship[key]]
    for b in boxes:
        if b["kind"] == "file" and len(b["name"]) > 64:
            b["name"] = "…" + b["name"][-63:]                 # the end of a long path says more than its start
    found = seen.get("checkout") or {}
    behind = number(found.get("behind"))
    down = [b["name"] for b in boxes if b["state"] == "bad"]
    running = [b for b in boxes if b["kind"] != "file"]
    if down:
        state, why = "bad", "down or unhealthy: " + ", ".join(down[:4])
    elif running and all(b["state"] == "off" for b in running):
        state, why = "off", "stopped" if "at" in seen else "not looked at yet"
    elif behind:
        state, why = "behind", f"running; its checkout is {behind} commit{'' if behind == 1 else 's'} behind its upstream"
    else:
        state, why = "ok", "running" if running else "watched by its log files" if boxes else "takes alerts only"
    if state == "behind":
        for b in boxes:
            b["state"] = "behind" if b["state"] == "ok" else b["state"]
    return {"id": ship["name"], "weight": ship["weight"], "state": state, "why": why, "containers": boxes[:40],
            "version": text(found.get("version"), 12), "subject": text(found.get("subject"), 120), "behind": behind,
            "github": found.get("github") if isinstance(found.get("github"), dict) else None,
            "repo": bool(ship["repo"]), "restart": ship["restart"] is True, "copy_of": ship["copy_of"],
            "web": ", ".join(ship["web"]["hosts"])[:120] if ship["web"] else "", "pod": None}


def ships(cfg: dict, probe) -> list:
    """Every ship; a test copy is drawn as the pod on the ship it copies (the first one, when there are several)."""
    made = {s["name"]: ship_view(s, probe.ship(s["name"])) for s in cfg["ships"]}
    out = []
    for name, s in made.items():
        parent = made.get(s["copy_of"])
        if parent is not None and not parent["copy_of"] and parent["pod"] is None:
            parent["pod"] = s
        else:
            out.append(s)
    return out


def state(folder: Path, cfg: dict | None, probe, now: float | None = None, host: str = "", demo: bool = False,
          problems: tuple = ()) -> dict:
    """Everything the page draws, as one dict (GET /state). `cfg` is None while the config cannot be read."""
    now = time.time() if now is None else now
    out = {"at": now, "host": host, "demo": demo, "mode": cfg["mode"] if cfg else "", "note": "",
           "ships": ships(cfg, probe) if cfg else [], "machine": probe.machine(),
           "sources": sum(len(s[k]) for s in cfg["ships"] for k in ("docker", "journald", "files")) if cfg else 0,
           "restart_on": [s["name"] for s in cfg["ships"] if s["restart"] is True] if cfg else [],
           "incidents": [], "waiting": [], "closed": [], "watch_at": None, "trouble": [], "notifiers": [],
           "last_message": None, "last_event": 0, "record": None, "alerts": None, "restarts": None,
           "crew_installed": False, "crew": {}, "budget": None, "usage": [], "stopped": False,
           "stale": True, "ledger_unreadable": False}
    if not cfg:
        out["note"] = text(problems[0] if problems else "the config cannot be read", 100) + " (./mothership doctor)"
    try:
        db = open_ledger(Path(folder) / "ledger.db")
    except sqlite3.Error:
        db = None
        out["ledger_unreadable"] = True
    if db is not None:
        try:
            out.update(ledger_view(db, cfg, now))
        except Exception:      # locked, mid-change or of another shape: the ships are still drawn,
            out["ledger_unreadable"] = True                       # and the page keeps what it last showed
        finally:
            db.close()
    if out["ledger_unreadable"]:
        out["note"] = "The ledger cannot be read right now"
    out["stale"] = not out["watch_at"] or now - out["watch_at"] > status.STALE
    return out


# ---------------------------------------------------------------- events, and one incident

def after(query: str, key: str) -> int | None:
    """The one number a query may carry under `key`, or None when it is anything else."""
    try:
        args = parse_qs(query, keep_blank_values=True, max_num_fields=4)
    except ValueError:
        return None
    found = args.get(key, ["0"])
    return int(found[0]) if len(found) == 1 and NUMBER.fullmatch(found[0]) else None


def events(folder: Path, query: str) -> tuple[int, dict]:
    """GET /events?after=<id>: the events after that id, oldest first, at most EVENTS_MAX."""
    since = after(query, "after")
    if since is None:
        return 400, {"error": "after must be a number"}
    try:
        db = open_ledger(Path(folder) / "ledger.db")
    except sqlite3.Error:
        db = None
    if db is None:
        return 200, {"events": [], "last": since}
    try:
        found = rows(db, "select * from events where id > ? order by id limit ?", (since, EVENTS_MAX))
        # ship and role only in their known shapes: the page uses them as keys, and a name like
        # __proto__ must never get there.
        out = [{"id": r["id"], "at": number(r["at"]), "kind": text(r["kind"], 20), "role": event_role(db, r),
                "ship": r["ship"] if isinstance(r["ship"], str) and config.NAME.match(r["ship"]) else "",
                "incident": number(r["incident_id"]), "text": text(r["text"], 200)}
               for r in found if isinstance(r["id"], int)]
    except Busy:
        return 503, {"error": "The ledger is busy: try again in a moment"}
    finally:
        db.close()
    return 200, {"events": out, "last": out[-1]["id"] if out else since}


def incident(folder: Path, query: str, now: float | None = None) -> tuple[int, dict]:
    """GET /incident?id=<n>: what `./mothership incident <n>` prints, for the page's panel."""
    number_ = after(query, "id")
    now = time.time() if now is None else now
    if not number_:
        return 400, {"error": "id must be a number"}
    try:
        db = open_ledger(Path(folder) / "ledger.db")
    except sqlite3.Error:
        db = None
    if db is None:
        return 404, {"error": "There is no such incident"}
    try:
        found = rows(db, "select * from incidents where id = ?", (number_,))
        if not found:
            return 404, {"error": "There is no such incident"}
        hour = int(now // 3600)
        counts = {r[0]: r[1] for r in rows(db, "select hour, n from hourly where incident_id = ? and hour > ?", (number_, hour - 24))}
        return 200, {
            "incident": incident_row(found[0]),
            "samples": [{"at": number(s["ts"]), "source": text(s["source"], 120)[-60:], "line": text(s["line"], 260)}
                        for s in rows(db, "select ts, source, line from samples where incident_id = ? order by ts, rowid limit 10", (number_,))],
            "hours": [number(counts.get(h)) or 0 for h in range(hour - 23, hour + 1)],
            "wakes": [{"at": number(w["at"]), "level": number(w["level"]), "action": text(w["action"], 12), "reason": text(w["reason"], 200)}
                      for w in rows(db, "select at, level, action, reason from wakes where incident_id = ? order by id desc limit 6", (number_,))],
            "events": [{"at": number(e["at"]), "text": text(e["text"], 200)}
                       for e in rows(db, "select at, text from events where incident_id = ? order by id desc limit 8", (number_,))]}
    except Busy:
        return 503, {"error": "The ledger is busy: try again in a moment"}
    finally:
        db.close()
