"""How lines become records: a traceback and the line it was logged under."""

import unittest

from mothership import parse

TRACEBACK = ["Traceback (most recent call last):", '  File "/app/orders.py", line 3, in save', "ValueError: bad amount"]


def read(lines, seconds_apart=0):
    found = parse.records([(1_000_000_000 * k * seconds_apart, str(k), line, None) for k, line in enumerate(lines)])
    return [parse.classify(None, record) for record, _ in found]


class TracebackUnderItsLine(unittest.TestCase):
    def test_an_error_and_the_traceback_under_it_are_one_record(self):
        got = read(["2026-11-21 19:00:00 ERROR orders | could not save"] + TRACEBACK + ["2026-11-21 19:00:01 INFO next"])
        self.assertEqual(got, [("error", "orders | could not save: ValueError: bad amount"), (None, "next")])

    def test_a_line_that_says_nothing_of_its_level_carries_it_too(self):
        self.assertEqual(read(["something odd happened"] + TRACEBACK), [("error", "something odd happened: ValueError: bad amount")])

    def test_a_traceback_is_never_swallowed_by_a_line_that_says_it_is_fine(self):
        got = read(["2026-11-21 19:00:00 INFO orders | request done"] + TRACEBACK)
        self.assertEqual(got[0], (None, "orders | request done"))
        self.assertEqual(got[1][0], "error")
        self.assertIn("ValueError: bad amount", got[1][1])

    def test_one_written_seconds_later_stands_alone(self):
        got = read(["2026-11-21 19:00:00 ERROR orders | could not save"] + TRACEBACK, seconds_apart=5)
        self.assertEqual([level for level, _ in got], ["error", "error"])
        self.assertEqual(got[0][1], "orders | could not save")

    def test_alone_it_is_named_by_its_exception_and_place(self):
        self.assertEqual(read(TRACEBACK), [("error", 'Traceback: ValueError: bad amount (File "/app/orders.py", line 3, in save)')])


if __name__ == "__main__":
    unittest.main()
