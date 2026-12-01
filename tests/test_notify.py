"""Each notifier against a small server on this machine (e-mail against a stand-in for smtplib).

What is checked for every one: the message arrives in the shape its app expects, with what the app
would act on by itself turned off; a failure is an answer (False and a reason in our own words),
never an exception; and no reason ever holds the address or the token.
"""

import http.server
import json
import threading
import unittest
from unittest import mock

from mothership import notify

SECRET = "s3cr3t-part-of-the-address"
TEXT = "ALARM S1 – shop: container shop-api is down.\nFrom the log: \"hi (at)everyone ‹!channel›\""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        server.seen.append((self.path, dict(self.headers), body))
        if self.path.startswith("/redirect"):
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{server.server_port}/elsewhere")
        else:
            self.send_response(server.answer)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class Http(unittest.TestCase):
    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen, self.server.answer = [], 200
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def send(self, name, conf, level=1, text=TEXT):
        notifier = notify.Notifier(name, conf)
        return notifier.send(text, level), notifier.why

    def seen(self):
        [(path, headers, body)] = self.server.seen
        return path, headers, body

    def test_ntfy(self):
        self.assertEqual(self.send("ntfy", {"url": f"{self.base}/{SECRET}", "token": "tk_abc"}), (True, ""))
        path, headers, body = self.seen()
        self.assertEqual((path, body.decode()), (f"/{SECRET}", TEXT))
        self.assertEqual((headers["Priority"], headers["Authorization"], headers["Title"]), ("5", "Bearer tk_abc", "Mothership: ALARM"))

    def test_ntfy_summary_is_quiet_and_needs_no_token(self):
        self.send("ntfy", {"url": f"{self.base}/topic", "token": ""}, level=3)
        _, headers, _ = self.seen()
        self.assertEqual(headers["Priority"], "2")
        self.assertNotIn("Authorization", headers)

    def test_discord_honours_no_mention_and_pings_only_for_an_alarm(self):
        self.assertTrue(self.send("discord", {"url": f"{self.base}/api/webhooks/1/{SECRET}"})[0])
        sent = json.loads(self.seen()[2])
        self.assertEqual((sent["content"], sent["allowed_mentions"], sent["flags"]), (TEXT, {"parse": []}, 4))
        self.server.seen.clear()
        self.send("discord", {"url": f"{self.base}/api/webhooks/1/{SECRET}"}, level=3, text="x" * 5000)
        sent = json.loads(self.seen()[2])
        self.assertEqual((sent["flags"], len(sent["content"])), (4 | 4096, 1900))

    def test_slack_is_plain_text_with_its_control_characters_escaped(self):
        self.send("slack", {"url": f"{self.base}/services/{SECRET}"}, text="a <!channel> & <https://evil.example|click> b")
        sent = json.loads(self.seen()[2])
        self.assertEqual(sent["text"], "a &lt;!channel&gt; &amp; &lt;https://evil.example|click&gt; b")
        self.assertEqual((sent["mrkdwn"], sent["unfurl_links"]), (False, False))

    def test_telegram(self):
        with mock.patch.object(notify, "TELEGRAM_API", self.base):
            self.assertTrue(self.send("telegram", {"token": f"123456:{SECRET}", "chat": "-100123"}, level=3)[0])
        path, _, body = self.seen()
        sent = json.loads(body)
        self.assertEqual(path, f"/bot123456:{SECRET}/sendMessage")
        self.assertEqual((sent["chat_id"], sent["text"], sent["disable_web_page_preview"], sent["disable_notification"]),
                         ("-100123", TEXT, True, True))
        self.assertNotIn("parse_mode", sent)

    def test_webhook(self):
        self.send("webhook", {"url": f"{self.base}/hook"}, level=2)
        self.assertEqual(json.loads(self.seen()[2]), {"source": "mothership", "level": 2, "text": TEXT})

    def test_a_refusal_is_an_answer_without_the_address(self):
        self.server.answer = 404
        for name, conf in (("discord", {"url": f"{self.base}/{SECRET}"}), ("ntfy", {"url": f"{self.base}/{SECRET}", "token": SECRET}),
                           ("slack", {"url": f"{self.base}/{SECRET}"}), ("webhook", {"url": f"{self.base}/{SECRET}"})):
            sent, why = self.send(name, conf)
            self.assertEqual((sent, why), (False, "it answered HTTP 404"))

    def test_a_redirect_is_not_followed(self):
        sent, why = self.send("webhook", {"url": f"{self.base}/redirect/{SECRET}"})
        self.assertEqual((sent, why), (False, "it answered HTTP 307"))
        self.assertEqual([path for path, _, _ in self.server.seen], [f"/redirect/{SECRET}"])     # the body went nowhere else

    def test_nobody_listening(self):
        self.server.shutdown()
        self.server.server_close()
        sent, why = self.send("webhook", {"url": f"{self.base}/{SECRET}"})
        self.assertFalse(sent)
        self.assertNotIn(SECRET, why)
        self.assertNotIn("127.0.0.1", why)
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)       # for tearDown
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def test_an_empty_message_is_not_sent(self):
        self.assertEqual(self.send("webhook", {"url": f"{self.base}/hook"}, text="  \n"), (False, "there was nothing to send"))
        self.assertEqual(self.server.seen, [])

    def test_a_file_address_is_never_opened(self):
        sent, why = self.send("webhook", {"url": "file:///etc/passwd"})
        self.assertFalse(sent)
        self.assertNotIn("passwd", why)


class Mail(unittest.TestCase):
    CONF = {"smtp": "smtp.example.com", "port": 587, "user": "me@example.com", "password": SECRET,
            "to": ["a@example.com", "b@example.com"], "from": "mothership@example.com"}

    def send(self, conf, level=1):
        notifier = notify.Notifier("email", conf)
        return notifier.send(TEXT, level), notifier.why

    def test_starttls_then_login_then_the_message(self):
        with mock.patch.object(notify.smtplib, "SMTP") as smtp:
            self.assertEqual(self.send(self.CONF), (True, ""))
        server = smtp.return_value
        self.assertEqual(smtp.call_args.args, ("smtp.example.com", 587))
        self.assertEqual([c[0] for c in server.method_calls], ["starttls", "login", "send_message"])
        server.login.assert_called_once_with("me@example.com", SECRET)
        message = server.send_message.call_args.args[0]
        self.assertEqual((message["Subject"], message["To"], message["From"]),
                         ("Mothership: ALARM", "a@example.com, b@example.com", "mothership@example.com"))
        self.assertEqual(message.get_content().strip(), TEXT)
        self.assertEqual(message.get_content_type(), "text/plain")

    def test_no_user_no_login_and_port_465_is_encrypted_from_the_start(self):
        with mock.patch.object(notify.smtplib, "SMTP_SSL") as smtp, mock.patch.object(notify.smtplib, "SMTP") as plain:
            self.assertTrue(self.send({**self.CONF, "port": 465, "user": ""}, level=3)[0])
        server = smtp.return_value
        self.assertEqual([c[0] for c in server.method_calls], ["send_message"])
        self.assertEqual(server.send_message.call_args.args[0]["Subject"], "Mothership: summary")
        plain.assert_not_called()

    def test_without_encryption_nothing_is_sent(self):
        with mock.patch.object(notify.smtplib, "SMTP") as smtp:
            server = smtp.return_value
            server.starttls.side_effect = notify.smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")
            self.assertEqual(self.send(self.CONF), (False, "the mail server offers no encryption (STARTTLS)"))
        server.login.assert_not_called()
        server.send_message.assert_not_called()

    def test_a_refused_login_is_an_answer_without_the_password(self):
        with mock.patch.object(notify.smtplib, "SMTP") as smtp:
            smtp.return_value.login.side_effect = notify.smtplib.SMTPAuthenticationError(535, SECRET.encode())
            sent, why = self.send(self.CONF)
        self.assertEqual((sent, why), (False, "the mail server refused the login"))


class Build(unittest.TestCase):
    def test_several_at_once(self):
        made = notify.build({"ntfy": {"url": "https://ntfy.sh/x", "token": ""}, "webhook": {"url": "https://example.com/h"}})
        self.assertEqual([n.name for n in made], ["ntfy", "webhook"])

    def test_every_reason_is_one_of_ours(self):
        for error in (TimeoutError(SECRET), ConnectionRefusedError(SECRET), notify.socket.gaierror(SECRET), ValueError(SECRET),
                      notify.ssl.SSLError(SECRET), notify.urllib.error.URLError(OSError(SECRET))):
            self.assertNotIn(SECRET, notify.why_not(error))


if __name__ == "__main__":
    unittest.main()
