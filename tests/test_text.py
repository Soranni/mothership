import unittest

from mothership import text


class Fingerprint(unittest.TestCase):
    def test_same_error_other_numbers_is_one(self):
        a = text.fingerprint("blog", "Billing: order 1234 failed after 3 tries (took 0.52 s)")
        b = text.fingerprint("blog", "Billing: order 98 failed after 12 tries (took 10.1 s)")
        self.assertEqual(a, b)

    def test_times_ids_addresses_quotes_and_queries_do_not_count(self):
        a = text.fingerprint("x", 'at 2026-11-20T18:43:47.903Z job 3f2a9c1e-1111-2222-3333-444455556666 from 10.0.0.5:443 '
                                  'user "Jane Doe" GET /api/x?id=5&t=9 hash 0xdeadbeef commit a1b2c3d4e5f6 at 18:43')
        b = text.fingerprint("x", 'at 2025-01-02 03:04:05 job 00000000-aaaa-bbbb-cccc-111111111111 from 192.168.1.20 '
                                  'user "Bob" GET /api/x?id=77 hash 0x1 commit 9f8e7d6c5b4a at 9:05')
        self.assertEqual(a, b)

    def test_one_fault_among_many_named_things_is_one(self):
        f = lambda m: text.fingerprint("a", m)
        self.assertEqual(f("Fetching sku9 failed (status: 502 (Bad Gateway)); retrying in 5s"),
                         f("Fetching item11ab failed (status: 500 (Internal Server Error)); retrying in 60s"))
        self.assertEqual(f("upstream answered 503 (Service Unavailable)"), f("upstream answered 502 (Bad Gateway)"))
        self.assertEqual(f("worker web3 lost"), f("worker web12 lost"))
        # words stay words, and a different sentence is a different incident
        self.assertNotEqual(f("Fetching sets failed"), f("Fetching cards failed"))
        self.assertNotEqual(f("payment 4411 failed"), f("refund 4411 failed"))
        self.assertNotIn("W", text.normalise("Shop.Api.Catalogue.Importer failed for user-id"))

    def test_different_messages_and_apps_differ(self):
        self.assertNotEqual(text.fingerprint("x", "disk full"), text.fingerprint("x", "connection refused"))
        self.assertNotEqual(text.fingerprint("blog", "disk full"), text.fingerprint("feeds", "disk full"))

    def test_shape(self):
        fp = text.fingerprint("x", "y")
        self.assertRegex(fp, r"^[0-9a-f]{16}$")

    def test_ipv6_and_email(self):
        self.assertEqual(text.normalise("from fe80::1 and jane@example.org"), "from IP and [email]")


class Redact(unittest.TestCase):
    def test_secrets_are_hidden(self):
        line = ("posting to https://discord.com/api/webhooks/123/abcDEF and Authorization: Bearer abcdefghijklmnop "
                "CHAT_BOT_TOKEN=s3cr3tvalue password: hunter22")
        out = text.redact(line)
        for secret in ("abcDEF", "abcdefghijklmnop", "s3cr3tvalue", "hunter22"):
            self.assertNotIn(secret, out)
        self.assertIn("[discord webhook]", out)

    def test_clip_redacts_before_cutting_and_is_one_line(self):
        out = text.clip("x" * 250 + " api_key=0123456789abcdef\nnext", 260)
        self.assertLessEqual(len(out), 260)
        self.assertNotIn("0123456789", out)
        self.assertNotIn("\n", out)


class RedactGaps(unittest.TestCase):
    def test_json_secret(self):
        out = text.redact('{"password":"hunter2","user":"x"} {"api_key": "k-123"}')
        self.assertNotIn("hunter2", out)
        self.assertNotIn("k-123", out)
        self.assertIn('"user":"x"', out)

    def test_email_addresses(self):
        out = text.redact("sent to jane.doe+x@example.org ok")
        self.assertNotIn("jane.doe", out)
        self.assertIn("[email]", out)
        self.assertNotIn("corp.example", text.title("Customer bob@corp.example got no text"))


class Speed(unittest.TestCase):
    """A long line must cost linear time: the old pattern took seconds on 16,000 characters."""

    def test_long_lines_are_cheap(self):
        import time
        for line in ("a" * 16_000, "ERROR /" + "a" * 15_990, "a." * 8000, "token" * 3200, "x@" * 8000):
            start = time.perf_counter()
            text.redact(line)
            text.clip(line, 260)
            text.title(line)
            text.fingerprint("blog", line)
            self.assertLess(time.perf_counter() - start, 0.1, line[:20])


class Title(unittest.TestCase):
    def test_short_one_line_redacted(self):
        t = text.title("boom   token=abc123secret\n" + "y" * 300)
        self.assertLessEqual(len(t), text.TITLE)
        self.assertNotIn("abc123secret", t)
        self.assertNotIn("\n", t)

    def test_short_stays(self):
        self.assertEqual(text.title("  disk  full "), "disk full")


class MoreSecrets(unittest.TestCase):
    def test_other_webhooks_keys_and_passwords_in_addresses(self):
        # Made up, and put together here so no file holds a whole token-shaped string: a code host's
        # secret scanning reads the files, not what the test builds (1 Dec: an alert on the Telegram one)
        line = ("hook https://hooks.slack.com/" + "services/T000/B000/XXXXsecretXXXX bot https://api.telegram.org/bot123456:"
                + "AAsecret" * 4 + "AA/send db postgres://shop:s3cretpw@db:5432/shop key " + "AKIA" + "ABCDEFGHIJKLMNOP"
                + " and " + "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789 "
                + "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop")
        out = text.redact(line)
        for secret in ("XXXXsecretXXXX", "AAsecretAA", "s3cretpw", "AKIA" + "ABCDEFGHIJKLMNOP", "ghp_abc", "eyJhbGci"):
            self.assertNotIn(secret, out)
        self.assertIn("postgres://[hidden]@db", out)

    def test_two_lines_that_differ_only_in_a_secret_are_one_incident(self):
        self.assertEqual(text.fingerprint("x", "refused token=abc"), text.fingerprint("x", "refused token=hunter22"))


class Unseen(unittest.TestCase):
    """What a terminal or a chat app would act on never survives into what is stored or sent."""

    def test_control_codes_never_reach_a_title_or_a_sample(self):
        hostile = "boom \x1b[2J\x1b]0;owned\x07 \u202egnp.exe \u200b end\r\nnext"
        for made in (text.title(hostile), text.clip(hostile, 260), text.plain(hostile, 160)):
            for bad in ("\x1b", "\x07", "\u202e", "\u200b", "\n", "\r"):
                self.assertNotIn(bad, made)

    def test_plain_takes_apart_what_a_chat_app_acts_on(self):
        made = text.plain("hi @everyone <!channel> <@123> [free](https://evil.example/a) ```x``` http://evil.example token=abcdef12", 200)
        for live in ("@", "<", ">", "](", "://e", "`", "abcdef12"):
            self.assertNotIn(live, made)
        self.assertIn("(at)everyone", made)

    def test_plain_is_cut(self):
        self.assertLessEqual(len(text.plain("@" * 5000, 160)), 160)


if __name__ == "__main__":
    unittest.main()
