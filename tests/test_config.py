"""The config check: every problem is said in words a person can act on, and no secret is ever shown."""

import os
import tempfile
import tomllib
import unittest
from pathlib import Path

from mothership import config
from tests.world import CONFIG

DISCORD = "https://discord.com/api/webhooks/123/verysecretpart"


def problems(text: str, secrets: dict | None = None) -> list[str]:
    return config.check(tomllib.loads(text), secrets)[1]


class Valid(unittest.TestCase):
    def test_the_design_example_is_valid(self):
        cfg, found = config.check(tomllib.loads("""
            mode = "watch"
            [[ship]]
            name = "shop"
            weight = "high"
            logs = { docker = ["shop-api", "shop-web"] }
            web = { caddy = "/var/log/caddy/access.log", host = "shop.example" }
            repo = "/srv/shop"
            test = "npm test"
            copy_of = ""
            [notify]
            ntfy = "https://ntfy.sh/your-topic"
            [budget]
            day_usd = 4.0
            week_usd = 15.0
        """))
        self.assertEqual(found, [])
        [ship] = cfg["ships"]
        self.assertEqual((ship["docker"], ship["web"]["hosts"], ship["restart"]), (["shop-api", "shop-web"], ["shop.example"], False))
        self.assertEqual(cfg["notify"], {"ntfy": {"url": "https://ntfy.sh/your-topic", "token": ""}})
        self.assertEqual(cfg["budget"], {"day_usd": 4.0, "week_usd": 15.0})

    def test_the_test_world_is_valid_and_weight_defaults_to_medium(self):
        self.assertEqual(problems(CONFIG.replace("ACCESS", "/var/log/caddy/access.log")), [])
        cfg, _ = config.check(tomllib.loads('[[ship]]\nname = "a"\nlogs = { journald = ["a.service"], files = ["/var/log/a/*.log"] }'))
        self.assertEqual((cfg["ships"][0]["weight"], cfg["mode"]), ("medium", "watch"))

    def test_an_empty_file_is_a_config_with_nothing_to_watch(self):
        cfg, found = config.check({})
        self.assertEqual((found, cfg["ships"], cfg["notify"]), ([], [], {}))


class Problems(unittest.TestCase):
    def one(self, text: str, *needles: str, secrets: dict | None = None):
        found = problems(text, secrets)
        self.assertEqual(len(found), 1, found)
        for needle in needles:
            self.assertIn(needle, found[0])

    def test_a_mistyped_weight(self):
        self.one('[[ship]]\nname = "shop"\nweight = "hihg"', "ship 'shop': weight must be high, medium or low; got 'hihg'")

    def test_an_unknown_key_is_reported_with_the_one_that_was_meant(self):
        self.one('[[ship]]\nname = "shop"\nwieght = "high"', "ship 'shop': unknown key 'wieght'", "did you mean 'weight'")
        self.one('mood = "watch"', "unknown key 'mood'", "did you mean 'mode'")
        self.one('[[ship]]\nname = "shop"\nlogs = { dokcer = ["a"] }', "ship 'shop': logs: unknown key 'dokcer'", "'docker'")
        self.one('[notify]\ndiscrod = "x"', "[notify]: unknown key 'discrod'", "'discord'")
        self.one('[budget]\nday = 3', "[budget]: unknown key 'day'")

    def test_auto_merge_is_refused_beside_fixes_auto(self):
        ship = '[[ship]]\nname = "shop"\nrepo = "/srv/shop"\nauto_merge = true\n'
        self.assertEqual(problems(ship), [])
        self.one(ship + 'fixes = "auto"', "auto_merge = true needs fixes = \"ask\"")
        cfg, _ = config.check(tomllib.loads(ship + 'fixes = "auto"'))
        self.assertFalse(cfg["ships"][0]["auto_merge"])         # never on, whatever else the config says

    def test_every_problem_is_listed_not_only_the_first(self):
        found = problems('mode = "auto"\n[[ship]]\nname = "shop"\nweight = "x"\nrestart = "yes"\n[[ship]]\nname = "Bad Name"')
        self.assertEqual(len(found), 4, found)       # the mode, the weight, restart, the second ship's name

    def test_names_that_could_become_arguments_are_refused(self):
        for bad in ('"-rf"', '"a;b"', '"a b"', '"$(x)"', '"../x"'):
            self.assertTrue(problems(f'[[ship]]\nname = "s"\nlogs = {{ docker = [{bad}] }}'), bad)
        for bad in ('"--since=x"', '"a b"', '"x;y"'):
            self.assertTrue(problems(f'[[ship]]\nname = "s"\nlogs = {{ journald = [{bad}] }}'), bad)
        self.one('[[ship]]\nname = "s"\nlogs = { files = ["var/log/x.log"] }', "must be a full path starting with /")
        self.one('[[ship]]\nname = "-s"', "ship number 1: name must be")

    def test_ships_looked_at_together(self):
        self.one('[[ship]]\nname = "a"\n[[ship]]\nname = "a"', "the name is used by 2 ships")
        self.one('[[ship]]\nname = "a"\nlogs = { docker = ["x"] }\n[[ship]]\nname = "b"\nlogs = { docker = ["x"] }',
                 "ship 'b': container 'x' is already watched by ship 'a'")
        self.one('[[ship]]\nname = "shop"\n[[ship]]\nname = "shop-test"\ncopy_of = "shpo"', "no other ship called 'shpo'", "did you mean 'shop'")
        self.one('[[ship]]\nname = "shop"\ncopy_of = "shop"', "copy_of")

    def test_single_brackets(self):
        self.one('[ship]\nname = "a"', "[[ship]] with double brackets")

    def test_rules(self):
        self.one('[[ship]]\nname = "a"\n[[ship.group]]\nname = "g"\npattern = "(unclosed"', "group rule 1", "not a valid regular expression")
        self.one('[[ship]]\nname = "a"\n[[ship.parse]]\nformat = "text"\npattern = "^x"', "parse rule 1", "(?P<level>...)")
        self.one('[[ship]]\nname = "a"\n[[ship.parse]]\nformat = "yaml"', 'format must be "json" or "text"')
        self.assertIn("ship 'a': noise rule 1: unknown key 'contain' (did you mean 'contains'?)",
                      problems('[[ship]]\nname = "a"\n[[ship.noise]]\ncontain = "x"'))

    def test_a_noise_rule_holds_one_piece_or_all_of_several(self):
        cfg, found = config.check(tomllib.loads('[[ship]]\nname = "a"\n[[ship.noise]]\ncontains = "x y"\n'
                                                '[[ship.noise]]\nall = ["socketserver.py", "BrokenPipeError"]\nreason = "r"'))
        self.assertEqual((found, cfg["ships"][0]["noise"]), ([], [("x y",), ("socketserver.py", "BrokenPipeError")]))
        for rule in ('all = []', 'all = ["a", ""]', 'all = ["a", "  "]', 'all = "a"', 'all = ["a", 3]',
                     'contains = "a"\nall = ["b"]', 'reason = "only a reason"', 'contains = ""'):
            self.one(f'[[ship]]\nname = "a"\n[[ship.noise]]\n{rule}', "noise rule 1")

    def test_web_and_restart(self):
        self.one('[[ship]]\nname = "a"\nweb = { caddy = "/var/log/caddy/access.log" }', "host is needed")
        self.one('[[ship]]\nname = "a"\nweb = { nginx = "/a", caddy = "/b", host = "x.example" }', "exactly one access log")
        self.one('[[ship]]\nname = "a"\nweb = { nginx = "/a", host = "https://x.example/" }', "without https://")
        self.assertEqual(problems('[[ship]]\nname = "a"\nweb = { nginx = "/var/log/nginx/a.log" }'), [])
        self.one('[[ship]]\nname = "a"\nrestart = true\nlogs = { journald = ["a.service"] }', "restart = true starts a Docker container")

    def test_timezone(self):
        self.one('timezone = "Mars/Olympus"', "is not a zone this machine knows")
        self.assertEqual(problems('timezone = "America/New_York"'), [])


class Notify(unittest.TestCase):
    def test_a_wrong_address_is_reported_without_showing_it(self):
        for text in ('[notify]\ndiscord = "https://example.com/verysecretpart"', '[notify]\nslack = "ftp://verysecretpart"',
                     '[notify]\nwebhook = "verysecretpart with spaces"', '[notify]\ntelegram = { token = "verysecretpart", chat = "1" }'):
            found = problems(text)
            self.assertEqual(len(found), 1, found)
            self.assertNotIn("verysecretpart", found[0])

    def test_secrets_env_turns_a_notifier_on_and_fills_one_in(self):
        cfg, found = config.check(tomllib.loads('[notify]\nemail = { smtp = "smtp.example.com", user = "me@example.com", to = "me@example.com" }'),
                                  {"DISCORD": DISCORD, "SMTP_PASSWORD": "pw", "TELEGRAM_TOKEN": "123456:" + "A" * 35, "TELEGRAM_CHAT": "-100123"})
        self.assertEqual(found, [])
        self.assertEqual(sorted(cfg["notify"]), ["discord", "email", "telegram"])
        self.assertEqual(cfg["notify"]["email"], {"smtp": "smtp.example.com", "port": 587, "user": "me@example.com",
                                                  "password": "pw", "to": ["me@example.com"], "from": "me@example.com"})
        self.assertEqual(cfg["notify"]["telegram"]["chat"], "-100123")

    def test_a_password_alone_turns_nothing_on(self):
        self.assertEqual(config.check({}, {"SMTP_PASSWORD": "pw", "NTFY_TOKEN": "t", "TELEGRAM_CHAT": "1"})[0]["notify"], {})

    def test_the_config_wins_over_secrets_env(self):
        cfg, _ = config.check(tomllib.loads('[notify]\nntfy = "https://ntfy.sh/in-config"'), {"NTFY": "https://ntfy.sh/in-env"})
        self.assertEqual(cfg["notify"]["ntfy"]["url"], "https://ntfy.sh/in-config")

    def test_email_needs_its_parts(self):
        found = problems('[notify]\nemail = { smtp = "smtp.example.com" }')
        self.assertEqual(len(found), 2, found)      # to, and from
        self.assertTrue(problems('[notify]\nemail = { smtp = "smtp.example.com", to = "a@b.example\\nBcc: x@y.example", from = "a@b.example" }'))


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.home = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_no_config_points_at_init(self):
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.home)
        self.assertIn("./mothership init", caught.exception.problems[0])

    def test_broken_toml_says_where(self):
        (self.home / config.FILE).write_text('mode = "watch"\n[[ship]\nname = "a"\n')
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.home)
        self.assertIn("not valid TOML", caught.exception.problems[0])
        self.assertIn("line 2", caught.exception.problems[0])

    def test_secrets_env_is_read(self):
        (self.home / config.SECRETS).write_text(f'# mine\nDISCORD="{DISCORD}"\nexport NTFY=https://ntfy.sh/x\n\nbroken line\n')
        self.assertEqual(config.read_secrets(self.home / config.SECRETS), {"DISCORD": DISCORD, "NTFY": "https://ntfy.sh/x"})
        (self.home / config.FILE).write_text("")
        self.assertEqual(sorted(config.load(self.home)["notify"]), ["discord", "ntfy"])

    def test_home_follows_the_environment(self):
        self.assertEqual(config.home({"MOTHERSHIP_HOME": "/x/y"}), Path("/x/y"))
        self.assertEqual(config.home({}), Path.home() / ".mothership")
        made = self.home / "new"
        config.ensure_home(made)
        self.assertEqual(os.stat(made).st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
