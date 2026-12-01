"""Where log lines come from: Docker, journald, plain files, and a web server's access log.

Each reader gives the lines that are new since its cursor in the ledger, as
(nanoseconds, position, text, hint): `position` is what the cursor becomes once that line is
handled, so a pass that is cut short (by the cap, or by a record still being written) picks up
exactly where it stopped. The very first read of a source only marks "now": history is not replayed.

    Docker     `docker logs --since`, the cursor a timestamp and how many lines at it were taken
    journald   `journalctl --after-cursor`, the cursor journald's own
    files      a byte offset per file (device and inode), so a rotated file keeps its place and a
               new or truncated one is read from its start
    web        the same offsets, for 5xx answers in a Caddy JSON log or an nginx/Apache combined log
"""

import calendar
import json
import re
import time

from . import ledger, parse
from .outside import LINE_CHARS, Outside

LINES = 2000               # log lines handled per source per pass; the rest wait for the next pass
LAG = 600                  # seconds: a cursor this far behind after a full read jumps ahead …
LAG_KEEP = 120             # … to this many seconds before now, and the skip is recorded
SETTLE = 2                 # seconds: a record this fresh may still be getting its indented lines
FILE_BYTES = 2_000_000     # of one log file per pass
FILE_BACKLOG = 32_000_000  # more unread than this in one file: jump to its end, and say so
FILES_PER_PATTERN = 20     # files one pattern with a * may match
WEB_BYTES = 8_000_000      # of an access log per pass
ENTRY_LINES = 50           # lines of one journal entry kept (a long traceback keeps its start and its end)
PACKED = (".gz", ".xz", ".bz2", ".zst", ".zip", ".lz4")

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$")
FIVE_XX_JSON = re.compile(rb'"status":\s*5')
COMBINED = re.compile(r'^\S{1,60} \S{1,60} \S{1,120} \[(?P<when>[^\]]{1,40})\] "(?P<method>[A-Z]{1,10}) (?P<uri>\S{1,2000})'
                      r'[^"]{0,20}" (?P<status>5\d\d) ')


def ts_ns(stamp: str) -> int:
    """Docker's `2026-11-20T17:43:47.903399986Z` as nanoseconds since 1970."""
    whole, _, frac = stamp.rstrip("Z").partition(".")
    seconds = calendar.timegm(time.strptime(whole, "%Y-%m-%dT%H:%M:%S"))
    return seconds * 1_000_000_000 + int((frac + "000000000")[:9])


def docker_stamp(at: float) -> str:
    ns = int(round(at * 1_000_000_000))
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ns // 1_000_000_000)) + f".{ns % 1_000_000_000:09d}Z"


def iso_seconds(stamp: str) -> float | None:
    """Docker inspect's StartedAt (UTC, nanoseconds) as Unix seconds; None for the zero time or another shape."""
    if not TIMESTAMP.match(stamp or "") or stamp.startswith("0001-"):
        return None
    return ts_ns(stamp) / 1e9


# ---------------------------------------------------------------- Docker

def docker_lines(db, out: Outside, container: str, now: float) -> tuple[list[tuple], bool]:
    """The container's new lines, and whether the cap cut the read."""
    key = f"logs:docker:{container}"
    position = ledger.get_cursor(db, key)
    if position is None:
        ledger.set_cursor(db, key, f"{docker_stamp(now)} 0", now)
        return [], False
    since, _, k = position.partition(" ")
    skip_ns, skip_k = ts_ns(since), int(k or 0)
    lines, last_ns, same = [], None, 0
    for raw in out.logs(container, since):
        stamp, _, body = raw.partition(" ")
        if not TIMESTAMP.match(stamp):
            continue
        ns = ts_ns(stamp)
        if ns < skip_ns:
            continue
        same = same + 1 if ns == last_ns else 1
        last_ns = ns
        if ns == skip_ns and same <= skip_k:
            continue
        lines.append((ns, f"{stamp} {same}", body, None))
        if len(lines) >= LINES:
            return lines, True
    return lines, False


# ---------------------------------------------------------------- journald

def journal_entry(raw: str) -> tuple[int, str, list[str], str | None] | None:
    """One line of `journalctl --output=json` as (ns, cursor, the message's lines, error | warning | None)."""
    try:
        d = json.loads(raw)
        cursor, ns = d["__CURSOR"], int(d["__REALTIME_TIMESTAMP"]) * 1000
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(cursor, str) or not cursor or len(cursor) > 500:
        return None
    message = d.get("MESSAGE")
    if isinstance(message, list):          # journald writes bytes that are not text as a list of numbers
        try:
            message = bytes(message[:LINE_CHARS]).decode("utf-8", "replace")
        except (ValueError, TypeError):
            message = ""
    if not isinstance(message, str):
        message = ""
    lines = [l[:LINE_CHARS] for l in message[:LINE_CHARS * 4].splitlines() if l.strip()] or [""]
    if len(lines) > ENTRY_LINES:
        lines = lines[:ENTRY_LINES - 10] + lines[-10:]
    priority = str(d.get("PRIORITY", ""))
    hint = "error" if priority in ("0", "1", "2", "3") else "warning" if priority == "4" else None
    return ns, cursor, lines, hint


def journal_lines(db, out: Outside, unit: str, now: float) -> tuple[list[tuple], bool]:
    """The unit's new lines. An entry of several lines stays one record: the lines after its first
    are indented, which is what makes a line a continuation. (A traceback's last line is left as it
    is: the exception line is what closes a traceback.)"""
    key = f"logs:journald:{unit}"
    position = ledger.get_cursor(db, key)
    if position is None:
        ledger.set_cursor(db, key, f"t:{now:.0f}", now)
        return [], False
    lines, entries = [], 0
    for raw in out.journal(unit, position):
        entry = journal_entry(raw)
        if entry is None:
            continue
        ns, cursor, bodies, hint = entry
        closes = len(bodies) - 1 if bodies[0].startswith("Traceback (most recent call last)") else 0
        for n, body in enumerate(bodies):
            lines.append((ns, f"c:{cursor}", body if n in (0, closes) or body[:1] in (" ", "\t") else "  " + body, hint))
        entries += 1
        if entries >= LINES:
            return lines, True
    return lines, False


# ---------------------------------------------------------------- plain files

def _tail(out: Outside, path: str, offset: int, size: int, limit: int, nofollow: bool = False) -> tuple[bytes, bool]:
    """(the bytes after `offset`, at most `limit`, cut at the last whole line; whether the limit cut the read)."""
    chunk = out.read_bytes(path, offset, min(size - offset, limit), nofollow) if size > offset else b""
    end = chunk.rfind(b"\n") + 1
    if end == 0 and len(chunk) >= limit:
        end = len(chunk)                                # one absurd line: step over it
    return chunk[:end], len(chunk) >= limit


def newest(out: Outside, pattern: str) -> list[str]:
    """The FILES_PER_PATTERN most recently changed files a pattern names. By name, a folder of daily
    files (oldest first) left today's out, and an app that can write its log folder could hide its
    real log behind twenty files that sort first (outside review, 26 Nov). More than that is said."""
    paths = out.glob(pattern)
    if len(paths) > FILES_PER_PATTERN:
        out.warn(f"{pattern}: {len(paths)} files match; only the {FILES_PER_PATTERN} newest are read")
    dated = [(found[2], p) for p in paths if (found := out.file_id(p, True)) is not None]
    return [p for _, p in sorted(dated, reverse=True)[:FILES_PER_PATTERN]]


def file_lines(db, out: Outside, ship: str, pattern: str, now: float):
    """For each file the pattern names: (path, cursor key, new lines, capped, bytes skipped).
    A file that appears later under a pattern already seen is new, and is read from its start."""
    wild = any(c in pattern for c in "*?[")
    seen = f"files:{ship}:{pattern}"
    first = ledger.get_cursor(db, seen) is None
    found = []
    for path in (newest(out, pattern) if wild else [pattern]):
        fid = out.file_id(path, wild)
        # a packed file is not text; a name with control characters in it would end up in `status`
        if fid is None or path.endswith(PACKED) or not path.isprintable():
            continue
        key, size = f"file:{fid[0]}", fid[1]
        position = ledger.get_cursor(db, key)
        if position is None and first:
            ledger.set_cursor(db, key, str(size), now)  # the first look at this log: start at its end
            continue
        offset = int(position) if position and position.isdigit() else 0
        if size < offset:
            offset = 0                                  # truncated (or the inode was given to a new file)
        if size - offset > FILE_BACKLOG:
            ledger.set_cursor(db, key, str(size), now)
            found.append((path, key, [], False, size - offset))
            continue
        chunk, full = _tail(out, path, offset, size, FILE_BYTES, wild)
        at = int(min(fid[2], now) * 1e9)                # a file's lines carry no time we can trust: its own
        lines = []
        for raw in chunk.splitlines(keepends=True):
            offset += len(raw)
            lines.append((at, str(offset), raw[:LINE_CHARS].decode("utf-8", "replace").rstrip("\r\n"), None))
            if len(lines) >= LINES:
                break
        found.append((path, key, lines, full or len(lines) >= LINES, 0))
    ledger.set_cursor(db, seen, "1", now)
    return found


# ---------------------------------------------------------------- records, and the cursor moved past them

def take(db, out: Outside, ship: str, key: str, name: str, lines: list[tuple], capped: bool, now: float,
         jump: str | None) -> list[parse.Record]:
    """The records to handle now, and the cursor moved past them. A record still being written (its
    last line under SETTLE seconds old, or cut by the cap) waits for the next pass. A source that
    writes more than we read falls behind; past LAG its cursor jumps to `jump`, once recorded."""
    if not lines:
        return []
    found = parse.records(lines)
    if (capped and len(found) > 1) or lines[found[-1][1]][0] > (now - SETTLE) * 1e9:
        found.pop()
    if not found:
        return []
    ns, position, _, _ = lines[found[-1][1]]
    if capped and jump and ns < (now - LAG) * 1e9:
        ledger.set_cursor(db, key, jump, now)
        ledger.event(db, "skipped", f"Log lines from {name} skipped: more than {LINES} a minute, "
                                    f"reading jumped ahead to now", ship=ship, at=now)
        out.warn(f"{name}: over {LAG} s behind, skipped ahead")
    else:
        ledger.set_cursor(db, key, position, now)
        if capped:
            out.warn(f"{name}: more than the watch reads in one pass, the rest next pass")
    return [r for r, _ in found]


# ---------------------------------------------------------------- 5xx answers in an access log

def host_owner(host: str, hosts: dict[str, str]) -> str | None:
    """The ship a host belongs to: its own name, or the longest one it is a subdomain of."""
    host = host.lower().split(":")[0].rstrip(".")
    if host in hosts:
        return hosts[host]
    best = max((d for d in hosts if host.endswith("." + d)), key=len, default=None)
    return hosts[best] if best else None


def _route(uri: str) -> str:
    """The path of a request with nothing in it but what a path is made of (never the query)."""
    return re.sub(r"[^\w/.-]", "", uri.split("?")[0])[:80]


def _caddy_hit(raw: bytes, hosts: dict[str, str], now: float) -> tuple[str, float, str] | None:
    if not FIVE_XX_JSON.search(raw):
        return None
    try:
        d = json.loads(raw)
        status, req = int(d.get("status", 0)), d.get("request") or {}
        ship = host_owner(str(req.get("host", "")), hosts)
        at = float(d.get("ts", now))
    except (ValueError, TypeError, AttributeError, RecursionError):
        return None
    if status < 500 or not ship:
        return None
    return ship, at, f"{status} {re.sub(r'[^A-Z]', '', str(req.get('method', '')))[:8]} {_route(str(req.get('uri', '')))}"


def _combined_hit(raw: bytes, now: float) -> tuple[float, str] | None:
    if b'" 5' not in raw:
        return None
    m = COMBINED.match(raw[:4000].decode("utf-8", "replace"))
    if not m:
        return None
    try:
        at = float(calendar.timegm(time.strptime(m["when"][:20], "%d/%b/%Y:%H:%M:%S"))) - _offset(m["when"][20:])
    except ValueError:
        at = now
    return at, f"{m['status']} {m['method']} {_route(m['uri'])}"


def _offset(zone: str) -> int:
    """" +0100" as seconds east of UTC; 0 for anything else."""
    m = re.fullmatch(r"\s*([+-])(\d{2})(\d{2})", zone)
    return (1 if m[1] == "+" else -1) * (int(m[2]) * 3600 + int(m[3]) * 60) if m else 0


def read_web(db, out: Outside, ships: list[dict], now: float) -> dict[str, list]:
    """New 5xx answers per ship as (ts, "502 GET /path"). Each access log is read once, whoever
    names it, from a byte offset; a rotated or truncated log is read from its start. One log
    failing is said and the others go on."""
    logs: dict[tuple[str, str], list[dict]] = {}
    for ship in ships:
        if ship["web"]:
            logs.setdefault((ship["web"]["format"], ship["web"]["path"]), []).append(ship)
    hits: dict[str, list] = {}
    for (kind, path), users in logs.items():
        try:
            fid = out.file_id(path)
            if fid is None:
                continue
            ident, size, _ = fid
            key = f"web:{path}"
            try:
                was, offset = (ledger.get_cursor(db, key) or "").split(" ")
                offset = int(offset)
            except ValueError:
                ledger.set_cursor(db, key, f"{ident} {size}", now)      # the first look: start at its end
                continue
            if was != ident or size < offset:
                offset = 0                                              # rotated or truncated
            chunk, _ = _tail(out, path, offset, size, WEB_BYTES)
            ledger.set_cursor(db, key, f"{ident} {offset + len(chunk)}", now)
            hosts = {h: s["name"] for s in users for h in s["web"]["hosts"]}
            for raw in chunk.splitlines():
                if kind == "caddy":
                    hit = _caddy_hit(raw, hosts, now)
                    if hit:
                        hits.setdefault(hit[0], []).append(hit[1:])
                else:
                    hit = _combined_hit(raw, now)
                    for ship in users if hit else ():
                        hits.setdefault(ship["name"], []).append(hit)
        except Exception as e:
            out.warn(f"access log {path}: {e.__class__.__name__}")
    return hits
