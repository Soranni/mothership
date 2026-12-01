"""`./mothership claude`: the setup from the first question to the drill, its dry run, --off and
--remove; the run's unit; what `doctor`, `status`, `stop`, `start` and `usage` say about the crew."""

import contextlib
import io
import json
import os
import shutil
import stat
import time
import unittest
from pathlib import Path

from mothership import cli, connect, crew, doctor, runner, sandbox, status, workshop
from tests.test_clerk import Crew
from tests.world import CONFIG

TOKEN = "sk-ant-oat01-" + "T0ken_" * 12
KEY = "sk-ant-api03-" + "K3y-" * 20
HELP = "Usage: claude [options]\n" + "\n".join(f"  {flag} <value>" for flag in sandbox.FLAGS)


class Setup(Crew):
    """A Linux machine with systemd and sudo, made up: `install`, `tee` and the run's unit are
    played by the fake outside world, in the test's own folders."""
    config = CONFIG

    def prepare(self):
        self.fake.place = self.place = crew.Place(self.root / "var", self.root / "etc", self.root / "lib")
        self.fake.paths.add("/run/systemd/system")
        Path(self.access).touch()
        self.fake.uid = None                                   # no sandbox user yet
        self.fake.commands = {(str(self.place.agent), "--version"): (0, "2.1.311 (Claude Code)\n", ""),
                              (str(self.place.agent), "--help"): (0, HELP, ""),
                              ("id", "-nG"): (0, crew.USER + "\n", ""),
                              ("systemctl", "is-active", "mothership-run@lookout.timer"): (0, "active\n", "")}
        self.systemd = self.root / "systemd"
        self.systemd.mkdir()
        self.addCleanup(setattr, sandbox, "SYSTEMD", sandbox.SYSTEMD)
        sandbox.SYSTEMD = self.systemd
        self.said, self.answers = [], []
        self.fake.interactive = self.as_root
        self.fake.feed = self.tee
        self.fake.on_sleep = self.the_run
        self.verdict_of = lambda inc: self.verdict(inc, level=4, evidence=[connect.DRILL_LINES[0]], **{"class": "noise", "fixable": "no"})
        self.result = {}

    # --- root's commands, played

    def as_root(self, args):
        args = list(args)
        self.fake.calls.append(("interactive", tuple(args)))
        self.assertEqual(args[0], "sudo")
        cmd = args[1:]
        if cmd[0] == "useradd":
            self.fake.uid = os.getuid()
        elif cmd[:2] == ["install", "-d"]:
            path = Path(cmd[-1])
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(int(cmd[cmd.index("-m") + 1], 8))
        elif cmd[0] == "install":
            src, dst = cmd[-2], Path(cmd[-1])
            if dst.exists():
                dst.chmod(0o600)
            dst.write_bytes(b"#!/bin/sh\n" if src == sandbox.ROOT_AGENT else b"" if src == "/dev/null" else Path(src).read_bytes())
            dst.chmod(int(cmd[cmd.index("-m") + 1], 8))
        elif cmd[0] == "rm":
            for path in (c for c in cmd[1:] if c.startswith("/")):
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else Path(path).unlink(missing_ok=True)
        elif cmd[0] == "userdel":
            self.fake.uid = None
        return 0

    def tee(self, args, data):
        self.fake.calls.append(("feed", tuple(args)))
        self.fake.fed.append((tuple(args), data))
        path = Path(args[-1])
        path.chmod(0o600)
        path.write_text(data)
        return 0

    def the_run(self):
        """The run's unit, played: it claims the job, and a sleep later leaves its result."""
        for job in self.place.queue.glob("*.json"):
            run = int(job.stem)
            if not (self.place.results / f"{run}.claim").exists():
                (self.place.results / f"{run}.claim").write_text("x")
                self.fake.active.add("mothership-run@lookout.service")
                self.case = {str(p.relative_to(self.place.cases)): p.read_text() for p in self.place.cases.rglob("*.txt")}
            else:
                data = {"cost_usd": 0.07, **self.result}
                self.write_result(run, data.pop("output", self.verdict_of(json.loads(job.read_text())["incidents"][0])), **data)
                self.fake.active.clear()

    # --- the command

    def claude(self, *answers, typed=(TOKEN,), **kw):
        self.answers, self.fake.typed = list(answers), list(typed)
        code = connect.run(self.home, self.fake, lambda prompt: self.answers.pop(0) if self.answers else "", self.said.append, **kw)
        return code, "\n".join(self.said)

    def sudo(self):
        return [" ".join(c[1][1:]) for c in self.fake.calls if c[0] in ("interactive", "feed")]

    def mode(self):
        return self.cfg()["mode"]


class Connect(Setup):
    def test_the_whole_setup_ends_with_a_drill_and_only_then_the_mode(self):
        code, said = self.claude("1")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.mode(), "lookout")
        ran = self.sudo()
        order = [next(i for i, c in enumerate(ran) if c.startswith(start)) for start in (
            "useradd --system", "install -d -m 751", "install -d -m 3770", f"install -m 644 -o root -g root {sandbox.source('runner.py')}",
            "-H env CLAUDE_INSTALL_ALLOW_SUDO=1 bash", f"install -m 755 -o root -g root {sandbox.ROOT_AGENT}",
            "install -m 644 -o root -g root " + str(self.home / "setup" / "mothership-run@.service"), "systemctl daemon-reload",
            "install -m 600 -o root -g root /dev/null", "tee ", "systemctl enable --now mothership-run@lookout.timer")]
        self.assertEqual(order, sorted(order))
        self.assertIn(f"useradd --system --user-group --home-dir {self.place.home} --no-create-home --shell /usr/sbin/nologin mothership-crew", ran)
        self.assertEqual(self.fake.fed, [(("sudo", "tee", str(self.place.credential)), f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n")])
        self.assertIn("It worked.", said)
        self.assertIn("class noise, confidence high", said)
        self.assertIn("Cost: $0.07", said)
        self.assertEqual(self.fake.sent, [])                        # a drill's report goes to nobody's phone
        self.assertEqual(self.incidents(), [])                      # … and its incident into no real ledger
        self.assertEqual([(r["ship"], r["state"], r["cost_usd"]) for r in self.rows("select * from runs")], [("drill", "done", 0.07)])
        self.assertIn("made-up line 1 of 2", self.case["1/incident-1/samples.txt"])
        self.assertIn("DRILL", self.case["1/incident-1/incident.txt"])
        for folder in (self.place.results, self.place.cases, self.place.queue):
            self.assertEqual(list(folder.iterdir()), [])
        self.assertFalse((self.home / "setup").exists())
        self.assertEqual([p.name for p in self.home.glob("drill-*")], [])
        self.assertEqual([f for f in doctor.check(self.home, self.fake) if f[0] == doctor.BAD], [])

    def test_the_credential_is_never_said_shown_or_put_on_a_command_line(self):
        for choice, typed, name in (("1", TOKEN, "CLAUDE_CODE_OAUTH_TOKEN"), ("2", KEY, "ANTHROPIC_API_KEY")):
            self.said.clear()
            self.fake.calls.clear()
            code, said = self.claude("n", choice, typed=(typed,)) if self.place.credential.exists() else self.claude(choice, typed=(typed,))
            self.assertEqual(code, 0, said)
            self.assertNotIn(typed, said + json.dumps(self.fake.calls))
            self.assertNotIn(typed[:20], said + json.dumps(self.fake.calls))
            self.assertEqual(self.place.credential.read_text(), f"{name}={typed}\n")
            self.assertEqual(stat.S_IMODE(self.place.credential.stat().st_mode), 0o600)
        everywhere = "".join(p.read_text(errors="replace") for p in self.home.rglob("*") if p.is_file())
        self.assertNotIn(KEY, everywhere)                           # not in secrets.env, the config, the ledger or a draft
        self.assertNotIn(TOKEN, everywhere)

    def test_a_wrong_paste_is_refused_without_being_repeated(self):
        code, said = self.claude("1", typed=("hunter2-not-a-token", KEY, ""))
        self.assertEqual(code, 1)
        self.assertIn("does not look like a subscription token", said)
        self.assertIn("it looks like an API key (choice 2)", said)
        for secret in ("hunter2", KEY):
            self.assertNotIn(secret, said)
        self.assertEqual(self.sudo(), [])                           # nothing was done as root
        self.assertEqual(self.mode(), "watch")
        self.assertEqual(self.claude("")[0], 1)                     # Enter: stops

    def test_the_text_offers_both_and_decides_nothing(self):
        _, said = self.claude("")
        for there in ("A subscription token", "An API key", "the route Anthropic\n     documents for automated use", "decides nothing for you"):
            self.assertIn(there, said)

    def test_a_drill_that_fails_leaves_watch_mode(self):
        for result, why in (({"ok": False, "error": "credential refused", "output": None}, "credential refused"),
                            ({"output": {"verdicts": [{"incident": 1, "level": 9}]}}, "form refused"),
                            ({"output": {"verdicts": [{"incident": 1, "level": 2, "class": "noise", "confidence": "high", "summary": "s",
                                                       "cause": "c", "fixable": "no", "evidence": ["a line it made up"]}]}}, "form refused")):
            self.result = result
            self.said.clear()
            code, said = self.claude("1") if not self.place.credential.exists() else self.claude("y")
            self.assertEqual(code, 1)
            self.assertIn(why, said)
            self.assertIn("The Lookout is NOT turned on", said)
            self.assertEqual(self.mode(), "watch")
        self.assertEqual(self.fake.sent, [])

    def test_a_run_that_never_starts_is_said_after_five_minutes(self):
        self.fake.on_sleep = None
        code, said = self.claude("1")
        self.assertEqual(code, 1)
        self.assertIn("No run started within five minutes", said)
        self.assertEqual((self.mode(), list(self.place.queue.iterdir())), ("watch", []))

    def test_a_sandbox_that_is_not_right_starts_no_run(self):
        self.fake.commands[("id", "-nG")] = (0, "mothership-crew docker\n", "")
        code, said = self.claude("1")
        self.assertEqual(code, 1)
        self.assertIn("is in the group docker", said)
        self.assertEqual(self.fake.fed, [])                         # stopped before the credential was stored
        self.fake.commands[("id", "-nG")] = (0, "mothership-crew\n", "")
        self.fake.commands[(str(self.place.agent), "--help")] = (0, "Usage: claude\n  --tools\n", "")
        code, said = self.claude("1")
        self.assertIn("does not know --restricted", said)
        self.assertNotIn("The drill", said)
        self.assertEqual(self.mode(), "watch")

    def test_a_command_that_fails_stops_everything_after_it(self):
        real = self.as_root
        self.fake.interactive = lambda args: 1 if "3770" in args else real(args)
        code, said = self.claude("1")
        self.assertEqual(code, 1)
        self.assertIn("That command failed", said)
        self.assertFalse(any("tee" in c or "runner.py" in c for c in self.sudo()))

    def test_running_it_again_keeps_what_is_there(self):
        self.assertEqual(self.claude("1")[0], 0)
        self.fake.calls.clear()
        self.said.clear()
        code, said = self.claude(yes=True)
        self.assertEqual(code, 0, said)
        ran = self.sudo()
        self.assertFalse(any(c.startswith(("useradd", "tee", "-H env")) for c in ran), ran)
        self.assertIn("install -d -m 3770", " ".join(ran))          # owners and modes are put right every time
        self.assertEqual(self.place.credential.read_text(), f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n")
        self.assertEqual(self.mode(), "lookout")

    def test_without_systemd_it_says_so_kindly_and_does_nothing(self):
        self.fake.paths.clear()
        code, said = self.claude("1")
        self.assertEqual(code, 1)
        self.assertIn("The crew needs Linux with systemd", said)
        self.assertIn("The watch works here", said)
        self.assertEqual(self.fake.calls[-1:], [("inspect", ("blog-test",))])      # nothing since the first pass

    def test_the_dry_run_prints_every_command_and_runs_none(self):
        self.fake.calls.clear()
        self.fake.paths.clear()                                     # also on a machine without systemd
        code, said = self.claude(dry=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.fake.typed, [TOKEN])                  # nothing was asked
        for there in ("DRY RUN", "$ sudo useradd --system", f"$ sudo install -d -m 3770 -o {os.environ.get('USER', '')}"[:30],
                      "$ sudo -H env CLAUDE_INSTALL_ALLOW_SUDO=1 bash", f"$ sudo tee {self.place.credential}",
                      "$ sudo systemctl enable --now mothership-run@lookout.timer", "The drill", "--remove"):
            self.assertIn(there, said)
        self.assertFalse(self.place.base.exists())
        self.assertEqual(self.mode(), "watch")

    def test_off_and_remove(self):
        self.assertEqual(self.claude("1")[0], 0)
        self.said.clear()
        self.assertEqual(connect.off(self.home, self.fake, self.said.append), 0)
        self.assertEqual(self.mode(), "watch")
        self.assertIn("systemctl disable --now mothership-run@lookout.timer", self.sudo())
        self.assertTrue(self.place.credential.exists())
        self.assertEqual(connect.remove(self.home, self.fake, lambda p: "n", self.said.append), 1)
        self.assertTrue(self.place.base.exists())
        self.assertEqual(connect.remove(self.home, self.fake, lambda p: "y", self.said.append), 0)
        ran = self.sudo()
        self.assertIn(f"rm -rf --one-file-system {self.place.etc} {self.place.base} {self.place.lib}", ran)
        self.assertEqual(ran[-1], "userdel mothership-crew")
        for gone in (self.place.base, self.place.etc, self.place.lib, self.systemd / "mothership-run@.service", self.home / "mirror"):
            self.assertFalse(gone.exists(), gone)
        self.assertTrue((self.home / "ledger.db").exists())
        self.assertIn("revoke the credential", "\n".join(self.said))

    def test_no_command_holds_a_shell_or_anything_but_fixed_words_and_our_own_paths(self):
        commands = [c for _, _, cs in sandbox.steps(self.place, "soran", self.home / "setup", have_user=False, install_agent=True) for c in cs]
        commands += sandbox.credential_steps(self.place) + sandbox.timer_steps(True) + sandbox.remove_steps(self.place, True)
        for command in commands:
            self.assertNotIn(command[0], ("sh", "bash", "eval"), command)
            self.assertFalse(any(c in part for part in command for c in ";|&$`\n*?"), command)
        with self.assertRaises(ValueError):
            sandbox.steps(self.place, "soran; rm -rf /", self.home, have_user=True, install_agent=False)
        with self.assertRaises(ValueError):
            sandbox.steps(self.place, "-o root", self.home, have_user=True, install_agent=False)

    def test_set_mode_changes_one_line_and_nothing_else(self):
        text = '# my ships\nmode = "watch"   # comment\n\n[[ship]]\nname = "a"\nlogs = { docker = ["mode"] }\n'
        (self.home / "mothership.toml").write_text(text)
        connect.set_mode(self.home, "lookout")
        self.assertEqual((self.home / "mothership.toml").read_text(), text.replace('"watch"', '"lookout"'))
        (self.home / "mothership.toml").write_text('[[ship]]\nname = "a"\n')
        connect.set_mode(self.home, "lookout")
        self.assertEqual((self.home / "mothership.toml").read_text(), 'mode = "lookout"\n[[ship]]\nname = "a"\n')


class Doctor(Setup):
    def bad(self):
        return "\n".join(f"{what} | {fix}" for state, what, fix in doctor.check(self.home, self.fake) if state == doctor.BAD)

    def test_each_part_of_the_sandbox_has_its_check_and_its_fix(self):
        self.assertEqual(self.claude("1")[0], 0)
        self.assertEqual(self.bad(), "")
        place = self.place
        for breakage, said in (
                (lambda: place.results.chmod(0o777), "folders are missing or have another owner or mode"),
                (lambda: place.agent.chmod(0o777), "the agent program is not at"),
                (lambda: place.agent.unlink(), "the agent program is not at"),
                (lambda: (place.lib / "runner.py").write_text("# an old version\n"), "root's copy of the runner differs"),
                (lambda: (place.lib / "roles" / "lookout.md").chmod(0o666), "can be written by someone other than root"),
                (lambda: place.credential.chmod(0o644), "is not root's alone"),
                (lambda: place.credential.write_text(""), "the credential file is empty"),
                (lambda: place.credential.unlink(), "no credential is stored"),
                (lambda: (place.net / "hosts").write_text("10.0.0.5 api.anthropic.com\n"), "outside the model API's range"),
                (lambda: (self.systemd / "mothership-run@.service").write_text("[Service]\nUser=root\n"), "is not the one this version writes"),
                (lambda: (self.systemd / "mothership-run@.timer").unlink(), "unit is not installed"),
                (lambda: self.fake.commands.update({("systemctl", "is-active", "mothership-run@lookout.timer"): (3, "inactive\n", "")}), "timer is off"),
                (lambda: self.fake.commands.update({("id", "-nG"): (0, "mothership-crew sudo\n", "")}), "is in the group sudo"),
                (lambda: setattr(self.fake, "uid", None), "there is no sandbox user")):
            self.assertEqual(self.claude("1", yes=True)[0], 0, said)  # put right again by the same command
            self.fake.uid = os.getuid()
            self.assertEqual(self.bad(), "", said)
            breakage()
            found = self.bad()
            self.assertIn(said, found)
            self.assertTrue("./mothership claude" in found or "sudo " in found, found)
            self.fake.commands[("id", "-nG")] = (0, "mothership-crew\n", "")
            self.fake.commands[("systemctl", "is-active", "mothership-run@lookout.timer")] = (0, "active\n", "")

    def test_watch_mode_without_the_crew_is_a_note_and_lookout_without_it_a_problem(self):
        found = doctor.check(self.home, self.fake)
        self.assertIn("the crew is not set up", " ".join(what for state, what, _ in found if state == doctor.NOTE))
        self.write_config(CONFIG.replace('mode = "watch"', 'mode = "lookout"'))
        self.assertIn("there is no sandbox user", self.bad())
        self.fake.paths.clear()
        self.assertIn("the crew needs Linux with systemd", self.bad())

    def test_a_changed_address_and_a_stop_are_notes(self):
        self.assertEqual(self.claude("1")[0], 0)
        self.fake.addresses = ["160.79.105.77"]
        self.place.stop.touch()
        notes = " ".join(what for state, what, _ in doctor.check(self.home, self.fake) if state == doctor.NOTE)
        self.assertIn("now resolves to another address", notes)
        self.assertIn("the crew is STOPPED", notes)

    def test_hosts_take_only_addresses_in_the_range(self):
        text = sandbox.hosts_text(["160.79.104.10", "160.79.105.20", "10.0.0.1", "8.8.8.8", "not an address", "::1"])
        self.assertEqual([line for line in text.splitlines() if line.endswith("api.anthropic.com")],
                         ["160.79.104.10 api.anthropic.com", "160.79.105.20 api.anthropic.com"])
        self.assertIn("160.79.104.10 api.anthropic.com", sandbox.hosts_text(["1.2.3.4"]))        # none usable: the published one


class Unit(unittest.TestCase):
    """The unit file is the sandbox. A change here is a change to what a fooled run can do."""

    def setUp(self):
        self.unit = sandbox.unit_text()
        self.lines = [line for line in self.unit.splitlines() if line and not line.startswith("#")]

    def value(self, key):
        return [line.split("=", 1)[1] for line in self.lines if line.startswith(key + "=")]

    def test_the_run_unit_keeps_its_sandbox(self):
        for line in ("User=mothership-crew", "Group=mothership-crew", "Type=exec", "UMask=0077", "NoNewPrivileges=yes",
                     "CapabilityBoundingSet=", "RestrictSUIDSGID=yes", "RestrictNamespaces=yes", "SystemCallFilter=@system-service",
                     "PrivateTmp=yes", "PrivateDevices=yes", "ProtectHome=yes", "ProtectSystem=strict", "ProtectProc=invisible",
                     "ProtectKernelTunables=yes", "ProtectControlGroups=yes", "LockPersonality=yes",
                     "EnvironmentFile=/etc/mothership/crew.env", "ConditionPathExists=!/var/lib/mothership/STOP",
                     "ExecStart=/usr/bin/python3 -I /usr/local/lib/mothership-crew/runner.py %i"):
            self.assertIn(line, self.lines)

    def test_a_run_writes_one_folder_and_reads_three(self):
        self.assertEqual(self.value("ReadWritePaths"), ["/var/lib/mothership/results"])
        self.assertEqual(self.value("ReadOnlyPaths"), ["/var/lib/mothership/queue /var/lib/mothership/cases /var/lib/mothership/mirror"])
        hidden = " ".join(self.value("InaccessiblePaths")).split()
        for path in ("/etc/mothership", "/root", "/opt", "/srv", "/var/lib/docker", "/run/docker.sock", "/var/log", "/etc/ssh"):
            self.assertIn("-" + path, hidden)
        self.assertTrue(all(p.startswith("-/") for p in hidden))           # each may be missing on a machine
        for path in hidden:                                                # … and none hides what a run needs
            for needed in ("/var/lib/mothership", "/usr/local/lib/mothership-crew", "/usr/bin", "/var/tmp"):
                self.assertFalse(needed.startswith(path[1:] + "/") or needed == path[1:], path)

    def test_a_run_reaches_the_model_api_and_not_even_loopback(self):
        self.assertEqual(self.value("IPAddressDeny"), ["any"])
        self.assertEqual(self.value("IPAddressAllow"), ["160.79.104.0/23"])
        self.assertNotIn("127.0.0", "\n".join(self.lines))
        self.assertNotIn("localhost", "\n".join(self.lines))
        self.assertEqual(self.value("RestrictAddressFamilies"), ["AF_UNIX AF_INET AF_INET6"])

    def test_a_run_has_no_resolver(self):
        self.assertIn("TemporaryFileSystem=/run/systemd/resolve:ro", self.lines)
        self.assertIn("BindReadOnlyPaths=/var/lib/mothership/net/hosts:/etc/hosts", self.lines)
        self.assertIn("BindReadOnlyPaths=/var/lib/mothership/net/resolv.conf:/run/systemd/resolve/stub-resolv.conf", self.lines)
        self.assertIn("-/run/dbus/system_bus_socket", " ".join(self.value("InaccessiblePaths")))
        self.assertIn("nameserver 192.0.2.1", sandbox.RESOLV)

    def test_the_bubblewrap_probe_has_every_rule_of_the_engineers_unit(self):
        probe = sandbox.probe_command()
        props = [probe[i + 1] for i, part in enumerate(probe) if part == "-p"]
        for key, value in sandbox.HARDENING + sandbox.BWRAP_UNIT:
            if key not in ("SystemCallFilter",):
                self.assertTrue(any(p.startswith(f"{key}=") for p in props), key)
        self.assertIn("RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK", props)   # bubblewrap's loopback
        self.assertIn("SystemCallFilter=@system-service @mount", props)
        self.assertIn("IPAddressDeny=any", props)
        self.assertIn("RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK", sandbox.shell_text(True).splitlines())
        self.assertNotIn("AF_NETLINK", sandbox.shell_text(False))       # without bubblewrap, no netlink
        self.assertIn("ProtectHostname=no", props)                       # it covers a part of /proc: no new /proc for bubblewrap
        self.assertIn("ProtectHostname=no", sandbox.shell_text(True).splitlines())

    def test_the_unit_outlasts_the_agent(self):
        self.assertEqual(self.value("RuntimeMaxSec"), ["25min"])
        self.assertLess(max(role["minutes"] for name, role in runner.ROLES.items() if name != "engineer"), 25)
        shell = sandbox.shell_text(True).splitlines()
        self.assertIn("RuntimeMaxSec=40min", shell)        # the Engineer: 30 minutes, then the copy and the patch
        self.assertGreater(40, runner.ROLES["engineer"]["minutes"] + 5)
        self.assertIn("RuntimeMaxSec=15min", sandbox.test_unit_text().splitlines())    # the tests: workshop.TEST_MINUTES, and the copy
        self.assertGreater(15, workshop.TEST_MINUTES + 2)
        self.assertIn("OnCalendar=*:*:20", sandbox.timer_text())

    def test_the_runner_and_the_unit_agree_on_every_path(self):
        place = crew.Place()
        self.assertEqual((runner.BASE, runner.AGENT), (place.base, place.agent))
        paths = runner.Paths()
        self.assertEqual((paths.queue, paths.results, paths.cases, paths.mirror, paths.stop, paths.tested),
                         (place.queue, place.results, place.cases, place.mirror, place.stop, place.tested))
        self.assertEqual(set(crew.ROLES), set(runner.ROLES))
        for name in sandbox.RUNNER_FILES:
            self.assertTrue(sandbox.source(name).is_file(), name)
        self.assertIn("tester.py", sandbox.RUNNER_FILES)


class SealedTestUnit(unittest.TestCase):
    """mothership-test.service: the Engineer's tests, after its run, with a loopback of their own."""

    def setUp(self):
        self.lines = [line for line in sandbox.test_unit_text().splitlines() if line and not line.startswith("#")]
        self.run_lines = [line for line in sandbox.unit_text().splitlines() if line and not line.startswith("#")]

    def value(self, key):
        return [line.split("=", 1)[1] for line in self.lines if line.startswith(key + "=")]

    def test_it_has_no_network_but_its_own_loopback(self):
        self.assertEqual(self.value("PrivateNetwork"), ["yes"])
        self.assertEqual((self.value("IPAddressDeny"), self.value("IPAddressAllow")), (["any"], ["localhost"]))
        self.assertNotIn("160.79", "\n".join(self.lines))                          # not even the model API
        self.assertIn("TemporaryFileSystem=/run/systemd/resolve:ro", self.lines)   # no resolver of the machine's
        self.assertIn("-/run/dbus/system_bus_socket", " ".join(self.value("InaccessiblePaths")))

    def test_it_holds_no_credential_and_writes_nothing_that_outlives_it(self):
        self.assertEqual((self.value("EnvironmentFile"), self.value("ReadWritePaths")), ([], []))
        self.assertEqual(self.value("ReadOnlyPaths"), ["/var/lib/mothership/queue /var/lib/mothership/results /var/lib/mothership/mirror"])
        self.assertIn("-/var/lib/mothership/cases", " ".join(self.value("InaccessiblePaths")))
        self.assertEqual(self.value("StandardOutput"), ["append:/var/lib/mothership/tested"])     # opened by systemd, as root
        self.assertEqual(self.value("ExecStart"), ["/usr/bin/python3 -I /usr/local/lib/mothership-crew/tester.py"])

    def test_it_keeps_every_file_rule_of_the_runs_unit(self):
        for key, value in sandbox.HARDENING:
            self.assertIn(f"{key}={value}", self.lines)
        for line in self.run_lines:
            if line.startswith(("InaccessiblePaths=-/etc", "InaccessiblePaths=-/mnt", "InaccessiblePaths=-/var", "User=", "Group=",
                                "ProtectProc=", "UMask=", "RestrictAddressFamilies=")):
                self.assertIn(line, self.lines)

    def test_it_starts_after_the_engineers_unit_has_stopped_and_only_for_a_patch(self):
        for wrap in (True, False):
            self.assertIn(f"OnSuccess={crew.TEST_UNIT}", sandbox.shell_text(wrap).splitlines())
        self.assertIn("ConditionPathExistsGlob=/var/lib/mothership/results/*.patch", self.lines)
        self.assertIn("ConditionPathExists=!/var/lib/mothership/STOP", self.lines)
        self.assertNotIn("[Install]", sandbox.test_unit_text())                     # nothing else starts it

    def test_remove_takes_it_away(self):
        place = crew.Place()
        flat = [" ".join(c) for c in sandbox.remove_steps(place, True)]
        self.assertIn(f"systemctl stop {crew.TEST_UNIT}", flat)
        self.assertTrue(any(str(sandbox.test_unit_file()) in c and c.startswith("rm -f") for c in flat))


class Commands(Crew):
    def cli(self, *argv):
        said = io.StringIO()
        real = (os.environ.get("MOTHERSHIP_HOME"), cli.outside.Outside)
        os.environ["MOTHERSHIP_HOME"] = str(self.home)
        place = self.place

        class Here(real[1]):
            def __init__(self, *a):
                super().__init__(*a)
                self.place = place
        cli.outside.Outside = Here
        try:
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                code = cli.main(list(argv))
        finally:
            cli.outside.Outside = real[1]
            os.environ.pop("MOTHERSHIP_HOME") if real[0] is None else os.environ.__setitem__("MOTHERSHIP_HOME", real[0])
        return code, said.getvalue()

    def test_stop_and_start(self):
        self.incident()
        code, said = self.cli("stop")
        self.assertEqual(code, 0)
        self.assertIn("no new run starts", said)
        self.assertTrue(self.place.stop.exists())
        self.assertIsNone(self.decide())
        self.assertIn("STOPPED", self.cli("status")[1])
        self.assertIn("The crew is STOPPED", self.cli("usage")[1])
        self.assertEqual(self.cli("start")[0], 0)
        self.assertIsNotNone(self.decide())
        self.assertEqual([e["text"][:24] for e in self.events("crew")][:2], ["The crew is stopped: by ", "The crew may go on: star"])

    def test_stop_without_the_crew_says_there_is_nothing_to_stop(self):
        shutil.rmtree(self.place.base)
        code, said = self.cli("stop")
        self.assertEqual(code, 0)
        self.assertIn("nothing to stop", said)

    def test_status_and_usage_show_the_crew(self):
        self.spend(1.25, at=time.time() - 5)                           # the commands go by the real clock
        inc = self.incident()
        run = self.decide()
        _, said = self.cli("status")
        self.assertIn("Crew · the lookout is about to start on shop #1 · today $1.25 of $4.00 · this week $1.25 of $15.00", said)
        self.assertIn("capture failed for order 4411", said)           # an incident being investigated is still shown
        _, said = self.cli("usage")
        self.assertIn("Today      $1.25 of $4.00", said)
        self.complete(run, self.verdict(inc, needs=["Ask the provider."], noise_rule={"contains": "capture failed", "reason": "known"}))
        _, said = self.cli("incident", str(inc))
        for there in ("THE LOOKOUT'S VERDICT", "bug-ours · confidence high", "waits for: owner", "cause: A missing check.",
                      "for you: Ask the provider.", "it proposes to count lines holding this as noise (known):", "[reported]"[:0]):
            self.assertIn(there, said)

    def test_watch_mode_status_has_no_crew_line(self):
        self.write_config(CONFIG)
        self.assertNotIn("Crew ·", self.cli("status")[1])
        self.assertIn("The crew is off (watch mode)", self.cli("usage")[1])

    def test_claude_on_this_machine_without_systemd_is_kind(self):
        if os.path.exists("/run/systemd/system"):
            self.skipTest("this machine has systemd")
        code, said = self.cli("claude")
        self.assertEqual(code, 1)
        self.assertIn("The crew needs Linux with systemd", said)
        code, said = self.cli("claude", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("$ sudo useradd", said)

    def test_the_status_line_function(self):
        db = self.db()
        self.assertIn("the Lookout is waiting", status.crew_line(db, self.cfg(), self.fake.t, status.Paint(False)))
        db.close()


if __name__ == "__main__":
    unittest.main()


class ReviewSandbox(unittest.TestCase):
    """The outside review of 26 Nov: what the units and the runner must hold."""

    def test_every_unit_has_an_empty_run_and_its_own_shm_and_ipc(self):
        for text in (sandbox.unit_text(), sandbox.test_unit_text()):
            lines = text.splitlines()
            for line in ("TemporaryFileSystem=/run:ro", "TemporaryFileSystem=/dev/shm:mode=1777,size=256M,nosuid,nodev,noexec",
                         "PrivateIPC=yes", "RemoveIPC=yes"):
                self.assertIn(line, lines)

    def test_the_result_is_the_runners_stdout_kept_by_systemd(self):
        place = crew.Place()
        self.assertIn(f"StandardOutput=append:{place.ran}", sandbox.unit_text().splitlines())

    def test_the_apparmor_profile_names_the_crews_own_bubblewrap_only(self):
        text = sandbox.apparmor_text()
        self.assertIn(f"profile mothership-bwrap {crew.Place().bwrap} ", text)
        self.assertNotIn("/usr/bin/bwrap", text)
        self.assertIn(str(crew.Place().bwrap), sandbox.probe_command())

    def test_the_engineers_tools_are_kept_out_of_proc_and_the_credential_comes_last(self):
        deny = runner.settings(True)["permissions"]["deny"]
        for rule in ("Read(//proc/**)", "Grep(//proc/**)", "Glob(//proc/**)", "Grep(//etc/mothership/**)"):
            self.assertIn(rule, deny)
        env = runner.environment({"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-x", "OTHER": "y"}, Path("/tmp/h"), shell=True)
        self.assertEqual(list(env)[-1], "CLAUDE_CODE_OAUTH_TOKEN")
        self.assertNotIn("OTHER", env)
        self.assertTrue(env["PATH"].startswith(str(runner.BIN) + ":"))

    def test_what_git_reads_from_the_tree_is_the_codes_own(self):
        import tempfile
        root = Path(tempfile.mkdtemp())
        code, tree = root / "code", root / "tree"
        (code / "app").mkdir(parents=True)
        (code / ".gitignore").write_text("__pycache__/\n")
        (tree / "app" / "sub" / ".git").mkdir(parents=True)
        (tree / ".gitignore").write_text("*\n")                       # hides everything from the patch
        (tree / "app" / ".gitattributes").write_text("* binary\n")
        (tree / "app" / ".gitignore").write_text(".gitattributes\n")
        workshop.own_git_files(code, tree)
        self.assertEqual((tree / ".gitignore").read_text(), "__pycache__/\n")
        self.assertFalse((tree / "app" / ".gitattributes").exists() or (tree / "app" / ".gitignore").exists())
        self.assertFalse((tree / "app" / "sub" / ".git").exists())
