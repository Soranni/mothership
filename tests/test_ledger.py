"""The ledger's schema steps: a ledger made by watch mode is brought up to date, once, all or none."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from mothership import ledger
from tests.world import NOW, Base, say


def columns(db, table):
    return [r[1] for r in db.execute(f"pragma table_info({table})")]


class Migrations(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "ledger.db"

    def tearDown(self):
        self.dir.cleanup()

    def watch_mode_ledger(self):
        """A ledger as the first version made it, with an incident and an event in it."""
        db = sqlite3.connect(self.path)
        db.executescript(ledger.SCHEMA)
        db.execute("insert into incidents (ship, fingerprint, kind, title, level, first_seen, last_seen, count, updated) "
                   "values ('shop', 'abc', 'log', 'Could not save order', 2, 1, 2, 3, 4)")
        db.execute("insert into events (at, kind, ship, incident_id, text) values (1, 'incident', 'shop', 1, 'New incident #1')")
        db.commit()
        db.close()

    def test_a_watch_mode_ledger_gets_the_crews_tables_and_keeps_what_it_held(self):
        self.watch_mode_ledger()
        db = ledger.connect(self.path)
        self.assertEqual(ledger.version(db), len(ledger.MIGRATIONS))
        row = db.execute("select * from incidents").fetchone()
        self.assertEqual((row["title"], row["level"], row["state"]), ("Could not save order", 2, "open"))
        self.assertEqual((row["level_by"], row["holder"], row["class"], row["confidence"], row["cause"], row["fixable"], row["needs"]),
                         ("rule", "", "", "", "", "", ""))
        self.assertEqual(db.execute("select text, run_id from events").fetchone()[:], ("New incident #1", None))
        db.close()

    def test_the_contract_with_the_ship_page(self):
        """The names docs/DESIGN.md promises the page. A change here is a change to that page."""
        db = ledger.connect(self.path)
        for column in ("id", "role", "incident_id", "ship", "state", "created", "started", "ended", "turns", "cost_usd", "model"):
            self.assertIn(column, columns(db, "runs"))
        for column in ("class", "confidence", "cause", "fixable", "needs", "holder"):
            self.assertIn(column, columns(db, "incidents"))
        self.assertEqual(ledger.RUN_STATES, ("queued", "running", "done", "failed", "refused"))
        for kind in ("run-start", "run-end", "tool", "verdict", "needs-owner"):
            self.assertIn(kind, ledger.EVENTS)
        for state in ("investigating", "reported"):
            self.assertIn(state, ledger.STATES)
        self.assertEqual(columns(db, "meta"), ["key", "value"])
        db.close()

    def test_a_new_ledger_and_a_migrated_one_are_the_same(self):
        self.watch_mode_ledger()
        old = ledger.connect(self.path)
        new = ledger.connect(Path(self.dir.name) / "new.db")
        for table in ("incidents", "runs", "events", "wakes", "samples", "hourly", "noise", "cursors", "meta"):
            self.assertEqual(columns(old, table), columns(new, table), table)
        old.close()
        new.close()

    def test_opening_again_changes_nothing(self):
        ledger.connect(self.path).close()
        db = ledger.connect(self.path)
        self.assertEqual(ledger.version(db), len(ledger.MIGRATIONS))
        self.assertEqual(columns(db, "incidents").count("holder"), 1)
        db.close()

    def test_a_step_that_fails_leaves_the_ledger_as_it_was(self):
        self.watch_mode_ledger()
        real = ledger.MIGRATIONS
        self.addCleanup(setattr, ledger, "MIGRATIONS", real)
        ledger.MIGRATIONS = (real[0] + ("alter table nowhere add column x text",),)
        with self.assertRaises(sqlite3.OperationalError):
            ledger.connect(self.path)
        db = sqlite3.connect(self.path)
        self.assertNotIn("holder", columns(db, "incidents"))        # the whole step went back, not half of it
        self.assertEqual(db.execute("select count(*) from sqlite_master where name = 'runs'").fetchone()[0], 0)
        db.close()
        ledger.MIGRATIONS = real
        db = ledger.connect(self.path)                              # … and the next start does it properly
        self.assertIn("holder", columns(db, "incidents"))
        db.close()

    def test_steps_are_applied_in_order_from_where_the_ledger_is(self):
        ledger.connect(self.path).close()
        real = ledger.MIGRATIONS
        self.addCleanup(setattr, ledger, "MIGRATIONS", real)
        ledger.MIGRATIONS = real + (("create table second (x text)",), ("alter table second add column y text",))
        db = ledger.connect(self.path)
        self.assertEqual(columns(db, "second"), ["x", "y"])
        self.assertEqual(ledger.version(db), len(real) + 2)
        db.close()

    def test_a_ledger_from_a_newer_version_is_left_alone(self):
        db = ledger.connect(self.path)
        ledger.set_meta(db, "schema_version", "99")
        db.commit()
        db.close()
        db = ledger.connect(self.path)
        self.assertEqual(ledger.version(db), 99)
        db.close()

    def test_states_events_and_spending(self):
        db = ledger.connect(self.path)
        with self.assertRaises(ValueError):
            ledger.event(db, "made-up")
        with self.assertRaises(ValueError):
            ledger.set_state(db, 1, "made-up", 0)
        db.execute("insert into runs (role, state, created, started, cost_usd) values ('lookout', 'done', 10, 20, 0.25)")
        db.execute("insert into runs (role, state, created, cost_usd) values ('lookout', 'failed', 30, 0.4)")
        self.assertAlmostEqual(ledger.spent(db, 15), 0.65)
        self.assertAlmostEqual(ledger.spent(db, 25), 0.4)
        db.close()


class TheWatchAfterTheLookout(Base):
    """An incident the Lookout has reported on is still the watch's to count, show and level."""

    def error(self, step=60):
        say(self.fake, "shop-api", self.fake.t, "2026-11-20 18:00:00 ERROR orders | Could not save order 4411 for user 17")
        self.run_once(step)

    def test_a_reported_incident_is_counted_and_keeps_the_lookouts_level(self):
        self.error()
        with self.write() as db:
            db.execute("update incidents set level = 3, level_by = 'lookout', state = 'reported'")
        self.error()
        row = self.incidents("shop")[0]
        self.assertEqual((row["level"], row["state"], row["count"], row["level_by"]), (3, "reported", 2, "lookout"))

    def test_what_the_table_calls_s1_is_s1_whatever_the_lookout_said(self):
        say(self.fake, "shop-api", self.fake.t, "2026-11-20 18:00:00 ERROR payment | charge failed for order 9")
        self.run_once(60)
        with self.write() as db:
            db.execute("update incidents set level = 4, level_by = 'lookout', state = 'reported'")
        say(self.fake, "shop-api", self.fake.t, "2026-11-20 18:00:00 ERROR payment | charge failed for order 10")
        self.run_once(60)
        row = self.incidents("shop")[0]
        self.assertEqual((row["level"], row["level_by"]), (1, "rule"))

    def test_back_from_quiet_the_table_levels_it_again(self):
        self.error()
        with self.write() as db:
            db.execute("update incidents set level = 4, level_by = 'lookout', state = 'quiet'")
        self.error()
        row = self.incidents("shop")[0]
        self.assertEqual((row["level"], row["level_by"], row["state"], row["holder"]), (2, "rule", "open", ""))

    def test_a_small_reported_incident_closes_itself_unless_it_waits_for_the_owner(self):
        self.error()
        self.error()
        with self.write() as db:
            db.execute("update incidents set level = 3, level_by = 'lookout', state = 'reported'")
            db.execute("insert into incidents (ship, fingerprint, kind, title, level, state, holder, first_seen, last_seen, count, updated) "
                       "values ('shop', 'waits', 'log', 'Needs the owner', 3, 'reported', 'owner', ?, ?, 1, ?)", (NOW, NOW, NOW))
        self.run_once(25 * 3600)
        self.assertEqual([(r["title"], r["state"]) for r in self.incidents("shop")],
                         [("orders | Could not save order 4411 for user 17", "quiet"), ("Needs the owner", "reported")])


if __name__ == "__main__":
    unittest.main()
