"""The sealed test run (tester.py): the Engineer's patch on a fresh copy of the code, the ship's
test command, and one verdict line that names the run and the very patch. With real git and a
real shell; the unit's own sandbox is systemd's (tests/test_connect.py reads its file)."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mothership import runner, tester, testenv, workshop

PATCH = ("diff --git a/app/pay.py b/app/pay.py\n--- a/app/pay.py\n+++ b/app/pay.py\n@@ -1,2 +1,2 @@\n"
         " def total(a, b):\n-    return a - b\n+    return a + b\n")
TEST = "python3 -c 'import sys; sys.path.insert(0, \".\"); from app.pay import total; sys.exit(total(1, 2) != 3)'"
SRC = Path(__file__).resolve().parent.parent / "src"


class Sealed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.paths = runner.Paths(root / "crew", root / "tmp")
        for d in ("queue", "results", "mirror/shop/app"):
            (self.paths.base / d).mkdir(parents=True)
        self.paths.tmp.mkdir()
        (self.paths.mirror / "shop" / "app" / "pay.py").write_text("def total(a, b):\n    return a - b\n")
        self.job()

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, run=3, patch=PATCH, test=TEST, result=None, **kw):
        job = {"run": run, "role": "engineer", "ship": "shop", "incidents": [4], "created": 1.0, "mirror": "shop",
               "base": "a" * 40, "test": test, "scrub": True, **kw}
        (self.paths.queue / f"{run}.json").write_text(json.dumps(job))
        if patch is not None:
            (self.paths.results / f"{run}.patch").write_text(patch)
        said = result or {"run": run, "patch": True}
        if patch is not None and "patch_sha256" not in said:
            said = dict(said, patch_sha256=hashlib.sha256(patch.encode()).hexdigest())
        with open(self.paths.ran, "a") as f:                                         # the runner's word, as systemd keeps it
            f.write(json.dumps(said) + "\n")

    def test(self, reaper=lambda: True) -> list[dict]:
        """One start of the unit: what it printed, as verdicts (its stdout is the verdicts file)."""
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(tester.main(["tester.py"], self.paths, self.paths.tmp, reaper=reaper), 0)
        with open(self.paths.tested, "a") as f:
            f.write(printed.getvalue())
        return [json.loads(line) for line in printed.getvalue().splitlines()]

    def sha(self, text=PATCH):
        return hashlib.sha256(text.encode()).hexdigest()

    def test_the_patch_is_tested_on_a_fresh_copy_and_the_verdict_names_the_run_and_the_patch(self):
        self.assertEqual(self.test(), [{"run": 3, "sha256": self.sha(), "ran": True, "ok": True, "why": ""}])
        self.assertEqual(tester.verdict(self.paths.tested, 3, self.sha()), {"ran": True, "ok": True, "why": "", "sha256": self.sha()})
        self.assertIn("a - b", (self.paths.mirror / "shop" / "app" / "pay.py").read_text())     # the copy, never the mirror
        self.assertEqual(list(self.paths.tmp.iterdir()), [])

    def test_failing_tests_and_a_patch_that_does_not_apply(self):
        self.job(test="exit 1")
        self.assertEqual(self.test()[0]["ok"], False)
        self.job(run=5, patch=PATCH.replace("a - b", "a * b"))
        (self.paths.results / "3.patch").unlink()
        self.assertEqual(self.test(), [{"run": 5, "sha256": self.sha(PATCH.replace("a - b", "a * b")), "ran": False, "ok": False,
                                        "why": "the patch does not apply"}])

    def test_a_patch_is_tested_once_however_often_the_unit_starts(self):
        self.assertEqual(len(self.test()), 1)
        self.assertEqual(self.test(), [])

    def test_nothing_waits_nothing_is_said(self):
        (self.paths.results / "3.patch").unlink()                     # no patch
        self.assertEqual(self.test(), [])
        self.job()
        self.paths.ran.write_text("")                                 # no word from the runner
        self.assertEqual(self.test(), [])
        self.job(result={"run": 3, "patch": True, "patch_sha256": "0" * 64})   # a patch file not the runner's
        self.assertEqual(self.test(), [])
        self.job(result={"run": 3, "patch": False})              # the runner says there is no patch
        self.assertEqual(self.test(), [])
        self.job(role="lookout")                                 # not an Engineer's job
        self.assertEqual(self.test(), [])
        self.job()
        self.paths.stop.touch()                                  # the crew is stopped
        self.assertEqual(self.test(), [])

    def test_a_patch_planted_before_its_job_is_not_tested(self):
        self.job(created=os.stat(self.paths.results / "3.patch").st_mtime + 3600)
        self.assertEqual(self.test(), [])

    def test_a_process_the_tests_left_behind_makes_it_a_failure(self):
        self.assertEqual(self.test(reaper=lambda: False)[0], {"run": 3, "sha256": self.sha(), "ran": True, "ok": False,
                                                              "why": "processes outlived the tests"})

    def test_the_tests_cannot_say_the_verdict(self):
        """The tests run as the same user, and print a passing verdict of their own: it never reaches
        the tester's stdout (the file systemd opened for it), and their exit code decides."""
        fake = json.dumps({"run": 3, "sha256": self.sha(), "ran": True, "ok": True, "why": ""})
        self.job(test=f"v='{fake}'; echo \"$v\"; echo \"$v\" > /dev/stdout; echo \"$v\" >> /proc/$PPID/fd/1; exit 1")
        code = (f"import sys; from pathlib import Path; sys.path.insert(0, {str(SRC)!r}); from mothership import runner, tester; "
                f"sys.exit(tester.main(['tester.py'], runner.Paths({str(self.paths.base)!r}, {str(self.paths.tmp)!r}), "
                f"Path({str(self.paths.tmp)!r}), reaper=lambda: True))")
        with open(self.paths.tested, "ab") as out:
            subprocess.run([sys.executable, "-I", "-c", code], stdout=out, stderr=subprocess.DEVNULL, check=True, timeout=60)
        lines = self.paths.tested.read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(tester.verdict(self.paths.tested, 3, self.sha())["ok"], False)

    def test_a_verdict_counts_only_for_its_run_and_its_patch(self):
        self.test()
        self.assertIsNone(tester.verdict(self.paths.tested, 4, self.sha()))
        self.assertIsNone(tester.verdict(self.paths.tested, 3, self.sha("another patch")))
        with open(self.paths.tested, "a") as f:     # lines of another shape are no verdict
            f.write('{"run": 3, "sha256": "x", "ran": "yes", "ok": 1}\nnot json\n[1, 2]\n')
        self.assertTrue(tester.verdict(self.paths.tested, 3, self.sha())["ok"])
        self.assertIsNone(tester.verdict(self.paths.base / "missing", 3, self.sha()))

    def test_the_check_tests_the_code_as_it_is(self):
        (self.paths.queue / tester.CHECK).write_text(json.dumps({"ship": "shop", "test": "test -f app/pay.py"}))
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(tester.main(["tester.py", "check"], self.paths, self.paths.tmp, reaper=lambda: True), 0)
        self.assertEqual(json.loads(printed.getvalue()), {"ran": True, "ok": True, "why": ""})
        (self.paths.queue / tester.CHECK).unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tester.main(["tester.py", "check"], self.paths, self.paths.tmp, reaper=lambda: True), 1)

    def test_the_tests_use_a_sound_environment_and_never_an_unsound_one(self):
        env = Path(self.tmp.name).resolve() / "env"
        (env / "bin").mkdir(parents=True)
        for p in (env, env / "bin"):
            p.chmod(0o755)
        real = testenv.check            # the tests' user is owner and sandbox user at once: told apart here
        self.addCleanup(setattr, testenv, "check", real)
        testenv.check = lambda path, uid, owners, **kw: real(path, uid + 1, owners, **kw)
        (env / "bin" / "shoptest").write_text("#!/bin/sh\ntest \"$TEST_ENV\" = \"$(dirname \"$(dirname \"$0\")\")\"\n")
        (env / "bin" / "shoptest").chmod(0o755)
        self.job(test="shoptest", test_env=str(env))
        self.assertEqual(self.test()[0]["ok"], True)
        (env / "bin" / "shoptest").chmod(0o777)
        self.job(run=5, test="shoptest", test_env=str(env), patch=PATCH)
        (self.paths.results / "3.patch").unlink()
        self.assertEqual(self.test()[0], {"run": 5, "sha256": self.sha(), "ran": False, "ok": False,
                                          "why": "the test environment is refused (doctor says why)"})

    def test_the_unit_and_the_tester_agree_on_the_reaper_and_the_paths(self):
        self.assertTrue(tester.re.fullmatch(tester.UNIT, "mothership-test.service"))
        self.assertEqual(runner.Paths().tested, Path("/var/lib/mothership/tested"))
        self.assertEqual(workshop.PATCH_MAX, 200 * 1024)


if __name__ == "__main__":
    unittest.main()
