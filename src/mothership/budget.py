"""What the crew may spend and what it has spent.

A day and a week are the owner's (the config's timezone): the day's dollars are theirs from
midnight, the week's from Monday. Part of the day is kept back for S1 investigations, and when the
week is used up only S1 goes on. What a run cost is what the clerk recorded for it: the program's
own figure, or the run's whole limit when it died or said nothing (clerk.take_result).
"""

from datetime import timedelta

from . import clock, crew, ledger

PERIODS = (("24 hours", 86400), ("7 days", 7 * 86400), ("30 days", 30 * 86400), ("all time", None))


def day_start(now: float, zone: str) -> float:
    return clock.local(now, zone).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def week_start(now: float, zone: str) -> float:
    start = clock.local(day_start(now, zone), zone)
    # by the calendar, not by 24-hour steps: a week with a clock change in it still starts at Monday's midnight
    return (start - timedelta(days=start.weekday())).replace(hour=0).timestamp()


def is_night(now: float, zone: str) -> bool:
    start, end = crew.NIGHT
    hour = clock.local(now, zone).hour
    return (hour >= start or hour < end) if start > end else start <= hour < end


def spent(db, now: float, zone: str) -> tuple[float, float]:
    """(today, this week)."""
    return ledger.spent(db, day_start(now, zone)), ledger.spent(db, week_start(now, zone))


def allows(db, cfg: dict, now: float, s1: bool) -> bool:
    """Whether one more run may start. An S1 may use the whole day; anything else leaves the reserve."""
    caps = crew.caps(cfg)
    day, week = spent(db, now, cfg["timezone"])
    if week >= caps["week_usd"]:
        return s1 and day < caps["day_usd"]
    return day < (caps["day_usd"] if s1 else caps["day_usd"] - caps["s1_reserve_usd"])


def usage(db, cfg: dict, now: float, stopped: bool) -> str:
    """`./mothership usage`: the caps, what is left, each period, and the runs going now."""
    caps = crew.caps(cfg)
    day, week = spent(db, now, cfg["timezone"])
    lines = [f"Today      ${day:.2f} of ${caps['day_usd']:.2f}   (left: ${max(0.0, caps['day_usd'] - day):.2f}; "
             f"${caps['s1_reserve_usd']:.2f} of the day is kept for S1)",
             f"This week  ${week:.2f} of ${caps['week_usd']:.2f}   (left: ${max(0.0, caps['week_usd'] - week):.2f}; from Monday)",
             f"One run    ${caps['run_usd']:.2f} at most", ""]
    for label, seconds in PERIODS:
        row = db.execute("select count(*), coalesce(sum(cost_usd), 0), coalesce(sum(state = 'done'), 0), coalesce(sum(turns), 0) "
                         "from runs where coalesce(started, created) >= ?", (now - seconds if seconds else 0,)).fetchone()
        lines.append(f"  last {label:<9} {row[0]:>4} run{' ' if row[0] == 1 else 's'}  ${row[1]:>7.2f}   "
                     f"{row[2]} finished, {row[0] - row[2]} not   {row[3]} turns")
    going = db.execute("select * from runs where state in ('queued', 'running') order by id").fetchall()
    lines.append("")
    for r in going:
        lines.append(f"Going now: run {r['id']}, the {r['role']} on {r['ship']}"
                     + (f" (incident #{r['incident_id']})" if r["incident_id"] else "")
                     + (f", started {clock.ago(now - r['started'])} ago" if r["started"] else ", waiting to start"))
    if not going:
        lines.append("No run is going now.")
    if cfg["mode"] == "watch":
        lines.append("The crew is off (watch mode): nothing is spent. `./mothership claude` turns the Lookout on.")
    elif stopped:
        lines.append("The crew is STOPPED: no new run starts. `./mothership start` lets it go on.")
    return "\n".join(lines)
