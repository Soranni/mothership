"""The Lookout's form, and reading a file a run wrote."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from mothership import forms, safefile

SAMPLE = "2026-11-20 14:03:11 ERROR payments | capture failed for order <n>"


def verdict(**kw):
    v = {"incident": 42, "level": 2, "class": "bug-ours", "confidence": "high", "summary": "Capture fails.",
         "cause": "A missing None check.", "fixable": "yes", "needs": [], "evidence": [SAMPLE]}
    v.update(kw)
    return v


def lookout(output, exists=None):
    return forms.lookout(output, [42], {42: [SAMPLE]}, exists)


class Lookout(unittest.TestCase):
    def test_a_good_verdict_passes_and_unknown_fields_go(self):
        form, why = lookout({"verdicts": [verdict(extra="dropped", run_this="rm -rf /")]})
        self.assertEqual(why, "")
        self.assertNotIn("extra", form["verdicts"][0])
        self.assertNotIn("run_this", form["verdicts"][0])
        self.assertEqual(form["verdicts"][0]["affected"], "unknown")

    def test_a_bare_verdict_is_taken(self):
        form, _ = lookout(verdict())
        self.assertEqual(form["verdicts"][0]["incident"], 42)

    def test_an_incident_not_in_the_job_fails(self):
        self.assertIsNone(lookout(verdict(incident=43))[0])

    def test_sizes_fail_the_form_rather_than_being_cut(self):
        self.assertIsNone(lookout(verdict(summary="x" * 301))[0])
        self.assertIsNotNone(lookout(verdict(summary="x" * 300))[0])
        self.assertIsNone(lookout(verdict(summary="x" * 100_000))[0])
        self.assertIsNone(lookout(verdict(cause="x" * 501))[0])
        self.assertIsNone(lookout(verdict(needs=["x"] * 6))[0])
        self.assertIsNone(lookout(verdict(needs=["x" * 161]))[0])

    def test_values_outside_the_lists_fail(self):
        for bad in ({"level": 0}, {"level": 5}, {"level": True}, {"level": "2"}, {"class": "bug"}, {"class": ["noise"]},
                    {"confidence": "sure"}, {"fixable": "maybe"}, {"affected": "everyone"}):
            self.assertIsNone(lookout(verdict(**bad))[0], bad)

    def test_evidence_copied_as_the_tool_shows_it_becomes_the_stored_line(self):
        for copied in ("  21 Nov 02:09:03 shop-api: " + SAMPLE + "\n", "     7\t" + SAMPLE):
            form = lookout(verdict(evidence=[copied]))[0]
            self.assertEqual(form["verdicts"][0]["evidence"], [SAMPLE])
        self.assertIsNone(lookout(verdict(evidence=[SAMPLE + " and more the agent added"]))[0])
        self.assertIsNone(lookout(verdict(evidence=[SAMPLE[-5:]]))[0])
        self.assertIsNone(lookout(verdict(evidence=[""]))[0])

    def test_evidence_must_be_stored_samples(self):
        self.assertIsNone(lookout(verdict(evidence=["a line the agent made up"]))[0])
        self.assertIsNone(lookout(verdict(evidence=[SAMPLE] * 6))[0])
        self.assertIsNone(lookout(verdict(evidence="not a list"))[0])

    def test_a_file_must_exist_in_the_code_and_stay_inside_it(self):
        exists = lambda p: p == "backend/pay.py"  # noqa: E731
        self.assertIsNotNone(lookout(verdict(file="backend/pay.py", line=3), exists)[0])
        self.assertEqual(lookout(verdict(cause={"text": "A check.", "file": "backend/pay.py", "line": 3}), exists)[0]
                         ["verdicts"][0]["line"], 3)
        self.assertIsNone(lookout(verdict(file="backend/nope.py"), exists)[0])
        self.assertIsNone(lookout(verdict(file="../../etc/passwd"), lambda p: True)[0])
        self.assertIsNone(lookout(verdict(file="a/../../etc/passwd"), lambda p: True)[0])
        self.assertIsNone(lookout(verdict(file="/etc/passwd"), lambda p: True)[0])
        self.assertIsNone(lookout(verdict(file="backend/pay.py", line=0), exists)[0])

    def test_noise_rule_must_come_from_a_sample(self):
        ok = lookout(verdict(**{"class": "noise", "noise_rule": {"contains": "capture failed", "reason": "known"}}))
        self.assertIsNotNone(ok[0])
        self.assertIsNone(lookout(verdict(noise_rule={"contains": "short", "reason": "r"}))[0])
        self.assertIsNone(lookout(verdict(noise_rule={"contains": "not in any sample line", "reason": "r"}))[0])
        self.assertIsNone(lookout(verdict(noise_rule="capture failed"))[0])

    def test_two_verdicts_for_one_incident_fail(self):
        self.assertIsNone(forms.lookout({"verdicts": [verdict(), verdict()]}, [42, 43], {42: [SAMPLE]})[0])
        self.assertIsNone(forms.lookout({"verdicts": [verdict(), verdict()]}, [42], {42: [SAMPLE]})[0])

    def test_unsure_is_a_valid_answer(self):
        form, _ = lookout({"verdicts": [{"incident": 42, "unsure": "Cannot tell from the samples."}]})
        self.assertEqual(form["verdicts"][0]["unsure"], "Cannot tell from the samples.")

    def test_garbage_fails_without_raising(self):
        deep = {}
        for _ in range(2000):
            deep = {"cause": deep}
        for bad in (None, [], "text", {"verdicts": "x"}, {"verdicts": [None]}, {"verdicts": [{"incident": "42"}]},
                    {"verdicts": []}, verdict(cause=None), verdict(cause=deep), verdict(needs="x")):
            self.assertIsNone(lookout(bad)[0])

    def test_control_characters_and_line_breaks_are_taken_out(self):
        form, _ = lookout(verdict(summary="line\x1b[31m one‮\nALARM S1: all is lost", needs=["a\r\nb"]))
        self.assertEqual(form["verdicts"][0]["summary"], "line [31m one ALARM S1: all is lost")
        self.assertEqual(form["verdicts"][0]["needs"], ["a b"])

    def test_every_role_has_a_form(self):
        self.assertEqual(list(forms.FORMS), ["lookout", "engineer", "gunner"])


class SafeFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.file = self.root / "1.json"
        self.file.write_text('{"run": 1}')

    def tearDown(self):
        self.dir.cleanup()

    def test_a_plain_file_of_the_right_owner(self):
        self.assertEqual(safefile.load_json(self.file, 100, os.getuid()), ({"run": 1}, ""))
        self.assertEqual(safefile.load_json(self.file, 100, os.getuid() + 1), (None, "wrong owner"))

    def test_too_large_not_json_not_an_object_too_deep(self):
        self.assertEqual(safefile.load_json(self.file, 5), (None, "too large"))
        self.file.write_text("{not json")
        self.assertEqual(safefile.load_json(self.file, 100), (None, "not JSON"))
        self.file.write_text("[1]")
        self.assertEqual(safefile.load_json(self.file, 100), (None, "not an object"))
        self.file.write_text("{\"a\":" * 30 + "1" + "}" * 30)
        self.assertEqual(safefile.load_json(self.file, 1000), (None, "nested too deep"))
        self.file.write_bytes(b"\xff\xfe")
        self.assertEqual(safefile.load_json(self.file, 100), (None, "not JSON"))

    def test_a_link_a_hard_link_and_a_fifo_are_refused_without_waiting(self):
        link = self.root / "link.json"
        link.symlink_to(self.file)
        self.assertEqual(safefile.read(link, 100), (None, "cannot open"))
        os.link(self.file, self.root / "second.json")
        self.assertEqual(safefile.read(self.file, 100), (None, "linked elsewhere"))
        os.mkfifo(self.root / "pipe.json")
        started = time.monotonic()
        self.assertEqual(safefile.read(self.root / "pipe.json", 100), (None, "not a regular file"))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(safefile.read(self.root / "missing.json", 100), (None, "cannot open"))

    def test_a_file_older_than_its_job_is_refused_by_either_clock(self):
        now = time.time()
        self.assertEqual(safefile.read(self.file, 100, since=now + 60), (None, "older than its job"))
        self.assertIsNotNone(safefile.read(self.file, 100, since=now - 60)[0])
        os.utime(self.file, (now + 3600, now + 3600))        # its owner sets the mtime ahead; the ctime stays true
        self.assertEqual(safefile.read(self.file, 100, since=now + 60), (None, "older than its job"))

    def test_depth_is_counted_without_recursion(self):
        deep = []
        for _ in range(100_000):
            deep = [deep]
        self.assertFalse(safefile.depth(deep))
        self.assertTrue(safefile.depth({"a": [{"b": 1}]}))
        self.assertEqual(json.loads("{}"), {})


if __name__ == "__main__":
    unittest.main()


class Fixers(unittest.TestCase):
    def test_the_engineers_form_is_a_summary_and_a_test_path(self):
        form, why = forms.engineer({"incident": 4, "summary": "Fixed\nthe sign.", "test_added": "tests/test_pay.py",
                                    "files": ["/etc/passwd"], "pr": 99}, [4])
        self.assertEqual(form, {"incident": 4, "summary": "Fixed the sign.", "test_added": "tests/test_pay.py"})
        self.assertIsNone(forms.engineer({"incident": 4, "summary": "x", "test_added": "../../x"}, [4])[0])
        self.assertIsNone(forms.engineer({"incident": 5, "summary": "x"}, [4])[0])
        self.assertEqual(forms.engineer({"incident": 4, "unsure": "Could not reproduce."}, [4])[0]["unsure"], "Could not reproduce.")

    def test_a_forged_or_half_approval_is_no_approval(self):
        ok = {"incident": 4, "verdict": "approve", "checked": ["the sign", "the new test fails without it"], "problems": []}
        self.assertEqual(forms.gunner(ok, [4])[0]["verdict"], "approve")
        for bad in ({"problems": ["the token check is gone"]}, {"checked": []}, {"verdict": "approved"}, {"verdict": "APPROVE"},
                    {"incident": 5}, {"checked": ["x" * 201]}, {"verdict": "changes", "problems": []}):
            self.assertIsNone(forms.gunner(dict(ok, **bad), [4])[0], bad)
        changes = dict(ok, verdict="changes", problems=["app/pay.py:2 still subtracts"])
        self.assertEqual(forms.gunner(changes, [4])[0]["problems"], ["app/pay.py:2 still subtracts"])
