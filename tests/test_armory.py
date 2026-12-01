"""`./mothership claude --fixes`: the token, the ships' CI, bubblewrap and its probe, the
Engineer's unit, the dry run and --off; what doctor says; `./mothership fix`."""

import contextlib
import io
import os
import stat
from pathlib import Path

from mothership import armory, ciguard, cli, config, crew, doctor, sandbox
from tests.test_connect import Setup
from tests.test_fixes import GUARDED, TOKEN, FakeHost, Hub, git


class Armory(Setup):
    def prepare(self):
        super().prepare()
        src = self.src = self.root / "shop-src"
        (src / ".github" / "workflows").mkdir(parents=True)
        (src / ".github" / "workflows" / "ci.yml").write_text(GUARDED)
        (src / "app.py").write_text("x = 1\n")
        git(src, "init", "-q", "-b", "main")
        git(src, "add", "-A")
        git(src, "commit", "-q", "-m", "First")
        git(src, "config", "user.name", "Ada Owner")
        git(src, "config", "user.email", "ada@example.org")
        git(src, "remote", "add", "origin", "git@github.com:acme/shop.git")
        self.hub = Hub(self.root)
        self.fake.code_host = lambda kind, token, owner, name: FakeHost(self.hub, token, owner, name)
        bwrap = self.root / "usr" / "bin" / "bwrap"                  # the machine's bubblewrap, made up
        bwrap.parent.mkdir(parents=True)
        bwrap.write_text("#!/bin/sh\n")
        self.addCleanup(setattr, sandbox, "BWRAP", sandbox.BWRAP)
        sandbox.BWRAP = str(bwrap)
        self.fake.paths.update({sandbox.BWRAP, sandbox.SOCAT})
        self.fake.commands[("systemctl", "is-active", "mothership-run@engineer.timer")] = (0, "active\n", "")
        self.fake.commands[("systemctl", "is-active", "mothership-run@gunner.timer")] = (0, "active\n", "")
        etc = self.root / "apparmor"
        etc.mkdir()
        for name, value in (("SHELL_UNIT", self.systemd / "mothership-run@engineer.service.d" / "shell.conf"),
                            ("APPARMOR", etc / "mothership-bwrap"), ("RESTRICTED_USERNS", str(self.root / "userns"))):
            self.addCleanup(setattr, sandbox, name, getattr(sandbox, name))
            setattr(sandbox, name, value)
        Path(sandbox.RESTRICTED_USERNS).write_text("1\n")
        self.fake.paths.add(sandbox.RESTRICTED_USERNS)
        self.probe_works = True
        played = self.fake.interactive

        def as_root(args):
            if args[1] == "systemd-run":
                self.fake.calls.append(("interactive", tuple(args)))
                return 0 if self.probe_works else 1
            if args[1] in ("apt-get", "dnf"):
                self.fake.calls.append(("interactive", tuple(args)))
                Path(sandbox.BWRAP).write_text("#!/bin/sh\n")
                self.fake.paths.update({sandbox.BWRAP, sandbox.SOCAT})   # the packages put them there
                return 0
            if args[1] == "apparmor_parser":
                self.fake.calls.append(("interactive", tuple(args)))
                return 0
            return played(args)
        self.fake.interactive = as_root

    def lookout(self):
        self.assertEqual(self.claude("1")[0], 0)
        text = (self.home / config.FILE).read_text().replace('name = "shop"\n', f'name = "shop"\nrepo = "{self.src}"\n')
        (self.home / config.FILE).write_text(text)
        self.said.clear()
        self.fake.calls.clear()

    def arm(self, *answers, typed=(TOKEN,), **kw):
        self.answers, self.fake.typed = list(answers), list(typed)
        code = armory.run(self.home, self.fake, lambda prompt: self.answers.pop(0) if self.answers else "", self.said.append, **kw)
        return code, "\n".join(self.said)


class Run(Armory):
    def test_the_token_the_ships_bubblewrap_the_unit_the_timers_and_then_full(self):
        self.lookout()
        code, said = self.arm()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.mode(), "full")
        self.assertIn("shop: acme/shop (into main); its CI skips crew branches", said)
        ran = self.sudo()
        for command in (f"install -m 644 -o root -g root {self.home}/setup/mothership-bwrap {sandbox.APPARMOR}",
                        f"apparmor_parser -r {sandbox.APPARMOR}", "systemctl enable --now mothership-run@engineer.timer",
                        "systemctl enable --now mothership-run@gunner.timer", "systemctl daemon-reload"):
            self.assertIn(command, ran)
        self.assertTrue(any(c.startswith("systemd-run --wait") and "User=mothership-crew" in c for c in ran))
        self.assertEqual(sandbox.SHELL_UNIT.read_text(), sandbox.shell_text(True))
        self.assertEqual(sandbox.test_unit_file().read_text(), sandbox.test_unit_text(self.place))
        self.assertEqual(stat.S_IMODE(self.place.tested.stat().st_mode), 0o640)       # yours; the sandbox's group reads it
        self.assertTrue((self.place.lib / "workshop.py").is_file() and (self.place.lib / "tester.py").is_file())
        secrets = self.home / config.SECRETS
        self.assertEqual(stat.S_IMODE(secrets.stat().st_mode), 0o600)
        self.assertIn(f"GITHUB_TOKEN={TOKEN}", secrets.read_text())
        self.assertNotIn(TOKEN, said + " ".join(ran))                 # never said, never on a command line
        self.assertTrue(self.cfg()["crew"]["bubblewrap"])
        problems = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "PROBLEM"]
        self.assertEqual(problems, [])

    def test_a_missing_bubblewrap_is_installed_from_the_systems_packages_on_a_yes(self):
        self.lookout()
        self.fake.paths.discard(sandbox.BWRAP)
        Path(sandbox.BWRAP).unlink()                                  # not installed
        self.fake.programs.add("apt-get")
        code, said = self.arm("")                                    # Enter: yes, install it
        self.assertEqual((code, self.mode()), (0, "full"), said)
        self.assertIn("apt-get install -y bubblewrap socat", self.sudo())
        self.assertTrue(self.cfg()["crew"]["bubblewrap"])
        self.assertEqual(sandbox.SHELL_UNIT.read_text(), sandbox.shell_text(True))

    def test_a_missing_socat_is_installed_with_bubblewrap_and_doctor_says_so(self):
        self.lookout()
        self.fake.paths.discard(sandbox.SOCAT)                      # bubblewrap is there, socat is not
        self.fake.programs.add("apt-get")
        code, said = self.arm("")
        self.assertEqual((code, self.mode()), (0, "full"), said)
        self.assertIn("apt-get install -y bubblewrap socat", self.sudo())
        self.fake.paths.discard(sandbox.SOCAT)
        problems = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "PROBLEM"]
        self.assertTrue(any("socat is not installed" in p for p in problems), problems)

    def test_a_no_to_installing_bubblewrap_asks_about_running_without_it(self):
        self.lookout()
        self.fake.paths.discard(sandbox.BWRAP)
        Path(sandbox.BWRAP).unlink()                                  # not installed
        self.fake.programs.add("dnf")
        code, said = self.arm("n", "n")
        self.assertEqual((code, self.mode()), (1, "lookout"))
        self.assertNotIn("dnf install -y bubblewrap socat", self.sudo())
        self.assertIn("can read the model credential", said)

    def test_without_bubblewrap_it_says_what_is_weaker_and_goes_on_only_on_a_yes(self):
        self.lookout()
        self.probe_works = False
        code, said = self.arm("n")
        self.assertEqual((code, self.mode()), (1, "lookout"))
        self.assertIn("can read the model credential", said)
        self.assertFalse(sandbox.SHELL_UNIT.exists())
        self.said.clear()
        code, said = self.arm("y", "y")
        self.assertEqual((code, self.mode()), (0, "full"))
        self.assertFalse(self.cfg()["crew"]["bubblewrap"])
        self.assertNotIn("RestrictNamespaces", sandbox.SHELL_UNIT.read_text())
        notes = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "note"]
        self.assertTrue(any("without bubblewrap" in n for n in notes))

    def test_the_sealed_test_unit_is_checked_and_an_old_systemd_is_refused(self):
        self.lookout()
        self.assertEqual(self.arm()[0], 0)
        sandbox.test_unit_file().write_text("[Service]\nPrivateNetwork=no\n")
        problems = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "PROBLEM"]
        self.assertTrue(any("sealed test unit" in p for p in problems), problems)
        self.fake.commands[("systemctl", "--version")] = (0, "systemd 245 (245.4-4ubuntu3)\n+PAM +AUDIT\n", "")
        problems = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "PROBLEM"]
        self.assertTrue(any("systemd 245" in p for p in problems), problems)
        self.said.clear()
        code, said = self.arm()
        self.assertEqual(code, 1)
        self.assertIn("needs systemd 249 or newer", said)

    def test_doctor_refuses_a_test_environment_the_sandbox_could_change(self):
        self.lookout()
        self.assertEqual(self.arm()[0], 0)
        env = self.root.resolve() / "envs" / "shop"
        self.addCleanup(setattr, config, "NOT_ENV", config.NOT_ENV)          # the test's folder may lie in /tmp
        config.NOT_ENV = tuple(p for p in config.NOT_ENV if not str(env).startswith(p + "/"))
        (env / "bin").mkdir(parents=True)
        for p in (env.parent, env, env / "bin"):
            p.chmod(0o755)
        text = (self.home / config.FILE).read_text().replace('name = "shop"\n', f'name = "shop"\ntest_env = "{env}"\n')
        (self.home / config.FILE).write_text(text)
        self.fake.uid = os.getuid() + 1                   # the sandbox user is not the owner
        found = doctor.check(self.home, self.fake)
        self.assertIn("shop: its test environment is root's and read-only", [what for state, what, _ in found if state == "ok"])
        (env / "bin" / "python").write_text("x")
        (env / "bin" / "python").chmod(0o666)
        problems = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "PROBLEM"]
        self.assertTrue(any("test environment is refused" in p and "can be written" in p for p in problems), problems)

    def test_a_token_of_the_wrong_kind_or_one_that_reaches_nothing_changes_nothing(self):
        self.lookout()
        code, said = self.arm(typed=("ghp_" + "a" * 36,))
        self.assertEqual((code, self.mode()), (1, "lookout"))
        self.assertIn("not a fine-grained token", said)
        code, said = self.arm(typed=("github_pat_" + "b" * 70,))
        self.assertEqual((code, self.mode()), (1, "lookout"))
        self.assertIn("does not reach acme/shop", said)
        self.assertFalse((self.home / config.SECRETS).exists())

    def test_the_lookout_comes_first(self):
        code, said = self.arm()
        self.assertEqual(code, 1)
        self.assertIn("./mothership claude", said)

    def test_the_dry_run_prints_every_command_and_runs_none(self):
        self.fake.calls.clear()
        code, said = self.arm(dry=True)
        self.assertEqual((code, self.fake.calls), (0, []))
        for there in ("DRY RUN", "Fine-grained tokens", "$ sudo systemd-run --wait", "apparmor_parser -r",
                      "$ sudo systemctl enable --now mothership-run@engineer.timer", "$ sudo install -m 644 -o root -g root"):
            self.assertIn(there, said)

    def test_off_turns_the_two_timers_off_and_keeps_the_lookout(self):
        self.lookout()
        self.arm()
        self.said.clear()
        self.assertEqual(armory.off(self.home, self.fake, self.said.append), 0)
        self.assertEqual(self.mode(), "lookout")
        self.assertIn("systemctl disable --now mothership-run@engineer.timer", self.sudo())
        self.assertNotIn("systemctl disable --now mothership-run@lookout.timer", self.sudo())

    def test_no_command_holds_a_shell(self):
        for command in (sandbox.probe_command(), *sandbox.timer_steps(True, crew.FIXERS), *sandbox.remove_steps(self.place, True, True)):
            self.assertNotIn(command[0], ("sh", "bash", "eval"))
            self.assertFalse(any(c in part for part in command for c in ";|&$`\n*?"), command)


class Doctor(Armory):
    def test_a_ship_whose_ci_would_run_a_crew_branch_is_named_with_the_line_to_add(self):
        self.lookout()
        self.arm()
        (self.src / ".github" / "workflows" / "ci.yml").write_text("on: push\njobs:\n  build:\n    runs-on: x\n")
        git(self.src, "commit", "-q", "-am", "unguarded")
        found = [(what, fix) for state, what, fix in doctor.check(self.home, self.fake) if state == "PROBLEM"]
        self.assertEqual(len(found), 1, found)
        self.assertIn("build", found[0][0])
        self.assertIn(ciguard.LINE, found[0][1])

    def test_an_origin_mothership_does_not_know_and_a_missing_identity(self):
        self.lookout()
        self.arm()
        git(self.src, "remote", "set-url", "origin", "https://gitlab.example/acme/shop.git")
        problems = " ".join(what for state, what, _ in doctor.check(self.home, self.fake) if state == "PROBLEM")
        self.assertIn("origin", problems)

    def test_a_token_without_full_mode_is_a_note(self):
        self.lookout()
        armory.write_secret(self.home, "GITHUB_TOKEN", TOKEN)
        notes = [what for state, what, _ in doctor.check(self.home, self.fake) if state == "note"]
        self.assertTrue(any("fixes are off" in n for n in notes))


class FixCommand(Armory):
    def test_the_owner_gives_the_go_ahead_from_the_command_line(self):
        self.lookout()
        self.arm()
        inc = self.incident(state="reported", wake=None, fixable="yes", **{"class": "bug-ours"})
        said, err = io.StringIO(), io.StringIO()
        old = os.environ.get("MOTHERSHIP_HOME")
        os.environ["MOTHERSHIP_HOME"] = str(self.home)
        try:
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["fix", str(inc)]), 0)
                self.assertEqual(cli.main(["fix", str(inc)]), 1)
                self.assertEqual(cli.main(["incident", str(inc)]), 0)
        finally:
            os.environ.pop("MOTHERSHIP_HOME") if old is None else os.environ.__setitem__("MOTHERSHIP_HOME", old)
        self.assertIn("the Engineer takes it", said.getvalue())
        self.assertIn("already under way", err.getvalue())
        self.assertIn("THE FIX", said.getvalue())
