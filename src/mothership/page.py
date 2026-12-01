"""The ship page's server: a small HTTP server in the same process as the watch.

    GET  /            the page (web/ship.html), drawn by /ship.js from the three below
    GET  /state       everything the page draws (view.state), every few seconds
    GET  /events      the ledger's events after an id
    GET  /incident    one incident's case
    POST /act         close, reopen or ignore an incident (press.act)
    POST /alert       an alert from another tool, with the alert secret (press.alert_in)
    GET  /login       the link `./mothership page` prints: answers with the cookie
    GET  /manifest.webmanifest, /icon-*.png   what a phone needs to put the page on its home screen

Everything but /login, /alert, the manifest and the icons needs the cookie. Nothing is served from
a path the request names: the files are a fixed table. A request gets ten seconds per read and twenty in all,
sixteen are answered at a time, and nothing a client sends is ever written to a log.

Plain HTTP on purpose: it listens on this machine only unless the config says otherwise, and for
anything further away an SSH tunnel, Tailscale or a reverse proxy carries it (docs/SECURITY.md).
"""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from . import __version__, config, door, machine, outside, press, view

WEB = Path(__file__).resolve().parent / "web"
# The only files served: a fixed table, never a path made from the request.
FILES = {"/": ("ship.html", "text/html; charset=utf-8"), "/ship.js": ("ship.js", "text/javascript; charset=utf-8"),
         "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
         "/icon-180.png": ("icon-180.png", "image/png"), "/icon-192.png": ("icon-192.png", "image/png"),
         "/icon-512.png": ("icon-512.png", "image/png")}
# Served without the cookie: a home-screen app's name and icons say nothing about this machine,
# and a phone may fetch them before it has logged in.
OPEN = ("/manifest.webmanifest", "/icon-180.png", "/icon-192.png", "/icon-512.png")
CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; manifest-src 'self'; form-action 'none'; "
       "frame-ancestors 'none'; script-src 'self'; connect-src 'self'; base-uri 'none'")
BARE_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
LOGIN_CSP = BARE_CSP.replace("form-action 'none'", "form-action 'self'")
AT_ONCE = 16               # requests answered at a time; the next one is turned away
DEADLINE = 20              # seconds one request may take in all
CONFIG_EVERY = 5           # seconds a read config is used for
STATE_EVERY = 1.5          # seconds a made state is handed out again (many tabs cost one read)
NOTE = """<!doctype html><meta charset="utf-8">%s<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mothership</title><body style="margin:0;display:grid;place-items:center;min-height:100vh;background:#05080f;color:#e9e6dc;font:15px/1.6 system-ui,sans-serif">
<main style="max-width:30em;padding:24px"><p style="font:600 13px/1 system-ui;letter-spacing:.18em;text-transform:uppercase;color:#86d9f0">Mothership</p>
<p>%s</p><p style="color:#8f9bb0">%s</p>%s</main>"""
# On a phone's home screen there is no address bar to open the link in: the link is pasted here.
PASTE = """<form action="/login" method="get" style="margin-top:20px"><label for="token" style="color:#8f9bb0">Or paste the login link:</label>
<input id="token" name="token" type="text" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" maxlength="400"
 style="display:block;box-sizing:border-box;width:100%;margin:8px 0 10px;padding:9px 10px;background:#0f1724;color:#e9e6dc;border:1px solid #2b3950;border-radius:2px;font:16px ui-monospace,Menlo,monospace">
<button style="padding:8px 16px;background:#18233a;color:#e9e6dc;border:1px solid #44546f;border-radius:2px;font:600 14px system-ui">Log in</button></form>"""


def static(path: str, form_token: str) -> tuple[bytes, str] | None:
    """The page or its script, or None. The page carries the form token in a meta tag."""
    if path not in FILES:
        return None
    name, ctype = FILES[path]
    body = (WEB / name).read_bytes()
    if name.endswith(".html"):
        body = body.replace(b"{{token}}", form_token.encode())
    return body, ctype


address = door.address


class Page:
    """One running page: where it reads from, who may open it, and what it remembers between requests."""

    def __init__(self, folder: Path, conf: dict, probe=None, load=None, demo: bool = False):
        self.folder, self.conf, self.demo = Path(folder), conf, demo
        self.door = door.Door(None if demo else self.folder, open_to_all=demo)
        self.probe = probe or machine.Probe(outside.Outside())
        self.load = load or (lambda: config.load(self.folder))
        self.alert_fails, self.alerts = door.Limit(10, 600), door.Limit(30, 60)
        self.lock = threading.Lock()
        self.cfg, self.problems, self.cfg_at = None, (), 0.0
        self.made, self.made_at = b"", 0.0
        self.host = "DEMO" if demo else "".join(c for c in socket.gethostname().split(".")[0] if c.isalnum() or c == "-")[:20]
        self.server = None

    def config(self) -> dict | None:
        """The config, read again every few seconds (an edit needs no restart); None while it is broken."""
        now = time.monotonic()
        if now - self.cfg_at >= CONFIG_EVERY or not self.cfg_at:
            try:
                self.cfg, self.problems = self.load(), ()
            except config.ConfigError as e:
                self.cfg, self.problems = None, tuple(e.problems)
            self.cfg_at = now
        return self.cfg

    def state(self) -> bytes:
        with self.lock:
            now = time.monotonic()
            if not self.made or now - self.made_at >= STATE_EVERY:
                cfg = self.config()
                if cfg:
                    self.probe.kick(cfg["ships"])
                found = view.state(self.folder, cfg, self.probe, host=self.host, demo=self.demo, problems=self.problems)
                found["version"] = __version__
                self.made, self.made_at = json.dumps(found, separators=(",", ":")).encode(), now
            return self.made

    def forget(self) -> None:
        """After a press: the next state is read afresh."""
        with self.lock:
            self.made = b""


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "mothership", ""
    protocol_version = "HTTP/1.0"          # one request per connection: a held-open one keeps no thread
    timeout = 10                           # seconds for each read of the request

    def log_message(self, *args) -> None:
        """Nothing: what a client sent is never written anywhere."""

    def setup(self) -> None:
        super().setup()
        # However slowly a client sends, its connection is cut after DEADLINE seconds.
        self.cut = threading.Timer(DEADLINE, self.hang_up)
        self.cut.daemon = True
        self.cut.start()

    def hang_up(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self) -> None:
        self.cut.cancel()
        try:
            super().finish()
        except OSError:
            pass

    # ------------------------------------------------------------ answering

    def answer(self, code: int, body: bytes, ctype: str, csp: str = CSP, cookie: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, code: int, found) -> None:
        body = found if isinstance(found, bytes) else json.dumps(found, separators=(",", ":")).encode()
        self.answer(code, body, "application/json; charset=utf-8")

    def note(self, code: int, said: str, more: str = "", cookie: str = "", head: str = "", paste: bool = False) -> None:
        self.answer(code, (NOTE % (head, said, more, PASTE if paste else "")).encode(), "text/html; charset=utf-8",
                    LOGIN_CSP if paste else BARE_CSP, cookie)

    def send_error(self, code, message=None, explain=None) -> None:
        """http.server's own refusals (a bad request line, an unknown method), in our headers and without echoing anything."""
        try:
            self.answer(code, b"", "text/plain; charset=utf-8", BARE_CSP)
        except OSError:
            pass

    # ------------------------------------------------------------ routing

    def route(self) -> tuple[str, str] | None:
        """(path, query) of a request that names this machine, or None after refusing it."""
        page = self.server.page
        if not door.host_allowed(self.headers.get("Host", ""), page.conf["hosts"]):
            self.answer(421, b"This name is not one the ship page answers to. Add it to [page] hosts in the config.\n",
                        "text/plain; charset=utf-8", BARE_CSP)
            return None
        path, _, query = self.path[:2000].partition("?")
        return path, query

    def do_GET(self) -> None:
        found = self.route()
        if found is None:
            return
        (path, query), page = found, self.server.page
        if path == "/login" and not page.demo:
            return self.login(query)
        if path in OPEN:
            return self.answer(200, *static(path, ""))
        if not page.door.logged_in(self.headers):
            if path == "/":
                return self.note(401, "This page needs its login link.",
                                 "Run <code>./mothership page</code> on the machine: it prints the link.", paste=True)
            return self.json(401, {"error": "Log in first: ./mothership page prints the link"})
        if path == "/state":
            return self.json(200, page.state())
        if path == "/events":
            return self.json(*view.events(page.folder, query))
        if path == "/incident":
            return self.json(*view.incident(page.folder, query))
        served = static(path, page.door.form_token())
        if served is None:
            return self.json(404, {"error": "Not found"})
        self.answer(200, *served)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        found = self.route()
        if found is None:
            return
        (path, _), page = found, self.server.page
        if path == "/alert" and not page.demo:
            return self.json(*press.alert_in(page.folder, self.headers, self.rfile, page.alert_fails, page.alerts))
        if path != "/act":
            return self.json(404, {"error": "Not found"})
        if not page.door.logged_in(self.headers):
            return self.json(401, {"error": "Log in first: ./mothership page prints the link"})
        code, said = press.act(page.folder, self.headers, self.rfile, page.door.form_token())
        page.forget()
        self.json(code, said)

    def login(self, query: str) -> None:
        """The link from `./mothership page`. A right token gets the cookie and a page that goes on
        to / by itself, so the token leaves the address bar and is in no later request."""
        page = self.server.page
        try:
            given = parse_qs(query, max_num_fields=2).get("token", [""])[0]
        except ValueError:
            given = ""
        if "token=" in given:                       # a whole link pasted in the login field
            given = given.rpartition("token=")[2]
        given = given.strip()
        shut = page.door.fails.full()
        session = page.door.login(given)
        if session is None and shut:
            return self.note(429, "Too many wrong login links.", "Try again in ten minutes.")
        if session is None:
            return self.note(403, "That login link is not valid (any more).",
                             "Run <code>./mothership page</code> on the machine: it prints the current one.", paste=True)
        secure = self.headers.get("X-Forwarded-Proto", "") == "https"        # only ever makes the cookie stricter
        self.note(200, "Logged in.", '<a href="/" style="color:#86d9f0">Open the ship</a>',
                  cookie=door.set_cookie(session, secure), head='<meta http-equiv="refresh" content="0;url=/">')


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, where, page: Page):
        self.page, self.slots = page, threading.BoundedSemaphore(AT_ONCE)
        self.address_family = socket.AF_INET6 if ":" in where[0] else socket.AF_INET
        super().__init__(where, Handler)

    def process_request(self, request, client_address) -> None:
        if not self.slots.acquire(blocking=False):       # busy: turned away at once, no thread made
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address) -> None:
        """A client that hung up or sent rubbish is nobody's news."""


def start(folder: Path, conf: dict, **more) -> Page:
    """Starts the page in a thread of its own and returns it. OSError when the port cannot be had."""
    page = Page(folder, conf, **more)
    page.server = Server((conf["listen"], conf["port"]), page)
    threading.Thread(target=page.server.serve_forever, daemon=True, name="mothership-page").start()
    return page


def stop(page: Page) -> None:
    page.server.shutdown()
    page.server.server_close()
