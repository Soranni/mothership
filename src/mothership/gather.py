"""What one pass gathers before anything is written: the problems in a ship's new log lines, the
health of its containers and units, and its 5xx answers, each as one `Gathered` per fingerprint.

Nothing here decides how serious a thing is (levels.py) or writes an incident (watch.settle).
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from . import ledger, levels, parse, restart, sources, text
from .outside import Outside

START_MUTE = 300           # a container started this recently is muted
DOWN_CONFIRM = 45          # seconds a container must stay down (two passes) before it is an incident
WINDOW = 15                # minutes of counts kept per incident
DOWN = ("missing", "exited", "dead", "restarting", "created", "failed")
# An app's own 4xx answer logged as a line: «ERROR 429: GET /api/… - wait a minute», «401 - …».
# A line that merely holds a 4xx number elsewhere («the partner answered 429») is not one.
REFUSED = re.compile(r"^(?:(?:ERROR|WARNING|WARN)\s+)?4\d\d\b\s*[:-]")

# Noise on every ship, before its own rules: each is pieces that must all be in the line.
BUILT_IN_NOISE = (
    # A visitor who hangs up before the answer is done: Python's own web server prints the
    # traceback (socketserver, then the reset or broken pipe). Only with the server's frame: the
    # same error from a call the app makes stays an incident.
    ("socketserver.py", "ConnectionResetError: [Errno 104]"),
    ("socketserver.py", "BrokenPipeError: [Errno 32]"),
    # Caddy (its error logger) can't reach an app for the seconds it restarts: every deploy writes
    # these. An app that is really down is still caught by its container (down) and its 5xx answers;
    # the same words from an app's own log stay an incident.
    ('"logger":"http.log.error', "dial tcp", "connect: connection refused"),
    ('"logger":"http.log.error', "dial tcp: lookup", "server misbehaving"),
)


def bump_window(db, source: str, minutes: Counter, now: float) -> tuple[int, int]:
    """Adds counts per minute to the incident's 15-minute window; (last 5 minutes, last 15)."""
    try:
        window = {int(k): int(v) for k, v in json.loads(ledger.get_cursor(db, source) or "{}").items()}
    except (ValueError, AttributeError):
        window = {}
    for minute, n in minutes.items():
        window[minute] = window.get(minute, 0) + n
    current = int(now // 60)
    window = {m: n for m, n in window.items() if m > current - WINDOW}
    if window:
        ledger.set_cursor(db, source, json.dumps(window), now)
    else:
        ledger.drop_cursor(db, source)
    return sum(n for m, n in window.items() if m > current - 5), sum(window.values())


# ---------------------------------------------------------------- incidents being gathered this pass

@dataclass
class Gathered:
    fingerprint: str
    kind: str                    # log | container | unit | web | alert
    what: str                    # error | warning | down | unhealthy | web
    title: str
    source: str = ""
    count: int = 0
    first: float = 0.0
    last: float = 0.0
    samples: list = field(default_factory=list)
    hours: Counter = field(default_factory=Counter)
    minutes: Counter = field(default_factory=Counter)
    critical: bool = False
    noise: bool | None = None    # None: no line yet; then whether every line so far matched a noise rule
    refused: bool | None = None  # None: no line yet; then whether every line so far is a logged 4xx answer
    muted: bool = True
    unhealthy_for: float = 0.0
    twin: str = ""               # a test copy's line: the fingerprint the same line has on the ship it copies

    def add(self, at: float, source: str, sample: str, muted: bool) -> None:
        self.count += 1
        self.first = at if not self.first else min(self.first, at)
        self.last = max(self.last, at)
        self.hours[int(at // 3600)] += 1
        self.minutes[int(at // 60)] += 1
        self.muted = self.muted and muted
        if len(self.samples) < ledger.SAMPLES:
            self.samples.append((at, source, text.clip(sample, ledger.SAMPLE_TEXT)))
        else:
            self.samples[-1] = (at, source, text.clip(sample, ledger.SAMPLE_TEXT))


def is_noise(ship: dict, rows: list, whole: str, fp: str) -> bool:
    """The built-in rules, the ship's own `[[ship.noise]]` rules (each a set of pieces that must all
    be in the line), and what the owner ignored with `./mothership ignore`."""
    if any(all(n in whole for n in needles) for needles in (*BUILT_IN_NOISE, *ship["noise"])):
        return True
    for row in rows:
        if row["ship"] not in (ship["name"], "", "*"):
            continue
        if row["kind"] == "fingerprint" and row["pattern"] == fp:
            return True
        if row["kind"] == "contains" and row["pattern"] and row["pattern"] in whole:
            return True
    return False


def group_key(ship: dict, message: str) -> str | None:
    """What a line is counted as when one of the ship's `[[ship.group]]` rules matches it: the
    rule's name and what its named groups caught, and nothing else of the line. So «[north/hot] …
    poll failed (1x): ReadTimeout» and the same from thirty other feeds are one incident, and
    HTTPStatusError another. The patterns are the owner's own, tried on a cut line."""
    for rule in ship["group"]:
        found = rule["pattern"].search(message)
        if found:
            caught = "|".join(f"{k}={v or ''}"[:80] for k, v in sorted(found.groupdict().items()))
            return f"group:{rule['name']}:{caught}"
    return None


def logs(ship: dict, label: str, source: str, found: list, muted: bool, rows: list, into: dict) -> None:
    """`label` is the source as the config names it (what a parse rule matches); `source` is where
    the line was read (the same, or the one file a pattern matched)."""
    rule = parse.rule_for(ship, label)
    for record in found:
        level, message = parse.classify(rule, record)
        if level is None:
            continue
        message = message[:text.MESSAGE]
        whole = " | ".join(l.strip()[:text.MESSAGE] for l in record.lines[:6])
        key = group_key(ship, message) or message
        fp = text.fingerprint(ship["name"], key)
        g = into.get(fp)
        if g is None:
            g = into[fp] = Gathered(fp, "log", level, text.title(message) or "(empty line)", source)
            if ship["copy_of"]:
                g.twin = text.fingerprint(ship["copy_of"], key)
        elif level == "error":
            g.what = "error"
        g.critical = g.critical or bool(level == "error" and ship["critical"] and ship["critical"].search(message))
        # Noise only when every line of the group is: one line carrying a rule's text in a part the
        # fingerprint ignores must not bury the incident for good (outside review, 26 Nov).
        # A long traceback's exception line is past the first lines: the message names it.
        hit = is_noise(ship, rows, f"{whole} | {message}", fp)
        g.noise = hit if g.noise is None else (g.noise and hit)
        this = bool(REFUSED.match(message.strip()))
        g.refused = this if g.refused is None else (g.refused and this)
        g.add(record.ns / 1e9, source, whole, muted)


def container_states(out: Outside, names: list[str]) -> dict:
    states = {}
    for d in out.inspect(names):
        try:
            st = d["State"]
            states[d["Name"].lstrip("/")] = {
                "status": st.get("Status", ""), "exit_code": st.get("ExitCode", 0), "oom": bool(st.get("OOMKilled")),
                "health": (st.get("Health") or {}).get("Status", ""), "started": sources.iso_seconds(st.get("StartedAt", "")),
                "restarts": int(d.get("RestartCount", 0)),
                "policy": ((d.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name", "")}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return states


def unit_states(out: Outside, units: list[str]) -> dict:
    """systemd units in the words used for containers. A unit systemd could not tell us about is left out."""
    states = {}
    for unit in units:
        s = out.unit_state(unit)
        if s is None:
            continue
        failed = s["active"] == "failed"
        status = "failed" if failed else "exited" if s["active"] == "inactive" else "running"
        states[unit] = {"status": status, "exit_code": int(failed), "health": "", "started": None, "restarts": s["restarts"]}
    return states


def health(db, out: Outside, ship: dict, kind: str, names: list[str], states: dict, now: float,
                  into: dict) -> list[str]:
    """Down and unhealthy containers (or units). Every one stopped cleanly is the app stopped on
    purpose. Returns the containers that are down and that the watch may start again."""
    def clean(name):
        s = states.get(name)
        return s is None or (s["status"] in ("exited", "created") and s["exit_code"] == 0)

    app, thing, start = ship["name"], kind.capitalize(), []
    if all(clean(n) for n in names):
        for n in names:
            ledger.drop_cursor(db, f"down:{n}")
            ledger.drop_cursor(db, f"health:{n}")
        return start
    for name in names:
        s = states.get(name)
        restarted = False
        if s is not None:
            before = ledger.get_cursor(db, f"restarts:{name}")
            restarted = before is not None and before.isdigit() and s["restarts"] > int(before)
            ledger.set_cursor(db, f"restarts:{name}", str(s["restarts"]), now)
        status = "missing" if s is None else s["status"]
        if status in DOWN or restarted:
            since = ledger.get_cursor(db, f"down:{name}")
            if since is None:
                ledger.set_cursor(db, f"down:{name}", repr(now), now)
                if ship["restart"] and kind == "container" and s is not None:
                    restart.judge(db, out, name, s, now)
            if restarted or (since is not None and now - float(since) >= DOWN_CONFIRM):
                label = "has restarted" if restarted and status == "running" else f"is down ({status})"
                fp = text.fingerprint(app, f"{kind} {name} down", own=True)
                g = into.setdefault(fp, Gathered(fp, kind, "down", f"{thing} {name} {label}", name))
                g.add(now, name, f"{kind} {name}: {status}, restarts {s['restarts'] if s else '-'}", False)
                if ship["restart"] and kind == "container" and restart.wanted(db, name):
                    start.append(name)
            continue
        ledger.drop_cursor(db, f"down:{name}")
        if kind == "container":
            restart.running(db, name, now)
        if not (s["started"] and now - s["started"] < START_MUTE):
            recovered(db, app, kind, name, "down", now)
        if s["health"] == "unhealthy":
            since = ledger.get_cursor(db, f"health:{name}")
            if since is None:
                ledger.set_cursor(db, f"health:{name}", repr(now), now)
            fp = text.fingerprint(app, f"{kind} {name} unhealthy", own=True)
            g = into.setdefault(fp, Gathered(fp, kind, "unhealthy", f"{thing} {name} is unhealthy", name))
            g.unhealthy_for = now - float(since) if since else 0.0
            started = s["started"]
            g.add(now, name, f"{kind} {name}: unhealthy", bool(started and now - started < START_MUTE))
        else:
            ledger.drop_cursor(db, f"health:{name}")
            recovered(db, app, kind, name, "unhealthy", now)
    return start


def recovered(db, ship: str, kind: str, name: str, what: str, now: float) -> None:
    """A container (or unit) that is up again closes its own incident: here the watch knows the
    cause is gone, which it never does for a line in a log. One that goes down again opens it again."""
    row = db.execute(f"select id from incidents where ship = ? and fingerprint = ? and {ledger.LIVE}",
                     (ship, text.fingerprint(ship, f"{kind} {name} {what}", own=True))).fetchone()
    if row:
        ledger.set_state(db, row["id"], "quiet", now)
        ledger.event(db, "recovered", f"closed by itself: {kind} {name} is {'running' if what == 'down' else 'healthy'} again",
                     ship=ship, incident=row["id"], at=now)


def web(db, ship: dict, found: list, now: float, into: dict) -> None:
    minutes = Counter(int(at // 60) for at, _ in found)
    in_5m, _ = bump_window(db, f"web5xx:{ship['name']}", minutes, now)
    if not found or in_5m < levels.WEB_5XX:
        return
    fp = text.fingerprint(ship["name"], "web 5xx", own=True)
    g = into.setdefault(fp, Gathered(fp, "web", "web", "Many 5xx answers to users", "web"))
    for at, line in found:
        g.add(at, "web", line, False)
