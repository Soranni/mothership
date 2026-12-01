"""The notifiers: ntfy, Discord, Slack, Telegram, e-mail and a plain JSON webhook.

Each is one small function (its settings, the text, the level in; an exception when it did not go
out). `Notifier.send(text, level) -> bool` wraps one so that nothing here ever raises into a watch
pass, and keeps *why* it failed in words that cannot hold a secret: a status code or the kind of
error, never the address, the token or what the other side answered.

The caller writes the text. What it quotes from a log has been through text.plain(); each adapter
also turns off what its app would do with the text on its own (mentions, link previews, markup).
A redirect is never followed: the address is the secret, and the body must not go anywhere else.
"""

import email.message
import email.utils
import json
import smtplib
import socket
import ssl
import urllib.error
import urllib.request

TIMEOUT = 10
TELEGRAM_API = "https://api.telegram.org"
SUBJECT = {1: "Mothership: ALARM", 2: "Mothership: something happened", 3: "Mothership: summary"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None           # the 3xx answer then counts as a failure


_OPENER = urllib.request.build_opener(_NoRedirect)


def _post(url: str, body: bytes, headers: dict[str, str]) -> None:
    request = urllib.request.Request(url, data=body, method="POST", headers={"User-Agent": "mothership", **headers})
    with _OPENER.open(request, timeout=TIMEOUT) as answer:
        if not 200 <= answer.status < 300:
            raise urllib.error.HTTPError(url, answer.status, "", answer.headers, None)


def _json(url: str, body: dict, headers: dict[str, str] | None = None) -> None:
    _post(url, json.dumps(body).encode(), {"Content-Type": "application/json", **(headers or {})})


def ntfy(conf: dict, text: str, level: int) -> None:
    """The text as the body; the title and the priority (5 rings through do-not-disturb) are ours."""
    headers = {"Title": SUBJECT.get(level, SUBJECT[3]), "Priority": {1: "5", 2: "3"}.get(level, "2"),
               "Content-Type": "text/plain; charset=utf-8"}
    if conf.get("token"):
        headers["Authorization"] = f"Bearer {conf['token']}"
    _post(conf["url"], text.encode()[:3800].decode("utf-8", "ignore").encode(), headers)


def discord(conf: dict, text: str, level: int) -> None:
    """No mention is honoured, no link gets a preview, and only an alarm pings the phone."""
    _json(conf["url"], {"content": text[:1900], "allowed_mentions": {"parse": []}, "flags": 4 | (0 if level == 1 else 4096)})


def slack(conf: dict, text: str, level: int) -> None:
    """Sent as plain text: Slack's three control characters are escaped, so nothing in it is a mention or a link."""
    safe = text[:3000].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    _json(conf["url"], {"text": safe, "mrkdwn": False, "unfurl_links": False, "unfurl_media": False})


def telegram(conf: dict, text: str, level: int) -> None:
    """No parse mode, so the text is shown as it is; no link preview; only an alarm makes a sound."""
    _json(f"{TELEGRAM_API}/bot{conf['token']}/sendMessage",
          {"chat_id": conf["chat"], "text": text[:4000], "disable_web_page_preview": True, "disable_notification": level != 1})


def webhook(conf: dict, text: str, level: int) -> None:
    _json(conf["url"], {"source": "mothership", "level": level, "text": text[:4000]})


def mail(conf: dict, text: str, level: int) -> None:
    """Plain text over SMTP, always encrypted: STARTTLS (or TLS from the start on port 465), or nothing is sent."""
    message = email.message.EmailMessage()
    message["Subject"] = SUBJECT.get(level, SUBJECT[3])
    message["From"] = conf["from"]
    message["To"] = ", ".join(conf["to"])
    message["Date"] = email.utils.formatdate(localtime=True)
    message.set_content(text[:10_000])
    secure = ssl.create_default_context()
    if conf["port"] == 465:
        server = smtplib.SMTP_SSL(conf["smtp"], conf["port"], timeout=TIMEOUT, context=secure)
    else:
        server = smtplib.SMTP(conf["smtp"], conf["port"], timeout=TIMEOUT)
    with server:
        if conf["port"] != 465:
            server.starttls(context=secure)
        if conf["user"]:
            server.login(conf["user"], conf["password"])
        server.send_message(message)


ADAPTERS = {"ntfy": ntfy, "discord": discord, "slack": slack, "telegram": telegram, "email": mail, "webhook": webhook}


def why_not(error: Exception) -> str:
    """What went wrong, from a short list of our own words. Never str(error): it can hold the address."""
    if isinstance(error, urllib.error.HTTPError):
        return f"it answered HTTP {error.code}"
    if isinstance(error, urllib.error.URLError):
        error = error.reason if isinstance(error.reason, Exception) else error
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "no answer in time"
    if isinstance(error, socket.gaierror):
        return "the host name was not found"
    if isinstance(error, ssl.SSLError):
        return "the encrypted connection failed"
    if isinstance(error, ConnectionError):
        return "the connection was refused or dropped"
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "the mail server refused the login"
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return "the mail server offers no encryption (STARTTLS)"
    if isinstance(error, smtplib.SMTPException):
        return "the mail server refused the message"
    return f"it failed ({error.__class__.__name__})"


class Notifier:
    """One notifier that is on. `why` says what went wrong with the last send, "" when it went out."""

    def __init__(self, name: str, conf: dict):
        self.name, self.conf, self.why = name, conf, ""

    def send(self, text: str, level: int) -> bool:
        if not text.strip():
            self.why = "there was nothing to send"
            return False
        try:
            ADAPTERS[self.name](self.conf, text, level)
        except Exception as e:
            self.why = why_not(e)
            if isinstance(e, urllib.error.HTTPError):
                e.close()                 # the refusal's body is never read
            return False
        self.why = ""
        return True


def build(notify: dict) -> list[Notifier]:
    """The config's [notify] (already checked) as notifiers."""
    return [Notifier(name, conf) for name, conf in notify.items() if name in ADAPTERS]
