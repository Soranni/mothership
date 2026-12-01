"""The watch's limits: long lines, floods, lag, commands that hang, alarms only after the commit."""

import os
import sqlite3
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mothership import gather, ledger, outside, parse, sources, watch
from tests.world import NOW, Base, blog, say, state


class LongLines(Base):
    def test_a_huge_line_is_handled_quickly(self):
        ship = next(s for s in self.cfg()["ships"] if s["name"] == "blog")
        ship["noise"] = [("zzz",)]
        record = parse.Record(int(NOW * 1e9), ["ERROR /" + "a" * 15_990])
        start = time.perf_counter()
        gathered = {}
        gather.logs(ship, "blog", "blog", [record] * 5, False, [], gathered)
        self.assertLess(time.perf_counter() - start, 0.1)
        [g] = gathered.values()
        self.assertEqual(g.count, 5)
        self.assertLessEqual(len(g.samples[0][2]), ledger.SAMPLE_TEXT)

    def test_every_shape_is_cheap_on_a_hostile_line(self):
        for line in ("a " * 8000, "[" * 16_000, "level=" * 2600, "x.y." * 4000 + "Error: ", '{"level":' * 1700,
                     "ERROR " + "\x1b[" * 8000, " ".join(["WARN"] * 3000)):
            start = time.perf_counter()
            parse.classify(None, parse.records([(1, "p", line, None)])[0][0])
            self.assertLess(time.perf_counter() - start, 0.1, line[:20])


    def test_json_nested_to_trip_the_parser_is_only_a_line(self):
        deep = '{"level":' * 20_000
        self.assertEqual(parse.classify(None, parse.Record(1, [deep]))[0], None)
        self.assertIsNone(sources.journal_entry('{"__CURSOR":' + '[' * 100_000))
        self.assertIsNone(sources._caddy_hit(b'{"status": 500, "request":' + b'{"a":' * 100_000, {"x.example": "x"}, 0.0))
        say(self.fake, "blog", NOW + 10, deep[:16_000])
        say(self.fake, "blog", NOW + 11, blog("ERROR", "the line after it is still read"))
        self.run_once(60)
        self.assertEqual(len(self.incidents("blog")), 1)


class AlarmAfterCommit(Base):
    def test_the_wake_is_committed_before_a_notifier_is_called(self):
        seen = []
        path = self.home / "ledger.db"

        def send(message, level):
            other = sqlite3.connect(path)
            seen.append(other.execute("select count(*) from wakes where action = 'alarm'").fetchone()[0])
            other.close()
            return [("fake", True, "")]

        self.fake.send = send
        say(self.fake, "blog", NOW + 10, blog("ERROR", "Payment failed"))
        self.run_once(60)
        self.assertEqual(seen, [1])

    def test_a_failed_commit_sends_nothing(self):
        say(self.fake, "blog", NOW + 10, blog("ERROR", "Payment failed"))
        real = watch.watch_ship

        def broken(db, *a, **kw):
            real(db, *a, **kw)
            raise sqlite3.OperationalError("disk I/O error")

        with mock.patch.object(watch, "watch_ship", broken):
            self.run_once(60)
        self.assertEqual(self.fake.sent, [])


class Flood(Base):
    def test_new_incidents_per_pass_are_capped_and_the_rest_folded(self):
        for i, name in enumerate("abcdefghijkl"):
            say(self.fake, "blog", NOW + 10 + i, blog("ERROR", f"login failed for {name}{name}{name}"))
        self.run_once(60)
        found = self.incidents("blog")
        self.assertEqual(len(found), watch.NEW_PER_PASS + 1)
        many = [i for i in found if i["title"].startswith("Many new")]
        self.assertEqual(len(many), 1)
        self.assertEqual(many[0]["count"], 12 - watch.NEW_PER_PASS)
        self.assertEqual(many[0]["level"], 1)              # still critical: the owner hears of it once

    def test_at_most_three_alarms_an_hour_then_one_summary(self):
        for i, name in enumerate("abcdef"):
            say(self.fake, "blog", NOW + 10 + i, blog("ERROR", f"login failed for {name}{name}"))
        self.run_once(60)
        alarms = [m for m, _ in self.fake.sent if m.startswith("ALARM S1")]
        summaries = [m for m, _ in self.fake.sent if "held back" in m]
        self.assertEqual(len(alarms), watch.ALARMS_PER_HOUR)
        self.assertEqual(len(summaries), 1)
        self.assertIn("3 more S1 alarms held back", summaries[0])
        for i, name in enumerate("ghijk"):
            say(self.fake, "blog", NOW + 70 + i, blog("ERROR", f"login failed for {name}{name}"))
        self.run_once(60)
        self.assertEqual(len(self.fake.sent), 4)           # all held, and no second summary within the hour
        self.fake.t += 3600
        for i, name in enumerate("lm"):
            say(self.fake, "blog", self.fake.t - 10 + i, blog("ERROR", f"login failed for {name}{name}"))
        self.run_once(0)
        self.assertEqual(len([m for m, _ in self.fake.sent if m.startswith("ALARM S1")]), 5)

    def test_old_rows_are_pruned(self):
        old = NOW - 40 * 86400
        with self.write() as db:
            db.execute("insert into incidents (ship, fingerprint, kind, title, level, first_seen, last_seen, updated) "
                       "values ('blog', 'f', 'log', 't', 3, ?, ?, ?)", (old, old, old))
            db.execute("insert into hourly (incident_id, hour, n) values (1, ?, 1)", (int(old // 3600),))
            db.execute("insert into hourly (incident_id, hour, n) values (1, ?, 1)", (int(NOW // 3600),))
            db.execute("insert into wakes (incident_id, at, level, action) values (1, ?, 3, 'batch')", (old,))
            ledger.event(db, "incident", "old", ship="blog", at=old)
            ledger.event(db, "incident", "new", ship="blog", at=NOW)
        self.run_once(60)
        self.assertEqual([r["text"] for r in self.events("incident")], ["new"])
        # the forty-day-old S3 incident closed itself in the same pass, and said so
        self.assertEqual(self.incidents()[0]["state"], "quiet")
        self.assertEqual(self.wakes(), [])
        self.assertEqual(len(self.rows("select * from hourly")), 1)


class Lag(Base):
    def test_far_behind_after_a_full_read_jumps_to_now_and_says_so(self):
        for i in range(10):
            say(self.fake, "blog", NOW + 10 + i, blog("ERROR", "Fault"))
        with mock.patch.object(sources, "LINES", 3):
            self.run_once(1200)
        self.assertEqual(self.cursor("logs:docker:blog"), f"{sources.docker_stamp(self.fake.t - sources.LAG_KEEP)} 0")
        self.assertEqual([e["ship"] for e in self.events("skipped")], ["blog"])

    def test_a_little_behind_keeps_reading(self):
        for i in range(10):
            say(self.fake, "blog", NOW + 10 + i, blog("ERROR", "Fault"))
        with mock.patch.object(sources, "LINES", 3):
            self.run_once(60)
            self.run_once(60)
        self.assertEqual(self.incidents("blog")[0]["count"], 4)


class CriticalWords(Base):
    def test_whole_words_in_the_message_only(self):
        say(self.fake, "shop-api", NOW + 10, "fail: Microsoft.AspNetCore.Authentication.Cookies[7]")
        say(self.fake, "shop-api", NOW + 10, "      Unauthorized: the author has no logins")
        say(self.fake, "blog", NOW + 10, '{"level": "ERROR", "logger": "login", "message": "Report failed"}')
        self.run_once(60)
        self.assertEqual({i["level"] for i in self.incidents()}, {2})
        self.assertEqual(self.fake.sent, [])

    def test_a_whole_word_counts(self):
        say(self.fake, "blog", NOW + 10, blog("ERROR", "Login failed: the code is not valid"))
        self.run_once(60)
        self.assertEqual(self.incidents("blog")[0]["level"], 1)


class Timeouts(Base):
    def test_a_timeout_fails_that_ship_only_and_keeps_its_cursor(self):
        before = self.cursor("logs:docker:blog")
        real = self.fake.logs

        def logs(container, since):
            if container == "blog":
                raise outside.Timeout("slow")
            return real(container, since)

        self.fake.logs = logs
        say(self.fake, "blog", NOW + 10, blog("ERROR", "Fault"))
        say(self.fake, "feeds", NOW + 10, "2026-11-20 23:40:53 ERROR   feeds.engine | poll crashed")
        self.run_once(60)
        self.assertEqual(self.cursor("logs:docker:blog"), before)
        self.assertEqual(self.incidents("blog"), [])
        self.assertEqual(len(self.incidents("feeds")), 1)

    def test_the_real_docker_call_is_killed_after_the_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            docker = Path(d) / "docker"
            docker.write_text("#!/bin/sh\necho '2026-11-20T10:00:00.000000000Z first'\nexec sleep 30\n")
            docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"PATH": f"{d}:{os.environ.get('PATH', '')}"}), \
                    mock.patch.object(outside, "TIMEOUT", 0.5):
                start = time.perf_counter()
                got = []
                with self.assertRaises(outside.Timeout):
                    for line in outside.Outside().logs("blog", "2026-11-20T09:00:00Z"):
                        got.append(line)
                self.assertLess(time.perf_counter() - start, 5)
        self.assertEqual(got, ["2026-11-20T10:00:00.000000000Z first"])

    def test_a_program_that_is_not_installed_is_an_answer_not_a_crash(self):
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            out = outside.Outside()
            self.assertEqual(out.run(["docker", "version"])[0], 127)
            self.assertEqual(out.docker_problem(), "missing")
            self.assertIsNone(out.docker_running())
            self.assertIsNone(out.unit_state("shop.service"))
            with self.assertRaises(OSError):
                list(out.logs("blog", "2026-11-20T09:00:00Z"))


if __name__ == "__main__":
    unittest.main()


class Review(Base):
    """The outside review of 26 Nov: what attacker-written log lines must not be able to do."""

    def test_log_alarms_never_hold_back_a_container_going_down(self):
        for i, name in enumerate("abcd"):                          # four critical log lines: the hour's alarms used
            say(self.fake, "blog", NOW + 10 + i, blog("ERROR", f"login failed for {name}{name}"))
        self.run_once(60)
        self.fake.states["shop-db"] = state("shop-db", "exited", exit_code=137)
        self.run_once(60)
        self.run_once(60)
        down = [m for m, _ in self.fake.sent if "container shop-db is down" in m]
        self.assertEqual(len(down), 1)                             # sent, past the cap

    def test_a_forged_log_line_is_not_the_watchs_own_incident(self):
        self.fake.states["shop-db"] = state("shop-db", "exited", exit_code=137)
        self.run_once(60)
        self.run_once(60)
        say(self.fake, "shop-api", self.fake.t + 5, "2026-11-26 10:00:00 ERROR container shop-db down")
        self.run_once(60)
        kinds = sorted(i["kind"] for i in self.incidents("shop"))
        self.assertEqual(kinds, ["container", "log"])              # two incidents, never one

    def test_one_line_with_a_noise_word_does_not_bury_an_incident(self):
        with self.write() as db:
            db.execute("insert into noise (ship, kind, pattern, reason, added) values ('blog', 'contains', 'healthcheck', 'known', 0)")
        say(self.fake, "blog", NOW + 10, blog("ERROR", "payment failed for order 'healthcheck'"))
        say(self.fake, "blog", NOW + 11, blog("ERROR", "payment failed for order 'x'"))
        self.run_once(60)
        [inc] = self.incidents("blog")
        self.assertNotEqual(inc["state"], "noise")                 # not every line was noise
        self.assertEqual(inc["level"], 1)

    def test_the_newest_files_of_a_pattern_are_read(self):
        folder = self.root / "many"
        folder.mkdir()
        for n in range(25):
            (folder / f"{n:02d}.log").write_text("")
            os.utime(folder / f"{n:02d}.log", (NOW - 10000 + n, NOW - 10000 + n))
        (folder / "zz-today.log").write_text("")                    # sorts last by name, newest by time
        os.utime(folder / "zz-today.log", (NOW, NOW))
        picked = sources.newest(self.fake, str(folder / "*.log"))
        self.assertEqual(len(picked), sources.FILES_PER_PATTERN)
        self.assertEqual(Path(picked[0]).name, "zz-today.log")
        self.assertTrue(any("only the 20 newest" in w for w in self.fake.trouble))

    def test_a_slow_source_fails_alone_and_the_health_check_runs(self):
        real = sources.docker_lines

        def slow(db, out, name, now):
            if name == "blog":
                raise outside.Timeout("docker logs took over 20 s")
            return real(db, out, name, now)
        self.fake.states["blog"] = state("blog", "exited", exit_code=137)
        with mock.patch.object(sources, "docker_lines", slow):
            for _ in range(3):
                self.run_once(60)
        self.assertEqual([i["kind"] for i in self.incidents("blog")], ["container"])     # still seen to be down
        self.assertTrue(any("cannot read blog in time" in m for m, _ in self.fake.sent))
