"""The capped restart: only a crash, only a container the watch saw running, three times a day at most."""

import unittest

from tests.world import Base, state

CONFIG = """
timezone = "UTC"

[[ship]]
name = "shop"
weight = "high"
restart = true
logs = { docker = ["shop-api"] }

[[ship]]
name = "blog"
weight = "high"
logs = { docker = ["blog"] }
"""


class Restart(Base):
    config = CONFIG

    def starts(self):
        return [c for c in self.fake.calls if c[0] == "start"]

    def crash(self, name="shop-api", **how):
        self.fake.states[name] = state(name, "exited", **{"exit_code": 1, **how})

    def passes(self, n):
        for _ in range(n):
            self.run_once(60)

    def test_a_crashed_container_is_started_once_the_crash_is_confirmed(self):
        self.crash()
        self.run_once(60)
        self.assertEqual(self.starts(), [])                      # first sight: it may be a deploy
        self.run_once(60)
        self.assertEqual(self.starts(), [("start", "shop-api")])
        [event] = self.events("restart")
        self.assertIn("Container shop-api was down and was started again (1 of 3 in 24 hours)", event["text"])
        texts = [m for m, _ in self.fake.sent]
        self.assertTrue(any(m.startswith("RESTART – shop: container shop-api was down (exit code 1) and was started again") for m in texts))
        self.assertTrue(any(m.startswith("ALARM S1 – shop: container shop-api is down") for m in texts))    # and it is still told as down
        self.passes(3)
        self.assertEqual(len(self.starts()), 1)                  # it runs: nothing more is done

    def test_at_most_three_times_in_a_day_then_it_is_left_down_and_said_once(self):
        for _ in range(12):
            self.crash()                                         # it crashes again every time it is started
            self.run_once(60)
        self.assertEqual(len(self.starts()), 3)
        left = [e for e in self.events("restart") if "left down" in e["text"]]
        self.assertEqual(len(left), 1)
        self.assertEqual(len([m for m, _ in self.fake.sent if "It is left down" in m]), 1)
        self.fake.t += 24 * 3600                                 # a day later the count is fresh
        self.passes(2)
        self.assertEqual(len(self.starts()), 4)

    def test_a_container_someone_stopped_is_left_alone(self):
        self.fake.asked["shop-api"] = ["kill", "stop"]           # Docker was asked to stop it
        self.crash()
        self.passes(5)
        self.assertEqual(self.starts(), [])
        self.fake.asked["shop-api"] = []                         # Docker forgets its events; the verdict is kept
        self.passes(5)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.incidents("shop")[0]["title"], "Container shop-api is down (exited)")    # still an incident

    def test_exit_codes_a_stop_leaves_behind_are_not_crashes(self):
        for code in (0, 130, 143, 137):
            self.fake.states["shop-api"] = state("shop-api")
            self.run_once(60)
            self.crash(exit_code=code)
            self.passes(3)
            self.assertEqual(self.starts(), [], code)

    def test_killed_for_memory_is_a_crash(self):
        self.crash(exit_code=137, oom=True)
        self.passes(2)
        self.assertEqual(len(self.starts()), 1)

    def test_nothing_is_started_when_docker_cannot_say_what_was_asked(self):
        self.fake.asked["shop-api"] = None
        self.crash()
        self.passes(4)
        self.assertEqual(self.starts(), [])

    def test_a_container_docker_restarts_itself_is_dockers(self):
        for policy in ("always", "unless-stopped", "on-failure"):
            self.crash(policy=policy)
            self.passes(3)
            self.assertEqual(self.starts(), [], policy)
            self.fake.states["shop-api"] = state("shop-api")
            self.run_once(60)

    def test_missing_dead_and_restarting_are_never_touched(self):
        for status in ("dead", "restarting", "created"):
            self.fake.states["shop-api"] = state("shop-api", status, exit_code=1)
            self.passes(3)
        del self.fake.states["shop-api"]
        self.passes(3)
        self.assertEqual(self.starts(), [])

    def test_a_failed_start_counts_and_is_said(self):
        self.fake.start_works = False
        self.crash()
        self.passes(12)
        self.assertEqual(len(self.starts()), 3)
        self.assertIn("could not be started", self.events("restart")[0]["text"])

    def test_the_attempt_is_counted_before_it_is_made(self):
        def dies(container):
            raise RuntimeError("the watch was killed here")

        self.fake.docker_start = dies
        self.crash()
        self.passes(2)
        self.assertEqual(len(self.cursor("started:shop-api").split(",")), 1)

    def test_a_ship_that_did_not_ask_is_never_restarted(self):
        self.crash("blog")
        self.passes(4)
        self.assertEqual(self.starts(), [])
        self.assertEqual([c for c in self.fake.calls if c[0] == "events"], [])


class NeverSeenRunning(Base):
    config = CONFIG

    def prepare(self):
        self.fake.states["shop-api"] = state("shop-api", "exited", exit_code=1)

    def test_a_container_that_was_down_when_the_watch_began_is_not_started(self):
        for _ in range(4):
            self.run_once(60)
        self.assertEqual([c for c in self.fake.calls if c[0] == "start"], [])
        self.assertEqual(len(self.incidents("shop")), 1)


if __name__ == "__main__":
    unittest.main()
