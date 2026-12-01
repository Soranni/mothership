"""Telling the owner: one message to every notifier that is on, and how each one is doing.

The health of a notifier is kept in the ledger (when it last worked, when it last failed and why,
in our own words) so that `status` and `doctor` can say "discord has been failing since 09:58"
without anything being sent.
"""

import json

from . import clock, ledger, text


def deliver(db, out, message: str, level: int, now: float) -> str:
    """Sends, records each notifier's health, and says how it went in a few words for an event."""
    results = out.send(message, level)
    record(db, results, now)
    went = [name for name, sent, _ in results if sent]
    if went:
        return f"sent ({', '.join(went)})"
    return "not sent: " + ("; ".join(f"{name}: {why}" for name, _, why in results)[:120] if results else "no notifier is set up")


def record(db, results: list[tuple[str, bool, str]], now: float) -> None:
    """Keeps how each send went: (name, sent, why not)."""
    for name, sent, why in results:
        was = health(db, name)
        made = {"ok": now if sent else was["ok"], "failed": was["failed"] if sent else now, "why": "" if sent else why[:80]}
        ledger.set_meta(db, f"notify:{name}", json.dumps(made))


def health(db, name: str) -> dict:
    """{"ok": when it last worked, "failed": when it last failed, "why": …}; zeros before the first send."""
    try:
        found = json.loads(ledger.get_meta(db, f"notify:{name}", "{}"))
        return {"ok": float(found.get("ok", 0)), "failed": float(found.get("failed", 0)), "why": str(found.get("why", ""))}
    except (ValueError, TypeError, AttributeError):
        return {"ok": 0.0, "failed": 0.0, "why": ""}


def quoted(title: str) -> str:
    """An incident's title as a notification may carry it: it came from a log line, so it is made
    harmless (text.plain) and marked as a quote."""
    return f"From the log: \"{text.plain(title, 160)}\""


def since(at: float, now: float, zone: str) -> str:
    return f"Since {clock.short(at, now, zone)}"
