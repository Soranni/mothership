"""One test per row of the level table (docs/DESIGN.md, "Levels"), and the actions with their cooldowns."""

import unittest

from mothership.levels import Seen, action, level


def lv(what, weight, **kw):
    return level(Seen(what, weight, **kw))[0]


class Table(unittest.TestCase):
    def test_noise_rule_or_closed_as_noise_is_s4(self):
        for weight in ("high", "medium", "low"):
            self.assertEqual(lv("error", weight, noise=True, critical=True, in_5m=500), 4)
            self.assertEqual(lv("down", weight, known="noise"), 4)

    def test_container_down(self):
        self.assertEqual(lv("down", "high"), 1)
        self.assertEqual(lv("down", "medium"), 1)
        self.assertEqual(lv("down", "low"), 2)

    def test_unhealthy(self):
        self.assertEqual(lv("unhealthy", "medium", unhealthy_for=3600), 2)
        self.assertEqual(lv("unhealthy", "low", unhealthy_for=3600), 2)
        self.assertEqual(lv("unhealthy", "high", unhealthy_for=60), 2)
        self.assertEqual(lv("unhealthy", "high", unhealthy_for=300), 1)

    def test_web_5xx(self):
        self.assertEqual(lv("web", "high", in_5m=10), 1)
        self.assertEqual(lv("web", "medium", in_5m=10), 2)
        self.assertEqual(lv("web", "low", in_5m=10), 3)
        self.assertEqual(lv("web", "high", in_5m=9), 4)

    def test_error_critical_word_high(self):
        self.assertEqual(lv("error", "high", critical=True, known="known"), 1)
        self.assertEqual(lv("error", "medium", critical=True, known="known"), 3)   # the word counts on high only

    def test_error_high(self):
        self.assertEqual(lv("error", "high", known="known"), 2)
        self.assertEqual(lv("error", "high"), 2)

    def test_error_medium(self):
        self.assertEqual(lv("error", "medium", known="new"), 2)
        self.assertEqual(lv("error", "medium", known="known", in_15m=5), 2)
        self.assertEqual(lv("error", "medium", known="known", in_15m=4), 3)

    def test_error_low(self):
        self.assertEqual(lv("error", "low"), 3)
        self.assertEqual(lv("error", "low", in_15m=40), 3)

    def test_warning(self):
        self.assertEqual(lv("warning", "high", in_15m=19), 4)
        self.assertEqual(lv("warning", "high", in_15m=20), 3)

    def test_a_refused_request_is_s4_whatever_its_words(self):
        # «ERROR 429: GET /api/admin/payables - wait a minute» was an S1 alarm on the crew this came from: the app working
        self.assertEqual(lv("error", "high", critical=True, refused=True), 4)
        self.assertEqual(lv("error", "medium", refused=True), 4)
        self.assertEqual(lv("warning", "high", refused=True), 4)

    def test_someone_guessing_is_still_seen(self):
        self.assertEqual(lv("error", "high", critical=True, refused=True, in_15m=20), 3)
        self.assertEqual(lv("error", "high", critical=True, refused=True, in_5m=50, in_15m=50), 2)   # a burst: one up

    def test_burst_one_level_up(self):
        self.assertEqual(lv("error", "high", known="known", in_5m=50), 1)
        self.assertEqual(lv("error", "medium", known="known", in_5m=50, in_15m=50), 1)
        self.assertEqual(lv("error", "low", in_5m=50), 2)
        self.assertEqual(lv("warning", "low", in_5m=50, in_15m=50), 2)    # S3 from 20 in 15 min, then up
        self.assertEqual(lv("error", "high", known="known", in_5m=49), 2)

    def test_burst_reaches_s1_only_on_high_and_medium(self):
        self.assertEqual(lv("down", "low", in_5m=500), 2)
        self.assertEqual(lv("error", "low", in_5m=5000, known="fixed"), 2)

    def test_closed_as_fixed_comes_back_is_s2_at_least(self):
        self.assertEqual(lv("error", "low", known="fixed"), 2)
        self.assertEqual(lv("warning", "high", known="fixed"), 2)
        self.assertEqual(lv("down", "high", known="fixed"), 1)

    def test_unknown_weight(self):
        with self.assertRaises(ValueError):
            lv("down", "none")

    def test_unknown_what(self):
        with self.assertRaises(ValueError):
            level(Seen("weird", "high"))


class Actions(unittest.TestCase):
    NOW = 1_800_000_000.0

    def test_each_level(self):
        self.assertEqual(action(1, now=self.NOW)[0], "alarm")
        self.assertEqual(action(2, now=self.NOW)[0], "lookout")
        self.assertEqual(action(3, now=self.NOW)[0], "batch")
        self.assertEqual(action(4, now=self.NOW)[0], "none")

    def test_muted_does_nothing(self):
        for n in (1, 2, 3):
            self.assertEqual(action(n, now=self.NOW, muted=True), ("none", "muted"))

    def test_alarm_once_per_six_hours(self):
        a = self.NOW - 3600
        self.assertEqual(action(1, now=self.NOW, last_alarm=a, last_lookout=a)[0], "none")
        old = self.NOW - 6 * 3600
        self.assertEqual(action(1, now=self.NOW, last_alarm=old, last_lookout=old)[0], "alarm")

    def test_s1_after_alarm_still_wakes_lookout_once_a_day(self):
        self.assertEqual(action(1, now=self.NOW, last_alarm=self.NOW - 60, last_lookout=None)[0], "lookout")

    def test_lookout_once_per_day(self):
        self.assertEqual(action(2, now=self.NOW, last_lookout=self.NOW - 23 * 3600)[0], "none")
        self.assertEqual(action(2, now=self.NOW, last_lookout=self.NOW - 24 * 3600)[0], "lookout")

    def test_batch_once_an_hour(self):
        self.assertEqual(action(3, now=self.NOW, last_batch=self.NOW - 600)[0], "none")
        self.assertEqual(action(3, now=self.NOW, last_batch=self.NOW - 3600)[0], "batch")


if __name__ == "__main__":
    unittest.main()
