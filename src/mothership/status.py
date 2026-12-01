"""What the terminal shows: `status`, `incidents` and `incident <id>`.

The ship page shows the same as a picture; this is the view that needs no browser, so it is
written to be read: aligned plain text, the worst first, times as "3 min ago". Colour only when the caller says the output is a
terminal. Titles and evidence lines were made safe for a terminal when they were stored.
"""

import json

from . import budget, clerk, clock, crew, door, ledger, tell

STALE = 180                # seconds without a pass before the watch counts as stopped
ACTION = {"alarm": "the alarm goes out (and wakes the Lookout, when it is on)", "lookout": "wakes the Lookout, when it is on",
          "batch": "goes to the Lookout's hourly batch, when it is on", "none": "nothing"}
BARS = " ▁▂▃▄▅▆▇█"


class Paint:
    """Colour codes, or nothing at all."""

    def __init__(self, on: bool):
        self.on = on

    def __call__(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text

    def level(self, n: int, text: str) -> str:
        return self({1: "1;31", 2: "33", 3: "36"}.get(n, "2"), text)

    def head(self, text: str) -> str:
        return self("1", text)

    def dim(self, text: str) -> str:
        return self("2", text)


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[:width - 1] + "…"


def _end(text: str, width: int) -> str:
    """The end of a long path says more than its start."""
    return text if len(text) <= width else "…" + text[-(width - 1):]


def _sources(ship: dict) -> str:
    parts = [f"{kind}: {', '.join(_end(name, 36) for name in ship[kind])}" for kind in ("docker", "journald", "files") if ship[kind]]
    if ship["web"]:
        parts.append("web: " + (", ".join(ship["web"]["hosts"]) or _end(ship["web"]["path"], 36)))
    return "; ".join(parts) or "alerts only"


def status(db, cfg: dict, now: float, colour: bool = False) -> str:
    paint, zone = Paint(colour), cfg["timezone"]
    at = ledger.get_meta(db, "watch_at")
    if not at:
        pulse = paint("33", "no pass yet") + ": start the watch with ./mothership up (or try one pass: ./mothership watch --once)"
    elif now - float(at) > STALE:
        pulse = paint("1;31", f"the watch has stopped: last pass {clock.ago(now - float(at))} ago") + " (start it: ./mothership up)"
    else:
        pulse = f"last pass {clock.ago(now - float(at))} ago"
    lines = [f"{paint.head('Mothership')} · {cfg['mode']} mode · {pulse}", ""]
    if cfg["mode"] != "watch":
        lines[1:1] = [crew_line(db, cfg, now, paint)]

    open_rows = db.execute(f"select * from incidents where {ledger.LIVE} order by level, last_seen desc").fetchall()
    lines.append(paint.head("SHIPS"))
    if not cfg["ships"]:
        lines.append("  none yet: add a [[ship]] to mothership.toml (./mothership init shows how)")
    wide = max((len(s["name"]) for s in cfg["ships"]), default=4)
    for ship in cfg["ships"]:
        mine = [r for r in open_rows if r["ship"] == ship["name"]]
        worst = min((r["level"] for r in mine), default=4)
        if any(r["level"] == 1 and r["kind"] in ("container", "unit") for r in mine):
            state = paint.level(1, "DOWN   ")
        elif worst <= 2:
            state = paint.level(worst, "trouble")
        else:
            state = paint("32", "ok     ")
        counts = " · ".join(f"S{n} {sum(1 for r in mine if r['level'] == n)}" for n in (1, 2, 3, 4)
                            if any(r["level"] == n for r in mine)) or "nothing open"
        extra = f"copy of {ship['copy_of']}; " if ship["copy_of"] else ""
        lines.append(f"  {ship['name']:<{wide}}  {ship['weight']:<6}  {state}  {counts:<24}  {paint.dim(_cut(extra + _sources(ship), 70))}")
    lines.append("")

    serious = [r for r in open_rows if r["level"] <= 3]
    lines.append(paint.head("OPEN INCIDENTS") + paint.dim("  (worst first; ./mothership incident <id> shows one)"))
    if not serious:
        lines.append("  none")
    for r in serious[:12]:
        lines.append(f"  {'#' + str(r['id']):>5}  {paint.level(r['level'], 'S' + str(r['level']))}  {r['ship']:<{wide}}  "
                     f"{_cut(r['title'], 58):<58}  {str(r['count']) + '×':>6}  last {clock.ago(now - r['last_seen'])} ago")
    hidden = len(serious) - 12
    s4 = sum(1 for r in open_rows if r["level"] == 4)
    if hidden > 0 or s4:
        more = ([f"{hidden} more"] if hidden > 0 else []) + ([f"{s4} S4 (only counted)"] if s4 else [])
        lines.append(paint.dim(f"  … and {', '.join(more)}: ./mothership incidents --all"))
    lines.append("")

    lines.append(paint.head("LATEST"))
    events = db.execute("select * from events order by id desc limit 8").fetchall()
    if not events:
        lines.append("  nothing has happened yet")
    for e in events:
        lines.append(f"  {clock.short(e['at'], now, zone):>12}  {e['ship'] or '-':<{wide}}  {e['text']}")
    lines.append("")

    lines.append(paint.head("NOTIFIERS"))
    if not cfg["notify"]:
        lines.append("  none set up: alarms and the morning summary are only shown here (docs/GUIDE.md shows how to add one)")
    for name in cfg["notify"]:
        h = tell.health(db, name)
        if h["failed"] > h["ok"]:
            lines.append(f"  {name:<9} " + paint("1;31", f"FAILING since {clock.short(h['failed'], now, zone)}: {h['why']}")
                         + "  (check it: ./mothership doctor --send)")
        elif h["ok"]:
            lines.append(f"  {name:<9} ok, last sent {clock.short(h['ok'], now, zone)}")
        else:
            lines.append(f"  {name:<9} set up, nothing sent yet  (try it: ./mothership doctor --send)")

    trouble = [t for t in ledger.get_meta(db, "trouble").splitlines() if t]
    if trouble:
        lines += ["", paint.head("COULD NOT READ") + paint.dim("  (the last pass; ./mothership doctor says how to fix it)")]
        lines += [f"  {t}" for t in trouble]
    if cfg.get("page", {}).get("enabled"):
        lines += ["", paint.head("SHIP PAGE") + paint.dim("  (all of this as a picture, while the watch runs)"),
                  f"  {door.address(cfg['page'])}   " + paint.dim("the login link: ./mothership page")]
    return "\n".join(lines)


def crew_line(db, cfg: dict, now: float, paint, place=None) -> str:
    """The crew in one line: stopped or not, the run going now, and what is spent of the day and the week."""
    caps = crew.caps(cfg)
    day, week = budget.spent(db, now, cfg["timezone"])
    going = db.execute("select * from runs where state in ('queued', 'running') order by id limit 1").fetchone()
    if ledger.get_meta(db, "stopped") == "1":
        doing = paint("1;31", "STOPPED") + " (./mothership start)"
    elif going:
        doing = f"the {going['role']} is " + ("on" if going["state"] == "running" else "about to start on") \
            + f" {going['ship']}" + (f" #{going['incident_id']}" if going["incident_id"] else "")
    else:
        doing = "the crew is waiting" if cfg["mode"] == "full" else "the Lookout is waiting"
    return (f"Crew · {doing} · today ${day:.2f} of ${caps['day_usd']:.2f} · this week ${week:.2f} of ${caps['week_usd']:.2f}"
            + paint.dim("  (./mothership usage)"))


def incidents(db, now: float, ship: str = "", everything: bool = False, colour: bool = False) -> str:
    """The open incidents, worst first; with `everything`, also the closed, quiet and ignored ones."""
    paint = Paint(colour)
    where, args = [], []
    if ship:
        where.append("ship = ?")
        args.append(ship)
    if not everything:
        where.append(f"{ledger.LIVE} and level <= 3")
    rows = db.execute("select * from incidents" + (" where " + " and ".join(where) if where else "")
                      + f" order by not ({ledger.LIVE}), level, last_seen desc limit 200", args).fetchall()
    if not rows:
        return "No open incidents." if not everything else "No incidents."
    wide = max(len(r["ship"]) for r in rows)
    lines = []
    for r in rows:
        state = "" if r["state"] == "open" else f" [{r['state']}]"
        lines.append(f"{'#' + str(r['id']):>5}  {paint.level(r['level'], 'S' + str(r['level']))}  {r['ship']:<{wide}}  "
                     f"{_cut(r['title'], 70):<70}  {str(r['count']) + '×':>6}  last {clock.ago(now - r['last_seen'])} ago{state}")
    return "\n".join(lines)


def incident(db, cfg: dict, number: int, now: float, colour: bool = False) -> str | None:
    """One incident's whole case, or None when there is no such number."""
    paint, zone = Paint(colour), cfg["timezone"]
    r = db.execute("select * from incidents where id = ?", (number,)).fetchone()
    if r is None:
        return None
    wake = db.execute("select * from wakes where incident_id = ? order by id desc limit 1", (number,)).fetchone()
    why = f" ({wake['reason'].split(';')[0]})" if wake else ""
    lines = [f"{paint.head('#' + str(r['id']))}  {paint.level(r['level'], 'S' + str(r['level']))}{why} · {r['ship']} · {r['kind']} · {r['state']}",
             f"  {r['title']}",
             f"  seen {r['count']}×: first {clock.short(r['first_seen'], now, zone)}, last {clock.short(r['last_seen'], now, zone)} "
             f"({clock.ago(now - r['last_seen'])} ago)"]
    hours = dict(db.execute("select hour, n from hourly where incident_id = ? and hour > ?", (number, int(now // 3600) - 24)).fetchall())
    if hours:
        top = max(hours.values())
        bars = "".join(BARS[min(8, -(-8 * hours.get(h, 0) // top))] for h in range(int(now // 3600) - 23, int(now // 3600) + 1))
        lines.append(f"  last 24 h, per hour: [{bars}] most in one hour: {top}")
    if r["class"]:
        lines += ["", paint.head("THE LOOKOUT'S VERDICT") + paint.dim("  (its reading of the logs and the code: advice, not checked fact)"),
                  f"  {r['class']} · confidence {r['confidence']} · can a code change fix it: {r['fixable']}"
                  + (f" · waits for: {r['holder']}" if r["holder"] else ""), f"  cause: {r['cause']}"]
        lines += [f"  for you: {need}" for need in r["needs"].splitlines()]
    fix = db.execute("select * from fixes where incident_id = ?", (number,)).fetchone()
    if fix is not None:
        state = {"asked": "the Engineer's turn", "review": "the change waits for the Gunner's review (nothing is pushed yet)",
                 "waiting": "a pull request waits for you", "merged": "merged", "closed": "closed",
                 "stopped": "no pull request"}.get(fix["state"], fix["state"])
        lines += ["", paint.head("THE FIX") + paint.dim(f"  (asked {'by you' if fix['asked_by'] == 'owner' else 'by the ship (fixes = auto)'}"
                                                        f"; Engineer runs {fix['attempts']}, reviews {fix['reviews']})"),
                  f"  {state}" + (f": {fix['pr_url']}" if fix["pr_url"] and fix["state"] in ("review", "waiting", "merged") else "")]
        if fix["verdict"]:
            lines.append(f"  the Gunner: {fix['verdict']}" + "".join(f"\n    - {p}" for p in json.loads(fix["problems"] or "[]")[:6]))
        if fix["why"]:
            lines.append(f"  {fix['why']}")
    elif r["fixable"] == "yes" and cfg["mode"] == "full":
        lines.append(paint.dim(f"  a fix as a pull request: ./mothership fix {number}"))
    try:
        rule = json.loads(ledger.get_meta(db, f"noise:{number}", "{}"))
        if r["state"] != "noise" and isinstance(rule, dict) and isinstance(rule.get("contains"), str):
            lines += [f"  it proposes to count lines holding this as noise ({rule.get('reason', '')}):", f"    {rule['contains']}",
                      paint.dim(f"    to accept: a [[ship.noise]] rule with that text in the config, or ./mothership ignore {number}")]
    except ValueError:
        pass
    lines += ["", paint.head("EVIDENCE") + paint.dim("  (redacted lines from the source; up to 10 are kept)")]
    for s in db.execute("select * from samples where incident_id = ? order by ts, rowid", (number,)):
        lines.append(f"  {clock.short(s['ts'], now, zone):>12}  {paint.dim(_end(s['source'], 28))}  {s['line']}")
    wakes = db.execute("select * from wakes where incident_id = ? order by id desc limit 6", (number,)).fetchall()
    if wakes:
        lines += ["", paint.head("WHAT THE WATCH DID")]
        lines += [f"  {clock.short(w['at'], now, zone):>12}  S{w['level']}: {ACTION.get(w['action'], w['action'])}  {paint.dim('(' + w['reason'] + ')')}"
                  for w in wakes]
    events = db.execute("select * from events where incident_id = ? order by id desc limit 8", (number,)).fetchall()
    if events:
        lines += ["", paint.head("LOG")]
        lines += [f"  {clock.short(e['at'], now, zone):>12}  {e['text']}" for e in events]
    lines += ["", paint.dim(f"  ./mothership close {number}   it is dealt with (--fixed: tell me if it comes back)"),
              paint.dim(f"  ./mothership ignore {number}  it is noise: count it, never raise it")]
    return "\n".join(lines)
