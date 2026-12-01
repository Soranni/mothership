"""The level table as pure functions: no clock, no ledger, no Docker.

level() says how serious one incident is now (1 critical … 4 noise); action() says what the watcher
does about it, given when it last did each thing for the same incident.
"""

from dataclasses import dataclass

ALARM_EVERY = 6 * 3600       # the alarm to the notifiers, at most once per incident
LOOKOUT_EVERY = 24 * 3600    # waking the Lookout, at most once per incident (an alarm counts as one)
BATCH_EVERY = 3600           # an S3 incident offered to the hourly batch
UNHEALTHY_S1 = 300           # unhealthy this long on a high-weight ship is S1
WEB_5XX = 10                 # 5xx answers in 5 minutes
BURST = 50                   # one fingerprint in 5 minutes: one level up

WEIGHTS = ("high", "medium", "low")


@dataclass(frozen=True)
class Seen:
    """What happened to one incident, as the watcher counted it."""
    what: str                    # error | warning (a log line, an alert) · down | unhealthy (a container, a unit) · web (5xx answers)
    weight: str                  # the ship's: high | medium | low
    known: str = "new"           # the fingerprint: new | known | noise (closed as noise) | fixed (closed as fixed)
    noise: bool = False          # a noise rule matches
    critical: bool = False       # the line holds one of the ship's critical words
    in_5m: int = 0               # occurrences in the last 5 minutes
    in_15m: int = 0              # … and 15 minutes
    unhealthy_for: float = 0     # seconds the container has been unhealthy
    refused: bool = False        # every line is the app's own 4xx answer, logged («ERROR 429: GET …»)


def level(seen: Seen) -> tuple[int, str]:
    """(1–4, why), row by row as the table in docs/DESIGN.md ("Levels")."""
    if seen.weight not in WEIGHTS:
        raise ValueError(f"unknown weight: {seen.weight}")
    if seen.noise:
        return 4, "noise rule"
    if seen.known == "noise":
        return 4, "closed as noise"
    high, heavy = seen.weight == "high", seen.weight in ("high", "medium")

    if seen.what == "down":
        n, why = (1 if heavy else 2), "down"
    elif seen.what == "unhealthy":
        long = seen.unhealthy_for >= UNHEALTHY_S1
        n, why = (1, "unhealthy 5 min") if high and long else (2, "unhealthy")
    elif seen.what == "web":
        if seen.in_5m < WEB_5XX:
            n, why = 4, "few 5xx"
        else:
            n, why = {"high": 1, "medium": 2}.get(seen.weight, 3), "5xx burst"
    elif seen.what in ("error", "warning") and seen.refused:
        # The app refused a request, as it should (a wrong password, «wait a minute»): no fault of
        # its own, whatever words the path holds. Many in a row are worth a look (someone guessing),
        # and a burst goes one level up below
        n, why = (3, "4xx answers 20 in 15 min") if seen.in_15m >= 20 else (4, "a refused request (4xx)")
    elif seen.what == "error":
        if high and seen.critical:
            n, why = 1, "error, critical word"
        elif high:
            n, why = 2, "error"
        elif seen.weight == "medium" and seen.known == "new":
            n, why = 2, "new error"
        elif seen.weight == "medium" and seen.in_15m >= 5:
            n, why = 2, "error 5 in 15 min"
        elif seen.weight == "medium":
            n, why = 3, "known error"
        else:
            n, why = 3, "error"
    elif seen.what == "warning":
        n, why = (3, "warnings 20 in 15 min") if seen.in_15m >= 20 else (4, "warning")
    else:
        raise ValueError(f"unknown: {seen.what}")

    if seen.what in ("error", "warning") and seen.in_5m >= BURST:
        floor = 1 if heavy else 2
        if n > floor:
            n, why = n - 1, why + ", burst"
    if seen.known == "fixed":
        n, why = min(n, 2), why + ", came back after a fix"
    return n, why


def action(n: int, *, now: float, muted: bool = False, last_alarm: float | None = None,
           last_lookout: float | None = None, last_batch: float | None = None) -> tuple[str, str]:
    """(alarm | lookout | batch | none, why). An alarm also wakes the Lookout, so it counts as a lookout."""
    if muted:
        return "none", "muted"
    if n == 1:
        if last_alarm is None or now - last_alarm >= ALARM_EVERY:
            return "alarm", "S1"
        if last_lookout is None or now - last_lookout >= LOOKOUT_EVERY:
            return "lookout", "S1, alarm sent within 6 h"
        return "none", "S1, cooldown"
    if n == 2:
        if last_lookout is None or now - last_lookout >= LOOKOUT_EVERY:
            return "lookout", "S2"
        return "none", "S2, cooldown"
    if n == 3:
        if last_batch is None or now - last_batch >= BATCH_EVERY:
            return "batch", "S3"
        return "none", "S3, in this hour's batch"
    return "none", "S4"
