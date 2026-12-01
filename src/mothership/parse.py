"""From log lines to records, and from a record to "is this a problem, and what does it say".

A record is one line and the indented lines under it (a .NET message, a Python traceback). Whether
it is an error or a warning comes from the ship's own `[[ship.parse]]` rule when one names the
source, and otherwise from the shapes most logs have, tried in order:

    {"level": "error", "msg": "..."}                 JSON lines (level/severity/lvl, message/msg/event/error)
    2026-11-20 23:38:06 ERROR    shop.orders | ...   a level word among the first few words
    fail: Shop.Orders.Checkout[0]                    .NET
     ⨯ Error: ...                                    Next.js
    2026/11/20 10:00:00 [error] 12#0: ...            a level in brackets (nginx, Apache, many more)
    ts=... level=error msg="..."                     logfmt
    Traceback (most recent call last): / TypeError: / panic:   a word that only trouble uses

Every pattern here looks at a cut line, and its repeats are bounded.
"""

import json
import re
from dataclasses import dataclass

from . import text

CONTINUATION = 200         # indented lines joined to one record at most

# ERROR in capitals, a traceback, a Go panic, and a line that opens with the name of an exception
# ("TypeError: x is not a function", "java.lang.IllegalStateException: ...").
KEYWORDS = re.compile(r"\b(?:ERROR|CRITICAL|FATAL)\b|Traceback|panic:|Unhandled|Exception in thread"
                      r"|^(?:[\w$]{1,60}\.){0,8}[\w$]{0,60}(?:Error|Exception):\s")
SEVERITY = {
    "error": "error", "err": "error", "fail": "error", "failed": "error", "crit": "error", "critical": "error",
    "fatal": "error", "ftl": "error", "panic": "error", "alert": "error", "emerg": "error", "emergency": "error",
    "severe": "error", "⨯": "error",
    "warn": "warning", "warning": "warning", "wrn": "warning", "⚠": "warning",
}
_WORDS = "TRACE|TRC|DEBUG|DBG|INFO|INF|NOTICE|WARNING|WARN|WRN|ERROR|ERR|CRITICAL|CRIT|FATAL|FTL|PANIC"
SHAPES = (
    re.compile(r"^(?P<level>trce|dbug|info|warn|fail|crit): (?P<message>.*)$"),                       # .NET
    re.compile(r"^\s*(?P<level>⨯|⚠)\s*(?P<message>.*)$"),                                             # Next.js
    # "2026-11-20 23:38:06 INFO  shop.engine | text", "2026-11-20 22:43:48 - shop - DEBUG - text",
    # "2026-11-20T17:12:54Z ERR text": the first level word within the first few words.
    re.compile(r"^(?:\S+\s+){0,5}?(?P<level>" + _WORDS + r")\b[\s|:\]-]*(?P<message>.*)$"),
    # "[2026-11-20 10:00:00] [error] [pid 7] text": a level in brackets, after at most two other bracketed things
    re.compile(r"^(?:[^\[\]]{0,40}\[[^\[\]]{0,40}\]){0,2}[^\[\]]{0,40}\[(?P<level>(?i:" + _WORDS + r"|emerg|alert|severe))\]"
               r"[\s:-]*(?P<message>.*)$"),
)
LOGFMT = re.compile(r"(?:^|\s)(?:level|lvl|severity)=\"?(?P<level>[A-Za-z]{1,12})")
LOGFMT_MESSAGE = re.compile(r"(?:^|\s)(?:msg|message|error|err)=(?:\"(?P<quoted>[^\"]{0,900})\"|(?P<bare>\S{1,300}))")
# Colour codes a program wrote for a terminal: taken out before a line is looked at ("\x1b[31mERROR\x1b[0m").
ANSI = re.compile(r"\x1b\[[0-9;?]{0,20}[A-Za-z]")
JSON_LEVELS = ("level", "severity", "lvl", "levelname", "log.level", "@l")
JSON_MESSAGES = ("message", "msg", "event", "error", "err", "@m", "@mt")


@dataclass
class Record:
    """One log entry: a line and the indented lines under it."""
    ns: int
    lines: list[str]
    traceback: bool = False
    done: bool = True            # a traceback is open until its exception line
    tail: bool = False           # a traceback written under this line by the same call (logger.exception)
    hint: str | None = None      # what the source itself said it was (journald's priority)


def records(lines: list[tuple]) -> list[tuple[Record, int]]:
    """Groups (ns, position, text, hint) lines into records; each with the index of its last line."""
    found: list[tuple[Record, int]] = []
    for i, (ns, _, body, hint) in enumerate(lines):
        body = ANSI.sub("", body)
        last = found[-1][0] if found else None
        # indented lines belong to the line above; Next.js indents its own " ⨯ Error" lines, which stand alone
        indented = body[:1] in (" ", "\t") and body.strip() and not body.lstrip().startswith(("⨯", "⚠"))
        if last and len(last.lines) <= CONTINUATION and (indented or ((last.traceback or last.tail) and not last.done)):
            last.lines.append(body)
            if (last.traceback or last.tail) and not indented:
                last.done = True          # the exception line ends a Python traceback
            found[-1] = (last, i)
            continue
        tb = body.startswith("Traceback (most recent call last)")
        # «ERROR could not save» with its traceback straight under it is one thing that went wrong, not
        # two incidents. Only within the same second, and never under a line that says it is fine
        # (INFO, DEBUG): there the traceback stands alone, so it cannot be swallowed and lost.
        if tb and last and last.done and not last.traceback and not last.tail and abs(ns - last.ns) < 1_000_000_000 \
                and _may_carry(last.lines[0]):
            last.lines.append(body)
            last.tail, last.done = True, False
            found[-1] = (last, i)
            continue
        found.append((Record(ns, [body], traceback=tb, done=not tb, hint=hint), i))
    return found


def _may_carry(head: str) -> bool:
    """A line a traceback may belong to: one that says error or warning, or says nothing about its level."""
    level, _, said = _by_shape(head)
    return not (said and level is None)


def severity(level) -> str | None:
    if isinstance(level, bool):
        return None
    if isinstance(level, (int, float)):     # pino and friends: 40 warn, 50 error
        return "error" if level >= 50 else "warning" if level >= 40 else None
    return SEVERITY.get(str(level or "").strip().lower())


def rule_for(ship: dict, source: str) -> dict | None:
    """The ship's own parse rule for this source (a container, a unit, a file as the config names it)."""
    for rule in ship["parse"]:
        if source in rule["sources"] or "*" in rule["sources"]:
            return rule
    return None


def _from_json(head: str, level_keys: tuple, message_keys: tuple) -> tuple[str | None, str, bool] | None:
    if not head.lstrip().startswith("{"):
        return None
    try:
        d = json.loads(head)
    except (ValueError, RecursionError):      # not JSON, or nested a thousand deep to trip the parser
        return None
    if not isinstance(d, dict):
        return None
    message = next((d[k] for k in message_keys if d.get(k)), "")
    message = message if isinstance(message, str) else json.dumps(message)[:text.MESSAGE]
    for key in level_keys:
        if key in d:
            return severity(d[key]), message, True
    return _by_word(message or head)


def _by_word(line: str) -> tuple[str | None, str, bool]:
    """A line of no known shape: an error only if it holds a word that only trouble uses."""
    return ("error" if KEYWORDS.search(line[:text.MESSAGE]) else None), line, False


def _by_shape(head: str) -> tuple[str | None, str, bool]:
    """(level, message, whether the line itself said its level)."""
    found = _from_json(head, JSON_LEVELS, JSON_MESSAGES)
    if found:
        return found
    cut = head[:text.MESSAGE]
    for shape in SHAPES:
        m = shape.match(cut)
        if m:
            return severity(m.group("level")), m.group("message") or cut, True
    m = LOGFMT.search(cut)
    if m:
        said = LOGFMT_MESSAGE.search(cut)
        return severity(m.group("level")), (said.group("quoted") or said.group("bare")) if said else cut, True
    return _by_word(head)


def classify(rule: dict | None, record: Record) -> tuple[str | None, str]:
    """(error | warning | None, the message to fingerprint)."""
    head = record.lines[0]
    found = None
    if rule and rule["format"] == "json":
        found = _from_json(head, (rule["level_key"],), (rule["message_key"],))
    elif rule and rule["pattern"]:
        m = rule["pattern"].match(head[:text.MESSAGE])
        if m:
            found = severity(m.group("level")), (m.groupdict().get("message") or head), True
    level, message, said = found or _by_shape(head)
    if level is None and not said:
        level = record.hint               # no level in the text itself: the journal's own priority counts
    if record.traceback:
        place = [l.strip() for l in record.lines if l.strip().startswith("File ")]
        level = level or "error"
        message = f"Traceback: {record.lines[-1].strip()}" + (f" ({place[-1]})" if place else "")
    elif record.tail:
        level = level or "error"          # whatever the line above called itself, an exception was raised
        message = f"{message.strip()}: {record.lines[-1].strip()}" if record.done else message
    elif len(record.lines) > 1:
        message = " ".join([message.strip()] + [l.strip() for l in record.lines[1:3]])
    return level, message
