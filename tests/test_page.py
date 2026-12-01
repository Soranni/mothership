"""The ship page: its state, its login, its buttons, alerts coming in, and what an attacker gets for trying."""

import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import socket
import sqlite3
import stat
import time
import unittest
import unittest.mock
from pathlib import Path
from urllib.parse import urlencode

from mothership import outside, alert, cli, config, demo, doctor, door, ledger, machine, page, press, view
from tests.world import NOW, Base, say, state

WEB = Path(page.__file__).resolve().parent / "web"
HOSTILE = '<img src=x onerror=alert(1)> <script>alert(2)</script> javascript:alert(3) "\' password=hunter2'
CREW = demo.CREW + "".join(f"alter table incidents add column {c} text not null default '';" for c in demo.COLUMNS)


def headers(**more):
    found = {"Host": "127.0.0.1:7373", "Origin": "http://127.0.0.1:7373", "Sec-Fetch-Site": "same-origin",
             "Content-Type": "application/x-www-form-urlencoded"}
    found.update(more)
    return found


def body(text_: str, **more):
    raw = text_.encode()
    return headers(**{"Content-Length": str(len(raw)), **more}), io.BytesIO(raw)


class Page(Base):
    """A machine with an error on shop, a warning on feeds, and a probe that has looked once."""

    def prepare(self):
        self.probe = machine.Probe(self.fake)

    def trouble(self):
        say(self.fake, "shop-api", self.fake.t + 1, "fail: Shop.Api.Orders[0] Could not save order 4411 " + HOSTILE)
        say(self.fake, "feeds", self.fake.t + 1, "2026-11-21 10:00:00 WARNING slow answer from upstream")
        self.run_once(60)

    def view(self, **more):
        self.probe.look(self.cfg()["ships"], self.fake.t)
        return view.state(self.home, self.cfg(), self.probe, now=self.fake.t, **more)

    def crew(self):
        """The crew's tables, for a ledger that lacks them (an older one); a current ledger has them already."""
        with self.write() as db:
            if not db.execute("select 1 from sqlite_master where name = 'runs'").fetchone():
                db.executescript(CREW)


class State(Page):
    def test_ships_incidents_and_what_waits(self):
        self.trouble()
        s = self.view()
        self.assertEqual([x["id"] for x in s["ships"]], ["edge", "shop", "feeds", "blog"])
        shop = s["ships"][1]
        self.assertEqual(shop["pod"]["id"], "shop-test")                  # a test copy is the pod on its ship
        self.assertEqual((shop["state"], shop["weight"], len(shop["containers"])), ("ok", "high", 3))
        self.assertEqual([i["level"] for i in s["incidents"]], [2, 4])
        self.assertEqual([w["why"] for w in s["waiting"]], ["look"])      # only the S2: an S4 waits for nobody
        self.assertFalse(s["stale"])
        self.assertEqual(s["sources"], 10)
        self.assertEqual((s["crew_installed"], s["crew"], s["budget"], s["usage"]), (False, {}, None, []))
        json.dumps(s)                                                     # everything in it is plain data

    def test_a_ship_is_what_its_containers_are_doing(self):
        self.fake.states["shop-db"] = state("shop-db", status="exited", exit_code=137)
        self.fake.states["blog"] = state("blog", status="exited", exit_code=0)
        self.fake.states["feeds"] = state("feeds", health="unhealthy")
        ships = {x["id"]: x for x in self.view()["ships"]}
        self.assertEqual(ships["shop"]["state"], "bad")
        self.assertIn("shop-db", ships["shop"]["why"])
        self.assertEqual(ships["blog"]["state"], "off")                   # stopped cleanly: off, not broken
        self.assertEqual(ships["feeds"]["state"], "bad")
        self.assertEqual(ships["edge"]["state"], "ok")

    def test_the_checkout_is_asked_three_short_things_and_never_fetched(self):
        self.write_config(self.config.replace('name = "blog"\n', 'name = "blog"\nrepo = "/srv/blog"\n'))
        answers = {"log": (0, "4c1e9a2\x00Fix <b>dates</b>\n"), "rev-list": (0, "3\n"),
                   "config": (0, "git@github.com:someone/blog.git\n")}
        asked = []

        def git(args, timeout=120):                                       # the safe wrapper, never out.run
            asked.append(tuple(args))
            return answers.get(args[2], (1, ""))
        self.fake.git = git
        blog = {x["id"]: x for x in self.view()["ships"]}["blog"]
        self.assertEqual((blog["version"], blog["behind"], blog["state"]), ("4c1e9a2", 3, "behind"))
        self.assertEqual(blog["github"], {"owner": "someone", "name": "blog"})
        self.assertEqual(len(asked), 3)
        self.assertTrue(all(a[:2] == ("-C", "/srv/blog") for a in asked))
        self.assertFalse(any(word in args for args in asked for word in ("fetch", "pull", "remote")))
        self.assertFalse([c for c in self.fake.calls if c[0] == "run" and c[1][0] == "git"])   # no unguarded git at all
        self.view()                                                       # and not again for five minutes
        self.assertEqual(len(asked), 3)

    def test_the_safe_git_turns_off_what_could_run_a_program(self):
        import inspect
        source = inspect.getsource(outside.Outside.git)
        for flag in ("core.hooksPath=/dev/null", "core.fsmonitor=false", "log.showSignature=false"):
            self.assertIn(flag, source)

    def test_only_a_github_remote_becomes_a_link(self):
        self.assertEqual(machine.github("https://github.com/someone/shop.git"), {"owner": "someone", "name": "shop"})
        self.assertEqual(machine.github("ssh://git@github.com/someone/shop"), {"owner": "someone", "name": "shop"})
        for remote in ("git@gitlab.com:someone/shop.git", "https://github.com.evil.example/someone/shop", "https://github.com/someone/..",
                       "https://evil.example/github.com/someone/shop", 'https://github.com/someone/x"><img src=x>', "javascript:alert(1)",
                       "https://user:pass@github.com/someone/shop.git", "https://github.com/someone/" + "a" * 101, "", None, 5):
            self.assertIsNone(machine.github(remote), remote)

    def test_this_machine_from_proc(self):
        proc = self.root / "proc"
        proc.mkdir()
        (proc / "loadavg").write_text("0.42 0.30 0.20 1/200 999\n")
        (proc / "meminfo").write_text("MemTotal:       16000000 kB\nMemAvailable:   12000000 kB\n")
        found = machine.readings(str(proc), str(self.root / "sys"), str(self.root))
        self.assertEqual((found["load"], found["mem_total"], found["mem_used"]), (0.42, 16000000 * 1024, 4000000 * 1024))
        self.assertGreater(found["disk_total"], 0)
        self.assertIsNone(found["temp"])
        self.assertIsNone(machine.readings(str(self.root / "none"), str(self.root), str(self.root / "none"))["mem_total"])

    def test_what_was_put_away_says_how(self):
        self.trouble()
        with self.write() as db:
            alert.close(db, 1, False, self.fake.t)
            alert.ignore(db, 2, self.fake.t)
        s = self.view()
        self.assertEqual(s["incidents"], [])
        self.assertEqual(sorted((i["id"], i["how"]) for i in s["closed"]), [(1, "owner"), (2, "ignored")])

    def test_no_ledger_a_broken_config_a_locked_ledger_and_a_file_that_is_no_ledger(self):
        (self.home / "ledger.db").unlink()
        s = self.view()
        self.assertEqual((len(s["ships"]), s["watch_at"], s["stale"], s["record"]), (4, None, True, None))
        s = view.state(self.home, None, self.probe, now=NOW, problems=("ship 'x': weight must be high, medium or low",))
        self.assertEqual(s["ships"], [])
        self.assertIn("weight must be", s["note"])
        self.run_once()
        holder = sqlite3.connect(self.home / "ledger.db")
        holder.execute("begin exclusive")
        try:
            with unittest.mock.patch.object(view, "BUSY_TIMEOUT", 0.05):
                self.assertTrue(self.view()["ledger_unreadable"])
                self.assertEqual(view.events(self.home, "after=0")[0], 503)
        finally:
            holder.close()
        (self.home / "ledger.db").write_bytes(b"this is not a database at all" * 50)
        s = self.view()
        self.assertTrue(s["ledger_unreadable"])
        self.assertEqual(len(s["ships"]), 4)                              # the ships are still drawn

    def test_the_ledger_is_opened_read_only(self):
        db = view.open_ledger(self.home / "ledger.db")
        with self.assertRaises(sqlite3.OperationalError):
            db.execute("delete from incidents")
        db.close()

    def test_hostile_log_text_stays_text_and_stays_small(self):
        say(self.fake, "shop-api", self.fake.t + 1, "ERROR " + HOSTILE + " " + "A" * 10_000_000)
        self.run_once(60)
        s = self.view()
        raw = json.dumps(s)
        self.assertLess(len(raw), 20_000)                                 # ten megabytes of log line is 120 characters of title
        self.assertNotIn("hunter2", raw)
        self.assertLessEqual(len(s["incidents"][0]["title"]), 200)
        code, case = view.incident(self.home, "id=1", self.fake.t)
        self.assertEqual(code, 200)
        self.assertTrue(all(len(x["line"]) <= 260 for x in case["samples"]))
        self.assertEqual(len(case["hours"]), 24)


class Crew(Page):
    """The crew's tables are another branch's to make: here they are read when there, and not missed when not."""

    def test_no_crew_is_no_crew(self):
        self.trouble()
        s = self.view()
        self.assertFalse(s["crew_installed"])
        code, found = view.events(self.home, "after=0")
        self.assertEqual((code, {e["role"] for e in found["events"]}), (200, {""}))

    def test_with_the_crew_tables(self):
        self.trouble()
        self.crew()
        with self.write() as db:
            db.execute("insert into runs (role, incident_id, ship, state, created, started) values ('lookout', 1, 'shop', 'running', ?, ?)", (self.fake.t, self.fake.t))
            db.execute("insert into runs (role, incident_id, ship, state, created, started, ended, turns, cost_usd) "
                       "values ('lookout', 2, 'feeds', 'done', ?, ?, ?, 6, 0.11)", (self.fake.t - 900, self.fake.t - 900, self.fake.t - 800))
            db.execute("insert into runs (role, incident_id, ship, state, created) values ('__proto__', 1, 'shop', 'running', ?)", (self.fake.t,))
            db.execute("insert into events (at, kind, ship, incident_id, text) values (?, 'tool', 'shop', 1, 'Reads the log')", (self.fake.t + 1,))
            db.execute("update incidents set state = 'reported', cause = ?, confidence = 'high', needs = ? where id = 2",
                       ("upstream is slow " + HOSTILE, json.dumps(["Ask the provider", 7, None])))
            for key, value in (("day_usd", "4"), ("spent_day", "1"), ("stopped", "1"), ("week_usd", "x")):
                ledger.set_meta(db, key, value)
        s = self.view()
        self.assertTrue(s["crew_installed"])
        self.assertEqual(list(s["crew"]), ["lookout", "engineer", "gunner"])
        run = s["crew"]["lookout"]["run"]
        self.assertEqual((run["ship"], run["incident"], [x["text"] for x in run["steps"]]), ("shop", 1, ["Reads the log"]))
        self.assertEqual(s["crew"]["lookout"]["last"][0]["cost_usd"], 0.11)
        self.assertEqual((s["budget"]["left_pct"], s["budget"]["week_usd"], s["stopped"]), (75, None, True))
        self.assertEqual(s["usage"][0]["roles"], {"lookout": {"runs": 2, "usd": 0.11}})
        report = [w for w in s["waiting"] if w["why"] == "report"][0]     # a report with something it needs waits, whatever its level
        self.assertEqual(report["needs"], ["Ask the provider", "7"])
        code, found = view.events(self.home, "after=0")
        self.assertEqual([e["role"] for e in found["events"] if e["kind"] == "tool"], ["lookout"])

    def test_an_event_is_its_own_runs_not_the_newest_runs(self):
        with self.write() as db:
            look = db.execute("insert into runs (role, incident_id, ship, state, created) values ('lookout', 1, 'shop', 'done', ?)", (self.fake.t,)).lastrowid
            db.execute("insert into runs (role, incident_id, ship, state, created) values ('gunner', 1, 'shop', 'done', ?)", (self.fake.t + 5,))
            db.execute("insert into events (at, kind, ship, incident_id, run_id, text) values (?, 'run-start', 'shop', 1, ?, 'The Lookout started')",
                       (self.fake.t + 1, look))
        _, found = view.events(self.home, "after=0")
        self.assertEqual([e["role"] for e in found["events"] if e["text"] == "The Lookout started"], ["lookout"])

    def test_a_run_that_never_ended_is_not_a_run_for_ever(self):
        self.crew()
        with self.write() as db:
            db.execute("insert into runs (role, incident_id, ship, state, created) values ('lookout', null, 'shop', 'running', ?)", (self.fake.t - 7200,))
        self.assertIsNone(self.view()["crew"]["lookout"]["run"])


class Events(Page):
    def test_after_and_cap(self):
        with self.write() as db:
            for n in range(260):
                ledger.event(db, "owner", f"line {n}", ship="shop", at=NOW + n)
        code, found = view.events(self.home, "after=0")
        self.assertEqual((code, len(found["events"])), (200, view.EVENTS_MAX))
        code, more = view.events(self.home, f"after={found['last']}")
        self.assertEqual(len(more["events"]), 60)
        self.assertEqual(view.events(self.home, f"after={more['last']}")[1]["events"], [])

    def test_a_ship_only_in_the_shape_of_a_name(self):
        with self.write() as db:
            db.execute("insert into events (at, kind, ship, text) values (?, 'owner', '__proto__', ?)", (NOW, "x" * 5000))
        event = view.events(self.home, "after=0")[1]["events"][-1]
        self.assertEqual((event["ship"], len(event["text"])), ("", 200))

    def test_bad_questions(self):
        for query in ("after=-1", "after=abc", "after=1&after=2", "after=" + "9" * 16, "after=1;drop", "after=%00", "a=1&b=2&c=3&d=4&e=5"):
            self.assertEqual(view.events(self.home, query)[0], 400, query)
        for query in ("id=0", "id=x", "id=1%20or%201", ""):
            self.assertEqual(view.incident(self.home, query)[0], 400, query)
        self.assertEqual(view.incident(self.home, "id=999")[0], 404)


class Buttons(Page):
    TOKEN = "form-token-of-the-test"

    def act(self, form, **more):
        return press.act(self.home, *body(form, **more), self.TOKEN, now=self.fake.t)

    def test_close_fixed_ignore_and_reopen_do_what_the_commands_do(self):
        self.trouble()
        self.assertEqual(self.act(f"action=close&incident=1&token={self.TOKEN}")[0], 200)
        self.assertEqual(self.incidents()[0]["state"], "quiet")
        self.assertEqual(self.act(f"action=reopen&incident=1&token={self.TOKEN}")[0], 200)
        self.assertEqual(self.act(f"action=fixed&incident=1&token={self.TOKEN}")[0], 200)
        self.assertEqual(self.incidents()[0]["state"], "closed")
        self.assertEqual(self.act(f"action=ignore&incident=2&token={self.TOKEN}")[0], 200)
        self.assertEqual(self.incidents()[1]["state"], "noise")
        self.assertEqual(len(self.rows("select * from noise")), 1)
        self.assertEqual([e["text"] for e in self.events("owner")][0], "#1 closed by the owner")

    def test_a_press_that_means_nothing_is_refused(self):
        self.trouble()
        self.assertEqual(self.act(f"action=reopen&incident=1&token={self.TOKEN}")[0], 404)       # it is open
        self.assertEqual(self.act(f"action=close&incident=999&token={self.TOKEN}")[0], 404)
        self.act(f"action=close&incident=1&token={self.TOKEN}")
        self.assertEqual(self.act(f"action=close&incident=1&token={self.TOKEN}")[0], 404)        # already closed

    def test_refused(self):
        self.trouble()
        good = f"action=close&incident=1&token={self.TOKEN}"
        for code, form, more in (
                (403, good, {"Origin": "https://evil.example"}), (403, good, {"Sec-Fetch-Site": "cross-site"}),
                (403, good, {"Origin": ""}), (403, good, {"Origin": "null"}),
                (403, "action=close&incident=1&token=wrong", {}), (403, "action=close&incident=1", {}), (403, "action=close&incident=1&token=", {}),
                (400, good, {"Content-Type": "text/plain"}), (400, good, {"Content-Type": "application/json"}),
                (400, good, {"Content-Length": "abc"}), (400, good, {"Content-Length": "0"}), (400, good, {"Content-Length": "999999"}),
                (400, good + "&incident=2", {}), (400, good + "&extra=1", {}), (400, f"action=delete&incident=1&token={self.TOKEN}", {}),
                (400, f"action=close&incident=-1&token={self.TOKEN}", {}), (400, f"action=close&incident=1%20or%201&token={self.TOKEN}", {}),
                (400, f"action=close&incident=01&token={self.TOKEN}", {}), (400, f"action=close&token={self.TOKEN}", {}),
                (400, f"action=__proto__&incident=1&token={self.TOKEN}", {}), (400, "%ff%fe", {}), (400, "a" * 2000, {})):
            self.assertEqual(self.act(form, **more)[0], code, (form[:60], more))
        self.assertEqual(self.incidents()[0]["state"], "open")
        self.assertEqual(self.events("owner"), [])

    def test_a_pass_that_holds_the_ledger_is_waited_for_and_then_said(self):
        self.trouble()
        held = press.watch.lock(self.home / "watch.lock")
        try:
            with unittest.mock.patch.object(press, "LOCK_WAIT", 0.2):
                self.assertEqual(self.act(f"action=close&incident=1&token={self.TOKEN}")[0], 503)
        finally:
            held.close()


class AlertsIn(Page):
    def setUp(self):
        super().setUp()
        self.secret = door.token(self.home, door.ALERT_TOKEN)
        self.fails, self.taken = door.Limit(10, 600), door.Limit(30, 60)

    def send(self, raw, **more):
        more.setdefault("Authorization", f"Bearer {self.secret}")
        return press.alert_in(self.home, *body(raw, **more), self.fails, self.taken, now=self.fake.t, out=self.fake)

    def test_an_alert_is_what_the_command_makes(self):
        code, found = self.send(json.dumps({"ship": "shop", "level": "down", "text": "the health check got no answer"}), **{"Content-Type": "application/json"})
        self.assertEqual((code, found["incident"], found["level"]), (200, 1, 1))
        self.assertEqual(self.incidents()[0]["kind"], "alert")
        self.assertEqual(len(self.fake.sent), 1)                          # an S1: the alarm went out
        code, found = self.send(f"ship=blog&level=warning&text=disk+91+%25+full&secret={self.secret}", Authorization="")
        self.assertEqual((code, found["level"]), (200, 4))

    def test_its_text_is_a_log_line(self):
        self.send(json.dumps({"ship": "shop", "level": "error", "text": HOSTILE + " token=abcdef123456 " + "B" * 3000}), **{"Content-Type": "application/json"})
        row, sample = self.incidents()[0], self.samples()[0]
        self.assertLessEqual(len(row["title"]), 120)
        self.assertNotIn("hunter2", row["title"] + sample["line"])
        self.assertNotIn("abcdef123456", sample["line"])

    def test_refused(self):
        good = "ship=shop&level=error&text=x"
        for code, raw, more in (
                (401, good, {"Authorization": "Bearer wrong"}), (401, good, {"Authorization": ""}), (401, good, {"Authorization": "Basic " + self.secret}),
                (401, good + "&secret=", {"Authorization": ""}),
                (400, "ship=shop&level=fatal&text=x", {}), (400, "ship=shop&level=error&text=", {}), (400, "ship=shop&level=error", {}),
                (404, "ship=nope&level=error&text=x", {}), (404, "ship=__proto__&level=error&text=x", {}), (404, "level=error&text=x", {}),
                (400, good + "&more=1", {}), (400, good + "&text=y", {}), (400, "x" * 5000, {}), (400, "", {}),
                (400, "[1,2]", {"Content-Type": "application/json"}), (400, '{"ship": {"a": 1}}', {"Content-Type": "application/json"}),
                (400, "[" * 3000, {"Content-Type": "application/json"}), (400, "{not json", {"Content-Type": "application/json"})):
            self.assertEqual(self.send(raw, **more)[0], code, (raw[:50], more))
        self.assertEqual(self.incidents(), [])

    def test_wrong_secrets_and_floods_are_counted(self):
        for _ in range(10):
            self.assertEqual(self.send("ship=shop&level=error&text=x", Authorization="Bearer nope")[0], 401)
        self.assertEqual(self.send("ship=shop&level=error&text=x", Authorization="Bearer nope")[0], 429)   # ten wrong: shut
        self.assertEqual(self.send("ship=shop&level=error&text=x")[0], 200)        # … but never to the right secret
        self.fails, self.taken = door.Limit(10, 600), door.Limit(30, 60)
        codes = [self.send(f"ship=shop&level=warning&text=thing+{n}")[0] for n in range(32)]
        self.assertEqual((codes.count(200), codes.count(429)), (30, 2))


class Door(Page):
    def test_the_token_is_made_once_for_its_owner_alone(self):
        first = door.token(self.home, door.PAGE_TOKEN)
        self.assertEqual(first, door.token(self.home, door.PAGE_TOKEN))
        self.assertGreaterEqual(len(first), 40)
        self.assertEqual(stat.S_IMODE((self.home / door.PAGE_TOKEN).stat().st_mode), 0o600)
        self.assertNotEqual(first, door.token(self.home, door.PAGE_TOKEN, new=True))
        self.assertNotEqual(door.token(self.home, door.PAGE_TOKEN), door.token(self.home, door.ALERT_TOKEN))
        (self.home / door.PAGE_TOKEN).write_text("short\n")              # a damaged file is no secret: a new one is made
        self.assertGreaterEqual(len(door.token(self.home, door.PAGE_TOKEN)), 40)

    def test_login_and_what_shuts_it(self):
        d = door.Door(self.home)
        session = d.login(d.secret())
        self.assertTrue(d.logged_in({"Cookie": f"other=1; {door.COOKIE}={session}"}))
        for cookie in ("", f"{door.COOKIE}=", f"{door.COOKIE}={session[:-1]}", f"{door.COOKIE}={d.secret()}", f"x{door.COOKIE}={session}"):
            self.assertFalse(d.logged_in({"Cookie": cookie}), cookie)
        old = door.session(d.secret(), time.time() - (door.COOKIE_DAYS * 86400 + 60))
        self.assertFalse(d.logged_in({"Cookie": f"{door.COOKIE}={old}"}))  # ended on the server's clock, whatever the browser kept
        issued, _, mac = session.partition(".")
        self.assertFalse(d.logged_in({"Cookie": f"{door.COOKIE}={int(issued) + 5}.{mac}"}))   # the time is signed
        self.assertNotEqual(session, d.secret())                          # the cookie is not the token
        self.assertNotEqual(d.form_token(), session)
        door.token(self.home, door.PAGE_TOKEN, new=True)                  # a new token shuts every browser out, with no restart
        self.assertFalse(d.logged_in({"Cookie": f"{door.COOKIE}={session}"}))
        for _ in range(10):
            self.assertIsNone(d.login("guess"))
        self.assertTrue(d.login(d.secret()))                              # ten wrong never shut the owner out
        self.assertTrue(d.fails.full())
        self.assertIsNone(door.Door(self.home).login(""))
        cookie = door.set_cookie("abc", False)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertIn("Secure", door.set_cookie("abc", True))

    def test_the_host_must_name_this_machine(self):
        own = socket.gethostname().lower()
        for host in ("127.0.0.1:7373", "localhost:7373", "localhost", "[::1]:7373", "192.168.1.20:7373", "LOCALHOST:8080", own, "ship.example"):
            self.assertTrue(door.host_allowed(host, ["ship.example"]), host)
        for host in ("", "evil.example", "evil.example:7373", "127.0.0.1.evil.example", "localhost.evil.example:7373", "a" * 300,
                     "ship.example.evil.example", "evil.example:7373@127.0.0.1", "127.0.0.1 evil.example"):
            self.assertFalse(door.host_allowed(host, ["ship.example"]), host)

    def test_same_site(self):
        self.assertTrue(door.same_site(headers()))
        self.assertTrue(door.same_site({"Host": "ship.example", "Origin": "https://ship.example"}))
        for more in ({"Origin": "http://evil.example"}, {"Origin": ""}, {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"},
                     {"Host": ""}, {"Origin": "http://127.0.0.1:7373.evil.example"}):
            self.assertFalse(door.same_site(headers(**more)), more)

    def test_the_limit_forgets_after_its_time(self):
        limit = door.Limit(2, 60)
        self.assertEqual([limit.count(0), limit.count(1), limit.count(2), limit.full(30), limit.full(61), limit.count(62)],
                         [True, True, False, True, False, True])


class Served(Page):
    """A real server on a free port of this machine."""

    def setUp(self):
        super().setUp()
        self.trouble()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.served = page.start(self.home, {"enabled": True, "listen": "127.0.0.1", "port": self.port, "hosts": []},
                                 probe=self.probe, load=self.cfg)
        self.addCleanup(page.stop, self.served)
        self.cookie = ""

    def ask(self, method, path, raw=None, **more):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        sent = {"Cookie": self.cookie} if self.cookie else {}
        sent.update(more)
        conn.request(method, path, body=raw, headers=sent)
        answer = conn.getresponse()
        found = answer.read()
        conn.close()
        return answer.status, dict(answer.getheaders()), found

    def login(self):
        code, got, _ = self.ask("GET", "/login?token=" + door.token(self.home, door.PAGE_TOKEN))
        self.assertEqual(code, 200)
        self.cookie = got["Set-Cookie"].split(";")[0]
        return got

    def test_nothing_without_the_login(self):
        for path in ("/state", "/events?after=0", "/incident?id=1", "/ship.js", "/nothing"):
            code, _, found = self.ask("GET", path)
            self.assertEqual(code, 401, path)
            self.assertNotIn(b"shop", found)
        code, got, found = self.ask("GET", "/")
        self.assertEqual(code, 401)
        self.assertIn(b"./mothership page", found)
        self.assertNotIn(b"<script", found)
        code, _, _ = self.ask("POST", "/act", "action=close&incident=1", **headers(Host=f"127.0.0.1:{self.port}", Origin=f"http://127.0.0.1:{self.port}"))
        self.assertEqual(code, 401)
        self.assertEqual(self.incidents()[0]["state"], "open")

    def test_the_link_logs_in_once_and_the_token_is_in_no_later_request(self):
        got = self.login()
        self.assertRegex(got["Set-Cookie"], r"^mothership=\d+\.[0-9a-f]{64}; Path=/; Max-Age=\d+; HttpOnly; SameSite=Strict$")
        code, _, found = self.ask("GET", "/")
        self.assertEqual(code, 200)
        self.assertNotIn(door.token(self.home, door.PAGE_TOKEN).encode(), found)
        self.assertIn(self.served.door.form_token().encode(), found)
        self.assertNotIn(b"{{token}}", found)
        code, _, found = self.ask("GET", "/state")
        self.assertEqual((code, json.loads(found)["incidents"][0]["ship"]), (200, "shop"))
        self.assertEqual(self.ask("GET", "/incident?id=1")[0], 200)
        self.assertEqual(self.ask("GET", "/events?after=0")[0], 200)
        self.assertIn("Secure", self.ask("GET", "/login?token=" + door.token(self.home, door.PAGE_TOKEN), **{"X-Forwarded-Proto": "https"})[1]["Set-Cookie"])

    def test_wrong_links_are_counted(self):
        for _ in range(10):
            self.assertEqual(self.ask("GET", "/login?token=guess")[0], 403)
        self.assertEqual(self.ask("GET", "/login")[0], 429)
        self.assertEqual(self.ask("GET", "/login?token=guess")[0], 429)
        self.assertEqual(self.ask("GET", "/login?token=" + door.token(self.home, door.PAGE_TOKEN))[0], 200)   # the owner still gets in

    def test_every_answer_carries_the_headers(self):
        self.login()
        for method, path in (("GET", "/"), ("GET", "/ship.js"), ("GET", "/state"), ("GET", "/nothing"), ("GET", "/login?token=x"),
                             ("POST", "/alert"), ("POST", "/act"), ("PUT", "/state"), ("DELETE", "/"), ("OPTIONS", "/act")):
            code, got, _ = self.ask(method, path)
            self.assertIn("default-src 'none'", got["Content-Security-Policy"], path)
            self.assertIn("frame-ancestors 'none'", got["Content-Security-Policy"])
            self.assertNotIn("unsafe-eval", got["Content-Security-Policy"])
            self.assertNotIn("script-src 'unsafe-inline'", got["Content-Security-Policy"])
            self.assertEqual((got["X-Frame-Options"], got["Cache-Control"], got["X-Content-Type-Options"], got["Referrer-Policy"]),
                             ("DENY", "no-store", "nosniff", "no-referrer"), path)
            self.assertNotIn("Access-Control-Allow-Origin", got)
            self.assertNotIn("Python", got.get("Server", ""))
        self.assertIn("script-src 'self'", self.ask("GET", "/")[1]["Content-Security-Policy"])
        self.assertEqual([self.ask(m, "/state")[0] for m in ("PUT", "DELETE", "OPTIONS", "PATCH")], [501] * 4)

    def test_a_name_that_is_not_this_machine_gets_nothing(self):
        self.login()
        for host in ("evil.example", f"evil.example:{self.port}", "localhost.evil.example"):       # DNS rebinding: their name, our address
            code, _, found = self.ask("GET", "/state", Host=host)
            self.assertEqual(code, 421, host)
            self.assertNotIn(b"incidents", found)
        self.assertEqual(self.ask("GET", "/state", Host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.ask("POST", "/alert", "x", Host="evil.example")[0], 421)

    def test_a_phone_gets_the_name_and_icons_before_it_logs_in_and_nothing_more(self):
        code, got, found = self.ask("GET", "/manifest.webmanifest")
        self.assertEqual((code, got["Content-Type"]), (200, "application/manifest+json"))
        self.assertNotIn("Set-Cookie", got)
        made = json.loads(found)
        self.assertEqual((made["start_url"], made["scope"], made["display"]), ("/", "/", "standalone"))
        for path in ["/icon-180.png"] + [i["src"] for i in made["icons"]]:
            code, got, found = self.ask("GET", path)
            self.assertEqual((code, got["Content-Type"], found[:8]), (200, "image/png", b"\x89PNG\r\n\x1a\n"), path)
        self.assertNotIn(socket.gethostname().split(".")[0].encode(), self.ask("GET", "/manifest.webmanifest")[2])
        self.assertEqual(self.ask("GET", "/ship.js")[0], 401)
        self.login()
        code, got, found = self.ask("GET", "/")
        self.assertIn(b'<link rel="manifest" href="/manifest.webmanifest">', found)
        self.assertIn(b'<link rel="apple-touch-icon" href="/icon-180.png">', found)
        self.assertIn("manifest-src 'self'", got["Content-Security-Policy"])
        self.assertIn("form-action 'none'", got["Content-Security-Policy"])

    def test_the_login_link_can_be_pasted_where_there_is_no_address_bar(self):
        code, got, found = self.ask("GET", "/")
        self.assertEqual(code, 401)
        self.assertIn(b'<form action="/login" method="get"', found)
        self.assertIn("form-action 'self'", got["Content-Security-Policy"])
        self.assertNotIn("script-src", got["Content-Security-Policy"])
        code, got, found = self.ask("GET", "/login?token=" + "%20http%3A%2F%2Fwrong%3A7373%2Flogin%3Ftoken%3Dguess%20")
        self.assertEqual(code, 403)
        self.assertIn(b'<form action="/login"', found)
        self.assertEqual(len(self.served.door.fails.times), 1)
        link = f"http://127.0.0.1:7373/login?token={door.token(self.home, door.PAGE_TOKEN)}"     # as `./mothership page` prints it, from another host
        code, got, _ = self.ask("GET", "/login?" + urlencode({"token": f"  {link}\n"}))
        self.assertEqual(code, 200)
        self.assertRegex(got["Set-Cookie"], r"^mothership=\d+\.[0-9a-f]{64};")

    def test_only_the_files_in_the_table(self):
        self.login()
        self.assertTrue(self.ask("GET", "/ship.js")[1]["Content-Type"].startswith("text/javascript"))
        for path in ("/ship.js/../../door.py", "/../door.py", "/web/ship.js", "/ship.css", "/ship.js%00", "/%2e%2e/%2e%2e/etc/passwd",
                     "//etc/passwd", "/ship.html", "/.git/config", "/page.token", "/ledger.db", "/icon.png", "/icon-180.png/../door.py",
                     "/manifest.json", "/web/icon-512.png"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
            self.assertIsNone(page.static(path, "x"), path)
        self.assertIn(self.ask("GET", "/" + "a" * 70000)[0], (404, 414))

    def test_a_button_through_the_server(self):
        self.login()
        own = {"Host": f"127.0.0.1:{self.port}", "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/x-www-form-urlencoded"}
        form = f"action=close&incident=1&token={self.served.door.form_token()}"
        self.assertEqual(self.ask("POST", "/act", form, **{**own, "Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.ask("POST", "/act", form.replace(self.served.door.form_token(), "x"), **own)[0], 403)
        self.assertEqual(self.incidents()[0]["state"], "open")
        self.assertEqual(self.ask("POST", "/act", form, **own)[0], 200)
        self.assertEqual(self.incidents()[0]["state"], "quiet")
        self.assertEqual(json.loads(self.ask("GET", "/state")[2])["incidents"][0]["id"], 2)       # the next state is read afresh

    def test_an_alert_through_the_server_needs_no_cookie_but_its_secret(self):
        raw = json.dumps({"ship": "blog", "level": "error", "text": "the nightly backup failed"})
        self.assertEqual(self.ask("POST", "/alert", raw, **{"Content-Type": "application/json"})[0], 401)
        self.assertEqual(self.ask("POST", "/alert?secret=" + door.token(self.home, door.ALERT_TOKEN), raw, **{"Content-Type": "application/json"})[0], 401)
        code, _, found = self.ask("POST", "/alert", raw, **{"Content-Type": "application/json", "Authorization": "Bearer " + door.token(self.home, door.ALERT_TOKEN)})
        self.assertEqual((code, json.loads(found)["level"]), (200, 2))
        self.assertEqual(self.ask("GET", "/alert")[0], 401)                # and it reads nothing

    def test_a_slow_client_is_cut_off_and_holds_nothing(self):
        with unittest.mock.patch.object(page, "DEADLINE", 0.4):
            slow = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            slow.sendall(b"GET /state HTTP/1.0\r\nHost: 127.0.0.1\r\n")     # … and never the rest
            started = time.monotonic()
            self.assertEqual(slow.recv(100), b"")
            self.assertLess(time.monotonic() - started, 3)
            slow.close()
        self.login()
        self.assertEqual(self.ask("GET", "/state")[0], 200)

    def test_more_than_it_answers_at_once_are_turned_away(self):
        self.served.server.slots = __import__("threading").BoundedSemaphore(1)
        held = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        held.sendall(b"GET /state HTTP/1.0\r\n")
        time.sleep(0.2)
        other = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        other.sendall(b"GET /state HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
        try:
            self.assertEqual(other.recv(100), b"")
        except ConnectionResetError:
            pass                                  # turned away either way: closed, or reset
        other.close()
        held.close()

    def test_rubbish_does_not_stop_it(self):
        for raw in (b"\x00\x01\x02\r\n\r\n", b"GET\r\n\r\n", b"GET / HTTP/9.9\r\n\r\n", b"POST /act HTTP/1.0\r\nContent-Length: -5\r\n\r\n",
                    b"GET /state HTTP/1.0\r\n" + b"X: y\r\n" * 500 + b"\r\n", b"POST /alert HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Length: 99999999\r\n\r\nx"):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall(raw)
            s.recv(4000)
            s.close()
        self.login()
        self.assertEqual(self.ask("GET", "/state")[0], 200)


class TheFiles(unittest.TestCase):
    """What the page's two files must never do, read as text."""

    js, html = (WEB / "ship.js").read_text(), (WEB / "ship.html").read_text()

    def test_no_inline_script_and_nothing_from_elsewhere(self):
        self.assertEqual(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", self.html), [])
        self.assertNotRegex(self.html, r"\son[a-z]+\s*=")                  # the CSP allows no inline handler
        for text_ in (self.js, self.html):
            self.assertEqual(re.findall(r"""(?:src|href|url\()\s*=?\s*["'(]?\s*(?:https?:)?//""", text_), [])
            self.assertNotIn("@import", text_)
            self.assertNotIn("@font-face", text_)
        self.assertEqual(set(re.findall(r"https?://[^\s\"'`<>)]+", self.js)), {"http://www.w3.org/2000/svg", "https://github.com/${owner}/${repo}/pull/${part.slice(1",
                                                                              "https://github.com/${owner}/${repo}/commit/${sha}",
                                                                              "https://github.com/${p.owner}/${p.repo}/pull/${p.number}"})

    def test_the_script_runs_no_text(self):
        for bad in ("eval(", "new Function", "document.write", "insertAdjacentHTML", "outerHTML =", "setTimeout(\"", "javascript:"):
            self.assertNotIn(bad, self.js)

    def test_names_from_the_server_are_looked_up_safely(self):
        self.assertIn("Object.hasOwn(table, key)", self.js)
        self.assertNotRegex(self.js, r"crewById\[(?!\s*\])")              # a role is looked up with own(), never crewById[e.role]
        self.assertNotRegex(self.js, r"crewEls\[t\.dataset")
        self.assertRegex(self.js, r"lastEvent = Math\.max\(lastEvent, e\.id\);\s*\n\s*try \{ onEvent")
        self.assertIn("OWNER = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/, REPO = /^[A-Za-z0-9._-]{1,100}$/, SHA = /^[0-9a-f]{7,40}$/", self.js)

    def test_text_from_the_ledger_goes_through_esc_wherever_it_becomes_html(self):
        # Every ${…} in the script that reads a field a log line can reach is wrapped in esc(…) or is a number.
        for field in ("title", "cause", "line", "source", "text", "why", "subject", "reason", "name"):
            for found in re.findall(r"\$\{([^{}]*\.%s\b[^{}]*)\}" % field, self.js):
                safe = "esc(" in found or re.match(r"^(?:num|okNum|arr|c\.|WATCH\.|r\.name|s\.name|room\()", found.strip())
                self.assertTrue(safe, f"${{{found}}}")

    def test_every_setting_has_a_control(self):
        keys = re.findall(r"(\w+):", re.search(r"const DEFAULTS = \{(.*?)\}", self.js).group(1))
        self.assertEqual(sorted(keys), sorted(re.findall(r'data-set="(\w+)"', self.html)))

    def test_nothing_of_the_page_it_was_ported_from(self):
        # The page began as another project's page. Its names are kept here only as hashes: no word
        # or pair of words in the page may be one of them.
        gone = {"ec665cad12842bf2", "a32bda9cabf05c77", "37b04ff76b3ee5c4", "6fcbb0dd01ede4bf", "43594b0691055214", "95f80aca6ab89760", "56a69d8cd268117c", "99377c63fbe5425d", "053bc65874ad6098"}
        words = re.findall(r"[\w.]+", self.js + self.html)
        for found in set(words) | {f"{a} {b}" for a, b in zip(words, words[1:])}:
            self.assertNotIn(hashlib.sha256(found.encode()).hexdigest()[:16], gone, found)


class Commands(Page):
    def run_cli(self, *args):
        said = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"MOTHERSHIP_HOME": str(self.home)}), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = cli.main(list(args))
        return code, said.getvalue()

    def test_page_prints_the_link_and_where_the_alert_secret_is(self):
        code, said = self.run_cli("page")
        self.assertEqual(code, 0)
        self.assertIn(f"http://127.0.0.1:7373/login?token={door.token(self.home, door.PAGE_TOKEN)}", said)
        self.assertNotIn(door.token(self.home, door.ALERT_TOKEN), said)     # named by its file, never shown
        self.assertIn(f"$(cat {self.home / door.ALERT_TOKEN})", said)
        self.assertIn("ssh -L 7373:127.0.0.1:7373", said)
        before = door.token(self.home, door.PAGE_TOKEN)
        self.assertNotIn(before, self.run_cli("page", "--new")[1])

    def test_status_says_where_the_page_is(self):
        self.assertIn("http://127.0.0.1:7373", self.run_cli("status")[1])
        self.write_config(self.config + "\n[page]\nenabled = false\n")
        self.assertNotIn("7373", self.run_cli("status")[1])

    def test_the_config_of_the_page(self):
        good, problems = config.check({"page": {"port": 8080, "listen": "0.0.0.0", "hosts": ["Ship.Example"], "enabled": False}})
        self.assertEqual((problems, good["page"]), ([], {"enabled": False, "listen": "0.0.0.0", "port": 8080, "hosts": ["ship.example"]}))
        self.assertEqual(config.check({})[0]["page"], {"enabled": True, "listen": "127.0.0.1", "port": 7373, "hosts": []})
        for bad in ({"port": 80}, {"port": "7373"}, {"port": True}, {"listen": "everywhere"}, {"listen": 5}, {"hosts": "ship.example"},
                    {"hosts": ["https://ship.example"]}, {"enabled": "yes"}, {"prot": 1}, "on"):
            self.assertEqual(len(config.check({"page": bad})[1]), 1, bad)

    def test_doctor_on_the_page(self):
        (self.home / door.PAGE_TOKEN).write_text("x" * 43)
        os.chmod(self.home / door.PAGE_TOKEN, 0o644)
        found = doctor.check(self.home, self.fake)
        self.assertIn((doctor.BAD, f"chmod 600 {self.home / door.PAGE_TOKEN}"), [(s, fix) for s, _, fix in found])
        self.assertTrue(any(s == doctor.OK and "ship page is served at http://127.0.0.1:7373" in what for s, what, _ in found))
        self.fake.port_taken = False
        self.assertTrue(any(s == doctor.NOTE and "nothing answers" in what for s, what, _ in doctor.check(self.home, self.fake)))
        self.fake.t += 3600                                               # no watch running …
        self.assertTrue(any(s == doctor.OK and "port 7373 is free" in what for s, what, _ in doctor.check(self.home, self.fake)))
        self.fake.port_taken = True                                       # … and somebody else has the port
        self.assertTrue(any(s == doctor.BAD and "port 7373 is taken" in what for s, what, _ in doctor.check(self.home, self.fake)))
        self.write_config(self.config + '\n[page]\nlisten = "0.0.0.0"\n')
        self.assertTrue(any(s == doctor.NOTE and "no TLS" in what and "SSH tunnel" in fix for s, what, fix in doctor.check(self.home, self.fake)))


class CalledAs(unittest.TestCase):
    """The demo's hint names the command as it was started (1 Dec: «./mothership init» after install.sh)."""

    def test_the_command_as_started(self):
        from mothership.demo import called_as
        home = os.path.expanduser("~")
        bin_dir = os.path.join(home, ".local", "bin")
        self.assertEqual(called_as("./mothership", "/usr/bin"), "./mothership")
        self.assertEqual(called_as(os.path.join(bin_dir, "mothership"), f"/usr/bin:{bin_dir}"), "mothership")
        self.assertEqual(called_as(os.path.join(bin_dir, "mothership"), "/usr/bin"), "~/.local/bin/mothership")
        self.assertEqual(called_as("mothership", "/usr/bin"), "mothership")
        self.assertEqual(called_as("src/../mothership", "/usr/bin"), "./src/../mothership")


class Demo(unittest.TestCase):
    def test_the_story_runs_on_a_ledger_of_its_own_and_the_real_page_reads_it(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg = demo.fleet()
            world = demo.Machine(cfg)
            story = demo.Story(Path(tmp), world)
            story.begin()
            for _, step in story.steps():
                step()
                story.db.commit()
                json.dumps(view.state(Path(tmp), cfg, world, demo=True))
            s = view.state(Path(tmp), cfg, world, demo=True)
            story.db.close()
        self.assertEqual([x["id"] for x in s["ships"]], ["shop", "blog", "feeds", "wiki", "photos", "mail"])
        self.assertTrue(s["crew_installed"])
        self.assertEqual(len(s["crew"]["lookout"]["last"]), 3)
        self.assertIn("shop-order", story.ids)
        self.assertEqual({i["how"] for i in s["closed"]}, {"itself", "owner", "ignored"})        # two closed by themselves on the way
        self.assertEqual(sorted(w["why"] for w in s["waiting"]), ["look", "pr"])
        pr = [w for w in s["waiting"] if w["why"] == "pr"][0]["pr"]
        self.assertEqual((pr["owner"], pr["repo"], pr["verdict"]), ("example", "shop", "approve"))
        self.assertEqual((len(s["crew"]["engineer"]["last"]), len(s["crew"]["gunner"]["last"])), (1, 1))

    def test_the_same_every_time(self):
        import tempfile
        told = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                story = demo.Story(Path(tmp), demo.Machine(demo.fleet()))
                story.begin()
                for _, step in story.steps():
                    step()
                told.append([(r["kind"], r["ship"], r["text"]) for r in story.db.execute("select * from events order by id")])
                story.db.close()
        self.assertEqual(told[0], told[1])
        self.assertGreater(len(told[0]), 15)

    def test_a_port_that_is_taken_is_said(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen(1)
            said = []
            self.assertEqual(demo.run(taken.getsockname()[1], 1.0, said.append), 1)
        self.assertIn("is taken", said[0])
        self.assertEqual(demo.run(80, 1.0, said.append), 1)


class Fixes(Buttons):
    """The Fix button and the pull requests on the bridge."""

    def full(self):
        self.write_config(self.config.replace('mode = "watch"', 'mode = "full"').replace('name = "shop"\n', 'name = "shop"\nrepo = "/srv/shop"\n'))
        (self.home / "secrets.env").write_text("GITHUB_TOKEN=github_pat_" + "x" * 70 + "\n")
        self.trouble()
        with self.write() as db:
            db.execute("update incidents set state = 'reported', fixable = 'yes', class = 'bug-ours' where id = 1")

    def test_the_fix_button_is_offered_only_where_a_fix_can_be_asked_for_and_asks_for_it(self):
        self.full()
        offered = {i["id"]: i["can_fix"] for i in self.view()["incidents"]}
        self.assertEqual((offered[1], offered[2]), (True, False))
        self.assertEqual(self.act(f"action=fix&incident=2&token={self.TOKEN}")[0], 409)        # the Lookout has not looked
        self.assertEqual(self.act(f"action=fix&incident=999&token={self.TOKEN}")[0], 404)
        with self.write() as db:
            db.execute("update incidents set state = 'reported', fixable = 'no' where id = 2")
        code, said = self.act(f"action=fix&incident=2&token={self.TOKEN}")
        self.assertEqual(code, 409)
        self.assertIn("names no repo", said["error"])
        self.assertEqual(self.act(f"action=fix&incident=1&token={self.TOKEN}")[0], 200)
        self.assertEqual(self.rows("select state, asked_by from fixes")[0], {"state": "asked", "asked_by": "owner"})
        self.assertFalse([i for i in self.view()["incidents"] if i["id"] == 1][0]["can_fix"])
        self.assertEqual(self.act("action=fix&incident=1&token=wrong")[0], 403)

    def test_a_waiting_pull_request_is_on_the_bridge_with_a_link_only_in_a_known_shape(self):
        self.full()
        with self.write() as db:
            for inc, repo in ((1, "acme/shop"), (2, "evil/../x")):
                db.execute("update incidents set state = 'reported' where id = ?", (inc,))
                db.execute("insert into fixes (incident_id, ship, state, created, updated, repo, pr, verdict) "
                           "values (?, 'shop', 'waiting', ?, ?, ?, 7, 'approve')", (inc, NOW, NOW, repo))
        waiting = {w["id"]: w for w in self.view()["waiting"]}
        self.assertEqual((waiting[1]["why"], waiting[1]["pr"]), ("pr", {"owner": "acme", "repo": "shop", "number": 7, "verdict": "approve"}))
        self.assertIsNone([i for i in self.view()["incidents"] if i["id"] == 2][0]["pr"])


if __name__ == "__main__":
    unittest.main()
