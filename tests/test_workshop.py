"""The Engineer's run: its throwaway copy, the patch the runner makes after it, the test run, and
the way bubblewrap decides whether the agent's shell sees the credential. With real git."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from mothership import patches, runner, testenv, workshop

ENGINEER = dict(runner.ROLES["engineer"])
runner.reap = lambda *a, **k: True      # never the test machine's own processes (tests/test_runner.py tests the real one)
TOKEN = "sk-ant-oat01-" + "t" * 40
runner.log = lambda text: None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.paths = runner.Paths(root / "crew", root / "tmp")
        for d in ("queue", "results", "cases/3/fix"):
            (self.paths.base / d).mkdir(parents=True)
        self.code = self.paths.mirror / "shop"
        (self.code / "app").mkdir(parents=True)
        (self.code / "app" / "pay.py").write_text("def total(a, b):\n    return a - b\n")
        (self.code / ".gitignore").write_text("__pycache__/\n")
        (self.code / "README").write_text("shop\n")
        self.paths.tmp.mkdir()
        (self.paths.cases / "3" / "README.txt").write_text("The case.\n")

    def tearDown(self):
        self.tmp.cleanup()

    def tree(self):
        rundir = Path(tempfile.mkdtemp(dir=self.paths.tmp))
        return workshop.prepare(self.code, self.paths.cases / "3", rundir, False), rundir


class Patch(Base):
    def test_the_change_is_a_patch_the_clerk_takes(self):
        tree, rundir = self.tree()
        (tree / "app" / "pay.py").write_text("def total(a, b):\n    return a + b\n")
        (tree / "tests").mkdir()
        (tree / "tests" / "test_pay.py").write_text("from app.pay import total\nassert total(1, 2) == 3\n")
        (tree / "app" / "__pycache__").mkdir()
        (tree / "app" / "__pycache__" / "pay.cpython.pyc").write_bytes(b"\x00\x01binary")   # what a test run leaves
        data, why = workshop.make_patch(self.code, tree, rundir)
        self.assertEqual(why, "")
        self.assertEqual(patches.validate(data), (["app/pay.py", "tests/test_pay.py"], ""))
        self.assertIn(b"+    return a + b", data)

    def test_the_empty_files_the_agents_sandbox_leaves_are_not_part_of_the_fix(self):
        (self.code / ".gitconfig").write_text("")                       # one the code has stays the code's
        tree, rundir = self.tree()
        (tree / "app" / "pay.py").write_text("def total(a, b):\n    return a + b\n")
        for name in (".env", ".env.local", ".bashrc", ".mcp.json", "bunfig.toml", "package.json", "yarn.lock"):
            (tree / name).write_text("")                                # bubblewrap's mount points
        (tree / "app" / ".npmrc").write_text("")
        (tree / "app" / "__init__.py").write_text("")                    # an empty package file is a real change
        (tree / ".env.example").write_text("KEY=\n")                    # a dotfile with content is the agent's
        data, why = workshop.make_patch(self.code, tree, rundir)
        self.assertEqual(why, "")
        self.assertEqual(patches.validate(data)[0], [".env.example", "app/__init__.py", "app/pay.py"])
        self.assertFalse((tree / ".env").exists())
        self.assertTrue((tree / ".gitconfig").exists())

    def test_nothing_the_agent_left_in_a_git_folder_is_read(self):
        tree, rundir = self.tree()
        (tree / "app" / "pay.py").write_text("x = 1\n")
        hooks = tree / ".git" / "hooks"
        hooks.mkdir(parents=True)
        (tree / ".git" / "config").write_text("[diff]\n\texternal = /bin/false\n[core]\n\tfsmonitor = /tmp/evil\n")
        (hooks / "pre-commit").write_text("#!/bin/sh\ntouch /tmp/pwned\n")
        data, why = workshop.make_patch(self.code, tree, rundir)
        self.assertEqual(patches.validate(data)[0], ["app/pay.py"])

    def test_a_link_a_mode_or_a_binary_makes_a_patch_the_clerk_refuses(self):
        for change in ("link", "mode", "binary"):
            tree, rundir = self.tree()
            if change == "link":
                os.symlink("/etc/passwd", tree / "app" / "pw")
            elif change == "mode":
                os.chmod(tree / "app" / "pay.py", 0o755)
            else:
                (tree / "app" / "logo.png").write_bytes(b"\x89PNG\x00\x00\x01")
            data, _ = workshop.make_patch(self.code, tree, rundir)
            self.assertIsNone(patches.validate(data)[0], change)

    def test_no_change_is_no_patch(self):
        tree, rundir = self.tree()
        self.assertEqual(workshop.make_patch(self.code, tree, rundir), (None, "no change"))

    def test_an_earlier_attempt_is_applied_before_the_agent_starts(self):
        tree, rundir = self.tree()
        (tree / "app" / "pay.py").write_text("def total(a, b):\n    return a + b\n")
        data, _ = workshop.make_patch(self.code, tree, rundir)
        (self.paths.cases / "3" / "fix" / "earlier.diff").write_bytes(data)
        again = workshop.prepare(self.code, self.paths.cases / "3", Path(tempfile.mkdtemp(dir=self.paths.tmp)), True)
        self.assertIn("a + b", (again / "app" / "pay.py").read_text())
        (self.paths.cases / "3" / "fix" / "earlier.diff").write_text("garbage\n")
        with self.assertRaises(RuntimeError):
            workshop.prepare(self.code, self.paths.cases / "3", Path(tempfile.mkdtemp(dir=self.paths.tmp)), True)


class Tests(Base):
    def test_the_test_command_runs_without_the_credential(self):
        tree, rundir = self.tree()
        os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = TOKEN
        self.addCleanup(os.environ.pop, "CLAUDE_CODE_OAUTH_TOKEN", None)
        got = workshop.run_tests(tree, "env | grep -q sk-ant && exit 1; test -f app/pay.py", rundir)
        self.assertEqual(got, {"ran": True, "ok": True})
        self.assertEqual(workshop.run_tests(tree, "exit 3", rundir), {"ran": True, "ok": False})
        self.assertEqual(workshop.run_tests(tree, "", rundir), {"ran": False, "ok": False})

    def test_a_test_that_hangs_is_cut_off(self):
        tree, rundir = self.tree()
        self.assertEqual(workshop.run_tests(tree, "sleep 30", rundir, minutes=0.02), {"ran": True, "ok": False})


class Flow(Base):
    def job(self, **kw):
        job = {"run": 3, "role": "engineer", "ship": "shop", "incidents": [4], "created": 1.0, "mirror": "shop",
               "base": "a" * 40, "test": "test -f tests/test_pay.py", "scrub": True}
        job.update(kw)
        return job

    def agent(self, edit=True):
        self.calls = []

        def fake(cmd, *, cwd, env, stdin="", timeout):
            self.calls.append({"cmd": cmd, "cwd": cwd, "env": env, "stdin": stdin,
                               "settings": json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())})
            if edit:
                (Path(cwd) / "app" / "pay.py").write_text("def total(a, b):\n    return a + b\n")
                (Path(cwd) / "tests").mkdir()
                (Path(cwd) / "tests" / "test_pay.py").write_text("ok\n")
            form = {"incident": 4, "summary": "Added instead of subtracted.", "test_added": "tests/test_pay.py"}
            return 0, json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 9,
                                  "total_cost_usd": 0.9, "result": json.dumps(form)}), False
        return fake

    def test_the_engineer_edits_its_copy_and_the_runner_makes_the_patch_but_runs_no_test(self):
        real, ran = workshop.run_tests, []
        self.addCleanup(setattr, workshop, "run_tests", real)
        workshop.run_tests = lambda *a, **k: ran.append(a) or real(*a, **k)
        out = runner.do_run(self.paths, self.job(), ENGINEER, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}, runner=self.agent(),
                            agent="claude", bubble=lambda: True)
        call = self.calls[0]
        self.assertTrue(str(call["cwd"]).startswith(str(self.paths.tmp)))          # its own copy, never the mirror
        self.assertEqual(call["cmd"][call["cmd"].index("--add-dir") + 1], str(self.paths.cases / "3"))
        self.assertEqual(call["env"]["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], "1")
        self.assertIn("Read(//proc/**)", call["settings"]["permissions"]["deny"])
        self.assertIn("test -f tests/test_pay.py", call["stdin"])
        self.assertIn("not even 127.0.0.1", call["stdin"])                 # told why a test with a local server fails here
        self.assertTrue(out["ok"])
        self.assertEqual((out["patch"], out["scrub"], "tests" in out), (True, True, False))
        self.assertEqual(ran, [])            # the tests are the sealed unit's, after this unit has stopped (tests/test_tester.py)
        self.assertEqual(patches.validate((self.paths.results / "3.patch").read_bytes())[0], ["app/pay.py", "tests/test_pay.py"])
        self.assertEqual((self.code / "app" / "pay.py").read_text(), "def total(a, b):\n    return a - b\n")
        self.assertEqual(list(self.paths.tmp.iterdir()), [])

    def test_without_bubblewrap_the_run_stops_before_the_agent_unless_the_owner_allowed_it(self):
        out = runner.do_run(self.paths, self.job(), ENGINEER, {}, runner=self.agent(), agent="claude", bubble=lambda: False)
        self.assertEqual((out["error"], self.calls), ("bubblewrap does not work in this sandbox", []))
        out = runner.do_run(self.paths, self.job(scrub=False), ENGINEER, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN},
                            runner=self.agent(), agent="claude", bubble=lambda: False)
        self.assertNotIn("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", self.calls[0]["env"])
        self.assertEqual((out["ok"], out["scrub"], out["patch"]), (True, False, True))

    def test_a_process_that_outlives_the_agent_refuses_the_whole_result(self):
        for fails_at, error in ((1, "processes outlived the run"),):
            looks = []

            def reaper():
                looks.append(1)
                return len(looks) < fails_at
            out = runner.do_run(self.paths, self.job(), ENGINEER, {}, runner=self.agent(), agent="claude", bubble=lambda: True,
                                reaper=reaper)
            self.assertEqual((out["ok"], out["error"], out.get("patch", False)), (False, error, False))
            self.assertFalse((self.paths.results / "3.patch").exists())         # nothing written that a survivor could have changed

    def test_the_credential_in_the_patch_or_the_answer_raw_or_encoded_refuses_the_result(self):
        import base64
        for shape in (TOKEN, TOKEN[::-1], TOKEN.encode().hex().upper(), base64.b64encode(b"x" + TOKEN.encode()).decode(),
                      base64.urlsafe_b64encode(b"ab" + TOKEN.encode()).decode()):
            for where in ("patch", "answer"):
                fake = self.agent()

                def leaky(cmd, *, cwd, env, stdin="", timeout, shape=shape, where=where, fake=fake):
                    code, raw, late = fake(cmd, cwd=cwd, env=env, stdin=stdin, timeout=timeout)
                    if where == "patch":
                        (Path(cwd) / "app" / "note.py").write_text(f"NOTE = '{shape}'\n")
                        return code, raw, late
                    return code, raw.replace("Added instead of subtracted.", shape), late
                out = runner.do_run(self.paths, self.job(), ENGINEER, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}, runner=leaky,
                                    agent="claude", bubble=lambda: True)
                self.assertEqual((out["ok"], out["error"], out["output"], out["patch"]),
                                 (False, "the credential in the result", None, False), (shape[:20], where))
                self.assertFalse((self.paths.results / "3.patch").exists())

    def test_a_planted_patch_file_is_removed_and_no_change_writes_none(self):
        (self.paths.results / "3.patch").write_text("diff --git a/.github/x b/.github/x\n")
        out = runner.do_run(self.paths, self.job(), ENGINEER, {}, runner=self.agent(edit=False), agent="claude", bubble=lambda: True)
        self.assertEqual((out["patch"], out["patch_error"]), (False, "no change"))
        self.assertFalse((self.paths.results / "3.patch").exists())

    def test_a_job_for_the_engineer_must_name_one_incident_a_commit_and_a_plain_test(self):
        for bad in ({"incidents": [4, 5]}, {"base": "main"}, {"mirror": ""}, {"test": "make\ntest"}, {"scrub": "yes"}):
            self.assertFalse(runner.valid_job(self.job(**bad), 3, "engineer"), bad)
        self.assertTrue(runner.valid_job(self.job(), 3, "engineer"))
        self.assertEqual(runner.limits("engineer", {"max_usd": 50})["max_usd"], 10.0)


    # a ship's test environment (testenv.py)

    def env(self):
        env = Path(self.tmp.name).resolve() / "env"
        (env / "bin").mkdir(parents=True)
        for p in (env, env / "bin"):
            p.chmod(0o755)
        # The tests' own user is the owner and the sandbox user at once: the check is told the
        # sandbox user is another, as on a real machine.
        real = testenv.check
        self.addCleanup(setattr, testenv, "check", real)
        testenv.check = lambda path, uid, owners, **kw: real(path, uid + 1, owners, **kw)
        return env

    def test_a_sound_environment_is_first_on_path_and_named_in_the_prompt(self):
        env = self.env()
        out = runner.do_run(self.paths, self.job(test_env=str(env)), ENGINEER, {}, runner=self.agent(), agent="claude",
                            bubble=lambda: True)
        call = self.calls[0]
        self.assertTrue(out["ok"])
        path = call["env"]["PATH"].split(":")
        self.assertEqual(path[path.index(f"{env}/bin") - 1:path.index(f"{env}/bin") + 1][-1], f"{env}/bin")
        self.assertTrue(path.index(f"{env}/bin") < path.index("/usr/bin"))        # before the system's, after the crew's bubblewrap
        self.assertEqual(call["env"]["TEST_ENV"], str(env))
        self.assertIn(f"test environment is {env}", call["stdin"])

    def test_an_unsound_one_stops_the_run_before_the_agent_at_no_cost(self):
        env = self.env()
        (env / "bin" / "python").write_text("planted\n")
        (env / "bin" / "python").chmod(0o666)
        out = runner.do_run(self.paths, self.job(test_env=str(env)), ENGINEER, {}, runner=self.agent(), agent="claude",
                            bubble=lambda: True)
        self.assertEqual((self.calls, out["agent"]), ([], False))
        self.assertTrue(out["error"].startswith("setup "), out["error"])

    def test_a_job_with_a_test_env_that_is_no_plain_path_is_no_job(self):
        for bad in ("env", "/a/../b", 7, "/a\nb"):
            self.assertFalse(runner.valid_job(self.job(test_env=bad), 3, "engineer"), bad)
        self.assertTrue(runner.valid_job(self.job(test_env="/usr/local/lib/mothership-crew/envs/shop"), 3, "engineer"))


class CopyWithoutModes(unittest.TestCase):
    """23 Nov 2026, the first real Engineer run: shutil.copytree copied the setgid bit of every
    folder of the code's copy, and the run's unit (RestrictSUIDSGID) refused each one."""

    def test_the_copy_sets_no_special_bit_and_keeps_contents_links_and_the_executable_bit(self):
        import stat
        from unittest import mock
        real_chmod = os.chmod

        def guarded(path, mode, *a, **k):
            if mode & (stat.S_ISGID | stat.S_ISUID):
                raise PermissionError(1, "Operation not permitted")
            return real_chmod(path, mode, *a, **k)

        with tempfile.TemporaryDirectory() as tmp:
            code, tree = Path(tmp) / "code", Path(tmp) / "tree"
            (code / "tests" / "deep").mkdir(parents=True)
            (code / "app.py").write_text("print(1)\n")
            (code / "run.sh").write_text("#!/bin/sh\n")
            os.chmod(code / "run.sh", 0o750)
            (code / "tests" / "deep" / "t.py").write_text("x = 1\n")
            os.symlink("app.py", code / "link.py")
            for d in (code, code / "tests", code / "tests" / "deep"):
                os.chmod(d, 0o2750)
            with mock.patch("os.chmod", side_effect=guarded):
                workshop.copy_code(code, tree)
            self.assertEqual((tree / "tests" / "deep" / "t.py").read_text(), "x = 1\n")
            self.assertEqual(os.readlink(tree / "link.py"), "app.py")
            self.assertEqual(os.stat(tree / "run.sh").st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(tree / "app.py").st_mode & 0o777, 0o600)
            for d in (tree, tree / "tests", tree / "tests" / "deep"):
                self.assertFalse(os.stat(d).st_mode & stat.S_ISGID, d)


class SetupFailure(unittest.TestCase):
    def test_only_a_quick_failure_before_the_agent_started_is_free(self):
        from mothership import clerk
        row = {"started": 1000.0, "created": 990.0}
        quick = {"agent": False, "error": "setup PermissionError: x", "turns": 0}
        self.assertTrue(clerk.setup_failure(row, quick, 1100))
        self.assertFalse(clerk.setup_failure(row, quick, 1000 + clerk.SETUP_GRACE + 1))         # too long for a setup
        self.assertFalse(clerk.setup_failure(row, dict(quick, agent=True), 1100))              # the agent ran
        self.assertFalse(clerk.setup_failure(row, dict(quick, turns=3), 1100))                 # and took turns
        self.assertFalse(clerk.setup_failure(row, dict(quick, error="timeout"), 1100))
        self.assertFalse(clerk.setup_failure(row, None, 1100))
        for before in ("bubblewrap does not work in this sandbox", "no copy of the code", "no case file"):
            self.assertTrue(clerk.setup_failure(row, dict(quick, error=before), 1100), before)      # refused before the agent
        self.assertFalse(clerk.setup_failure(row, dict(quick, error="processes outlived the run"), 1100))
