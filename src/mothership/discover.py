"""`init`: looks at the machine and writes the config, with comments.

Running Docker containers become ships: one per Compose project, and one per container that
belongs to none. A Compose project whose folder is a git checkout gets its `repo`. Running
systemd services become ships too, one each, when they look like an app of the owner's: the
program or its working folder lies under /opt, /srv, /home, /usr/local or /var/www, and the name
is not one of the system's own (DENY). A distribution's packages (nginx, postgres) live in /usr
and are left out; they are added by hand. A ship whose
name ends in -test or -staging, beside a ship with the rest of the name, is marked as its copy.
Every ship gets weight "medium": how much an app matters is the one thing only its owner knows.

An existing config is never written over: what `init` would add is printed instead.
"""

import json
import os
import re
from pathlib import Path

from . import config

PROJECT = "com.docker.compose.project"
FOLDER = "com.docker.compose.project.working_dir"
COPIES = ("-test", "-staging", "_test", "_staging")
# … or beside a sibling that says it is the real one: shop-staging next to shop-production.
REAL = ("production", "prod", "live")
TRIAL = ("staging", "stage", "test", "dev")
REPO_UP = 3                # folders above the Compose folder looked at for the checkout (app/deploy/compose.yml)
APP_PLACES = ("/opt/", "/srv/", "/home/", "/usr/local/", "/var/www/")
# The system's own services, and tools that live under /home or /opt but are no app: never proposed.
# A name ending in - . or @ is a start (systemd-resolved, getty@tty1, actions.runner.owner-repo.name);
# the rest are whole names, so `cron` leaves `cronicle` alone.
DENY = ("systemd-", "getty@", "serial-getty@", "user@", "user-runtime-dir@", "snap.", "cloud-", "actions.runner.", "mothership-",
        "dbus", "dbus-broker", "ssh", "sshd", "cron", "crond", "anacron", "atd", "snapd", "docker", "containerd", "podman",
        "polkit", "rsyslog", "unattended-upgrades", "udisks2", "networkd-dispatcher", "NetworkManager", "ModemManager",
        "wpa_supplicant", "accounts-daemon", "multipathd", "irqbalance", "packagekit", "fwupd", "chrony", "chronyd", "ntp",
        "avahi-daemon", "cups", "bluetooth", "thermald", "upower", "mothership", "gitlab-runner", "postfix", "exim4")
ASKED = {"1": ("ntfy", "NTFY", "its topic address, like https://ntfy.sh/a-name-nobody-can-guess"),
         "2": ("Discord", "DISCORD", "the channel's webhook address (Channel settings → Integrations → Webhooks)"),
         "3": ("Slack", "SLACK", "the incoming webhook's address"),
         "4": ("Telegram", "TELEGRAM_TOKEN", "the bot's token from @BotFather"),
         "5": ("a webhook of your own", "WEBHOOK", "the address that takes a JSON POST")}

HEAD = """\
# Mothership's config. docs/CONFIG.md in the clone explains every key.
# After an edit, `./mothership doctor` checks it; the running watch reads it again on its next pass.

mode = "watch"                    # watch: no AI anywhere; `./mothership claude` makes it lookout (--fixes: full)
# timezone = "Europe/Berlin"        # the clock for the morning summary and the times shown; default: this machine's
"""

NOTIFY = """
# Where alarms (S1) and the morning summary go. Any of these, or none: `./mothership status` always
# shows everything. An address is a secret: it may stand here, or in secrets.env beside this file
# as NTFY=..., DISCORD=..., SLACK=..., TELEGRAM_TOKEN=... and TELEGRAM_CHAT=..., WEBHOOK=..., SMTP_PASSWORD=...
[notify]
# ntfy = "https://ntfy.sh/a-name-nobody-can-guess"
# discord = "https://discord.com/api/webhooks/..."
# slack = "https://hooks.slack.com/services/..."
# telegram = { token = "123456:ABC...", chat = "123456789" }
# email = { smtp = "smtp.example.com", user = "you@example.com", to = "you@example.com" }
# webhook = "https://example.com/hook"

[budget]                          # for the crew, when it exists; nothing is spent in watch mode
day_usd = 4.0
week_usd = 15.0
"""

EXAMPLE = """
# No running Docker containers or app services were found, so here is a ship to fill in. Remove the # signs,
# keep the one `logs` line that fits, and run `./mothership doctor`.
#
# [[ship]]
# name = "shop"                   # a–z, 0–9, - and _
# weight = "high"                 # high | medium | low: how loud its trouble is
# logs = { journald = ["shop.service"] }          # a systemd service
# logs = { files = ["/var/log/shop/*.log"] }      # plain log files
# logs = { docker = ["shop-api", "shop-web"] }    # Docker containers
# web = { nginx = "/var/log/nginx/shop.access.log" }                     # optional: 5xx answers to users
# web = { caddy = "/var/log/caddy/access.log", host = "shop.example" }   # (Caddy's JSON log holds every site)
"""


def ship_name(raw: str, taken: set[str]) -> str:
    """A name the config accepts, made from a Compose project or a container name, and not used yet."""
    base = re.sub(r"[^a-z0-9_-]+", "-", raw.lower()).strip("-_")[:28] or "ship"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    taken.add(name)
    return name


def denied(stem: str) -> bool:
    return any(stem.startswith(d) if d[-1] in "-.@" else stem == d for d in DENY)


def app_services(services: list[dict] | None) -> list[dict]:
    """The services (as `systemctl show` describes them) that look like an app of the owner's:
    {"unit", "folder"}. A name systemd would not take, or that could be read as an option, is left out."""
    found = []
    for s in services or []:
        unit, start, folder = (str(s.get(k, "")) if isinstance(s, dict) else "" for k in ("Id", "ExecStart", "WorkingDirectory"))
        if not unit.endswith(".service") or not config.UNIT.match(unit) or denied(unit.removesuffix(".service")):
            continue
        program = re.search(r"\bpath=([^ ;]+)", start)
        folder = folder.lstrip("-!")
        if not folder.startswith("/") or len(folder) > 400 or "\n" in folder:
            folder = ""
        if (program and program.group(1).startswith(APP_PLACES)) or folder.startswith(APP_PLACES):
            found.append({"unit": unit, "folder": folder})
    return sorted(found, key=lambda s: s["unit"].lower())


def propose(containers: list[dict], exists=os.path.exists, services: list[dict] | None = None) -> list[dict]:
    """Ships for these `docker inspect` results and these services (app_services): name, containers
    or units, repo, copy_of."""
    groups: dict[tuple, dict] = {}
    for c in containers:
        try:
            name = str(c["Name"]).lstrip("/")
            labels = (c.get("Config") or {}).get("Labels") or {}
        except (KeyError, TypeError, AttributeError):
            continue
        if not config.CONTAINER.match(name) or not isinstance(labels, dict):
            continue
        project = labels.get(PROJECT)
        key = ("project", project) if isinstance(project, str) and project else ("container", name)
        group = groups.setdefault(key, {"containers": [], "folder": ""})
        group["containers"].append(name)
        folder = labels.get(FOLDER)
        if isinstance(folder, str) and folder.startswith("/") and len(folder) < 400 and "\n" not in folder:
            group["folder"] = folder
    taken: set[str] = set()
    ships = []
    for (_, raw), group in sorted(groups.items(), key=lambda item: item[0][1].lower()):
        ships.append({"name": ship_name(raw, taken), "containers": sorted(group["containers"]), "units": [],
                      "repo": checkout(group["folder"], exists), "copy_of": ""})
    for service in services or []:
        ships.append({"name": ship_name(service["unit"].removesuffix(".service"), taken), "containers": [],
                      "units": [service["unit"]], "repo": checkout(service["folder"], exists), "copy_of": ""})
    names = {s["name"] for s in ships}
    for ship in ships:
        for ending in COPIES:
            if ship["name"].endswith(ending) and ship["name"][:-len(ending)] in names:
                ship["copy_of"] = ship["name"][:-len(ending)]
        stem, _, last = ship["name"].replace("_", "-").rpartition("-")
        if not ship["copy_of"] and stem and last in TRIAL:
            real = [n for n in names if n.replace("_", "-") in {f"{stem}-{word}" for word in REAL}]
            if len(real) == 1:
                ship["copy_of"] = real[0]
    return ships


def checkout(folder: str, exists) -> str:
    """The git checkout the Compose folder is in: itself, or a folder a few levels up (many keep
    the Compose file in app/deploy/). Never the root of the disk."""
    for _ in range(REPO_UP + 1):
        if not folder or folder == "/":
            return ""
        if exists(os.path.join(folder, ".git")):
            return folder
        folder = os.path.dirname(folder.rstrip("/"))
    return ""


def block(ship: dict) -> str:
    """One [[ship]] as TOML, with the optional keys shown as comments."""
    lines = ["", "[[ship]]", f"name = {json.dumps(ship['name'])}",
             f'weight = "{"low" if ship["copy_of"] else "medium"}"' + " " * (20 if ship["copy_of"] else 17) + "# high | medium | low: how loud its trouble is",
             f"logs = {{ docker = {json.dumps(ship['containers'])} }}" if ship["containers"]
             else f"logs = {{ journald = {json.dumps(ship['units'])} }}"]
    if ship["repo"]:
        lines.append(f"repo = {json.dumps(ship['repo'])}")
    if ship["copy_of"]:
        lines.append(f"copy_of = {json.dumps(ship['copy_of'])}      # a test copy: the same trouble as on {ship['copy_of']} is counted, not raised")
    lines.append('# web = { caddy = "/var/log/caddy/access.log", host = "shop.example" }   # 5xx answers to users')
    if ship["containers"]:
        lines.append("# restart = true                  # start a crashed container again (3 times a day at most)")
    lines += ['# critical_words = ["payment", "login"]     # on a high ship, an error holding one of these is an alarm']
    return "\n".join(lines) + "\n"


def pick(ships: list[dict], ask, say) -> list[dict]:
    """What was found is a guess: the person at the terminal keeps the ones to watch. Containers and
    services alike, so an app that runs on this machine but is not for Mothership can be left out
    (on the first real machine with other apps, every container was written without a question).
    A test copy kept without its original is no copy of anything in the config."""
    if not ships:
        return ships
    width = max(len(s["name"]) for s in ships)
    say("\nThese running apps were found:")
    for n, ship in enumerate(ships, 1):
        say(f"  {n:>2} {ship['name']:<{width}}  {', '.join(ship['containers'] + ship['units'])}")
    answer = ask("Watch which? Enter: all of them, 0: none, or their numbers (like 1 3)\n> ").replace(",", " ").split()
    if not answer:
        return ships
    if answer == ["0"]:
        return []
    if not all(a.isdigit() and 1 <= int(a) <= len(ships) for a in answer):
        say("That is not a list of the numbers shown, so all of them are kept; remove a ship from the config to stop watching it.")
        return ships
    keep = {int(a) - 1 for a in answer}
    kept = [s for n, s in enumerate(ships) if n in keep]
    names = {s["name"] for s in kept}
    return [s if not s["copy_of"] or s["copy_of"] in names else dict(s, copy_of="") for s in kept]


def write_new(path: Path, text: str) -> None:
    """The file made for its owner only, and never over an existing one."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def save_secret(folder: Path, name: str, value: str) -> None:
    """NAME=value in secrets.env (mode 600), replacing an earlier line for the same name."""
    path = folder / config.SECRETS
    kept = [l for l in (path.read_text().splitlines() if path.exists() else []) if not l.startswith(f"{name}=")]
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(kept + [f"{name}={value}"]) + "\n")
    os.chmod(path, 0o600)


def ask_notifier(folder: Path, ask, say) -> None:
    """The one question `init` asks: where alarms go. The answer is checked and kept in secrets.env."""
    say("\nWhere should alarms go? (`./mothership status` always shows them; this is for your phone.)")
    say("  1 ntfy   2 Discord   3 Slack   4 Telegram   5 a webhook of your own   Enter: nowhere for now")
    choice = ask("> ").strip()
    if choice not in ASKED:
        say("No notifier for now. The [notify] part of the config shows how to add one (e-mail too).")
        return
    label, name, what = ASKED[choice]
    values = {name: ask(f"Paste {what}:\n> ").strip()}
    if name == "TELEGRAM_TOKEN":
        values["TELEGRAM_CHAT"] = ask("And the number of the chat it writes to (send the bot a message, then see docs/GUIDE.md):\n> ").strip()
    _, problems = config.check({}, values)
    if problems or not all(values.values()):
        say(f"That does not look right, so nothing was saved ({'; '.join(problems) or 'nothing was typed'}).")
        say("Add it later: the [notify] part of the config shows how.")
        return
    for key, value in values.items():
        save_secret(folder, key, value)
    say(f"Saved in {folder / config.SECRETS} (only you can read it). Try it: ./mothership doctor --send")


def init(folder: Path, out, ask, say, yes: bool) -> int:
    config.ensure_home(folder)
    path = folder / config.FILE
    running = out.docker_running()
    services = app_services(out.services())
    found = propose(running or [], out.exists, services)
    if path.exists():
        try:
            cfg = config.load(folder)
        except config.ConfigError:
            say(f"{path} is already there and has problems; `./mothership doctor` lists them. Nothing was changed.")
            return 1
        watched = {c for s in cfg["ships"] for c in s["docker"] + s["journald"]}
        new = propose([c for c in running or [] if str(c.get("Name", "")).lstrip("/") not in watched], out.exists,
                      [s for s in services if s["unit"] not in watched])
        taken = {s["name"] for s in cfg["ships"]}
        for ship in new:
            ship["name"] = ship_name(ship["name"], taken)
        say(f"{path} is already there, and init never writes over it.")
        if new:
            say("These running containers and services are in no ship yet. To watch them, add this to the config:")
            say("".join(block(s) for s in new))
        else:
            say("Every running container and app service is in a ship already." if running or services
                else "No running Docker containers or app services to add.")
        return 0
    if not yes:
        found = pick(found, ask, say)
    write_new(path, HEAD + ("".join(block(s) for s in found) if found else EXAMPLE) + NOTIFY)
    say(f"Wrote {path}")
    if found:
        say(f"\nFound {len(found)} ship{'' if len(found) == 1 else 's'} from the running Docker containers and services:")
        for ship in found:
            extra = "".join([f", repo {ship['repo']}" if ship["repo"] else "", f", a copy of {ship['copy_of']}" if ship["copy_of"] else ""])
            say(f"  {ship['name']:<{max(len(s['name']) for s in found)}}  {', '.join(ship['containers'] + ship['units'])}{extra}")
        say("\nEvery ship has weight \"medium\", and a test copy \"low\". Set the ones that matter most to \"high\":")
        say("that decides what is an alarm and what is only counted.")
    else:
        why = "Docker is not here (or this user may not use it)" if running is None else "No Docker containers are running"
        say(f"\n{why}, and no running service looks like an app of your own, so the config holds a commented example instead.")
        say("To watch a systemd service or plain log files, open it and fill in the [[ship]] block: three lines.")
    if not yes:
        ask_notifier(folder, ask, say)
    say("\nNext:  ./mothership doctor     checks everything, and says how to fix what it finds")
    return 0
