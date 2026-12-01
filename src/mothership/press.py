"""What may be done over HTTP: the page's three buttons, and alerts coming in.

    act()        POST /act: close, reopen or ignore one incident, or give the go-ahead for a fix. Exactly what the command line
                 does (alert.close, alert.reopen, alert.ignore, under the lock a pass holds), after
                 the request is checked: from this page, with the form token, a known action, a
                 number, and an incident that is in a state where the press means something.
    alert_in()   POST /alert: what `./mothership alert` does, for a tool on another machine. It
                 carries the install's alert secret; its text is treated exactly like a log line.

Both are plain functions of the headers and the body, so the tests need no server.
"""

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs

from . import alert, config, door, fixes, ledger, outside, text, view, watch

ID = re.compile(r"^[1-9][0-9]{0,11}$")
ACT_BODY = 1024            # bytes of a button's form
ALERT_BODY = 4096          # bytes of an alert
LOCK_WAIT = 5              # seconds to wait for a pass that holds the ledger
# The states a press means something in. Closing what is closed, or opening what is open, is refused.
ALLOWED = {"close": view.OPEN_STATES, "fixed": view.OPEN_STATES, "ignore": (*view.OPEN_STATES, "quiet"),
           "reopen": view.CLOSED_STATES, "fix": ("open", "reported")}


def length(headers, most: int) -> int:
    """The body's length when it is one we read, else -1."""
    try:
        n = int(headers.get("Content-Length", "0"))
    except ValueError:
        return -1
    return n if 0 < n <= most else -1


def form(raw: bytes, fields: int = 8) -> dict | None:
    """A urlencoded form with every name once, or None."""
    try:
        found = parse_qs(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True, max_num_fields=fields)
    except (ValueError, UnicodeDecodeError):
        return None
    if any(len(v) != 1 for v in found.values()):
        return None
    return {k: v[0] for k, v in found.items()}


def by_hand(folder: Path, change) -> tuple[int, dict]:
    """One change to the ledger, under the lock a pass holds (as the command line's by_hand)."""
    held = watch.lock(Path(folder) / "watch.lock", wait=LOCK_WAIT)
    if held is None:
        return 503, {"error": "The watch holds the ledger right now: try again in a moment"}
    try:
        db = ledger.connect(Path(folder) / "ledger.db")
        try:
            return change(db)
        finally:
            db.close()
    finally:
        held.close()


def act(folder: Path, headers, body, form_token: str, now: float | None = None) -> tuple[int, dict]:
    """POST /act. headers: a mapping with .get; body: a file to read the form from."""
    if not door.same_site(headers):
        return 403, {"error": "Only from the ship page itself"}
    size = length(headers, ACT_BODY)
    if size < 0 or "application/x-www-form-urlencoded" not in headers.get("Content-Type", ""):
        return 400, {"error": "Invalid form"}
    fields = form(body.read(size))
    if fields is None:
        return 400, {"error": "Invalid form"}
    if not door.same(fields.pop("token", ""), form_token):
        return 403, {"error": "The form has expired: reload the page"}
    action = fields.pop("action", "")
    if action not in ALLOWED or set(fields) != {"incident"}:
        return 400, {"error": "Unknown action"}
    if not ID.match(fields["incident"]):
        return 400, {"error": "Invalid incident"}
    number = int(fields["incident"])
    now = time.time() if now is None else now

    def change(db):
        row = db.execute("select state from incidents where id = ?", (number,)).fetchone()
        if row is None or row["state"] not in ALLOWED[action]:
            return 404, {"error": "Not found, or already taken care of"}
        if action == "fix":         # the owner's go-ahead: exactly what `./mothership fix` does, with the same checks
            try:
                cfg = config.load(Path(folder))
            except config.ConfigError:
                return 503, {"error": "The config has problems (./mothership doctor)"}
            ok, said = fixes.go_ahead(db, cfg, Path(folder), number, now)
            if not ok:
                return 409, {"error": "No fix: " + said[:200]}
        elif action == "reopen":
            said = alert.reopen(db, number, now)
        elif action == "ignore":
            said = alert.ignore(db, number, now)
        else:
            said = alert.close(db, number, action == "fixed", now)
        db.commit()
        return 200, {"ok": True, "said": said}

    return by_hand(folder, change)


def alert_fields(headers, raw: bytes) -> dict | None:
    """ship, level, text (and secret) from a JSON object or a urlencoded form, each a string; or None."""
    if "application/json" in headers.get("Content-Type", ""):
        try:
            found = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return None
    else:
        found = form(raw)
    if not isinstance(found, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in found.items()):
        return None
    return found if set(found) <= {"ship", "level", "text", "secret"} else None


def alert_in(folder: Path, headers, body, fails: door.Limit, taken: door.Limit, now: float | None = None,
             out=None) -> tuple[int, dict]:
    """POST /alert. The secret comes as `Authorization: Bearer …` or as the field `secret`, never
    in the address (addresses end up in other programs' logs)."""
    size = length(headers, ALERT_BODY)
    if size < 0:
        return 400, {"error": f"An alert is ship, level and text, {ALERT_BODY} bytes at most"}
    fields = alert_fields(headers, body.read(size))
    if fields is None:
        return 400, {"error": "An alert is ship, level and text, as JSON or as a form"}
    kind, _, bearer = headers.get("Authorization", "").partition(" ")
    given = bearer.strip() if kind.lower() == "bearer" else fields.get("secret", "")
    if not door.same(given[:200], door.token(folder, door.ALERT_TOKEN)):
        # Only wrong secrets are limited: a lockout of the right one too would let anyone who
        # guesses badly drop the owner's alerts.
        if not fails.count():
            return 429, {"error": "Too many wrong secrets: try again in ten minutes"}
        return 401, {"error": "The alert secret is missing or wrong (./mothership page shows it)"}
    if fields.get("level") not in alert.WHATS:
        return 400, {"error": "level must be down, error or warning"}
    message = fields.get("text", "").strip()[:text.MESSAGE]
    if not message:
        return 400, {"error": "An alert needs a text"}
    try:
        cfg = config.load(Path(folder))
    except config.ConfigError:
        return 503, {"error": "The config has problems (./mothership doctor)"}
    ship = next((s for s in cfg["ships"] if s["name"] == fields.get("ship")), None)
    if ship is None:
        return 404, {"error": "There is no ship of that name"}
    if not taken.count():
        return 429, {"error": "Too many alerts: 30 a minute at most"}
    now = time.time() if now is None else now

    def change(db):
        number, level, _ = alert.raise_alert(db, out or outside.real(cfg), cfg, ship, fields["level"], message, now)
        return 200, {"ok": True, "incident": number, "level": level}

    return by_hand(folder, change)
