"""`./mothership demo`: the ship page with a made-up fleet and a story, for someone who has installed nothing.

Six invented ships and a little over three minutes on a loop: a warning appears, an error wakes
the Lookout, which walks to the ship, investigates and reports it fixable; a database crashes, the
alarm goes out, the watch starts it again and the incident closes by itself; the owner says "fix
it", the Engineer writes the fix on the ship, a pull request is opened, the Gunner reviews it and
carries it to the bridge, where it waits for the owner; an alert comes in from outside; a small
incident goes quiet. The same every time.

Nothing real is touched. The ledger is a file in a temporary folder that is deleted on the way
out, the ships' containers and this machine's load are numbers in this file, no config is read, no
notifier is called, and the page listens on 127.0.0.1 only. The page itself is the real one,
reading that ledger through the same code: what the demo shows is what an install shows.

The crew's runs and the pull request are made up like the rest: no agent runs, nothing is pushed,
and the pull request's link goes to a repository called example/shop.
"""

import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import config, ledger, page, text

LOOP = 190                 # seconds of story, then it starts again
PASS_EVERY = 20            # the demo's watch makes a pass this often, so its round is seen
SHIPS = [
    {"name": "shop", "weight": "high", "logs": {"docker": ["shop-api", "shop-web", "shop-db"]}, "restart": True, "repo": "/srv/shop",
     "web": {"caddy": "/var/log/caddy/access.log", "host": "shop.example"}, "critical_words": ["payment", "login"]},
    {"name": "shop-test", "weight": "low", "copy_of": "shop", "logs": {"docker": ["shop-test-api"]}},
    {"name": "blog", "weight": "medium", "logs": {"docker": ["blog", "blog-db"]}, "repo": "/srv/blog"},
    {"name": "feeds", "weight": "medium", "logs": {"journald": ["feeds.service"], "files": ["/var/log/feeds/*.log"]}},
    {"name": "wiki", "weight": "low", "logs": {"docker": ["wiki"]}},
    {"name": "photos", "weight": "medium", "repo": "/srv/photos",
     "logs": {"docker": ["photos", "photos-worker", "photos-db", "photos-cache"]}},
    {"name": "mail", "weight": "high", "logs": {"journald": ["postfix.service", "dovecot.service"]}},
]
CHECKOUTS = {"shop": ("4c1e9a2", "Orders: retry the save once when the table is locked (#212)", 0),
             "blog": ("b70d3f1", "Fix the feed's dates in the archive", 0),
             "photos": ("19ae04c", "Thumbnails: keep the colour profile", 3)}
# The crew's part of the ledger, as the real one will have it. Made here only, in the demo's own file.
CREW = """
create table if not exists runs (
    id integer primary key, role text not null, incident_id integer, ship text not null default '',
    state text not null default 'queued', created real not null, started real, ended real,
    turns integer, cost_usd real, model text not null default '');
"""
COLUMNS = ("class", "confidence", "cause", "fixable", "needs")


def fleet() -> dict:
    """The made-up config, through the same check a real one gets."""
    cfg, problems = config.check({"mode": "full", "ship": SHIPS, "notify": {"ntfy": "https://ntfy.example/demo"},
                                  "budget": {"day_usd": 8.0, "week_usd": 30.0}})
    if problems:
        raise ValueError("; ".join(problems))
    return cfg


class Machine:
    """What machine.Probe is to a real install: the ships' sources and this machine's load, here from the story."""

    def __init__(self, cfg: dict):
        self.cfg, self.down, self.load = cfg, set(), 0.6

    def kick(self, ships, now=None) -> None:
        """Nothing to look at: the story sets what is seen."""

    def ship(self, name: str) -> dict:
        ship = next(s for s in self.cfg["ships"] if s["name"] == name)
        boxes = [{"name": n, "kind": "container", "health": "", "status": "exited" if n in self.down else "running",
                  "state": "bad" if n in self.down else "ok"} for n in ship["docker"]]
        boxes += [{"name": n, "kind": "unit", "health": "", "status": "running", "state": "ok"} for n in ship["journald"]]
        boxes += [{"name": n, "kind": "file", "health": "", "status": "3 files", "state": "ok"} for n in ship["files"]]
        sha, subject, behind = CHECKOUTS.get(name, ("", "", None))
        return {"sources": boxes, "at": 1, "checkout": {"version": sha, "subject": subject, "behind": behind,
                                                         "github": {"owner": "example", "name": name} if sha else None}}

    def machine(self) -> dict:
        return {"load": self.load, "cpus": 8, "mem_used": 5.1e9, "mem_total": 16e9, "disk_used": 212e9, "disk_total": 480e9, "temp": 47}


class Story:
    """The ledger of the made-up fleet, and the steps that happen to it."""

    def __init__(self, folder: Path, world: Machine):
        self.folder, self.world = folder, world
        self.db = ledger.connect(folder / "ledger.db")
        self.db.executescript(CREW)
        for column in COLUMNS:
            try:
                self.db.execute(f"alter table incidents add column {column} text not null default ''")
            except Exception:      # the ledger has it already
                pass
        self.ids: dict[str, int] = {}

    # ------------------------------------------------------------ what a step may do

    def event(self, kind: str, said: str, ship: str = "", key: str = "", ago: float = 0) -> None:
        self.db.execute("insert into events (at, kind, ship, incident_id, text) values (?, ?, ?, ?, ?)",
                        (time.time() - ago, kind, ship, self.ids.get(key), said[:ledger.EVENT_TEXT]))

    def incident(self, key: str, ship: str, kind: str, level: int, title: str, lines: list[tuple[str, str]], count: int = 1,
                 age: float = 0, action: str = "none", why: str = "", state: str = "open", say: bool = True) -> None:
        now = time.time()
        first = now - age
        self.ids[key] = number = self.db.execute(
            "insert into incidents (ship, fingerprint, kind, title, level, state, first_seen, last_seen, count, updated) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ship, text.fingerprint(ship, key), kind, title, level, state, first, now - min(age, 40), count, now - min(age, 40))).lastrowid
        for n, (source, line) in enumerate(lines):
            self.db.execute("insert into samples (incident_id, ts, source, line) values (?, ?, ?, ?)", (number, first + n * 7, source, line))
        hour = int(now // 3600)
        for back in range(min(23, int(age // 3600)) + 1):
            self.db.execute("insert into hourly (incident_id, hour, n) values (?, ?, ?)", (number, hour - back, max(1, count // (back + 2))))
        self.db.execute("insert into wakes (incident_id, at, level, action, reason) values (?, ?, ?, ?, ?)", (number, first, level, action, why))
        if say:
            self.event("incident", f"New incident #{number} ({kind}), S{level}", ship, key)

    def state(self, key: str, state: str, **columns) -> None:
        sets = "".join(f", {name} = ?" for name in columns)
        self.db.execute(f"update incidents set state = ?, updated = ?{sets} where id = ?", (state, time.time(), *columns.values(), self.ids[key]))

    def run(self, key: str, ship: str, role: str = "lookout", said: str = "") -> None:
        now = time.time()
        self.db.execute("insert into runs (role, incident_id, ship, state, created, started, model) values (?, ?, ?, 'running', ?, ?, 'demo')",
                        (role, self.ids[key], ship, now, now))
        if role == "lookout":
            self.state(key, "investigating")
        self.event("run-start", said or f"Woken for #{self.ids[key]} on {ship}", ship, key)

    def done(self, key: str, turns: int, cost: float) -> None:
        self.db.execute("update runs set state = 'done', ended = ?, turns = ?, cost_usd = ? where incident_id = ? and ended is null",
                        (time.time(), turns, cost, self.ids[key]))
        for name in ("spent_day", "spent_week"):
            ledger.set_meta(self.db, name, f"{float(ledger.get_meta(self.db, name, '0')) + cost:.2f}")

    def passed(self) -> None:
        ledger.set_meta(self.db, "watch_at", f"{time.time():.0f}")

    # ------------------------------------------------------------ the story

    def begin(self) -> None:
        """A fleet that has been watched for a while: three small things open, two put away, one earlier run."""
        db, now = self.db, time.time()
        for table in ("samples", "hourly", "wakes", "runs", "noise", "fixes", "incidents"):
            db.execute(f"delete from {table}")
        self.ids.clear()
        db.execute("delete from events where at < ? and kind != 'summary'", (now - 4 * LOOP,))     # the log keeps the last few loops
        self.world.down.clear()
        self.world.load = 0.6
        self.incident("feeds-poll", "feeds", "log", 3, "poll failed (3x): ReadTimeout", [
            ("feeds.service", "WARNING poll failed (3x): ReadTimeout for https://news.example/rss"),
            ("feeds.service", "WARNING poll failed (3x): ReadTimeout for https://weather.example/feed")],
            count=14, age=5 * 3600, action="batch", why="a known error, 5 in 15 minutes", say=False)
        self.incident("blog-deprecated", "blog", "log", 4, "Deprecated: the image filter 'sharpen2' will be removed in 5.0", [
            ("blog", "[warning] Deprecated: the image filter 'sharpen2' will be removed in 5.0")], count=212, age=20 * 3600, say=False)
        self.incident("photos-cache", "photos", "log", 4, "thumbnail cache miss ratio above 40 %", [
            ("photos-cache", "WARN thumbnail cache miss ratio above 40 % (41.7)")], count=31, age=9 * 3600, say=False)
        self.incident("wiki-old", "wiki", "log", 3, "Search index is 2 revisions behind", [("wiki", "ERROR Search index is 2 revisions behind")],
                      count=3, age=30 * 3600, state="quiet", say=False)
        self.incident("mail-noise", "mail", "log", 4, "warning: hostname mx7.example does not resolve to address 203.0.113.9", [
            ("postfix.service", "warning: hostname mx7.example does not resolve to address 203.0.113.9")], count=977, age=40 * 3600, state="noise", say=False)
        db.execute("insert into noise (ship, kind, pattern, reason, added) values ('mail', 'fingerprint', ?, 'ignored by the owner', ?)",
                   (text.fingerprint("mail", "mail-noise"), now - 86400))
        db.execute("insert into runs (role, incident_id, ship, state, created, started, ended, turns, cost_usd, model) "
                   "values ('lookout', ?, 'feeds', 'done', ?, ?, ?, 6, 0.11, 'demo')", (self.ids["feeds-poll"], now - 7200, now - 7200, now - 7100))
        for key, value in (("mode", "full"), ("stopped", "0"), ("day_usd", "8"), ("week_usd", "30"), ("spent_day", "0.11"), ("spent_week", "3.10"),
                           ("trouble", ""), ("notify:ntfy", json.dumps({"ok": now - 3 * 3600, "failed": 0, "why": ""}))):
            ledger.set_meta(db, key, value)
        if not db.execute("select 1 from events where kind = 'summary'").fetchone():
            self.event("summary", "Morning summary sent (ntfy)", ago=3 * 3600)
        self.passed()

    def steps(self) -> list[tuple[float, object]]:
        s = self
        lookout = lambda said, key, ship: (lambda: s.event("tool", said, ship, key))

        def error():
            s.incident("shop-order", "shop", "log", 2, "Could not save order 4411 for user 17", [
                ("shop-api", "ERROR Could not save order 4411 for user 17: lock wait timeout exceeded"),
                ("shop-api", "ERROR Could not save order 4412 for user 203: lock wait timeout exceeded"),
                ("shop-api", "ERROR Could not save order 4415 for user 17: lock wait timeout exceeded")],
                count=3, action="lookout", why="an error on a high ship")

        def report():
            s.state("shop-order", "reported", cause="The nightly export holds a lock on the orders table and now runs into opening hours; "
                    "saves wait for it and time out.", confidence="high", fixable="yes",
                    needs=json.dumps(["Move the export to 03:00, or run it against a replica"]))
            s.done("shop-order", 7, 0.14)
            s.event("verdict", f"Report on #{s.ids['shop-order']}: the nightly export locks the orders table", "shop", "shop-order")
            s.event("needs-owner", f"#{s.ids['shop-order']} on shop waits for you: the export's time is yours to choose", "shop", "shop-order")

        def crash():
            s.world.down.add("shop-db")
            s.world.load = 2.9
            s.incident("shop-db", "shop", "container", 1, "Container shop-db is down (exited)", [("shop-db", "container shop-db: exited, restarts 0")],
                       action="alarm", why="a container is down")
            s.event("alarm", f"S1 alarm for #{s.ids['shop-db']} sent (ntfy)", "shop", "shop-db")
            ledger.set_meta(s.db, "notify:ntfy", json.dumps({"ok": time.time(), "failed": 0, "why": ""}))

        def restart():
            s.world.down.discard("shop-db")
            s.world.load = 1.4
            s.event("restart", "Container shop-db was down and was started again (1 of 3 in 24 hours); sent (ntfy)", "shop")

        def cause():
            s.state("shop-db", "reported", cause="shop-db was killed for memory while the export ran. The watch started it again; "
                    "it is answering.", confidence="high", fixable="no")
            s.done("shop-db", 5, 0.09)
            s.event("verdict", f"Report on #{s.ids['shop-db']}: killed for memory during the export", "shop", "shop-db")

        def ask():
            inc = s.ids["shop-order"]
            s.db.execute("insert into fixes (incident_id, ship, state, asked_by, created, updated, attempts) "
                         "values (?, 'shop', 'asked', 'owner', ?, ?, 1)", (inc, time.time(), time.time()))
            s.db.execute("update incidents set holder = 'engineer' where id = ?", (inc,))
            s.event("fix", f"#{inc}: a fix is asked for (by the owner)", "shop", "shop-order")

        def pushed():
            inc = s.ids["shop-order"]
            s.done("shop-order", 23, 2.0)
            s.db.execute("update fixes set state = 'review', repo = 'example/shop', branch = ?, base = ?, tests = 'passed' "
                         "where incident_id = ?", (f"crew/{inc}-9", "4c1e9a2" + "0" * 33, inc))
            s.db.execute("update incidents set holder = 'gunner' where id = ?", (inc,))
            s.event("fix", f"#{inc}: a change is ready for the Gunner; nothing is pushed until it approves", "shop", "shop-order")

        def reviewed():
            inc = s.ids["shop-order"]
            s.done("shop-order", 8, 0.31)
            s.db.execute("update fixes set state = 'waiting', verdict = 'approve', reviews = 1, pr = 213, head = ? where incident_id = ?",
                         ("8d02b7e" + "0" * 33, inc))
            s.db.execute("update incidents set holder = 'owner', needs = '' where id = ?", (inc,))
            s.event("review", f"#{inc}: the Gunner says approve", "shop", "shop-order")
            s.event("pr", f"#{inc}: pull request 213 opened from crew/{inc}-9", "shop", "shop-order")
            s.event("needs-owner", f"#{inc}: a pull request waits: the Gunner approved it", "shop", "shop-order")

        def recovered():
            s.world.load = 0.7
            s.state("shop-db", "quiet")
            s.event("recovered", "closed by itself: container shop-db is running again", "shop", "shop-db")

        return [
            (8, lambda: s.incident("wiki-slow", "wiki", "log", 3, "Slow query: 2.4 s on page_revisions", [
                ("wiki", "WARN Slow query: 2.4 s on page_revisions (rows examined: 81234)")], count=20, action="batch", why="20 warnings in 15 minutes")),
            (20, error), (24, lambda: s.run("shop-order", "shop")),
            (31, lookout("Reads shop-api's log around the first error", "shop-order", "shop")),
            (37, lookout("Looks for earlier incidents with this fingerprint: none", "shop-order", "shop")),
            (43, lookout("Reads shop-db's log for the same minute: a lock held by the export", "shop-order", "shop")),
            (50, report),
            (68, crash), (73, lambda: s.run("shop-db", "shop")),
            (79, lookout("Reads shop-db's last lines before it stopped", "shop-db", "shop")),
            (85, restart),
            (90, lookout("Asks Docker why it exited: killed for memory", "shop-db", "shop")),
            (96, cause), (106, recovered),
            (110, ask), (114, lambda: s.run("shop-order", "shop", "engineer", f"The Engineer starts on #{s.ids['shop-order']}")),
            (120, lookout("Writes a test that fails: a save while the export holds the lock", "shop-order", "shop")),
            (127, lookout("Edits app/orders.py: the save waits for the lock, then retries once", "shop-order", "shop")),
            (134, lookout("Runs the tests: 41 passed", "shop-order", "shop")),
            (140, pushed), (144, lambda: s.run("shop-order", "shop", "gunner", "The Gunner reviews pull request 213")),
            (150, lookout("Reads the diff: two files, one new test", "shop-order", "shop")),
            (157, lookout("Who can reach the save: signed-in users only, as before", "shop-order", "shop")),
            (163, reviewed),
            (170, lambda: s.incident("blog-backup", "blog", "alert", 2, "The nightly backup failed with code 3", [
                ("alert", "The nightly backup failed with code 3")], action="lookout", why="an alert, new")),
            (180, lambda: (s.state("wiki-slow", "quiet"), s.event("quiet", "closed by itself: quiet for a day (the demo's days are short)", "wiki", "wiki-slow"))),
        ]

    def play(self, speed: float, stop: threading.Event) -> None:
        """The loop, until `stop`. One step failing (the owner closed its incident from the page) does not end the story."""
        while not stop.is_set():
            self.begin()
            self.db.commit()
            started, left, passes = time.monotonic(), self.steps(), 0
            while not stop.wait(0.25):
                at = (time.monotonic() - started) * speed
                if at >= LOOP:
                    break
                while left and left[0][0] <= at:
                    try:
                        left.pop(0)[1]()
                    except Exception:
                        self.db.rollback()
                if at // PASS_EVERY > passes:
                    passes = at // PASS_EVERY
                    self.passed()
                self.db.commit()


def run(port: int, speed: float, say) -> int:
    """Serves the demo on 127.0.0.1 until Ctrl-C, then deletes its temporary ledger."""
    if not 1024 <= port <= 65535 or not 0.1 <= speed <= 20:
        say("The port is a number from 1024 to 65535 and the speed one from 0.1 to 20.")
        return 1
    folder = Path(tempfile.mkdtemp(prefix="mothership-demo-"))
    stop = threading.Event()
    try:
        cfg = fleet()
        cfg["home"] = folder
        world = Machine(cfg)
        story = Story(folder, world)
        story.begin()
        story.db.commit()
        story.db.close()
        conf = {"enabled": True, "listen": "127.0.0.1", "port": port, "hosts": []}
        try:
            served = page.start(folder, conf, probe=world, load=lambda: cfg, demo=True)
        except OSError:
            say(f"Port {port} is taken on this machine. Try another:  ./mothership demo --port {port + 1}")
            return 1

        def tell():
            story.db = ledger.connect(folder / "ledger.db")        # a connection belongs to the thread that made it
            try:
                story.play(speed, stop)
            finally:
                story.db.close()

        threading.Thread(target=tell, daemon=True, name="mothership-demo").start()
        say(f"The demo is at {page.address(conf)}   (Ctrl-C stops it)")
        say("Six made-up ships and a story on a loop. Nothing on this machine is read or changed;")
        say(f"click a ship, a room or an incident. The real thing starts with {called_as()} init.")
        def ended(*_):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, ended)                       # a kill cleans up like Ctrl-C does
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            say("\nStopped.")
        stop.set()
        page.stop(served)
        return 0
    finally:
        stop.set()
        shutil.rmtree(folder, ignore_errors=True)


def called_as(argv0: str | None = None, path: str | None = None) -> str:
    """How the user started this command, to name it back in a hint: «./mothership» from a clone,
    «mothership» when it is on PATH (after install.sh), else the path it was started by."""
    argv0 = argv0 if argv0 is not None else (sys.argv[0] if sys.argv else "")
    path = path if path is not None else os.environ.get("PATH", "")
    name = os.path.basename(argv0) or "mothership"
    if "/" not in argv0:
        return name
    folder = os.path.dirname(os.path.abspath(argv0))
    if any(os.path.abspath(os.path.expanduser(p)) == folder for p in path.split(os.pathsep) if p):
        return name
    if not os.path.isabs(argv0):
        return argv0 if argv0.startswith(".") else "./" + argv0
    home = os.path.expanduser("~")
    return "~" + argv0[len(home):] if home and argv0.startswith(home + os.sep) else argv0
