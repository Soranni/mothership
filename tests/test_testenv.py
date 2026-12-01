"""A ship's test environment: what the runner, the sealed test run and doctor check before they
trust one, the config key, and `./mothership testenv`, which builds a Python one as root."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from mothership import config, envs, tester, testenv
from tests.test_connect import Setup

ME = os.getuid()
CREW = ME + 1                      # the sandbox user, made up: anyone but the owner


class Env(unittest.TestCase):
    """A folder as `./mothership testenv` leaves one, made by the tests' own user (here «root»)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name).resolve() / "envs" / "shop"
        (self.env / "bin").mkdir(parents=True)
        (self.env / "lib" / "site").mkdir(parents=True)
        (self.env / "bin" / "python").write_text("#!/bin/sh\n")
        (self.env / "bin" / "python").chmod(0o755)
        (self.env / "lib" / "site" / "pkg.py").write_text("x = 1\n")
        os.symlink("lib", self.env / "lib64")                    # a link inside it, as a virtualenv has
        os.symlink("../lib/site/pkg.py", self.env / "bin" / "pkg")
        for p in (self.env, self.env.parent, self.env / "bin", self.env / "lib", self.env / "lib" / "site"):
            p.chmod(0o755)
        self.addCleanup(self.tmp.cleanup)

    def check(self, sandbox=CREW, owners=(ME,)):
        return testenv.check(str(self.env), sandbox, set(owners))

    def test_a_sound_environment_passes(self):
        self.assertEqual(self.check(), "")

    def test_one_file_the_group_or_anyone_can_write_refuses_it(self):
        for path, mode in ((self.env / "lib" / "site" / "pkg.py", 0o664), (self.env / "lib" / "site", 0o777),
                           (self.env / "bin" / "python", 0o757)):
            path.chmod(mode)
            self.assertIn("can be written", self.check(), path)
            path.chmod(0o755 if path.is_dir() or path.name == "python" else 0o644)
        self.env.parent.chmod(0o775)                       # the folder above: the whole env could be swapped
        self.assertIn("can be written", self.check())

    def test_the_sandbox_users_own_file_refuses_it_whoever_the_caller_trusts(self):
        self.assertIn("belongs to another user", self.check(sandbox=ME, owners=(ME,)))
        self.assertIn("belongs to another user", self.check(owners=(ME + 7,)))

    def test_a_link_that_leaves_it_refuses_it(self):
        for target in ("/usr/bin/python3", "../../../etc/passwd", "../../shop-other/bin/python"):
            os.symlink(target, self.env / "bin" / "python3")
            self.assertIn("leaves the environment", self.check(), target)
            (self.env / "bin" / "python3").unlink()

    def test_a_link_for_the_whole_folder_or_no_bin_refuses_it(self):
        os.symlink(self.env, self.env.parent / "alias")
        self.assertIn("is a link", testenv.check(str(self.env.parent / "alias"), CREW, {ME}))
        self.assertIn("no bin/", testenv.check(str(self.env / "lib"), CREW, {ME}))
        self.assertIn("no test environment", testenv.check(str(self.env / "missing"), CREW, {ME}))
        for bad in ("relative/env", "/a/../etc", "/a b"):
            self.assertIn("not a full, plain path", testenv.check(bad, CREW, {ME}))

    def test_a_fifo_or_too_many_files_refuses_it(self):
        os.mkfifo(self.env / "lib" / "pipe")
        self.assertIn("not a file, a folder or a link", self.check())
        (self.env / "lib" / "pipe").unlink()
        self.assertIn("more than", testenv.check(str(self.env), CREW, {ME}, limit=3))


class Requirements(unittest.TestCase):
    def test_a_plain_name_and_an_exact_version_only(self):
        for good, got in (("pytest==8.3.3", "pytest==8.3.3"), ("Django[argon2]==5.1.4  # the web", "Django[argon2]==5.1.4"),
                          ("# a comment", ""), ("", ""), ("zope.interface==7.1.1", "zope.interface==7.1.1")):
            self.assertEqual(testenv.requirement(good), got)
        for bad in ("-r other.txt", "--index-url https://evil.example/simple", "-e .", "--extra-index-url x", "./pkg",
                    "pkg @ https://evil.example/pkg.whl", "git+https://github.com/x/y", "https://evil.example/p.tar.gz",
                    "requests>=2", "requests", "requests==2.0; python_version<'3'", "requests==2.0 --hash=sha256:ab",
                    "--trusted-host evil.example", "/abs/path.whl", "pkg==1.0\x00"):
            with self.assertRaises(ValueError, msg=bad):
                testenv.requirement(bad)


class Config(unittest.TestCase):
    def ship(self, env):
        return config.check({"ship": [{"name": "shop", "test_env": env}]})

    def test_a_folder_the_crew_can_see(self):
        cfg, problems = self.ship("/usr/local/lib/mothership-crew/envs/shop")
        self.assertEqual((problems, cfg["ships"][0]["test_env"]), ([], "/usr/local/lib/mothership-crew/envs/shop"))
        for bad, said in (("venv", "full path"), ("/srv/../etc", "full path"), ("/home/me/venv", "cannot be under /home"),
                          ("/opt/envs/shop", "cannot be under /opt"), ("/tmp/env", "cannot be under /tmp"),
                          ("/var/lib/mothership/x", "cannot be under /var/lib/mothership"), (3, "full path")):
            _, problems = self.ship(bad)
            self.assertTrue(problems and said in problems[0], (bad, problems))


class Command(Setup):
    """`./mothership testenv shop`, with root's commands played by the fake outside world."""

    def prepare(self):
        super().prepare()
        self.claude("1")
        src = self.root / "shop-src"
        src.mkdir()
        (src / "requirements.txt").write_text("# the app\nDjango==5.1.4\nrequests==2.32.3  # http\n")
        (src / "requirements-dev.txt").write_text("pytest==8.3.3\n")
        git = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "PATH": os.environ["PATH"],
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x.org"}
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "First"]):
            subprocess.run(["git", "-C", str(src), *args], check=True, env=git, capture_output=True)
        (src / "requirements.txt").write_text("not committed==1\n")        # the working checkout is never read
        text = (self.home / config.FILE).read_text().replace('name = "shop"\n', f'name = "shop"\nrepo = "{src}"\ntest = "pytest -q"\n')
        (self.home / config.FILE).write_text(text)
        self.said.clear()
        self.fake.calls.clear()
        self.fake.commands[("sudo", *envs.CLEAN)] = (0, "Django==5.1.4\nrequests==2.32.3\n", "")
        self.checked = {"ran": True, "ok": True, "why": ""}

        def checking(args, timeout=20):
            self.fake.calls.append(("run", tuple(args)))
            if "systemd-run" in args:
                self.asked = json.loads((self.place.queue / tester.CHECK).read_text())
                return 0, json.dumps(self.checked) + "\n", ""
            return 0, "Django==5.1.4\n", ""
        self.fake.run = checking
        self.fake.uid = ME + 1                         # the sandbox user is not the owner (testenv.check asks)
        played, self.drafted = self.fake.interactive, None

        def as_root(args):
            cmd = list(args[1:])
            if "venv" in cmd:                          # the virtualenv, made
                (Path(cmd[-1]) / "bin").mkdir(parents=True, exist_ok=True)
            if "-r" in cmd:                            # pip install: what it was given to read
                self.drafted = Path(cmd[cmd.index("-r") + 1]).read_text().split()
            if cmd[:2] == ["mv", "-T"]:                # the new environment put in place
                (Path(cmd[-1]) / "bin").mkdir(parents=True, exist_ok=True)
                for p in (Path(cmd[-1]), Path(cmd[-1]) / "bin"):
                    p.chmod(0o755)
            return played(args)
        self.fake.interactive = as_root

    def build(self, *files, adds=(), **kw):
        self.said.clear()
        code = envs.run(self.home, self.fake, self.said.append, "shop", list(files), list(adds), **kw)
        return code, "\n".join(self.said)

    def test_it_builds_from_the_committed_files_as_root_and_checks_as_the_sandbox_user(self):
        code, said = self.build("requirements.txt", "requirements-dev.txt")
        self.assertEqual(code, 0, said)
        env = envs.target(self.place, "shop")
        new = env.parent / ".shop.new"
        ran = self.sudo()
        self.assertIn(f"env -i PATH=/usr/bin:/bin HOME=/nonexistent LANG=C.UTF-8 /usr/bin/python3 -I -m venv --copies {new}", ran)
        pip = next(c for c in ran if " -m pip install " in c)
        for part in ("--isolated", "--only-binary=:all:", "--index-url https://pypi.org/simple", "--no-cache-dir"):
            self.assertIn(part, pip)
        self.assertIn(f"chown -R --no-dereference root:root {new}", ran)
        self.assertIn(f"chmod -R a-w,a+rX {new}", ran)
        self.assertIn(f"mv -T {new} {env}", ran)
        self.assertLess(ran.index(next(c for c in ran if "pip uninstall" in c)), ran.index(f"mv -T {new} {env}"))
        self.assertEqual([c for c in self.fake.fed if c[0][-1].endswith("FROZEN.txt")][0][1], "Django==5.1.4\n")
        self.assertEqual((self.home / "setup").exists(), False)                       # the drafts are gone
        check = next(c for k, c in self.fake.calls if k == "run" and "systemd-run" in c)
        for prop in ("User=mothership-crew", "PrivateNetwork=yes", "IPAddressAllow=localhost", "ProtectSystem=strict"):
            self.assertIn(prop, check)
        self.assertEqual(self.asked, {"ship": "shop", "test": "pytest -q", "test_env": str(env)})
        self.assertFalse((self.place.queue / tester.CHECK).exists())
        self.assertIn(f'test_env = "{env}"', said)
        self.assertIn("The tests pass", said)

    def test_the_lines_read_are_the_committed_ones_and_each_is_checked(self):
        self.build(adds=["pytest==8.3.3"])
        self.assertEqual(self.drafted, ["Django==5.1.4", "requests==2.32.3", "pytest==8.3.3"])

    def test_a_requirement_with_a_url_an_option_or_a_range_builds_nothing(self):
        src = self.root / "shop-src"
        for line in ("pkg @ https://evil.example/pkg.whl", "--index-url https://evil.example/simple", "requests>=2", "-e ."):
            (src / "requirements-dev.txt").write_text(line + "\n")
            subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@x.org", "commit", "-qam", "x"],
                           check=True, capture_output=True, env={"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": "/dev/null"})
            self.fake.calls.clear()
            code, said = self.build("requirements-dev.txt")
            self.assertEqual(code, 1)
            self.assertIn("line 1", said)
            self.assertEqual(self.sudo(), [], line)
        code, said = self.build("../etc/passwd")
        self.assertIn("inside the repository", said)
        code, said = self.build(adds=["evil @ https://x.example/e.whl"])
        self.assertEqual(code, 1)

    def test_the_dry_run_shows_every_command_and_runs_none(self):
        self.fake.calls.clear()
        code, said = self.build(dry=True)
        self.assertEqual((code, [c for c in self.fake.calls if c[0] in ("interactive", "feed")]), (0, []))
        for there in ("DRY RUN", "venv --copies", "--only-binary=:all:", "pip uninstall", "systemd-run --wait"):
            self.assertIn(there, said)

    def test_a_failing_check_is_said_with_the_command_to_see_why(self):
        self.checked = {"ran": True, "ok": False, "why": ""}
        code, said = self.build()
        self.assertEqual(code, 1)
        self.assertIn("did not pass", said)

    def test_another_test_env_is_the_owners_to_build(self):
        text = (self.home / config.FILE).read_text().replace('test = "pytest -q"\n', 'test = "pytest -q"\ntest_env = "/usr/lib/node-env"\n')
        (self.home / config.FILE).write_text(text)
        code, said = self.build()
        self.assertEqual((code, self.sudo()), (1, []))
        self.assertIn("builds only", said)
        code, said = self.build(only_check=True)                  # … but checks it the way the crew will use it
        self.assertEqual(code, 1)
        self.assertIn("not sound: there is no test environment at /usr/lib/node-env", said)


if __name__ == "__main__":
    unittest.main()
