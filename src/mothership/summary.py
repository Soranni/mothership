"""The morning summary: once a day, between 07 and 10 on the owner's clock, to the notifiers.

What is open and how serious, what closed by itself yesterday, what was restarted. Plain text
(the same message goes to a phone, a chat and a mail). The titles it quotes came from log lines,
so each goes through text.plain like the alarm's.
"""

from datetime import timedelta

from . import clock, ledger, tell, text

FROM, UNTIL = 7, 10        # the hours it may be sent in
LISTED = 5                 # incidents named per level


def morning(db, out, cfg: dict, now: float) -> None:
    zone = cfg["timezone"]
    here = clock.local(now, zone)
    today = here.strftime("%Y-%m-%d")
    if not cfg["notify"] or not FROM <= here.hour < UNTIL or ledger.get_meta(db, "morning") == today:
        return
    ledger.set_meta(db, "morning", today)               # said once, also when it could not be sent
    start = here.replace(hour=0, minute=0, second=0, microsecond=0)
    label = tell.deliver(db, out, compose(db, cfg, now, (start - timedelta(days=1)).timestamp(), start.timestamp()),
                         1 if _open(db, 1) else 3, now)
    ledger.event(db, "summary", f"Morning summary {label}", at=now)


def _open(db, level: int) -> list:
    return db.execute(f"select id, ship, title, kind from incidents where level = ? and {ledger.LIVE} order by id", (level,)).fetchall()


def _named(rows: list) -> str:
    """"#4 shop (container shop-api is down), #9 blog": ours as it is, a log's title made harmless."""
    if not rows:
        return "nothing"
    parts = [f"#{r['id']} {r['ship']} ({text.plain(r['title'], 70)})" for r in rows[:LISTED]]
    return "; ".join(parts) + (f"; and {len(rows) - LISTED} more" if len(rows) > LISTED else "")


def compose(db, cfg: dict, now: float, yesterday: float, today: float) -> str:
    s1, s2 = _open(db, 1), _open(db, 2)
    s3, s4 = (db.execute(f"select count(*) from incidents where level = ? and {ledger.LIVE}", (n,)).fetchone()[0] for n in (3, 4))
    lines = [f"Good morning. Mothership, {clock.day(now, cfg['timezone'])}: {len(cfg['ships'])} "
             f"ship{'' if len(cfg['ships']) == 1 else 's'} watched.",
             f"Down or critical (S1): {_named(s1)}",
             f"Needs a look (S2): {_named(s2)}",
             f"Smaller things: {s3} open S3, {s4} S4 (only counted)"]
    quiet = db.execute("select ship, count(*) as n from events where kind = 'quiet' and at >= ? and at < ? "
                       "group by ship order by n desc, ship", (yesterday, today)).fetchall()
    if quiet:
        total = sum(r["n"] for r in quiet)
        per = ", ".join(f"{r['ship']} {r['n']}" for r in quiet[:8])
        lines.append(f"Closed by themselves yesterday: {total} small incident{'' if total == 1 else 's'}, quiet for a day ({per})")
    restarts = db.execute("select count(*) from events where kind = 'restart' and at >= ? and at < ?", (yesterday, today)).fetchone()[0]
    if restarts:
        lines.append(f"Restarts yesterday: {restarts} (./mothership status shows which)")
    if s1 or s2:
        lines.append("Titles in brackets are quoted from logs.")
    lines.append("More: ./mothership status")
    return "\n".join(lines)
