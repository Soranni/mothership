"""Times as a person reads them: in the config's zone, or the machine's own when none is set."""

from datetime import datetime
from zoneinfo import ZoneInfo


def local(at: float, zone: str = "") -> datetime:
    """The moment on the owner's clock. An unknown zone (the config check refuses one) falls back to the machine's."""
    try:
        return datetime.fromtimestamp(at, ZoneInfo(zone)) if zone else datetime.fromtimestamp(at).astimezone()
    except Exception:
        return datetime.fromtimestamp(at).astimezone()


def short(at: float, now: float, zone: str = "") -> str:
    """"10:02" for today, "20 Nov 10:02" for another day."""
    when, today = local(at, zone), local(now, zone)
    return when.strftime("%H:%M") if when.date() == today.date() else f"{when.day} {when:%b %H:%M}"


def day(at: float, zone: str = "") -> str:
    when = local(at, zone)
    return f"{when.day} {when:%b}"


def ago(seconds: float) -> str:
    """"12 s", "3 min", "2 h", "4 days": how long, to one unit."""
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 90 * 60:
        return f"{seconds // 60} min"
    if seconds < 36 * 3600:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} days"
