"""The commands: init, doctor, alert, the owner's close/reopen/ignore, status, up and down, and the morning summary."""

import contextlib
import io
import os
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from mothership import alert, cli, config, discover, doctor, outside, service, status, summary
from tests.world import NOW, Base, append, blog, say, state

NOTIFY = '\n[notify]\nwebhook = "https://example.com/hook"\n'


def container(name, project="", folder=""):
    labels = {}
    if project:
        labels["com.docker.compose.project"] = project
    if folder:
        labels["com.docker.compose.project.working_dir"] = folder
    return {"Name": "/" + name, "Config": {"Labels": labels}, "State": {"Status": "running"}}


class ProposeOnARealServer(unittest.TestCase):
    """What the first run on a real machine got wrong."""

    def test_a_trial_beside_its_production_sibling_is_its_copy(self):
        found = {s["name"]: s for s in discover.propose([
            container("sl-api", "shop-production", "/srv/shop"), container("sl-test-api", "shop-staging", "/srv/shop"),
            container("a", "blog_prod"), container("b", "blog_dev"), container("c", "lone-staging"),
            container("d", "wiki-live"), container("e", "wiki-prod"), container("f", "wiki-test")], exists=lambda p: False)}
        self.assertEqual(found["shop-staging"]["copy_of"], "shop-production")
        self.assertEqual(found["blog_dev"]["copy_of"], "blog_prod")
        self.assertEqual(found["lone-staging"]["copy_of"], "")          # nothing to be a copy of
        self.assertEqual(found["wiki-test"]["copy_of"], "")             # two that could be the real one: not guessed
        self.assertEqual(found["shop-production"]["copy_of"], "")

    def test_the_checkout_may_be_above_the_compose_folder_but_never_the_root(self):
        has = lambda *gits: (lambda path: path in gits)
        self.assertEqual(discover.checkout("/opt/tracker/deploy", has("/opt/tracker/.git")), "/opt/tracker")
        self.assertEqual(discover.checkout("/opt/tracker", has("/opt/tracker/.git")), "/opt/tracker")
        self.assertEqual(discover.checkout("/a/b/c/d/e", has("/a/.git")), "")                 # too far up to be its own
        self.assertEqual(discover.checkout("/srv", has("/.git")), "")
        self.assertEqual(discover.checkout("", has()), "")


class Propose(unittest.TestCase):
    def test_one_ship_per_compose_project_and_one_per_loose_container(self):
        found = discover.propose([container("shop-api-1", "shop", "/srv/shop"), container("shop-web-1", "shop", "/srv/shop"),
                                  container("shop-test-api-1", "shop-test", "/srv/shop-test"), container("plex"),
                                  container("Blog_Staging"), container("blog")],
                                 exists=lambda path: path == "/srv/shop/.git")
        self.assertEqual([(s["name"], s["containers"], s["repo"], s["copy_of"]) for s in found], [
            ("blog", ["blog"], "", ""), ("blog_staging", ["Blog_Staging"], "", "blog"), ("plex", ["plex"], "", ""),
            ("shop", ["shop-api-1", "shop-web-1"], "/srv/shop", ""), ("shop-test", ["shop-test-api-1"], "", "shop")])

    def test_names_are_made_valid_and_unique_and_odd_containers_are_left_out(self):
        found = discover.propose([container("a", "My App!"), container("b", "my-app"), container("-rf"), container("c d"),
                                  {"Name": "/x", "Config": None}, {"no": "name"}, container("e", "x" * 80)], exists=lambda p: False)
        names = [s["name"] for s in found]
        self.assertEqual(len(set(names)), len(names))
        for name in names:
            self.assertRegex(name, config.NAME)
        self.assertEqual(sorted(c for s in found for c in s["containers"]), ["a", "b", "e", "x"])

    def test_what_init_writes_is_a_valid_config(self):
        ships = discover.propose([container("shop-api-1", "shop", '/srv/my "shop"'), container("shop-test-1", "shop-test")],
                                 exists=lambda p: True)
        text = discover.HEAD + "".join(discover.block(s) for s in ships) + discover.NOTIFY
        cfg, problems = config.check(tomllib.loads(text))
        self.assertEqual(problems, [])
        self.assertEqual([(s["name"], s["weight"], s["repo"], s["copy_of"]) for s in cfg["ships"]],
                         [("shop", "medium", '/srv/my "shop"', ""), ("shop-test", "low", "", "shop")])
        self.assertEqual(config.check(tomllib.loads(discover.HEAD + discover.EXAMPLE + discover.NOTIFY))[1], [])


def unit(name, program="/opt/app/bin/app", folder=""):
    return {"Id": name, "ExecStart": f"{{ path={program} ; argv[]={program} --serve ; ignore_errors=no }}",
            "WorkingDirectory": folder}


SERVICES = [unit("shop.service", "/usr/bin/node", "/srv/shop"), unit("shop-staging.service", "/srv/shop-staging/run"),
            unit("feeds@1.service", "/home/me/feeds/bin/feeds"), unit("tool.service", "/usr/local/bin/tool"),
            unit("nginx.service", "/usr/sbin/nginx"), unit("systemd-journald.service", "/usr/lib/systemd/systemd-journald"),
            unit("ssh.service", "/usr/sbin/sshd"), unit("getty@tty1.service", "/sbin/agetty"),
            unit("actions.runner.me-repo.box.service", "/home/runner/runsvc.sh", "/home/runner"),
            unit("mothership.service", "/home/me/mothership/mothership"), unit("docker.service", "/usr/bin/dockerd"),
            unit("cronicle.service", "/opt/cronicle/bin/run"), unit("bad$(id).service", "/opt/x/run"),
            unit("-rf.service", "/opt/x/run"), unit("x.socket", "/opt/x/run"), "not a dict", {"Id": 5}]


class Services(unittest.TestCase):
    """init proposes the running systemd services that look like apps of the owner's."""

    def test_only_apps_under_the_owners_folders_and_never_the_systems_own(self):
        self.assertEqual([s["unit"] for s in discover.app_services(SERVICES)],
                         ["cronicle.service", "feeds@1.service", "shop-staging.service", "shop.service", "tool.service"])
        self.assertEqual(discover.app_services(None), [])

    def test_a_service_becomes_a_journald_ship_with_its_repo_and_copy(self):
        ships = discover.propose([container("shop-api-1", "blog", "/srv/blog")], lambda path: path == "/srv/shop/.git",
                                 discover.app_services(SERVICES))
        found = {s["name"]: s for s in ships}
        self.assertEqual(found["shop"]["units"], ["shop.service"])
        self.assertEqual(found["shop"]["repo"], "/srv/shop")
        self.assertEqual(found["shop-staging"]["copy_of"], "shop")
        self.assertIn("feeds-1", found)
        text = discover.HEAD + "".join(discover.block(s) for s in ships) + discover.NOTIFY
        cfg, problems = config.check(tomllib.loads(text))
        self.assertEqual(problems, [])
        self.assertEqual(next(s for s in cfg["ships"] if s["name"] == "shop")["journald"], ["shop.service"])
        self.assertNotIn("restart = true", discover.block(found["shop"]))       # restart is for containers

    def test_the_person_at_the_terminal_picks_which_apps(self):
        ships = discover.propose([container("blog")], lambda p: False, discover.app_services(SERVICES))
        said = []
        self.assertEqual([s["name"] for s in ships], ["blog", "cronicle", "feeds-1", "shop-staging", "shop", "tool"])
        kept = discover.pick(ships, lambda prompt: "1, 3 6", said.append)
        self.assertEqual([s["name"] for s in kept], ["blog", "feeds-1", "tool"])
        self.assertIn("blog", said[1])                            # a container is offered like a service
        self.assertEqual(discover.pick(ships, lambda prompt: "0", said.append), [])
        alone = discover.pick(ships, lambda prompt: "4", said.append)
        self.assertEqual([(s["name"], s["copy_of"]) for s in alone], [("shop-staging", "")])   # its original is not kept
        self.assertEqual(len(discover.pick(ships, lambda prompt: "", said.append)), len(ships))
        self.assertEqual(len(discover.pick(ships, lambda prompt: "9 x", said.append)), len(ships))
        self.assertIn("all of them are kept", said[-1])

    def test_systemctl_show_is_read_block_by_block(self):
        listed = "shop.service loaded active running Shop\n-rf.service loaded active running X\n"
        shown = "Id=shop.service\nExecStart={ path=/opt/shop/run ; argv[]=/opt/shop/run }\nWorkingDirectory=\n\nId=b.service\nExecStart=\n"
        answers = {"list-units": (0, listed, ""), "show": (0, shown, "")}
        out = outside.Outside()
        asked = []
        def run(args, timeout=20):
            asked.append(args)
            return answers[args[1]]
        out.run = run
        self.assertEqual([s["Id"] for s in out.services()], ["shop.service", "b.service"])
        self.assertEqual(asked[1][-2:], ["--", "shop.service"])                 # a name like an option is never passed on
        out.run = lambda args, timeout=20: (127, "", "")
        self.assertIsNone(out.services())


class Init(Base):
    def setUp(self):
        super().setUp()
        self.fresh = self.root / "fresh"
        self.said: list[str] = []

    def init(self, answers=(), yes=False, folder=None):
        replies = iter(answers)
        return discover.init(folder or self.fresh, self.fake, lambda prompt: next(replies), self.said.append, yes)

    def test_with_docker_it_writes_ships_and_says_the_weight_is_medium(self):
        self.assertEqual(self.init(yes=True), 0)
        cfg = config.load(self.fresh)
        self.assertEqual(len(cfg["ships"]), 10)                 # the made-up machine's containers, none in a Compose project
        self.assertEqual({s["weight"] for s in cfg["ships"] if not s["copy_of"]}, {"medium"})
        self.assertEqual({s["weight"] for s in cfg["ships"] if s["copy_of"]}, {"low"})      # a test copy is quieter from the start
        self.assertEqual(next(s for s in cfg["ships"] if s["name"] == "blog-test")["copy_of"], "blog")
        self.assertIn('weight "medium"', "\n".join(self.said))
        self.assertEqual(os.stat(self.fresh).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(self.fresh / config.FILE).st_mode & 0o777, 0o600)

    def test_without_docker_it_writes_an_example_and_says_how_to_go_on(self):
        self.fake.docker = "missing"
        self.assertEqual(self.init(yes=True), 0)
        self.assertEqual(config.load(self.fresh)["ships"], [])
        text = (self.fresh / config.FILE).read_text()
        self.assertIn("journald", text)
        self.assertIn("files", text)
        self.assertIn("systemd service or plain log files", "\n".join(self.said))

    def test_it_never_writes_over_a_config_and_shows_what_is_new(self):
        before = (self.home / config.FILE).read_text()
        self.fake.states["newcomer"] = state("newcomer")
        self.assertEqual(self.init(yes=True, folder=self.home), 0)
        self.assertEqual((self.home / config.FILE).read_text(), before)
        said = "\n".join(self.said)
        self.assertIn("never writes over it", said)
        self.assertIn('logs = { docker = ["newcomer"] }', said)
        self.assertNotIn('"blog"', said)                        # already in a ship

    def test_the_one_question_saves_the_address_for_its_owner_only(self):
        self.assertEqual(self.init(answers=["", "1", "https://ntfy.sh/a-topic-nobody-guesses"]), 0)
        secrets = self.fresh / config.SECRETS
        self.assertEqual(secrets.read_text(), "NTFY=https://ntfy.sh/a-topic-nobody-guesses\n")
        self.assertEqual(os.stat(secrets).st_mode & 0o777, 0o600)
        self.assertEqual(list(config.load(self.fresh)["notify"]), ["ntfy"])
        self.assertNotIn("a-topic-nobody-guesses", "\n".join(self.said))

    def test_a_wrong_answer_saves_nothing_and_enter_means_none(self):
        self.assertEqual(self.init(answers=["", "2", "https://example.com/not-a-discord-hook"]), 0)
        self.assertFalse((self.fresh / config.SECRETS).exists())
        self.assertNotIn("not-a-discord-hook", "\n".join(self.said))
        self.assertEqual(discover.init(self.root / "other", self.fake, lambda prompt: "", self.said.append, False), 0)
        self.assertEqual(config.load(self.root / "other")["notify"], {})

    def test_running_apps_are_offered_and_the_answer_is_kept(self):
        self.fake.running_services = SERVICES

        def answer(prompt):
            if not prompt.startswith("Watch which"):
                return ""                                            # no notifier
            return " ".join(line.split()[0] for line in self.said if line.split()[1:2] in (["cronicle"], ["blog"]))
        self.assertEqual(discover.init(self.fresh, self.fake, answer, self.said.append, False), 0)
        names = {s["name"] for s in config.load(self.fresh)["ships"]}
        self.assertEqual(names, {"cronicle", "blog"})               # a container is left out like a service

    def test_none_picked_writes_the_example(self):
        self.assertEqual(self.init(answers=["0", ""]), 0)
        self.assertEqual(config.load(self.fresh)["ships"], [])
        self.assertIn("# [[ship]]", (self.fresh / config.FILE).read_text())

    def test_without_a_terminal_every_service_found_is_written(self):
        self.fake.running_services = SERVICES
        self.assertEqual(self.init(yes=True), 0)
        self.assertEqual(len(config.load(self.fresh)["ships"]), 15)

    def test_telegram_asks_for_its_two_values(self):
        self.init(answers=["", "4", "123456:" + "A" * 35, "-100123"])
        self.assertEqual(config.load(self.fresh)["notify"]["telegram"], {"token": "123456:" + "A" * 35, "chat": "-100123"})


FILES = """
timezone = "UTC"

[[ship]]
name = "site"
weight = "high"
logs = { files = ["ROOT/site.log", "ROOT/more/*.log"] }
critical_words = ["payment"]

[[ship]]
name = "site-test"
weight = "low"
copy_of = "site"
"""


class Doctor(Base):
    def prepare(self):
        Path(self.access).write_text("")

    def found(self, send=False):
        return doctor.check(self.home, self.fake, send)

    def bad(self, send=False):
        return [(what, fix) for state_, what, fix in self.found(send) if state_ == doctor.BAD]

    def test_a_healthy_machine_has_no_problem(self):
        self.assertEqual(self.bad(), [])

    def test_docker_this_user_may_not_use(self):
        self.fake.docker = "permission"
        [(what, fix)] = self.bad()
        self.assertIn("may not use it", what)
        self.assertIn("sudo usermod -aG docker", fix)

    def test_docker_missing_or_stopped(self):
        self.fake.docker = "missing"
        self.assertIn("not installed", self.bad()[0][0])
        self.fake.docker = "stopped"
        self.assertEqual(self.bad()[0][1], "sudo systemctl start docker")

    def test_a_container_that_is_not_there(self):
        del self.fake.states["shop-web"]
        [(what, fix)] = self.bad()
        self.assertEqual(what, "ship 'shop': there is no container called 'shop-web'")
        self.assertIn("docker ps -a", fix)

    def test_a_broken_config_lists_every_problem(self):
        self.write_config('mode = "auto"\n[[ship]]\nname = "shop"\nwieght = "high"\n')
        found = self.bad()
        self.assertEqual(len(found), 2)
        self.assertIn("did you mean 'weight'", found[1][0])
        self.assertIn("mothership.toml", found[1][1])

    def test_no_home_points_at_init(self):
        self.assertEqual(doctor.check(self.root / "nowhere", self.fake)[-1][2], "./mothership init")

    def test_files_and_journals(self):
        self.write_config('[[ship]]\nname = "site"\nlogs = { files = ["ROOT/site.log", "ROOT/none/*.log"], journald = ["a.service", "b.service", "c.service"] }\n'
                          'web = { nginx = "ROOT/access-missing.log" }\n')
        self.fake.units = {u: {"active": "active", "restarts": 0, "load": "loaded"} for u in ("a.service", "b.service")}
        self.fake.units["b.service"]["load"] = "not-found"
        self.fake.journal_trouble["c.service"] = "permission"
        found = self.found()
        bad = [what for s, what, _ in found if s == doctor.BAD]
        self.assertEqual(len(bad), 4, bad)
        self.assertTrue(any("site.log is not there" in b for b in bad))
        self.assertTrue(any("access-missing.log is not there" in b for b in bad))
        self.assertTrue(any("systemd knows no unit called 'b.service'" in b for b in bad))
        fix = next(fix for s, what, fix in found if "may not read the journal of 'c.service'" in what)
        self.assertIn("sudo usermod -aG systemd-journal", fix)
        self.assertTrue(any(s == doctor.NOTE and "matches no file right now" in what for s, what, _ in found))
        self.assertTrue(any(s == doctor.OK and "the journal of a.service is readable" in what for s, what, _ in found))

    def test_a_file_that_may_not_be_read(self):
        log = self.root / "site.log"
        log.write_text("x\n")
        log.chmod(0)
        self.write_config('[[ship]]\nname = "site"\nlogs = { files = ["ROOT/site.log"] }\n')
        if os.geteuid() != 0:                                   # root reads everything
            self.assertIn("may not read", self.bad()[0][0])

    def test_permissions_that_let_others_in(self):
        os.chmod(self.home, 0o755)
        os.chmod(self.home / "ledger.db", 0o644)
        (self.home / config.SECRETS).write_text("")
        os.chmod(self.home / config.SECRETS, 0o640)
        fixes = [fix for _, fix in self.bad()]
        self.assertEqual(fixes, [f"chmod 700 {self.home}", f"chmod 600 {self.home / config.SECRETS}", f"chmod 600 {self.home / 'ledger.db'}"])

    def test_notifiers_with_and_without_send(self):
        self.write_config(self.config + NOTIFY)
        self.assertEqual(self.bad(), [])
        self.assertEqual(self.fake.sent, [])                    # nothing is sent unless asked
        self.fake.send = lambda text, level: [("webhook", False, "it answered HTTP 404")]
        [(what, fix)] = self.bad(send=True)
        self.assertEqual(what, "webhook: the test message did not go out: it answered HTTP 404")
        self.assertIn("secrets.env", fix)
        self.assertIn("the last message did not go out", self.bad()[0][0])      # remembered for next time, and for status

    def test_the_service(self):
        self.fake.paths.add("/run/systemd/system")
        self.assertTrue(any(s == doctor.NOTE and "not installed" in what for s, what, _ in self.found()))
        self.fake.paths.add(str(service.SYSTEM))
        self.fake.commands[("systemctl", "is-active")] = (3, "inactive\n", "")
        self.assertEqual(self.bad()[0][1][:15], "./mothership up")
        self.fake.commands[("systemctl", "is-active")] = (0, "active\n", "")
        self.assertEqual(self.bad(), [])
        self.fake.t += 3600                                     # running, but no pass for an hour
        self.assertIn("no pass has finished", self.bad()[0][0])

    def test_restart_on_a_container_docker_restarts_itself_is_noted(self):
        self.write_config('[[ship]]\nname = "shop"\nrestart = true\nlogs = { docker = ["shop-api"] }\n')
        self.fake.states["shop-api"] = state("shop-api", policy="always")
        self.assertTrue(any(s == doctor.NOTE and "restart = true does nothing for shop-api" in what for s, what, _ in self.found()))

    def test_the_report_puts_the_fix_under_the_problem(self):
        text = doctor.report([(doctor.OK, "fine", ""), (doctor.BAD, "broken", "do this")])
        self.assertIn("PROBLEM  broken\n           fix: do this", text)
        self.assertIn("1 problem to fix", text)
        self.assertNotIn("\033", text)


class Alerts(Base):
    config = FILES

    def raise_(self, ship, what, message):
        cfg = self.cfg()
        db = self.db()
        try:
            return alert.raise_alert(db, self.fake, cfg, next(s for s in cfg["ships"] if s["name"] == ship), what, message, self.fake.t)
        finally:
            db.close()

    def test_down_on_a_high_ship_is_an_alarm_and_the_text_is_only_quoted(self):
        number, level, said = self.raise_("site", "down", "health check got no answer from @everyone token=hunter22abc")
        self.assertEqual((level, said), (1, f"S1 alarm for #{number} sent (fake)"))
        [inc] = self.incidents("site")
        self.assertEqual((inc["kind"], inc["title"]), ("alert", "health check got no answer from @everyone token=[hidden]"))
        message = self.fake.sent[0][0]
        self.assertIn("an alert says it is down", message.splitlines()[0])
        self.assertNotIn("hunter22abc", message)
        self.assertNotIn("@everyone", message)
        self.assertEqual(self.samples()[0]["source"], "alert")

    def test_the_same_alert_with_other_numbers_is_one_incident(self):
        first = self.raise_("site", "warning", "disk 91 % full")
        second = self.raise_("site", "warning", "disk 93 % full")
        self.assertEqual((first[0], first[1]), (second[0], 4))
        self.assertEqual(self.incidents("site")[0]["count"], 2)

    def test_levels_follow_the_ships_weight_and_its_critical_words(self):
        self.assertEqual(self.raise_("site", "error", "the nightly backup failed")[1], 2)
        self.assertEqual(self.raise_("site", "error", "the payment export failed")[1], 1)
        self.assertEqual(self.raise_("site-test", "error", "the nightly backup stopped early")[1], 3)
        self.assertEqual(self.raise_("site-test", "down", "no answer")[1], 2)
        self.assertEqual(self.raise_("site-test", "error", "the nightly backup failed")[1], 4)      # the same as on the ship it copies

    def test_an_ignored_alert_stays_quiet_until_it_is_reopened(self):
        number = self.raise_("site", "down", "no answer")[0]
        with self.write() as db:
            self.assertIn("noise from now on", alert.ignore(db, number, self.fake.t))
        self.assertEqual(self.raise_("site", "down", "no answer")[1:], (4, ""))
        self.assertEqual(self.incidents("site")[0]["state"], "noise")
        with self.write() as db:
            alert.reopen(db, number, self.fake.t)
        self.fake.t += 7 * 3600
        self.assertEqual(self.raise_("site", "down", "no answer")[1], 1)
        self.assertEqual(len(self.fake.sent), 2)

    def test_close_and_close_as_fixed(self):
        number = self.raise_("site-test", "error", "export failed")[0]
        with self.write() as db:
            alert.close(db, number, False, self.fake.t)
            self.assertIsNone(alert.close(db, 999, False, self.fake.t))
        self.assertEqual(self.incidents("site-test")[0]["state"], "quiet")
        self.assertEqual(self.raise_("site-test", "error", "export failed")[1], 3)             # back as itself
        with self.write() as db:
            alert.close(db, number, True, self.fake.t)
        self.assertEqual(self.raise_("site-test", "error", "export failed")[1], 2)             # a regression
        self.assertEqual([e["text"] for e in self.events("owner")], [f"#{number} closed by the owner", f"#{number} closed by the owner as fixed"])


class CommandLine(Base):
    """The program itself, with the real outside world (this config needs neither Docker nor a network)."""
    config = FILES

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        # The page's port is whatever this machine has open (a tunnel to a real page holds 7373): not the test's business.
        with mock.patch.dict(os.environ, {"MOTHERSHIP_HOME": str(self.home)}), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), mock.patch("mothership.outside.Outside.port_free", return_value=True):
            try:
                code = cli.main(list(args))
            except SystemExit as e:                              # argparse: --help, or a wrong argument
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_a_pass_then_status_incidents_and_one_incident(self):
        log = str(self.root / "site.log")
        append(log, "", time.time() - 60)
        self.assertEqual(self.run_cli("watch", "--once")[0], 0)
        append(log, "2026-11-20 10:00:00 ERROR site | payment refused \x1b[2J for order 17\n", time.time() - 30)
        self.assertEqual(self.run_cli("watch", "--once")[0], 0)
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        for part in ("watch mode", "last pass", "SHIPS", "site ", "S1 1", "OPEN INCIDENTS", "payment refused", "LATEST", "NOTIFIERS"):
            self.assertIn(part, out)
        self.assertNotIn("\x1b", out)                           # not a terminal: no colour, and never a log's own codes
        code, out, _ = self.run_cli("incidents", "site")
        self.assertIn("#1  S1  site", out)
        code, out, _ = self.run_cli("incident", "1")
        for part in ("EVIDENCE", "site.log", "WHAT THE WATCH DID", "the alarm goes out", "./mothership close 1"):
            self.assertIn(part, out)
        self.assertEqual(self.run_cli("close", "1", "--fixed")[0], 0)
        self.assertEqual(self.run_cli("incidents")[1].strip(), "No open incidents.")
        self.assertIn("[closed]", self.run_cli("incidents", "--all")[1])
        self.assertEqual(self.run_cli("reopen", "1")[0], 0)
        self.assertEqual(self.run_cli("ignore", "1")[0], 0)
        self.assertEqual(self.incidents()[0]["state"], "noise")

    def test_alert(self):
        code, out, _ = self.run_cli("alert", "site", "error", "the", "nightly", "backup", "failed")
        self.assertEqual((code, out.strip()), (0, "Incident #1 on site, S2."))
        self.assertEqual(self.incidents("site")[0]["title"], "the nightly backup failed")

    def test_every_error_points_at_doctor(self):
        for args in (("alert", "nosuch", "error", "x"), ("incident", "99"), ("close", "99"), ("incidents", "nosuch")):
            code, _, err = self.run_cli(*args)
            self.assertEqual(code, 1, args)
            self.assertIn("./mothership doctor", err)
        self.write_config('[[ship]]\nname = "site"\nweight = "hihg"\n')
        for args in (("status",), ("watch", "--once"), ("up",), ("alert", "site", "error", "x")):
            code, _, err = self.run_cli(*args)
            self.assertEqual(code, 1, args)
            self.assertIn("weight must be high, medium or low; got 'hihg'", err)
            self.assertIn("./mothership doctor", err)

    def test_doctor_exits_1_on_a_problem_and_0_without(self):
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 1)                               # site.log is not there
        self.assertIn("fix: ls -l", out)
        append(str(self.root / "site.log"), "", time.time())
        self.assertEqual(self.run_cli("doctor")[0], 0)

    def test_help_and_version(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("./mothership init", out)
        for command in ("init", "doctor", "up", "down", "run", "watch", "status", "incidents", "incident", "close", "reopen",
                        "ignore", "alert", "version"):
            code, out, _ = self.run_cli(command, "--help")
            self.assertEqual(code, 0, command)
            self.assertIn(f"usage: ./mothership {command}", out)
        self.assertRegex(self.run_cli("version")[1], r"^mothership \d+\.\d+\.\d+\n$")
        self.assertEqual(self.run_cli("alert", "site", "loud", "x")[0], 2)


class Status(Base):
    def test_a_ship_that_is_down_and_a_watch_that_stopped(self):
        self.fake.states["blog"] = state("blog", "exited", exit_code=1)
        say(self.fake, "feeds", NOW + 10, "2026-11-20 23:40:53 WARNING feeds.engine | slow poll")
        self.run_once(60)
        self.run_once(60)
        db = self.db()
        try:
            shown = status.status(db, self.cfg(), self.fake.t + 5)
            self.assertRegex(shown, r"blog +high +DOWN +S1 1")
            self.assertRegex(shown, r"shop +high +ok +nothing open")
            self.assertIn("1 S4 (only counted)", shown)
            self.assertIn("none set up", shown)
            self.assertIn("last pass 5 s ago", shown)
            self.assertIn("the watch has stopped: last pass 60 min ago", status.status(db, self.cfg(), self.fake.t + 3600))
            self.assertIn("\033[1;31m", status.status(db, self.cfg(), self.fake.t, colour=True))
        finally:
            db.close()

    def test_a_failing_notifier_and_a_source_that_could_not_be_read(self):
        self.write_config(self.config + NOTIFY)
        self.fake.send = lambda text, level: [("webhook", False, "it answered HTTP 404")]
        self.fake.broken.add("caddy")
        say(self.fake, "blog", NOW + 10, blog("ERROR", "payment failed"))
        self.run_once(60)
        db = self.db()
        try:
            shown = status.status(db, self.cfg(), self.fake.t)
        finally:
            db.close()
        self.assertRegex(shown, r"webhook +FAILING since \d\d:\d\d: it answered HTTP 404")
        self.assertIn("COULD NOT READ", shown)
        self.assertIn("edge/caddy", shown)
        self.assertIn("not sent: webhook: it answered HTTP 404", shown)


class Service(Base):
    def up(self, as_user=False):
        said: list[str] = []
        return service.up(self.home, self.fake, said.append, as_user), "\n".join(said), [c[1] for c in self.fake.calls if c[0] == "interactive"]

    def test_the_unit_runs_the_program_as_the_user_and_never_as_root(self):
        text = service.unit_text(self.home, "sam")
        self.assertIn("User=sam\n", text)
        self.assertIn(f'Environment="MOTHERSHIP_HOME={self.home}"', text)
        self.assertRegex(text, r'ExecStart=".+python[^"]*" ".+/mothership" run\n')
        self.assertIn("NoNewPrivileges=yes", text)
        self.assertIn("WantedBy=multi-user.target", text)
        user = service.unit_text(self.home, None)
        self.assertNotIn("User=", user)
        self.assertIn("WantedBy=default.target", user)
        self.assertTrue(service.program().exists())

    def test_a_path_a_unit_cannot_carry_is_refused(self):
        with self.assertRaises(ValueError):
            service.unit_text(Path('/home/sam/a"b'), "sam")
        self.assertIn("100%%", service.unit_text(Path("/home/sam/100%"), "sam"))

    def test_without_systemd_it_says_so_and_points_at_run(self):
        code, said, ran = self.up()
        self.assertEqual((code, ran), (1, []))
        self.assertIn("./mothership run", said)
        said = []
        self.assertEqual(service.down(self.fake, said.append), 1)

    def test_up_says_why_it_needs_root_before_sudo_asks(self):
        self.fake.paths.add("/run/systemd/system")
        with mock.patch.object(service.os, "geteuid", lambda: 1000):
            code, said, ran = self.up()
        self.assertEqual(code, 0)
        self.assertIn("needs root once", said)
        self.assertLess(said.index("needs root once"), said.index("$ sudo install"))
        self.assertEqual([c[:3] for c in ran], [("sudo", "install", "-m"), ("sudo", "systemctl", "daemon-reload"),
                                                ("sudo", "systemctl", "enable"), ("sudo", "systemctl", "restart")])
        self.assertEqual(ran[0][-1], "/etc/systemd/system/mothership.service")
        self.assertFalse((self.home / "mothership.service.new").exists())

    def test_up_as_a_user_unit_needs_no_sudo_and_says_when_lingering_is_off(self):
        self.fake.paths.add("/run/systemd/system")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "xdg")}):
            code, said, ran = self.up(as_user=True)
            self.assertTrue(service.user_unit().exists())
            self.assertEqual(service.installed(self.fake), "user")
            down: list[str] = []
            self.assertEqual(service.down(self.fake, down.append), 0)
        self.assertEqual(code, 0)
        self.assertFalse(any("sudo" in c for c in ran))
        self.assertIn("sudo loginctl enable-linger", said)
        self.assertEqual(self.fake.calls[-1][1], ("systemctl", "--user", "disable", "--now", "mothership.service"))

    def test_a_command_that_fails_stops_the_rest(self):
        self.fake.paths.add("/run/systemd/system")
        self.fake.interactive = lambda args: 1
        code, said, _ = self.up()
        self.assertEqual(code, 1)
        self.assertIn("That command failed", said)


class InitOffersTheService(Base):
    """The end of `init`: the watch as a service, asked once, or only shown."""

    def offer(self, want=None, asking=True, answer="", ships=True, as_user=False):
        said, asked = [], []
        go = service.offer(self.fake, lambda prompt: asked.append(prompt) or answer, said.append, asking, want, as_user, ships)
        return go, "\n".join(said), asked

    def test_enter_says_yes_and_the_question_names_sudo(self):
        self.fake.paths.add("/run/systemd/system")
        go, _, asked = self.offer()
        self.assertTrue(go)
        self.assertIn("(sudo, once) [Y/n]", asked[0])
        self.assertNotIn("sudo", self.offer(as_user=True)[2][0])
        go, said, _ = self.offer(answer="n")
        self.assertFalse(go)
        self.assertIn("./mothership up", said)

    def test_without_a_terminal_or_with_no_service_nothing_is_asked(self):
        self.fake.paths.add("/run/systemd/system")
        for want, asking in ((None, False), (False, True)):
            go, said, asked = self.offer(want=want, asking=asking)
            self.assertEqual((go, asked), (False, []))
            self.assertIn("./mothership up", said)
        self.assertEqual(self.offer(want=True, asking=False)[::2], (True, []))

    def test_without_systemd_run_is_the_watch(self):
        go, said, asked = self.offer(want=True)
        self.assertEqual((go, asked), (False, []))
        self.assertIn("`./mothership run` in a terminal is the watch", said)

    def test_a_running_service_or_an_empty_config_is_not_offered(self):
        self.fake.paths.add("/run/systemd/system")
        self.assertEqual(self.offer(ships=False)[::2], (False, []))
        self.fake.paths.add(str(service.SYSTEM))
        self.fake.commands[("systemctl", "is-active")] = (0, "active\n", "")
        go, said, asked = self.offer(want=True)
        self.assertEqual((go, asked), (False, []))
        self.assertIn("already runs as a service", said)

    def test_init_with_service_does_what_up_does(self):
        self.fake.paths.add("/run/systemd/system")
        with mock.patch.dict(os.environ, {"MOTHERSHIP_HOME": str(self.root / "fresh"), "XDG_CONFIG_HOME": str(self.root / "xdg")}), \
                mock.patch.object(cli.outside, "Outside", lambda: self.fake), contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(cli.main(["init", "--yes", "--service", "--user"]), 0)
        self.assertIn(("interactive", ("systemctl", "--user", "restart", "mothership.service")), self.fake.calls)
        self.assertIn("The watch is running", shown.getvalue())


class Morning(Base):
    """Once a day between 07 and 10 on the owner's clock: the config's zone, or the machine's own."""

    def morning(self, zone, at):
        cfg = self.cfg()
        cfg["timezone"] = zone
        self.fake.t = at
        db = self.db()
        try:
            summary.morning(db, self.fake, cfg, at)
            db.commit()
        finally:
            db.close()
        return [m for m, _ in self.fake.sent if m.startswith("Good morning")]

    def setUp(self):
        super().setUp()
        self.write_config(self.config + NOTIFY)

    def test_the_zone_in_the_config_decides_whatever_the_machines_is(self):
        day = 1795132800                                        # 2026-11-20 00:00 UTC
        self.assertEqual(self.morning("Europe/Berlin", day + 5 * 3600 + 1800), [])        # 06:30 in Berlin
        self.assertEqual(len(self.morning("Europe/Berlin", day + 6 * 3600 + 60)), 1)      # 07:01 in Berlin
        self.assertEqual(len(self.morning("Europe/Berlin", day + 7 * 3600)), 1)           # once a day
        self.assertEqual(len(self.morning("America/New_York", day + 86400 + 11 * 3600)), 1)        # the next day, 06:00 there: not yet
        self.assertEqual(len(self.morning("America/New_York", day + 86400 + 12 * 3600 + 60)), 2)
        self.assertEqual(len(self.morning("Europe/Berlin", day + 2 * 86400 + 9 * 3600 + 60)), 2)     # 10:01: too late
        self.assertEqual(len(self.morning("Europe/Berlin", day + 3 * 86400 + 8 * 3600)), 3)

    def test_without_a_zone_the_machines_own_clock_decides(self):
        day = 1795132800
        hours = {time.localtime(day + h * 3600).tm_hour: day + h * 3600 for h in range(24)}
        self.assertEqual(self.morning("", hours[5]), [])
        self.assertEqual(self.morning("", hours[11] + 86400), [])
        [message] = self.morning("", hours[8] + 2 * 86400)
        self.assertIn(time.strftime("%b", time.localtime(hours[8] + 2 * 86400)), message.splitlines()[0])

    def test_no_notifier_no_summary(self):
        self.write_config(self.config)
        self.assertEqual(self.morning("UTC", 1795132800 + 8 * 3600), [])
        self.assertEqual(self.events("summary"), [])

    def test_what_it_says(self):
        self.fake.states["blog"] = state("blog", "exited", exit_code=1)
        say(self.fake, "shop-api", NOW + 10, "fail: Shop.Orders[0]")
        say(self.fake, "shop-api", NOW + 10, "      Could not reach @everyone at http://evil.example")
        say(self.fake, "blog-test", NOW + 10, blog("ERROR", "small thing"))
        say(self.fake, "feeds", NOW + 10, "2026-11-20 23:40:53 WARNING feeds.engine | slow poll")
        self.run_once(60)
        self.run_once(60)
        self.run_once(26 * 3600)                                # the small thing closes itself
        self.fake.sent.clear()
        day = (int(self.fake.t) // 86400 + 1) * 86400
        self.run_once(day + 8 * 3600 - self.fake.t)             # the pass at 08:00 UTC sends it
        [(message, level)] = [(m, n) for m, n in self.fake.sent if m.startswith("Good morning")]
        lines = message.splitlines()
        self.assertRegex(lines[0], r"^Good morning\. Mothership, \d+ Nov: 6 ships watched\.$")
        self.assertRegex(lines[1], r"^Down or critical \(S1\): #\d+ blog \(Container blog is down \(exited\)\)$")
        self.assertIn("shop (Shop.Orders[0] Could not reach (at)everyone at http[://]evil.example)", lines[2])
        self.assertEqual(lines[3], "Smaller things: 0 open S3, 0 S4 (only counted)")
        self.assertIn("Closed by themselves yesterday: 2 small incidents, quiet for a day", lines[4])
        self.assertEqual(level, 1)
        self.assertEqual(len(self.events("summary")), 1)
        self.run_once(60)
        self.assertEqual(len([m for m, _ in self.fake.sent if m.startswith("Good morning")]), 1)


if __name__ == "__main__":
    unittest.main()


class Fixes(unittest.TestCase):
    """`./mothership fixes auto|ask|off [ship…]` writes the line into each [[ship]], and nothing else."""

    CONFIG = '''mode = "full"

[[ship]]
name = "shop"
weight = "high"
logs = { docker = ["shop"] }
fixes = "ask"                 # a comment that goes with the old line

[[ship.noise]]
contains = "fixes = nothing"

[[ship]]
name = "blog"   # the blog
logs = { docker = ["blog"] }
'''

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        (self.folder / config.FILE).write_text(self.CONFIG)

    def run_cli(self, *args):
        said = io.StringIO()
        with mock.patch.dict(os.environ, {"MOTHERSHIP_HOME": str(self.folder)}), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = cli.main(list(args))
        return code, said.getvalue()

    def fixes(self):
        return {s["name"]: s["fixes"] for s in config.load(self.folder)["ships"]}

    def test_every_ship_or_the_ones_named(self):
        code, said = self.run_cli("fixes", "auto")
        self.assertEqual((code, self.fixes()), (0, {"shop": "auto", "blog": "auto"}), said)
        self.assertIn("blog, shop", said)
        text = (self.folder / config.FILE).read_text()
        self.assertIn('contains = "fixes = nothing"', text)          # a noise rule's text is not the ship's key
        self.assertIn('name = "blog"   # the blog\nfixes = "auto"', text)
        self.assertEqual(self.run_cli("fixes", "off", "blog")[0], 0)
        self.assertEqual(self.fixes(), {"shop": "auto", "blog": "off"})

    def test_an_unknown_ship_or_a_refused_value_changes_nothing(self):
        code, said = self.run_cli("fixes", "auto", "nope")
        self.assertEqual(code, 1)
        self.assertIn("no ship called nope", said)
        text = self.CONFIG.replace('fixes = "ask"', 'fixes = "ask"\nauto_merge = true')
        (self.folder / config.FILE).write_text(text)
        code, said = self.run_cli("fixes", "auto")
        self.assertEqual(code, 1)
        self.assertIn("auto_merge", said)
        self.assertEqual((self.folder / config.FILE).read_text(), text)


class Readme(unittest.TestCase):
    def test_the_readme_lists_every_command(self):
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
        for name in cli.parser()._subparsers._group_actions[0].choices:
            self.assertIn(f"`mothership {name}", readme, name)
