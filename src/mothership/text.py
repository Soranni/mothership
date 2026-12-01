"""What the watch does to a log line's text: hides secrets, makes a fingerprint, makes a title.

The fingerprint is the ship plus the message with timestamps, numbers, hex ids, UUIDs, addresses,
query strings and quoted values replaced, hashed, so the same error with other numbers in it is one
incident. A log line is written by whoever uses the app, so everything here is bounded and linear:
callers cut long text first, and every pattern has bounded repeats where an unbounded one would
cost quadratic time.
"""

import hashlib
import re

TITLE = 120            # characters of an incident's title
NORMAL = 500           # characters of the normalised message that count for the fingerprint
MESSAGE = 1000         # characters of a message looked at, at most: every pattern then stays cheap

# What must never be stored even if a log line carries it. The name part of NAME=value is bounded
# (an unbounded one costs quadratic time on a long line) and JSON's quotes are allowed around the value.
_REDACT = (
    (re.compile(r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\S+"), "[discord webhook]"),
    (re.compile(r"https://hooks\.slack\.com/\S+"), "[slack webhook]"),
    (re.compile(r"https://api\.telegram\.org/bot\S+"), "[telegram bot]"),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}"), "[telegram token]"),
    (re.compile(r"://[^/\s:@]{1,64}:[^/\s@]{1,128}@"), "://[hidden]@"),          # user:password in a URL
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [hidden]"),
    # Keys with a shape of their own: AWS, GitHub, the sk-… kind, and a JWT.
    (re.compile(r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9_-]{20,}"
                r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"), "[key]"),
    # NAME=value, "name: value" and {"name":"value"} where the name says it is a secret
    # (API_TOKEN=..., password: ...). The value runs to the next space, quote, comma or brace.
    # The match starts at the secret word (what stands before it in the name is left as it is).
    (re.compile(r"(?i)((?:authorization|token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key)[\w.-]{0,40})"
                r"(\"?\s*[=:]\s*\"?)(?!Bearer \[hidden\])[^\s\",}]+"), r"\1\2[hidden]"),
    (re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}"), "[email]"),
)

# Characters that change what a terminal or a chat app shows without being seen: control codes
# (an escape sequence in a log line must not repaint the owner's terminal), zero-width characters
# and the direction overrides.
_UNSEEN = re.compile("[\x00-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")

# The order matters: a timestamp before its numbers, a time before an IPv6 address could eat it.
_NORMALISE = (
    (re.compile(r"\?[^\s\"'=?]*=[^\s\"']*"), "?Q"),                                  # query strings
    (re.compile(r'"[^"\n]{0,300}"'), '"Q"'),                                         # quoted values
    (re.compile(r"(?<![\w])'[^'\n]{0,300}'(?![\w])"), "'Q'"),
    (re.compile(r"«[^»\n]{0,300}»"), "«Q»"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "U"),
    (re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?)?(?:Z|[+-]\d{2}:?\d{2}\b)?"), "T"),
    (re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b"), "T"),                             # 20.11.2026
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?\b"), "IP"),                 # IPv4[:port]
    (re.compile(r"\b\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?\b"), "T"),                  # 18:43:47.903
    (re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}(?![\w:])"), "IP"),  # IPv6, full
    (re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*)?::(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*)?(?![\w:])"), "IP"),
    # "502 (Bad Gateway)", "500 (Internal Server Error)": one upstream fault, whatever it answered
    (re.compile(r"\b[45]\d\d \((?:[A-Z][A-Za-z-]*)(?: [A-Za-z-]+){0,4}\)"), "HTTP"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "H"),                                         # hex ids
    (re.compile(r"\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b"), "H"),
    # a word of letters and digits is a name for one thing among many (product sku9, order a7k2,
    # host web3): "Fetching xy5 failed" and "Fetching sm12 failed" are the same trouble
    (re.compile(r"(?<![\w.-])(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{2,24}(?![\w-])"), "W"),
    (re.compile(r"\d+(?:[.,]\d+)?"), "N"),                                            # numbers
    (re.compile(r"\s+"), " "),
)


def redact(text: str) -> str:
    """Secrets and e-mail addresses hidden. Linear in the text's length; callers cut long text first."""
    for pattern, replacement in _REDACT:
        text = pattern.sub(replacement, text)
    return text


def normalise(message: str) -> str:
    """The message with everything that changes from one occurrence to the next replaced. Secrets
    go first: two lines that differ only in a token are one incident, and no hash is made of one."""
    text = redact(message[:MESSAGE])
    for pattern, replacement in _NORMALISE:
        text = pattern.sub(replacement, text)
    return text.strip()[:NORMAL]


def fingerprint(ship: str, message: str, own: bool = False) -> str:
    """16 hex characters: the same for one ship's error whatever its numbers, ids and times.
    own: an incident the watch makes from what it saw itself (a container down or unhealthy, the
    5xx count, the fold). It never shares a fingerprint with a log line, whatever the line says: a
    forged «container shop-db-1 down» in a log would otherwise be that incident (outside review)."""
    kind = "\n\x00own" if own else ""
    return hashlib.sha256(f"{ship}{kind}\n{normalise(message)}".encode("utf-8", "replace")).hexdigest()[:16]


def title(message: str) -> str:
    """A short, redacted, one-line name for an incident, safe to print in a terminal."""
    text = re.sub(r"\s+", " ", _UNSEEN.sub(" ", redact(message[:TITLE * 4]))).strip()
    return text if len(text) <= TITLE else text[:TITLE - 1].rstrip() + "…"


def clip(text: str, limit: int) -> str:
    """Cut, redacted and cut again, for a stored sample line (twice the limit is redacted, so a
    secret that straddles the limit is still hidden)."""
    return redact(_UNSEEN.sub(" ", text[:limit * 2]))[:limit]


def plain(text: str, limit: int) -> str:
    """Text that came from a log line, made harmless for a chat app or a mail: redacted, one line,
    cut, and with what a chat app would act on taken apart. No mention (@everyone, Slack's
    <!channel>), no link written as [words](address) or <address|words>, no code fence, and an
    address with a scheme no longer starts a link. A bare domain can still be made a link by the
    app that shows it; every message says the text is quoted from a log."""
    text = re.sub(r"\s+", " ", _UNSEEN.sub(" ", redact(text[:limit * 2]))).strip()
    for old, new in (("@", "(at)"), ("<", "‹"), (">", "›"), ("`", "'"), ("](", "] ("), ("://", "[://]")):
        text = text.replace(old, new)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
