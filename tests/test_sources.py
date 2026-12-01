"""journald and plain files as sources: cursors, rotation, truncation, caps, and what a hostile log folder may not do."""

import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mothership import outside, sources
from tests.world import NOW, Base, append, journal

CONFIG = """
timezone = "UTC"

[[ship]]
name = "api"
weight = "high"
logs = { journald = ["api.service"] }

[[ship]]
name = "site"
weight = "medium"
logs = { files = ["ROOT/logs/site*.log", "ROOT/logs/worker.log"] }
web = { nginx = "ROOT/logs/access.log" }
"""
ERROR = "2026-11-20 10:00:00 ERROR site.orders | could not save order {}\n"


class Files(Base):
    config = CONFIG

    def prepare(self):
        self.logs = self.root / "logs"
        self.logs.mkdir()
        self.site = str(self.logs / "site.log")
        append(self.site, ERROR.format(1) * 3, NOW - 600)

    def later(self, path, text):
        """New lines, written ten seconds before the next pass."""
        append(path, text, self.fake.t + 50)

    def count(self):
        return sum(i["count"] for i in self.incidents("site"))

    def test_history_is_not_replayed_and_new_lines_are_read_once(self):
        self.assertEqual(self.incidents(), [])
        self.later(self.site, ERROR.format(2) + ERROR.format(3))
        self.run_once(60)
        [inc] = self.incidents("site")
        self.assertEqual((inc["count"], inc["level"], inc["kind"]), (2, 2, "log"))
        self.assertEqual(self.samples()[0]["source"], self.site)
        self.run_once(60)
        self.assertEqual(self.count(), 2)

    def test_a_line_without_its_end_waits(self):
        self.later(self.site, "2026-11-20 10:00:00 ERROR site.orders | half a li")
        self.run_once(60)
        self.assertEqual(self.incidents(), [])
        self.later(self.site, "ne\n")
        self.run_once(60)
        self.assertEqual(self.incidents("site")[0]["title"], "site.orders | half a line")

    def test_a_traceback_in_a_file_is_one_incident(self):
        self.later(self.site, 'Traceback (most recent call last):\n  File "/app/x.py", line 3, in run\n    go()\nKeyError: 17\n')
        self.run_once(60)
        [inc] = self.incidents("site")
        self.assertIn("KeyError", inc["title"])

    def test_a_file_written_this_second_keeps_its_last_record_for_the_next_pass(self):
        append(self.site, ERROR.format(4), self.fake.t + 59.5)
        self.run_once(60)
        self.assertEqual(self.incidents(), [])
        os.utime(self.site, (self.fake.t - 30, self.fake.t - 30))
        self.run_once(60)
        self.assertEqual(self.count(), 1)

    def test_rotation_by_rename_keeps_the_place_in_the_old_file_and_reads_the_new_one_from_its_start(self):
        self.later(self.site, ERROR.format(5))
        self.run_once(60)
        self.later(self.site, ERROR.format(6))                      # written just before the rotation
        os.rename(self.site, str(self.logs / "site-old.log"))       # the pattern still matches it
        self.later(self.site, ERROR.format(7) + ERROR.format(8))
        self.run_once(60)
        self.assertEqual(self.count(), 4)                           # 5, then 6 from the old file, 7 and 8 from the new
        self.run_once(60)
        self.assertEqual(self.count(), 4)

    def test_a_rotated_file_the_pattern_no_longer_matches_is_left_and_the_new_one_read(self):
        worker = str(self.logs / "worker.log")
        self.later(worker, ERROR.format(1))                         # appears after the first pass: read from its start
        self.run_once(60)
        self.assertEqual(self.count(), 1)
        os.rename(worker, worker + ".1")
        self.later(worker, ERROR.format(2))
        self.run_once(60)
        self.assertEqual(self.count(), 2)

    def test_truncation_starts_from_the_top(self):
        self.later(self.site, ERROR.format(5))
        self.run_once(60)
        with open(self.site, "w") as f:                             # copytruncate: the same file, emptied
            f.write(ERROR.format(6))
        os.utime(self.site, (self.fake.t + 50, self.fake.t + 50))
        self.run_once(60)
        self.assertEqual(self.count(), 2)

    def test_only_so_many_bytes_a_pass_and_nothing_is_lost(self):
        self.later(self.site, "".join(ERROR.format(n) for n in range(30)))
        with mock.patch.object(sources, "FILE_BYTES", 400):
            self.run_once(60)
            first = self.count()
            self.assertLess(first, 10)
            for _ in range(12):
                self.run_once(60)
        self.assertEqual(self.count(), 30)

    def test_a_huge_backlog_is_skipped_and_said(self):
        self.later(self.site, "".join(ERROR.format(n) for n in range(30)))
        with mock.patch.object(sources, "FILE_BACKLOG", 500):
            self.run_once(60)
        self.assertEqual(self.incidents(), [])
        [event] = self.events("skipped")
        self.assertIn("site.log", event["text"])
        self.later(self.site, ERROR.format(99))
        self.run_once(60)
        self.assertEqual(self.count(), 1)

    def test_one_absurd_line_is_stepped_over(self):
        self.later(self.site, "x" * 5000 + "\n" + ERROR.format(1))
        with mock.patch.object(sources, "FILE_BYTES", 1000):
            for _ in range(8):
                self.run_once(60)
        self.assertEqual(self.count(), 1)

    def test_packed_files_are_not_read(self):
        self.later(str(self.logs / "site-2026.log.gz"), ERROR.format(1))
        self.later(str(self.logs / "site-old.log.gz"), ERROR.format(1))
        self.run_once(60)
        self.assertEqual(self.incidents(), [])

    def test_a_file_name_made_to_repaint_the_terminal_is_not_read(self):
        self.later(str(self.logs / "site-\x1b[2J.log"), ERROR.format(1))
        self.run_once(60)
        self.assertEqual(self.incidents(), [])

    def test_a_link_planted_under_a_pattern_is_not_followed(self):
        secret = self.root / "elsewhere.txt"
        append(str(secret), "ERROR the admin password is hunter2\n", self.fake.t + 50)
        os.symlink(secret, self.logs / "site-planted.log")
        self.run_once(60)
        self.assertEqual(self.incidents(), [])
        self.assertIsNone(outside.Outside().file_id(str(self.logs / "site-planted.log"), nofollow=True))
        with self.assertRaises(OSError):
            outside.Outside().read_bytes(str(self.logs / "site-planted.log"), 0, 10, nofollow=True)

    def test_a_path_written_out_in_the_config_may_be_a_link(self):
        real = self.root / "current.log"
        os.symlink(real, self.logs / "worker.log")
        append(str(real), ERROR.format(1), self.fake.t + 50)
        self.run_once(60)
        self.assertEqual(self.count(), 1)

    def test_a_pipe_where_the_log_was_does_not_hang_the_watch(self):
        os.mkfifo(self.logs / "worker.log")
        self.run_once(60)
        self.assertIsNone(outside.Outside().file_id(str(self.logs / "worker.log")))
        self.assertEqual(outside.Outside().read_bytes(str(self.logs / "worker.log"), 0, 10), b"")

    def test_a_folder_that_cannot_be_read_stops_nothing(self):
        self.write_config(CONFIG.replace('"ROOT/logs/worker.log"', '"/nonexistent/dir/*.log", "/nonexistent/x.log"'))
        self.later(self.site, ERROR.format(1))
        self.run_once(60)
        self.assertEqual(self.count(), 1)

    def test_5xx_in_an_nginx_log(self):
        access = str(self.logs / "access.log")
        stamp = time.strftime("%d/%b/%Y:%H:%M", time.gmtime(NOW + 30))
        line = '203.0.113.9 - - [' + stamp + ':{:02d} +0000] "GET /api/orders?id={} HTTP/1.1" {} 512 "-" "curl/8"\n'
        append(access, line.format(0, 1, 500), NOW - 600)
        self.run_once(0)                                            # the log appears: start at its end
        append(access, "".join(line.format(n, n, 502) for n in range(11)) + line.format(30, 1, 200) + "garbage \" 5\n", self.fake.t + 50)
        self.run_once(60)
        [inc] = self.incidents("site")
        self.assertEqual((inc["kind"], inc["count"], inc["level"]), ("web", 11, 2))
        self.assertEqual(self.samples()[0]["line"], "502 GET /api/orders")      # never the query string

    def test_the_time_of_a_combined_line(self):
        at, what = sources._combined_hit(b'1.2.3.4 - bob [20/Nov/2026:11:00:05 +0100] "POST /x HTTP/2.0" 503 0 "-" "-"', 0.0)
        self.assertEqual((at, what), (1795168805.0, "503 POST /x"))


class Journald(Base):
    config = CONFIG

    def prepare(self):
        self.fake.units["api.service"] = {"active": "active", "restarts": 0, "load": "loaded"}
        journal(self.fake, "api.service", NOW - 600, "ERROR old trouble")

    def test_history_is_not_replayed_and_nothing_is_read_twice(self):
        self.assertEqual(self.incidents(), [])
        journal(self.fake, "api.service", NOW + 10, "2026-11-20 10:00:00 ERROR api | could not reach the database")
        journal(self.fake, "api.service", NOW + 11, "2026-11-20 10:00:01 INFO api | request served")
        self.run_once(60)
        [inc] = self.incidents("api")
        self.assertEqual((inc["count"], inc["level"]), (1, 2))
        self.assertEqual(self.cursor("logs:journald:api.service"), "c:s=abc;i=3")
        self.run_once(60)
        self.assertEqual(self.incidents("api")[0]["count"], 1)
        self.assertEqual(self.fake.calls[-1], ("journal", "api.service", "c:s=abc;i=3"))

    def test_the_journals_own_priority_counts_when_the_line_names_no_level(self):
        journal(self.fake, "api.service", NOW + 10, "the disk is almost full", priority=3)
        journal(self.fake, "api.service", NOW + 11, "something looks odd", priority=4)
        journal(self.fake, "api.service", NOW + 12, "INFO all is well", priority=3)      # the line itself says otherwise
        journal(self.fake, "api.service", NOW + 13, "just a line", priority=6)
        self.run_once(60)
        self.assertEqual(sorted((i["title"], i["level"]) for i in self.incidents()),
                         [("something looks odd", 4), ("the disk is almost full", 2)])

    def test_an_entry_of_many_lines_is_one_record(self):
        journal(self.fake, "api.service", NOW + 10, 'Traceback (most recent call last):\n  File "/app/x.py", line 3, in run\nKeyError: 17')
        journal(self.fake, "api.service", NOW + 11, "ERROR one\nERROR two")
        self.run_once(60)
        titles = sorted(i["title"] for i in self.incidents())
        self.assertEqual(len(titles), 2)
        self.assertIn("KeyError: 17", titles[0])
        self.assertEqual(titles[1], "one ERROR two")

    def test_bytes_that_are_not_text_and_broken_entries(self):
        self.fake.entries["api.service"].append({"__CURSOR": "s=abc;i=2", "__REALTIME_TIMESTAMP": str(int((NOW + 10) * 1e6)),
                                                 "PRIORITY": "3", "MESSAGE": list(b"ERROR caf\xe9 is closed")})
        self.fake.entries["api.service"].append({"__REALTIME_TIMESTAMP": str(int((NOW + 11) * 1e6)), "MESSAGE": "ERROR no cursor"})
        self.run_once(60)
        [inc] = self.incidents("api")
        self.assertIn("is closed", inc["title"])
        self.assertIsNone(sources.journal_entry("not json"))
        self.assertIsNone(sources.journal_entry(json.dumps({"__CURSOR": "x" * 600, "__REALTIME_TIMESTAMP": "1"})))

    def test_a_failed_unit_is_down_and_one_stopped_on_purpose_is_not(self):
        self.fake.units["api.service"]["active"] = "inactive"
        self.run_once(60)
        self.run_once(60)
        self.assertEqual(self.incidents(), [])
        self.fake.units["api.service"]["active"] = "failed"
        self.run_once(60)
        self.assertEqual(self.incidents(), [])                     # confirmed on the next pass
        self.run_once(60)
        [inc] = self.incidents("api")
        self.assertEqual((inc["kind"], inc["level"], inc["title"]), ("unit", 1, "Unit api.service is down (failed)"))
        self.assertIn("unit api.service is down", self.fake.sent[0][0])
        self.fake.units["api.service"]["active"] = "active"
        self.run_once(60)
        self.assertEqual(self.incidents("api")[0]["state"], "quiet")

    def test_a_unit_systemd_restarted_is_an_incident(self):
        self.run_once(60)
        self.fake.units["api.service"]["restarts"] = 2
        self.run_once(60)
        self.assertEqual(self.incidents("api")[0]["title"], "Unit api.service has restarted")

    def test_no_systemd_is_no_incident(self):
        del self.fake.units["api.service"]
        self.run_once(60)
        self.run_once(60)
        self.assertEqual(self.incidents(), [])


class RealCommands(unittest.TestCase):
    """The real Outside against stand-ins for journalctl and systemctl on the PATH."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.dict(os.environ, {"PATH": f"{self.dir.name}:{os.environ.get('PATH', '')}"})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def program(self, name, script):
        path = Path(self.dir.name) / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def test_journalctl_is_asked_for_what_is_after_the_cursor(self):
        self.program("journalctl", f'echo "$@" > {self.dir.name}/args\necho \'{{"__CURSOR":"c2","__REALTIME_TIMESTAMP":"5","MESSAGE":"hi"}}\'\necho noise >&2\n')
        out = outside.Outside()
        self.assertEqual([sources.journal_entry(l)[1] for l in out.journal("shop.service", "c:s=abc;i=1")], ["c2"])
        self.assertIn("--unit shop.service", (Path(self.dir.name) / "args").read_text())
        self.assertIn("--after-cursor=s=abc;i=1", (Path(self.dir.name) / "args").read_text())
        list(out.journal("shop.service", "t:1795200000"))
        self.assertIn("--since=@1795200000", (Path(self.dir.name) / "args").read_text())

    def test_systemctl_show(self):
        self.program("systemctl", "echo ActiveState=failed; echo NRestarts=4; echo LoadState=loaded\n")
        self.assertEqual(outside.Outside().unit_state("shop.service"), {"active": "failed", "restarts": 4, "load": "loaded"})

    def test_a_journal_this_user_may_not_read(self):
        self.program("journalctl", "echo 'Hint: You are currently not seeing messages from other users and the system.' >&2\n")
        self.assertEqual(outside.Outside().journal_problem("shop.service"), "permission")


if __name__ == "__main__":
    unittest.main()
