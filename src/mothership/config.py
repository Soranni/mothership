"""The home folder and the one config file in it.

    ~/.mothership/              (or $MOTHERSHIP_HOME), the owner's eyes only
        mothership.toml         what to watch and where to send alarms
        secrets.env             webhook addresses and tokens, as NAME=value lines
        ledger.db               the incidents
        watch.lock              one pass at a time
        page.token, alert.token the ship page's login and the secret of its alert endpoint (door.py)

The config is checked strictly: every problem is collected and said in words a person can act on,
and an unknown key is a problem, not something to skip (a mistyped `wieght` must not silently
become the default). No message here ever shows a secret's value.
"""

import difflib
import ipaddress
import os
import re
import tomllib
import urllib.parse
import zoneinfo
from pathlib import Path

from . import sandbox, testenv

FILE = "mothership.toml"
SECRETS = "secrets.env"
MODES = ("watch", "lookout", "full")
WEIGHTS = ("high", "medium", "low")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")                   # a ship
CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")      # Docker's own rule for names
UNIT = re.compile(r"^[A-Za-z0-9_@:][A-Za-z0-9_@:.\\-]{0,254}$")    # a systemd unit; never starts with a dash
HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
DISCORD = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")
# secrets.env: the name of each value, and the place in [notify] it fills when the config leaves it out
SECRET_KEYS = {"NTFY": ("ntfy", "url"), "NTFY_TOKEN": ("ntfy", "token"), "DISCORD": ("discord", "url"),
               "SLACK": ("slack", "url"), "TELEGRAM_TOKEN": ("telegram", "token"), "TELEGRAM_CHAT": ("telegram", "chat"),
               "SMTP_PASSWORD": ("email", "password"), "WEBHOOK": ("webhook", "url")}
BUDGET_KEYS = ("day_usd", "week_usd", "s1_reserve_usd", "run_usd", "engineer_usd", "gunner_usd")
RUN_BOUNDS = {"run_usd": (0.05, 5, "one investigation"), "engineer_usd": (0.5, 10, "one Engineer run"),
              "gunner_usd": (0.05, 5, "one review")}
FIXES = ("ask", "auto", "off")
MODEL = re.compile(r"^(?:sonnet|opus|haiku|claude-[a-z0-9][a-z0-9.-]{0,40})$")    # an alias, or a model's full name
SHIP_KEYS = ("name", "weight", "logs", "web", "repo", "test", "test_env", "copy_of", "restart", "critical_words", "parse", "noise",
             "group", "fixes", "auto_merge", "fix_deny")
# Where a test environment cannot be: hidden from the crew's units, private to each start of them,
# or the crew's own folders.
NOT_ENV = ("/home", "/root", "/tmp", "/var/tmp", "/run", "/proc", "/sys", "/dev", "/var/lib/mothership")


class ConfigError(Exception):
    """The config cannot be used. `problems` has one line per thing to fix."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def home(env=os.environ) -> Path:
    return Path(env.get("MOTHERSHIP_HOME") or Path.home() / ".mothership")


def ensure_home(path: Path) -> None:
    """The folder, made for its owner only. An existing one is left as it is (doctor checks it)."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)


def read_secrets(path: Path) -> dict[str, str]:
    """secrets.env as a dict: NAME=value lines, # comments, quotes around a value allowed."""
    found = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return found
    for line in lines:
        name, eq, value = line.strip().partition("=")
        if eq and name.strip() and not name.startswith("#"):
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            found[name.strip().removeprefix("export ").strip()] = value
    return found


def set_ships(folder: Path, key: str, value: str, names: list[str] | None = None) -> list[str]:
    """Writes `key = "value"` into each [[ship]] (only those named, when names are given): over the
    ship's own line for the key, or under its name. Everything else in the file stays as it was, and
    the file is checked after: a value the config refuses (fixes = "auto" with auto_merge = true)
    puts the file back and raises ConfigError. The names of the ships changed."""
    path = folder / FILE
    before = path.read_text()
    lines, changed, ship, start = before.split("\n"), [], None, None
    blocks = []                          # (first line, line after the ship's own keys)
    for n, line in enumerate(lines + ["["]):
        if line.lstrip().startswith("["):
            if start is not None:
                blocks.append((start, n))
            start = n if re.match(r"\s*\[\[ship\]\]\s*(#.*)?$", line) else None
    for first, end in reversed(blocks):
        own = lines[first + 1:end]
        name = next((m.group(1) for m in (re.match(r'\s*name\s*=\s*"([^"\n]*)"', x) for x in own) if m), None)
        if name is None or (names and name not in names):
            continue
        new = f'{key} = "{value}"'
        at = next((i for i, x in enumerate(own) if re.match(rf"\s*{key}\s*=", x)), None)
        if at is not None:
            lines[first + 1 + at] = new
        else:
            lines.insert(first + 1 + next(i for i, x in enumerate(own) if re.match(r"\s*name\s*=", x)) + 1, new)
        changed.append(name)
    path.write_text("\n".join(lines))
    try:
        load(folder)
    except ConfigError:
        path.write_text(before)
        raise
    return sorted(changed)


def load(folder: Path) -> dict:
    """The checked config, or ConfigError with everything that is wrong."""
    path = folder / FILE
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError([f"there is no config yet ({path}); `./mothership init` writes one"]) from None
    except OSError as e:
        raise ConfigError([f"cannot read {path}: {e.strerror}"]) from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError([f"{path} is not valid TOML: {e}"]) from None
    cfg, problems = check(data, read_secrets(folder / SECRETS))
    if problems:
        raise ConfigError(problems)
    cfg["home"] = folder
    return cfg


# ---------------------------------------------------------------- checking

class _Said:
    """Collects the problems of one part of the file, each starting with where it is."""

    def __init__(self, problems: list[str], where: str):
        self.problems, self.where = problems, where

    def __call__(self, text: str) -> None:
        self.problems.append(f"{self.where}: {text}")

    def unknown(self, table: dict, known) -> None:
        for key in table:
            if key not in known:
                near = difflib.get_close_matches(str(key), list(known), n=1)
                self(f"unknown key '{key}'" + (f" (did you mean '{near[0]}'?)" if near else f"; the keys are {', '.join(known)}"))


def _strings(value, say, what: str, most: int = 50, length: int = 400) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        say(f"{what} must be a list of strings, like [\"a\", \"b\"]")
        return []
    if len(value) > most or any(not v.strip() or len(v) > length or "\x00" in v or "\n" in v for v in value):
        say(f"{what} takes at most {most} entries, none empty and none over {length} characters")
        return []
    return value


def _pattern(value, say, what: str, groups: tuple = ()):
    if not isinstance(value, str) or not value or len(value) > 500:
        say(f"{what} must be a regular expression in quotes (single quotes keep backslashes as they are)")
        return None
    try:
        found = re.compile(value)
    except re.error as e:
        say(f"{what} is not a valid regular expression: {e}")
        return None
    for group in groups:
        if group not in found.groupindex:
            say(f"{what} needs a named group (?P<{group}>...)")
            return None
    return found


def check(data: dict, secrets: dict[str, str] | None = None) -> tuple[dict, list[str]]:
    """(the config in the shape the rest of the program uses, the problems). With problems, don't use it."""
    problems: list[str] = []
    top = _Said(problems, "mothership.toml")
    top.unknown(data, ("mode", "timezone", "ship", "notify", "budget", "crew", "page"))
    cfg = {"mode": data.get("mode", "watch"), "timezone": data.get("timezone", ""), "ships": [], "notify": {}, "budget": {},
           "crew": _crew(data.get("crew", {}), problems)}
    cfg["page"] = _page(data.get("page", {}), problems)
    if cfg["mode"] not in MODES:
        top(f"mode must be watch, lookout or full; got {cfg['mode']!r}")
    if cfg["timezone"]:
        try:
            zoneinfo.ZoneInfo(cfg["timezone"])
        except Exception:
            top(f"timezone {cfg['timezone']!r} is not a zone this machine knows; write one like \"Europe/Berlin\", "
                f"or leave it out for the machine's own")
    ships = data.get("ship", [])
    if isinstance(ships, dict):
        top("a ship is written [[ship]] with double brackets, once per app; found [ship]")
        ships = []
    elif not isinstance(ships, list):
        top("ship must be [[ship]] tables")
        ships = []
    for n, raw in enumerate(ships, 1):
        ship = _ship(raw, n, problems)
        if ship:
            cfg["ships"].append(ship)
    _across(cfg["ships"], problems)
    cfg["notify"] = _notify(data.get("notify", {}), secrets or {}, problems)
    budget = data.get("budget", {})
    say = _Said(problems, "[budget]")
    if not isinstance(budget, dict):
        say("must be a table")
    else:
        say.unknown(budget, BUDGET_KEYS)
        for key, value in budget.items():
            if key in BUDGET_KEYS and (isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10_000):
                say(f"{key} must be a number of dollars, 0 or more; got {value!r}")
            elif key in RUN_BOUNDS and not RUN_BOUNDS[key][0] <= value <= RUN_BOUNDS[key][1]:
                low, high, what = RUN_BOUNDS[key]
                say(f"{key} is what {what} may cost: between {low} and {high} dollars; got {value!r}")
        cfg["budget"] = {k: float(v) for k, v in budget.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return cfg, problems


def _crew(raw, problems: list[str]) -> dict:
    """[crew]: the model the crew runs on, and whether the Engineer may run without bubblewrap."""
    say = _Said(problems, "[crew]")
    if not isinstance(raw, dict):
        say("must be a table")
        return {"model": "sonnet", "bubblewrap": True}
    say.unknown(raw, ("model", "bubblewrap"))
    model = raw.get("model", "sonnet")
    if not isinstance(model, str) or not MODEL.match(model):
        say("model must be sonnet, opus or haiku (the newest of each), or a model's full name like \"claude-sonnet-5-5\"")
        model = "sonnet"
    wrap = raw.get("bubblewrap", True)
    if not isinstance(wrap, bool):
        say(f"bubblewrap must be true or false (no quotes); got {wrap!r}")
        wrap = True
    return {"model": model, "bubblewrap": wrap}


def _ship(raw, n: int, problems: list[str]) -> dict | None:
    if not isinstance(raw, dict):
        problems.append(f"ship number {n}: must be a [[ship]] table")
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        problems.append(f"ship number {n}: name must be 1–32 of a–z, 0–9, - and _, starting with a letter or digit; got {name!r}")
        return None
    say = _Said(problems, f"ship '{name}'")
    say.unknown(raw, SHIP_KEYS)
    ship = {"name": name, "weight": raw.get("weight", "medium"), "docker": [], "journald": [], "files": [], "web": None,
            "repo": "", "test": "", "test_env": "", "copy_of": raw.get("copy_of", ""), "restart": raw.get("restart", False),
            "critical": None, "parse": [], "noise": [], "group": [], "fixes": raw.get("fixes", "ask"),
            "auto_merge": raw.get("auto_merge", False), "fix_deny": []}
    if ship["weight"] not in WEIGHTS:
        say(f"weight must be high, medium or low; got {ship['weight']!r}")
    if not isinstance(ship["copy_of"], str):
        say("copy_of must be the name of the ship this one is a test copy of, in quotes")
        ship["copy_of"] = ""
    if not isinstance(ship["restart"], bool):
        say(f"restart must be true or false (no quotes); got {ship['restart']!r}")
    for key in ("repo", "test"):
        value = raw.get(key, "")
        if not isinstance(value, str) or len(value) > 400 or "\n" in value:
            say(f"{key} must be one line of text in quotes")
        else:
            ship[key] = value
    if ship["repo"] and not ship["repo"].startswith("/"):
        say(f"repo must be the full path of the checkout, starting with /; got {ship['repo']!r}")
    env = raw.get("test_env", "")
    if env:
        hidden = [p for p in (*NOT_ENV, *sandbox.HIDDEN) if isinstance(env, str) and (env == p or env.startswith(p + "/"))]
        if not isinstance(env, str) or not testenv.PATH.match(env) or env != os.path.normpath(env):
            say("test_env must be the full path of a folder, like \"/usr/local/lib/mothership-crew/envs/" + name + "\"")
        elif hidden:
            say(f"test_env cannot be under {hidden[0]}: the crew's units cannot see it there "
                f"(./mothership testenv {name} builds one in /usr/local/lib/mothership-crew/envs/)")
        else:
            ship["test_env"] = env
    if ship["fixes"] not in FIXES:
        say(f"fixes must be \"ask\" (a fix waits for your go-ahead), \"auto\" or \"off\"; got {ship['fixes']!r}")
        ship["fixes"] = "ask"
    if not isinstance(ship["auto_merge"], bool):
        say(f"auto_merge must be true or false (no quotes); got {ship['auto_merge']!r}")
        ship["auto_merge"] = False
    elif ship["auto_merge"] and not ship["repo"]:
        say("auto_merge = true merges the crew's pull requests, and this ship names no repo")
    elif ship["auto_merge"] and ship["fixes"] == "auto":
        # A fix started by a verdict alone (and the verdict is read from log text anyone can
        # write) must not also be merged without the owner: one of the two stays theirs.
        say("auto_merge = true needs fixes = \"ask\": a fix nobody asked for is never merged by itself")
        ship["auto_merge"] = False
    ship["fix_deny"] = _strings(raw.get("fix_deny", []), say, "fix_deny", most=30, length=100)

    logs = raw.get("logs", {})
    if not isinstance(logs, dict):
        say("logs must be a table, like logs = { docker = [\"shop-api\"] }")
        logs = {}
    _Said(problems, f"ship '{name}': logs").unknown(logs, ("docker", "journald", "files"))
    for key, rule, hint in (("docker", CONTAINER, "a container's name as `docker ps` shows it"),
                            ("journald", UNIT, "a unit's name as `systemctl` shows it, like shop.service")):
        for value in _strings(logs.get(key, []), say, f"logs.{key}", most=40, length=255):
            if rule.match(value):
                ship[key].append(value)
            else:
                say(f"logs.{key}: {value!r} is not {hint}")
    for value in _strings(logs.get("files", []), say, "logs.files", most=20):
        if value.startswith("/"):
            ship["files"].append(value)
        else:
            say(f"logs.files: {value!r} must be a full path starting with / (a * in it matches many files)")
    ship["web"] = _web(raw.get("web"), name, problems)
    if ship["restart"] is True and not ship["docker"]:
        say("restart = true starts a Docker container that went down, and this ship lists none under logs.docker")

    words = _strings(raw.get("critical_words", []), say, "critical_words", length=60)
    if words:     # whole words, any case
        ship["critical"] = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w.strip()) for w in words) + r")(?!\w)", re.IGNORECASE)
    for i, rule in enumerate(_tables(raw.get("parse", []), say, "parse"), 1):
        at = _Said(problems, f"ship '{name}': parse rule {i}")
        at.unknown(rule, ("sources", "format", "pattern", "level_key", "message_key"))
        kind = rule.get("format")
        made = {"sources": _strings(rule.get("sources", ["*"]), at, "sources"), "format": kind, "pattern": None,
                "level_key": rule.get("level_key", "level"), "message_key": rule.get("message_key", "message")}
        if kind == "text":
            made["pattern"] = _pattern(rule.get("pattern"), at, "pattern", groups=("level",))
        elif kind != "json":
            at(f"format must be \"json\" or \"text\"; got {kind!r}")
        if not isinstance(made["level_key"], str) or not isinstance(made["message_key"], str):
            at("level_key and message_key must be the names of two keys, in quotes")
        ship["parse"].append(made)
    for i, rule in enumerate(_tables(raw.get("noise", []), say, "noise"), 1):
        at = _Said(problems, f"ship '{name}': noise rule {i}")
        at.unknown(rule, ("contains", "all", "reason"))
        if ("contains" in rule) == ("all" in rule):
            at("needs contains = \"…\" (the text a line holds) or all = [\"…\", \"…\"] (every piece in the line), one of the two")
        elif "contains" in rule:
            if not isinstance(rule["contains"], str) or not rule["contains"].strip() or len(rule["contains"]) > 400:
                at("contains must be the text a line holds to count as noise, in quotes")
            else:
                ship["noise"].append((rule["contains"],))
        else:
            pieces = rule["all"]
            if (not isinstance(pieces, list) or not 1 <= len(pieces) <= 10
                    or not all(isinstance(p, str) and p.strip() and len(p) <= 400 for p in pieces)):
                at("all must be a list of 1–10 pieces of text, every one of them in a line that is noise, like all = [\"a\", \"b\"]")
            else:
                ship["noise"].append(tuple(pieces))
    for i, rule in enumerate(_tables(raw.get("group", []), say, "group"), 1):
        at = _Said(problems, f"ship '{name}': group rule {i}")
        at.unknown(rule, ("name", "pattern"))
        found = _pattern(rule.get("pattern"), at, "pattern")
        label = rule.get("name", rule.get("pattern", ""))
        if not isinstance(label, str):
            at("name must be text in quotes")
        elif found:
            ship["group"].append({"name": label[:80], "pattern": found})
    return ship


def _tables(value, say, what: str) -> list[dict]:
    if isinstance(value, list) and all(isinstance(v, dict) for v in value) and len(value) <= 50:
        return value
    say(f"{what} rules are written [[ship.{what}]] with double brackets, under their ship (50 at most)")
    return []


def _web(raw, name: str, problems: list[str]) -> dict | None:
    """web = { caddy = "<access log>", host = "shop.example" }, or nginx/apache with a log of their own."""
    if raw is None:
        return None
    say = _Said(problems, f"ship '{name}': web")
    if not isinstance(raw, dict):
        say("must be a table, like web = { caddy = \"/var/log/caddy/access.log\", host = \"shop.example\" }")
        return None
    say.unknown(raw, ("caddy", "nginx", "apache", "host"))
    kinds = [k for k in ("caddy", "nginx", "apache") if k in raw]
    if len(kinds) != 1:
        say("names exactly one access log: caddy = \"...\", nginx = \"...\" or apache = \"...\"")
        return None
    path = raw[kinds[0]]
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 400 or "\x00" in path or "\n" in path:
        say(f"{kinds[0]} must be the full path of the access log, starting with /")
        return None
    hosts = raw.get("host", [])
    hosts = [hosts] if isinstance(hosts, str) else hosts
    if not isinstance(hosts, list) or not all(isinstance(h, str) and HOST.match(h.lower()) for h in hosts) or len(hosts) > 20:
        say("host must be a host name like \"shop.example\" (or a list of them), without https:// or a path")
        return None
    if kinds[0] == "caddy" and not hosts:
        say("a Caddy log holds every site, so host is needed: web = { caddy = \"...\", host = \"shop.example\" }")
        return None
    # nginx and Apache write the same "combined" lines, which name no host: the file is the site.
    return {"format": "caddy" if kinds[0] == "caddy" else "combined", "path": path, "hosts": [h.lower() for h in hosts]}


def _across(ships: list[dict], problems: list[str]) -> None:
    """What only shows when the ships are looked at together."""
    names = [s["name"] for s in ships]
    for name in sorted({n for n in names if names.count(n) > 1}):
        problems.append(f"ship '{name}': the name is used by {names.count(name)} ships; each needs its own")
    for kind, what in (("docker", "container"), ("journald", "unit"), ("files", "log file")):
        owner: dict[str, str] = {}
        for ship in ships:
            for source in ship[kind]:
                if owner.setdefault(source, ship["name"]) != ship["name"]:
                    problems.append(f"ship '{ship['name']}': {what} '{source}' is already watched by ship "
                                    f"'{owner[source]}'; list it under one ship only")
    for ship in ships:
        copy = ship["copy_of"]
        if copy and (copy == ship["name"] or copy not in names):
            near = difflib.get_close_matches(copy, [n for n in names if n != ship["name"]], n=1)
            problems.append(f"ship '{ship['name']}': copy_of names the ship this one is a test copy of, and there is "
                            f"no other ship called '{copy}'" + (f" (did you mean '{near[0]}'?)" if near else ""))


def _url(value, say, what: str, prefixes: tuple = ()) -> str:
    """An http(s) address, or "" with the problem said. The value itself is never shown: it is a secret."""
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        say(f"{what} must be an address in quotes, with no spaces (the value is not shown here)")
        return ""
    try:
        parts = urllib.parse.urlsplit(value)
        usable = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        usable = False
    if not usable:
        say(f"{what} must be an address starting with https:// (the value is not shown here)")
        return ""
    if prefixes and not value.startswith(prefixes):
        say(f"{what} must start with {prefixes[0]} (the value is not shown here)")
        return ""
    return value


def _notify(raw, secrets: dict[str, str], problems: list[str]) -> dict:
    """The notifiers that are on, each with what it needs. A value the config leaves out comes from secrets.env."""
    say = _Said(problems, "[notify]")
    if not isinstance(raw, dict):
        say("must be a table")
        return {}
    say.unknown(raw, ("ntfy", "discord", "slack", "telegram", "email", "webhook"))
    wanted: dict[str, dict] = {}
    for key in ("ntfy", "discord", "slack", "webhook"):
        if isinstance(raw.get(key), str):
            wanted[key] = {"url": raw[key]}
        elif isinstance(raw.get(key), dict) and key == "ntfy":
            _Said(problems, "[notify] ntfy").unknown(raw[key], ("url", "token"))
            wanted[key] = dict(raw[key])
        elif key in raw:
            say(f"{key} must be its address in quotes")
    for key, keys in (("telegram", ("token", "chat")), ("email", ("smtp", "port", "user", "password", "to", "from"))):
        if isinstance(raw.get(key), dict):
            _Said(problems, f"[notify] {key}").unknown(raw[key], keys)
            wanted[key] = dict(raw[key])
        elif key in raw:
            say(f"{key} must be a table, like {key} = {{ {keys[0]} = \"...\", ... }}")
    for name, (key, field) in SECRET_KEYS.items():
        # An address or a bot token in secrets.env turns its notifier on; the others only fill one in.
        if secrets.get(name) and (key in wanted or field == "url" or name == "TELEGRAM_TOKEN"):
            wanted.setdefault(key, {}).setdefault(field, secrets[name])

    on: dict[str, dict] = {}
    for key, conf in wanted.items():
        at = _Said(problems, f"[notify] {key}")
        before = len(problems)
        if key in ("ntfy", "discord", "slack", "webhook"):
            made = {"url": _url(conf.get("url"), at, "the address", DISCORD if key == "discord" else ())}
            if key == "ntfy":
                made["token"] = conf.get("token", "")
                if not isinstance(made["token"], str) or "\n" in made["token"] or "\r" in made["token"]:
                    at("token must be one line of text in quotes")
        elif key == "telegram":
            made = {"token": conf.get("token", ""), "chat": str(conf.get("chat", ""))}
            if not isinstance(made["token"], str) or not re.fullmatch(r"\d{3,20}:[A-Za-z0-9_-]{20,80}", made["token"]):
                at("token must be the bot's token from @BotFather, like 123456:ABC… (the value is not shown here); "
                   "put it in the config or as TELEGRAM_TOKEN in secrets.env")
            if not re.fullmatch(r"-?\d{1,20}|@[A-Za-z0-9_]{3,64}", made["chat"]):
                at("chat must be the chat's number (or @channelname); put it in the config or as TELEGRAM_CHAT in secrets.env")
        else:
            made = _email(conf, at)
        if len(problems) == before:
            on[key] = made
    return on


def _page(raw, problems: list[str]) -> dict:
    """[page]: where the ship page listens. Off the machine only when the owner says so (doctor warns: no TLS)."""
    say = _Said(problems, "[page]")
    page = {"enabled": True, "listen": "127.0.0.1", "port": 7373, "hosts": []}
    if not isinstance(raw, dict):
        say("must be a table, like [page] with port = 7373 under it")
        return page
    say.unknown(raw, tuple(page))
    if not isinstance(raw.get("enabled", True), bool):
        say(f"enabled must be true or false (no quotes); got {raw['enabled']!r}")
    else:
        page["enabled"] = raw.get("enabled", True)
    port = raw.get("port", 7373)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        say(f"port must be a number from 1024 to 65535; got {port!r}")
    else:
        page["port"] = port
    listen = raw.get("listen", "127.0.0.1")
    try:
        page["listen"] = str(ipaddress.ip_address(listen)) if isinstance(listen, str) else None
    except ValueError:
        page["listen"] = None
    if page["listen"] is None:
        say("listen must be an address of this machine in quotes: \"127.0.0.1\" (only this machine, the default) "
            "or \"0.0.0.0\" (every network it is on)")
        page["listen"] = "127.0.0.1"
    hosts = raw.get("hosts", [])
    if not isinstance(hosts, list) or len(hosts) > 10 or not all(isinstance(h, str) and HOST.match(h.lower()) for h in hosts):
        say("hosts must be a list of the names the page is reached by, like [\"ship.example\"], without https:// or a port")
    else:
        page["hosts"] = [h.lower() for h in hosts]
    return page


def _email(conf: dict, at) -> dict:
    smtp = conf.get("smtp", "")
    host, _, port = smtp.partition(":") if isinstance(smtp, str) else ("", "", "")
    port = conf.get("port", port or 587)
    if not host or not HOST.match(host.lower()):
        at("smtp must be the mail server's name, like \"smtp.example.com\"")
    if isinstance(port, str) and port.isdigit():
        port = int(port)
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        at("port must be a number (587 when left out)")
    to = conf.get("to", [])
    to = [to] if isinstance(to, str) else to
    plain = re.compile(r"^[^@\s<>,;]{1,64}@[^@\s<>,;]{1,255}$")
    if not isinstance(to, list) or not to or not all(isinstance(a, str) and plain.match(a) for a in to) or len(to) > 10:
        at("to must be the address the mail goes to, like \"you@example.com\" (or a list of up to 10)")
    user, password, sender = conf.get("user", ""), conf.get("password", ""), conf.get("from", "")
    if not all(isinstance(v, str) and "\n" not in v and "\r" not in v for v in (user, password, sender)):
        at("user, password and from must each be one line of text in quotes")
        user = password = sender = ""
    sender = sender or (user if "@" in user else "")
    if not sender or not plain.match(sender):
        at("from must be the address the mail is sent from, like \"mothership@example.com\"")
    return {"smtp": host, "port": port, "user": user, "password": password, "to": to, "from": sender}
