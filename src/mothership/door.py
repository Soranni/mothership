"""Who may open the ship page. It shows a whole machine's troubles, so it is never open.

    page.token     made in the home folder, mode 600. `./mothership page` prints a link that carries
                   it once; the page answers with a cookie and takes the token out of the address
                   bar. Deleting the file (or `./mothership page --new`) shuts every browser out.
    alert.token    the secret a tool sends with `POST /alert`. Its own file: a cron job that may
                   raise an incident must not be able to read the page.

The cookie and the form token are made from page.token with HMAC, so the server keeps no list of
sessions and a restart logs nobody out. Every comparison takes the same time whatever is wrong.

Three more checks, each for one kind of attacker:

    host_allowed   a page on the internet that points its own name at 127.0.0.1 (DNS rebinding)
                   gets nothing: the Host header must be an address, localhost, this machine's
                   name or a name the config lists.
    same_site      another site open in the owner's browser cannot press a button here: the
                   browser says where a request comes from, and a page elsewhere cannot change it.
    Limit          wrong tokens and incoming alerts are counted; past the limit the answer is 429.
"""

import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import threading
import time
from pathlib import Path

PAGE_TOKEN, ALERT_TOKEN = "page.token", "alert.token"
COOKIE = "mothership"
COOKIE_DAYS = 30


def address(conf: dict) -> str:
    """Where the page is, as a person types it (`conf` is the config's [page])."""
    listen = conf["listen"]
    if listen in ("0.0.0.0", "::"):
        listen = (conf["hosts"] or [socket.gethostname()])[0]
    return f"http://{'[' + listen + ']' if ':' in listen else listen}:{conf['port']}"


def token(folder: Path, name: str, new: bool = False) -> str:
    """The secret in the home folder, made on first use (or again with `new`) for its owner's eyes only."""
    path = Path(folder) / name
    damaged = False
    if not new:
        try:
            found = path.read_text().strip()
            if len(found) >= 32 and found.isascii() and found.isprintable():
                return found
            damaged = True
        except OSError:
            pass
    made = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_name(f".{name}.{secrets.token_hex(6)}")
    fd = os.open(draft, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)      # made with its mode, never opened up for a moment
    try:
        with os.fdopen(fd, "w") as f:
            f.write(made + "\n")
        if new:
            os.replace(draft, path)
            return made
        if damaged:     # only one this call read as damaged: a missing one may be another caller's, made a moment ago
            try:
                path.unlink()
            except OSError:
                pass
        try:
            os.link(draft, path)                  # two that make it at once: the first one's stands, for both
        except OSError:
            pass
        return path.read_text().strip()
    finally:
        try:
            draft.unlink()
        except OSError:
            pass


def derived(secret: str, what: str) -> str:
    return hmac.new(secret.encode(), f"mothership {what}".encode(), hashlib.sha256).hexdigest()


def same(a: str, b: str) -> bool:
    """Equal, in a time that does not say where they differ. Never true for an empty secret."""
    return bool(b) and hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())


def session(secret: str, now: float) -> str:
    """A session cookie's value: when it was given, signed. It ends after COOKIE_DAYS on the server's
    own clock, not only in the browser: a copied cookie stops working then (outside review, 26 Nov),
    and a new page token (`./mothership page --new`) ends them all at once."""
    issued = int(now)
    return f"{issued}.{derived(secret, f'session {issued}')}"


def session_ok(secret: str, value: str, now: float) -> bool:
    issued, _, mac = value.partition(".")
    if not issued.isdigit() or len(issued) > 12:
        return False
    age = now - int(issued)
    return -60 <= age <= COOKIE_DAYS * 86400 and same(mac, derived(secret, f"session {issued}"))


def cookie_of(headers) -> str:
    """Our cookie's value from the Cookie header, or ""."""
    for part in (headers.get("Cookie") or "")[:4000].split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value[:128]
    return ""


def set_cookie(value: str, secure: bool) -> str:
    return (f"{COOKIE}={value}; Path=/; Max-Age={COOKIE_DAYS * 86400}; HttpOnly; SameSite=Strict"
            + ("; Secure" if secure else ""))


def host_allowed(host: str, names: list[str]) -> bool:
    """The Host header names this machine and nothing else: an IP address, localhost, the
    machine's own name, or a name from `[page] hosts`. The port is not looked at (an SSH tunnel
    has its own): a name is the one thing DNS rebinding has to supply, and it cannot supply these."""
    host = (host or "").strip().lower()
    if not host or len(host) > 255:
        return False
    if host.startswith("["):                       # [::1]:7373
        name = host[1:].partition("]")[0]
    else:
        name = host.rpartition(":")[0] if ":" in host else host
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    own = socket.gethostname().lower()
    return name in ("localhost", own, own.split(".")[0], *names)


def same_site(headers) -> bool:
    """A request from this page, not from some other site the browser has open."""
    if headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        return False
    origin, host = headers.get("Origin", ""), headers.get("Host", "")
    return bool(host) and origin in (f"http://{host}", f"https://{host}")


class Limit:
    """At most `most` in `seconds`, for everyone together: behind a proxy every caller has one
    address, and an address a client states about itself is never believed."""

    def __init__(self, most: int, seconds: float):
        self.most, self.seconds = most, seconds
        self.times: list[float] = []
        self.lock = threading.Lock()

    def full(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            self.times = [t for t in self.times if now - t < self.seconds]
            return len(self.times) >= self.most

    def count(self, now: float | None = None) -> bool:
        """Counts one; False when the limit was already reached (and nothing is counted)."""
        now = time.monotonic() if now is None else now
        with self.lock:
            self.times = [t for t in self.times if now - t < self.seconds]
            if len(self.times) >= self.most:
                return False
            self.times.append(now)
            return True


class Door:
    """The login of one running page."""

    def __init__(self, folder: Path | None, open_to_all: bool = False):
        self.folder, self.open = folder, open_to_all        # open: the demo, which shows nothing real
        self.fails = Limit(10, 600)                         # wrong login tokens
        self.memory = secrets.token_urlsafe(32)             # the demo's form token is made of this

    def secret(self) -> str:
        """Read each time: deleting page.token must shut everyone out without a restart."""
        return token(self.folder, PAGE_TOKEN) if self.folder else self.memory

    def form_token(self) -> str:
        return derived(self.secret(), "form")

    def logged_in(self, headers) -> bool:
        return self.open or session_ok(self.secret(), cookie_of(headers), time.time())

    def login(self, given: str) -> str | None:
        """The cookie's value for a right token, always; None for a wrong one (counted). Wrong guesses
        are what is limited: a lockout that also refused the right token would let anyone shut the
        owner out by guessing badly ten times."""
        if same(given[:200], self.secret()):
            return session(self.secret(), time.time())
        self.fails.count()
        return None
