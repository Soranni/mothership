"""A made-up machine for the tests: a fake outside world, a real ledger and real log files in a temporary home.

The ships are the kind a stranger would have: a shop (high, three containers, behind Caddy), its
test copy, a blog with JSON logs and its test copy, a feed reader, and the edge (Caddy, a tunnel).
"""

import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from mothership import config, crew, ledger, sources, watch
from mothership.outside import Outside

NOW = 1_795_200_000.0
CONTAINERS = ("caddy", "tunnel", "shop-api", "shop-web", "shop-db", "shop-test-api", "feeds", "feeds-vpn", "blog", "blog-test")

CONFIG = r"""
mode = "watch"
timezone = "UTC"

[[ship]]
name = "edge"
weight = "medium"
logs = { docker = ["caddy", "tunnel"] }
[[ship.noise]]
contains = "Incoming request ended abruptly: context canceled"
reason = "The visitor hung up before the answer"

[[ship]]
name = "shop"
weight = "high"
logs = { docker = ["shop-api", "shop-web", "shop-db"] }
critical_words = ["payment", "payments", "login", "sign-in", "password reset"]
[[ship.group]]
name = "catalogue source"
pattern = '^Shop\.Api\.Catalogue\.Importer\[\d+\] (?P<what>Fetching|Failed to import) '

[[ship]]
name = "shop-test"
weight = "low"
copy_of = "shop"
logs = { docker = ["shop-test-api"] }

[[ship]]
name = "feeds"
weight = "medium"
logs = { docker = ["feeds", "feeds-vpn"] }
web = { caddy = "ACCESS", host = "feeds.example" }
[[ship.group]]
name = "poll failed"
pattern = 'poll failed \(\d+x\): (?P<why>[A-Za-z]+)'
[[ship.noise]]
contains = "rate limited (429 from api.partner.example"

[[ship]]
name = "blog"
weight = "high"
logs = { docker = ["blog"] }
web = { caddy = "ACCESS", host = "blog.example" }
critical_words = ["payment", "billing", "login"]

[[ship]]
name = "blog-test"
weight = "low"
copy_of = "blog"
logs = { docker = ["blog-test"] }
"""


def state(name, status="running", health="", started=NOW - 3600, restarts=0, exit_code=0, oom=False, policy="no"):
    st = {"Status": status, "ExitCode": exit_code, "StartedAt": sources.docker_stamp(started), "OOMKilled": oom}
    if health:
        st["Health"] = {"Status": health}
    return {"Name": "/" + name, "State": st, "RestartCount": restarts, "HostConfig": {"RestartPolicy": {"Name": policy}}}


class Fake(Outside):
    """Docker, systemd and the notifiers, made up. Files are the real ones (the tests write them)."""

    def __init__(self):
        super().__init__()
        self.t = NOW
        self.lines: dict[str, list[str]] = {}
        self.entries: dict[str, list[dict]] = {}
        self.states = {n: state(n) for n in CONTAINERS}
        self.units: dict[str, dict] = {}
        self.sent: list[tuple[str, int]] = []
        self.calls: list[tuple] = []
        self.broken: set[str] = set()
        self.asked: dict[str, list[str] | None] = {}       # what `docker events` says per container
        self.start_works = True
        self.docker = ""                                   # docker_problem()
        self.journal_trouble: dict[str, str] = {}
        self.programs = {"docker", "journalctl", "systemctl"}
        self.paths: set[str] = set()                       # what exists() says yes to, besides real files
        self.commands: dict[tuple, tuple] = {}             # run(): the start of a command → (code, stdout, stderr)
        self.active: set[str] = set()                      # the run units that are going
        self.fed: list[tuple] = []                         # feed(): what went in on a command's stdin
        self.typed: list[str] = []                         # secret(): what the person types unseen
        self.addresses = ["160.79.104.10"]                 # resolve()
        self.root = os.getuid()                            # «root» in a test's folders is the tests' own user
        self.on_sleep = None                               # what happens in the world while the program waits
        self.uid: int | None = os.getuid()                 # the sandbox user: the tests' own, so its files are «the run's»
        self.windows: dict[str, list[str]] = {}            # window(): a source's lines, whatever the time asked for
        self.place = crew.Place(Path("/nonexistent/crew"), Path("/nonexistent/etc"), Path("/nonexistent/lib"))
        self.port_taken = True                             # port_free(): the ship page's port is in use (by the page)
        self.running_services: list[dict] | None = []      # services(): `systemctl show` of the running services

    def now(self):
        return self.t

    def warn(self, message):
        self.trouble.append(message)

    def logs(self, container, since):
        self.calls.append(("logs", container, since))
        if container in self.broken:
            raise OSError("docker is unhappy")
        return iter(list(self.lines.get(container, [])))

    def inspect(self, containers):
        self.calls.append(("inspect", tuple(containers)))
        return [self.states[n] for n in containers if n in self.states]

    def docker_running(self):
        return None if self.docker else [s for s in self.states.values() if s["State"]["Status"] == "running"]

    def docker_problem(self):
        return self.docker

    def docker_events(self, container, since, until):
        self.calls.append(("events", container))
        return self.asked.get(container, [])

    def docker_start(self, container):
        self.calls.append(("start", container))
        if self.start_works:
            self.states[container] = state(container, started=self.t)
        return self.start_works

    def journal(self, unit, position):
        self.calls.append(("journal", unit, position))
        entries = self.entries.get(unit, [])
        if position.startswith("c:"):
            at = next((i for i, e in enumerate(entries) if e["__CURSOR"] == position[2:]), -1)
            entries = entries[at + 1:]
        else:
            entries = [e for e in entries if int(e["__REALTIME_TIMESTAMP"]) >= float(position[2:]) * 1e6]
        return iter([json.dumps(e) for e in entries])

    def unit_state(self, unit):
        return self.units.get(unit)

    def services(self):
        return self.running_services

    def journal_problem(self, unit):
        return self.journal_trouble.get(unit, "")

    def has(self, program):
        return program in self.programs

    def unit_active(self, unit):
        return unit in self.active

    def feed(self, args, data):
        self.calls.append(("feed", tuple(args)))
        self.fed.append((tuple(args), data))
        return 0

    def secret(self, prompt):
        return self.typed.pop(0) if self.typed else ""

    def resolve(self, host):
        return list(self.addresses)

    def fetch(self, url, most=2_000_000):
        self.calls.append(("fetch", url))
        return b"#!/bin/bash\necho the official installer\n"

    def sleep(self, seconds):
        self.t += seconds
        if self.on_sleep:
            self.on_sleep()

    def crew_uid(self):
        return self.uid

    def window(self, kind, name, start, end):
        self.calls.append(("window", kind, name, start, end))
        if name in self.broken:
            raise OSError("docker is unhappy")
        return iter(list(self.windows.get(name, [])))

    # The machine's own places (systemd's, the crew's, the system's programs) are made up too: a
    # test must not see whether the machine it runs on has systemd (the CI runner does).
    SYSTEM = ("/run/", "/etc/", "/usr/", "/sys/", "/proc/", "/opt/", "/lib/", "/var/lib/", "/var/log/", "/srv/")

    def exists(self, path):
        return path in self.paths or (not str(path).startswith(self.SYSTEM) and super().exists(path))

    def run(self, args, timeout=20):
        self.calls.append(("run", tuple(args)))
        for start, answer in self.commands.items():
            if tuple(args[:len(start)]) == start:
                return answer
        return 0, "", ""

    def port_free(self, listen, port):
        return not self.port_taken

    def interactive(self, args):
        self.calls.append(("interactive", tuple(args)))
        return 0

    def send(self, message, level):
        self.sent.append((message, level))
        return [("fake", True, "")]


def say(fake, container, at, body):
    fake.lines.setdefault(container, []).append(f"{sources.docker_stamp(at)} {body}")


def journal(fake, unit, at, message, priority=6):
    """One journal entry for the unit, with a cursor of its own."""
    entries = fake.entries.setdefault(unit, [])
    entries.append({"__CURSOR": f"s=abc;i={len(entries) + 1}", "__REALTIME_TIMESTAMP": str(int(at * 1e6)),
                    "PRIORITY": str(priority), "MESSAGE": message})


def blog(level, message):
    return json.dumps({"timestamp": "2026-11-20T18:43:47.903111", "level": level, "logger": "blog", "message": message})


def access(host, status, at, uri="/api/x"):
    return json.dumps({"level": "info", "ts": at, "logger": "http.log.access", "msg": "handled request", "status": status,
                       "request": {"host": host, "method": "GET", "uri": uri, "remote_ip": "10.0.0.1"}}) + "\n"


def append(path, text, at):
    """Adds to a log file, last written at `at` on the fake clock (a file's lines get its time)."""
    with open(path, "a") as f:
        f.write(text)
    os.utime(path, (at, at))


class Base(unittest.TestCase):
    config = CONFIG

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.access = str(self.root / "access.log")
        self.write_config(self.config)
        self.fake = Fake()
        self.prepare()
        self.run_once()                     # the first pass only marks where to start

    def prepare(self):
        """What a test class wants on the machine before the first pass."""

    def tearDown(self):
        self.dir.cleanup()

    def write_config(self, text):
        (self.home / config.FILE).write_text(text.replace("ACCESS", self.access).replace("ROOT", str(self.root)))

    def cfg(self):
        return config.load(self.home)

    def run_once(self, step=0):
        self.fake.t += step
        self.assertEqual(watch.once(self.home, self.cfg(), self.fake), 0)

    def db(self):
        return ledger.connect(self.home / "ledger.db")

    @contextlib.contextmanager
    def write(self):
        """The ledger for a test that changes it: committed and closed on the way out."""
        db = self.db()
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def rows(self, query, args=()):
        db = self.db()
        try:
            return [dict(r) for r in db.execute(query, args)]
        finally:
            db.close()

    def incidents(self, ship=None):
        return self.rows("select * from incidents" + (" where ship = ?" if ship else "") + " order by id", (ship,) if ship else ())

    def wakes(self):
        return self.rows("select * from wakes order by id")

    def events(self, kind=None):
        return self.rows("select * from events" + (" where kind = ?" if kind else "") + " order by id", (kind,) if kind else ())

    def samples(self):
        return self.rows("select * from samples order by rowid")

    def cursor(self, source):
        found = self.rows("select position from cursors where source = ?", (source,))
        return found[0]["position"] if found else None
