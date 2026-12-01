"""What becomes of a checked verdict: it is recorded on the incident, and the owner is told.

The form was checked (forms.py) and its free text redacted before any of this runs. The report
goes through the notifiers and into the events. Its headline, labels and numbers are ours; what
the Lookout wrote goes through text.plain like a quoted log title (one line, no link, no mention,
no markup), and the message ends by saying whose words they are. A report never carries a log
line: the evidence stays in the ledger.
"""

import json

from . import budget, clock, ledger, tell, text

CLASS = {"bug-ours": "a bug in the app's own code", "external": "someone else's side (a service or provider it depends on)",
         "server": "the machine (disk, memory, network, a container)", "data": "data", "security": "security", "noise": "noise"}
AFFECTED = {"users": "the app's users", "nobody": "nobody", "unknown": "not known"}
FIXABLE = {"yes": "yes, a small one", "no": "no", "unsure": "not sure"}


def times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def loudness(level: int, now: float, zone: str) -> int:
    """How a report rings at the notifiers (1 alarm, 2 normal, 3 quiet): an S1's like an alarm by
    day, everything one step quieter at night."""
    return min(3, (1 if level == 1 else 2) + (1 if budget.is_night(now, zone) else 0))


def compose(row, v: dict, level: int, cost: float, cfg: dict, now: float) -> str:
    going = "still going on" if now - row["last_seen"] < 3600 else "not seen in the last hour"
    changed = "as the watch had it" if level == row["level"] else f"the watch had S{row['level']}"
    where = " " + text.plain(f"({v['file']}" + (f":{v['line']}" if "line" in v else "") + ")", 220) if "file" in v else ""
    lines = [f"Lookout report – {row['ship']} #{row['id']}: S{level} ({changed}), confidence {v['confidence']}.",
             f"What happened: {text.plain(v['summary'], 300)}",
             f"Since: {clock.short(row['first_seen'], now, cfg['timezone'])}, {times(row['count'])}, {going}.",
             f"Cause: {CLASS[v['class']]}. {text.plain(v['cause'], 500)}{where}",
             f"Who notices: {AFFECTED[v['affected']]}. Can a code change fix it: {FIXABLE[v['fixable']]}."]
    if v["needs"]:
        lines += ["For you to do:"] + [f"{n}. {text.plain(need, 160)}" for n, need in enumerate(v["needs"], 1)]
    if "noise_rule" in v:
        lines.append(f"It proposes to count this as noise from now on; nothing is muted until you say so: ./mothership incident {row['id']}")
    lines += [f"This investigation cost ${cost:.2f}. What stands after each colon is the Lookout's reading of your logs "
              f"and code, not something Mothership checked: read it as advice.", f"More: ./mothership incident {row['id']}"]
    return "\n".join(lines)


def to_owner(db, out, row, why: str, level: int, cfg: dict, now: float) -> None:
    ledger.event(db, "needs-owner", why[:150], ship=row["ship"], incident=row["id"], at=now)
    label = tell.deliver(db, out, f"Lookout – {row['ship']} #{row['id']}: {why} It is yours to look at.\n"
                                  f"More: ./mothership incident {row['id']}", loudness(level, now, cfg["timezone"]), now)
    ledger.event(db, "report", f"Note on #{row['id']} {label}", ship=row["ship"], incident=row["id"], at=now)


def done(db, out, cfg: dict, run, form: dict, cost: float, now: float) -> None:
    """Each verdict of a finished Lookout run onto its incident, and the report out."""
    share = cost / max(1, len(form["verdicts"]))
    for v in form["verdicts"]:
        row = db.execute("select * from incidents where id = ?", (v["incident"],)).fetchone()
        if row is None:
            continue
        waiting = row["state"] == "investigating"      # else the owner closed or ignored it meanwhile: their word stands
        if "unsure" in v:
            if waiting:
                ledger.set_state(db, row["id"], "reported", now, "owner")
            to_owner(db, out, row, f"the Lookout could not tell ({text.plain(v['unsure'], 300)}).", row["level"], cfg, now)
            continue
        ledger.set_meta(db, f"looked:{row['id']}", str(row["count"]))     # how often it had happened at this verdict (clerk.settled)
        level = v["level"]
        if row["level"] == 1 and row["level_by"] == "rule" and level > 1:
            level = 1          # an S1 the table found stays S1, whatever a run says
            ledger.event(db, "level", f"#{row['id']}: the Lookout wanted S{v['level']}; an S1 from the table stays S1",
                         ship=row["ship"], incident=row["id"], run=run["id"], at=now)
        cause = v["cause"] + (f" ({v['file']}" + (f":{v['line']}" if "line" in v else "") + ")" if "file" in v else "")
        db.execute("update incidents set level = ?, level_by = ?, class = ?, confidence = ?, cause = ?, fixable = ?, needs = ?, "
                   "updated = ? where id = ?", (level, "lookout" if level != row["level"] else row["level_by"], v["class"],
                                                v["confidence"], cause[:720], v["fixable"], "\n".join(v["needs"]), now, row["id"]))
        if level != row["level"]:
            ledger.event(db, "level", f"Incident #{row['id']}: S{row['level']} → S{level} (the Lookout)", ship=row["ship"],
                         incident=row["id"], run=run["id"], at=now)
        ledger.event(db, "verdict", f"#{row['id']}: S{level} · {v['class']} · confidence {v['confidence']} · fixable {v['fixable']}",
                     ship=row["ship"], incident=row["id"], run=run["id"], at=now)
        if "noise_rule" in v:      # a proposal the owner is shown; nothing is muted by a verdict
            ledger.set_meta(db, f"noise:{row['id']}", json.dumps(v["noise_rule"], ensure_ascii=False))
        holder = "owner" if v["needs"] or "noise_rule" in v else ""
        if waiting:
            ledger.set_state(db, row["id"], "reported", now, holder)
        if holder:
            ledger.event(db, "needs-owner", f"#{row['id']} waits for the owner", ship=row["ship"], incident=row["id"], at=now)
        # Told when it is serious, when something is asked of the owner, and always when the
        # Lookout made a serious incident smaller: a lowered level must never be a silent one.
        if min(level, row["level"]) <= 2 or holder:
            label = tell.deliver(db, out, compose(row, v, level, share, cfg, now), loudness(level, now, cfg["timezone"]), now)
            ledger.event(db, "report", f"Report on #{row['id']} {label}", ship=row["ship"], incident=row["id"], run=run["id"], at=now)
