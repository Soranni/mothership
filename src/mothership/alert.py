"""Alerts that come in, and what the owner does to an incident by hand.

`./mothership alert <ship> <down|error|warning> <text...>` lets a tool the owner already trusts
(a cron job, an uptime check, a CI run) raise an incident. The text is treated exactly like a log
line: redacted, fingerprinted (so "disk 91 % full" and "disk 93 % full" are one incident), levelled
by the ship's weight, and never anything but evidence. The HTTP form of this comes with the ship
page's server.

close / reopen / ignore are the owner's own decisions, recorded as events.
"""

from . import gather, ledger, text, watch

WHATS = ("down", "error", "warning")


def raise_alert(db, out, cfg: dict, ship: dict, what: str, message: str, now: float) -> tuple[int, int, str]:
    """(the incident's number, its level, how the alarm went or "")."""
    message = message[:text.MESSAGE]
    key = gather.group_key(ship, message) or message
    fp = text.fingerprint(ship["name"], f"alert\n{key}")
    g = gather.Gathered(fp, "alert", what, text.title(message) or "(an alert with no text)", "alert")
    if ship["copy_of"]:
        g.twin = text.fingerprint(ship["copy_of"], f"alert\n{key}")
    g.critical = bool(what == "error" and ship["critical"] and ship["critical"].search(message))
    g.noise = gather.is_noise(ship, db.execute("select ship, kind, pattern from noise").fetchall(), message, fp)
    g.add(now, "alert", message, False)
    before = db.execute("select coalesce(max(id), 0) from events").fetchone()[0]
    alarm = watch.settle(db, cfg, ship, g, now)
    db.commit()
    if alarm:
        watch.send_alarms(db, out, [alarm], now)
    row = db.execute("select id, level from incidents where ship = ? and fingerprint = ?", (ship["name"], fp)).fetchone()
    said = db.execute("select text from events where id > ? and incident_id = ? and kind = 'alarm'", (before, row["id"])).fetchone()
    return row["id"], row["level"], said[0] if said else ""


def close(db, number: int, fixed: bool, now: float) -> str | None:
    """Closes it. `fixed`: the owner says the cause is gone, so the same thing later is a regression (at least S2)."""
    row = db.execute("select ship from incidents where id = ?", (number,)).fetchone()
    if row is None:
        return None
    ledger.set_state(db, number, "closed" if fixed else "quiet", now)
    ledger.event(db, "owner", f"#{number} closed by the owner" + (" as fixed" if fixed else ""), ship=row["ship"], incident=number, at=now)
    return (f"#{number} is closed as fixed: if it comes back, it comes back as S2 or worse." if fixed else
            f"#{number} is closed. The same thing later opens it again.")


def reopen(db, number: int, now: float) -> str | None:
    row = db.execute("select ship, fingerprint from incidents where id = ?", (number,)).fetchone()
    if row is None:
        return None
    db.execute("delete from noise where ship = ? and kind = 'fingerprint' and pattern = ?", (row["ship"], row["fingerprint"]))
    ledger.set_state(db, number, "open", now)
    ledger.event(db, "owner", f"#{number} opened again by the owner", ship=row["ship"], incident=number, at=now)
    return f"#{number} is open again."


def ignore(db, number: int, now: float) -> str | None:
    """Noise from now on: still counted, never raised. `reopen` takes it back."""
    row = db.execute("select ship, fingerprint from incidents where id = ?", (number,)).fetchone()
    if row is None:
        return None
    db.execute("delete from noise where ship = ? and kind = 'fingerprint' and pattern = ?", (row["ship"], row["fingerprint"]))
    db.execute("insert into noise (ship, kind, pattern, reason, added) values (?, 'fingerprint', ?, 'ignored by the owner', ?)",
               (row["ship"], row["fingerprint"], now))
    db.execute("update incidents set level = 4 where id = ?", (number,))
    ledger.set_state(db, number, "noise", now)
    ledger.event(db, "owner", f"#{number} ignored by the owner: counted, never raised", ship=row["ship"], incident=number, at=now)
    return f"#{number} is noise from now on: counted, never raised. `./mothership reopen {number}` takes that back."
