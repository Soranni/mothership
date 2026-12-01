"""`./mothership claude --fixes`: arms the crew with the Engineer and the Gunner (mode = "full").

It needs the Lookout set up first (`./mothership claude`), then, in order: the code host's token
(asked for without echo, checked for its shape, tried against each ship's repository, kept in
the owner's own secrets.env, never in root's files and never in a run's reach); what each ship's
CI would do with a crew branch; and, with sudo and each command shown, the runner's new files,
bubblewrap's AppArmor profile where the machine restricts user namespaces, the Engineer's unit
drop-in, a probe of bubblewrap as the sandbox user (installed from the system's packages first when it is
missing, if the owner says yes), and the two timers. Without a working
bubblewrap the Engineer runs only if the owner says so, after being told what is weaker.

    ./mothership claude --fixes            set up, and mode = "full"
    ./mothership claude --fixes --off      back to mode = "lookout" (the Engineer's and Gunner's timers off)
    ./mothership claude --fixes --dry-run  every step and command, none run
"""

import getpass
import os
import re
import shutil
import stat
from pathlib import Path

from . import ciguard, codehost, config, connect, crew, sandbox, service, shipyard, testenv

ABOUT = """\
This lets the crew write fixes. When the Lookout judges an incident fixable by a small code
change, and you say so (on the page, or ./mothership fix <id>; or by itself on a ship with
fixes = "auto"), the Engineer writes the fix in its sandbox: a copy of the code, a shell, no
network but the model's API, no code-host credential. Mothership checks the patch and the
Gunner, a second agent that can only read, reviews it; only after its approval does Mothership
commit it as you, push a crew/ branch and open a pull request. Merging stays yours, unless a ship says auto_merge = true. Nothing is deployed.

What happens now, in order:
  1. a GitHub token for the pull requests (it is not shown);
  2. what each ship's CI would do with a crew branch;
  3. with sudo, saying why each time: the runner's new files, bubblewrap, the Engineer's unit,
     a test of bubblewrap as the sandbox user, the two timers;
  4. only if that worked: mode = "full" in your config.
"""
TOKEN_HOW = """\
A fine-grained personal access token, made at github.com → Settings → Developer settings →
Fine-grained tokens: "Only select repositories" (the ships' repositories, nothing else), and
Repository permissions: Contents "Read and write", Pull requests "Read and write" (Metadata
"Read" comes with them). No other permission. Give it an expiry date you will remember."""
WEAKER = """\
bubblewrap does not work here, so the agent program cannot keep the credential out of the
Engineer's shell. Without it, a fooled Engineer can read the model credential (your Claude token
or key) from its own process. Mothership still checks every patch and every answer for
credentials and stops the crew on a hit, and a run reaches no network but the model's API; but
the model's API itself takes any key, so a stolen credential could be carried out through it
under someone else's account. docs/SECURITY.md, «Without bubblewrap», says it all.
If you go on without it, use an API key with a spending limit, in a workspace of its own."""


ONSUCCESS = 249          # the first systemd with OnSuccess=, which starts the sealed test run


def systemd_version(out) -> int:
    """systemd's version number, or 0 when it cannot be told."""
    try:
        m = re.match(r"systemd (\d+)", out.run(["systemctl", "--version"], timeout=10)[1])
    except Exception:
        return 0
    return int(m[1]) if m else 0


def write_secret(folder: Path, name: str, value: str) -> None:
    """NAME=value into secrets.env, mode 600, replacing the line that is there."""
    path = folder / config.SECRETS
    try:
        lines = [line for line in path.read_text().splitlines() if line.strip().partition("=")[0].strip() != name]
    except OSError:
        lines = []
    data = "\n".join(lines + ([f"{name}={value}"] if value else [])) + "\n"
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(fd, 0o600)
        f.write(data)


# The system's own package for bubblewrap, by the package manager found first.
# bubblewrap and socat: the agent program's sandbox needs both (sandbox.SOCAT).
PACKAGERS = (("apt-get", ["apt-get", "install", "-y", "bubblewrap", "socat"]), ("dnf", ["dnf", "install", "-y", "bubblewrap", "socat"]),
             ("zypper", ["zypper", "--non-interactive", "install", "bubblewrap", "socat"]),
             ("pacman", ["pacman", "-S", "--needed", "--noconfirm", "bubblewrap", "socat"]), ("apk", ["apk", "add", "bubblewrap", "socat"]))


def sandbox_programs(out) -> bool:
    """bubblewrap and socat are both there."""
    return out.exists(sandbox.BWRAP) and out.exists(sandbox.SOCAT)


def install_bwrap(out, say, ask, yes: bool, dry: bool) -> bool:
    """bubblewrap from the system's own packages when it is missing: offered (yes by default), with
    the command shown. True when it is there afterwards. On the first real machine it was missing,
    and the owner had to install it by hand and start the whole setup again."""
    found = next((command for program, command in PACKAGERS if out.has(program)), None)
    if found is None:
        say("\n● bubblewrap\n  bubblewrap and socat are not both installed, and no package manager this knows was found. Install\n"
            "  them with your system's own tools, then run this again; or go on without them (asked below).")
        return False
    say("\n● bubblewrap\n  bubblewrap and socat are not both installed. The agent program's sandbox needs them to keep your\n"
        "  Claude credential out of the Engineer's shell; they come from your system's own packages.")
    if not yes and ask(f"  Install it now ({' '.join(found)})? [Y/n] ").strip().lower() not in ("", "y", "yes", "j", "ja"):
        say("  Not installed; the Engineer runs without it only if you say so (asked below).")
        return False
    if not connect.do(out, say, [found], dry):
        return False
    return dry or sandbox_programs(out)


def set_bubblewrap(folder: Path, on: bool) -> None:
    """[crew] bubblewrap = true|false in the config, and nothing else."""
    path = folder / config.FILE
    before = path.read_text()
    line = f"bubblewrap = {'true' if on else 'false'}"
    if re.search(r"(?m)^bubblewrap\s*=.*$", before):
        after = re.sub(r"(?m)^bubblewrap\s*=.*$", line, before, count=1)
    elif re.search(r"(?m)^\[crew\]\s*$", before):
        after = re.sub(r"(?m)^\[crew\]\s*$", "[crew]\n" + line, before, count=1)
    else:
        after = before.rstrip("\n") + f"\n\n[crew]\n{line}\n"
    path.write_text(after)
    try:
        if config.load(folder)["crew"]["bubblewrap"] is not on:
            raise config.ConfigError(["the bubblewrap line could not be written"])
    except config.ConfigError:
        path.write_text(before)
        raise


def ships_report(out, cfg: dict, token: str, say) -> list[str]:
    """Each ship that can get fixes: its repository, whether the token reaches it, its CI. The names that can."""
    good = []
    for ship in cfg["ships"]:
        if not ship["repo"] or ship["fixes"] == "off":
            continue
        remote = codehost.remote_of(out, ship["repo"])
        if remote is None:
            say(f"  {ship['name']}: its checkout's origin is not a GitHub address Mothership knows: no fixes for it")
            continue
        info = out.code_host(remote[0], token, remote[1], remote[2]).info()
        where = f"{remote[1]}/{remote[2]}"
        if info is None:
            say(f"  {ship['name']}: the token does not reach {where} (add the repository to the token)")
            continue
        problems = ciguard.check(ciguard.workflows(out, ["-C", ship["repo"]], "HEAD") or {})
        if problems:
            say(f"  {ship['name']}: {where}, but its CI would run a crew branch. Until every job has\n"
                f"      {ciguard.LINE}\n    the clerk refuses to push: " + "; ".join(problems[:3]))
        else:
            say(f"  {ship['name']}: {where} (into {info['default_branch']}); its CI skips crew branches")
        if shipyard.identity(out, ship["repo"]) is None:
            say(f"  {ship['name']}: git has no user.name and user.email for this checkout; commits need them")
        good.append(ship["name"])
    return good


def probe(out, dry: bool, say) -> bool:
    command = sandbox.probe_command(out.place)
    say(connect.shown(command))
    if dry:
        return True
    return out.interactive(connect.sudo(command)) == 0


def run(folder: Path, out, ask, say, *, dry: bool = False, yes: bool = False) -> int:
    if not dry and not service.has_systemd(out):
        say(connect.NOT_HERE)
        return 1
    cfg = None if dry and not (folder / config.FILE).exists() else config.load(folder)
    place = out.place
    say(ABOUT)
    if dry:
        say("DRY RUN: nothing below is run, nothing is asked, nothing is changed.\n")
    elif cfg["mode"] not in ("lookout", "full") or out.crew_uid() is None or not connect.credential_sound(out):
        say("The Lookout comes first: ./mothership claude sets up the sandbox and your Claude. Then run this again.")
        return 1
    token = shipyard.token(folder)
    if dry:
        say("● The token\n" + TOKEN_HOW + "\n  It goes into " + str(folder / config.SECRETS) + " (yours, mode 600) as GITHUB_TOKEN.")
    else:
        if not (token and codehost.TOKEN.match(token) and (yes or ask("A GitHub token is stored. Keep it? [Y/n] ").strip().lower()
                                                             not in ("n", "no"))):
            say(TOKEN_HOW)
            token = out.secret("Paste the token (github_pat_…; it is not shown): ").strip().strip("\"'")
            if not codehost.TOKEN.match(token):
                say("That is not a fine-grained token (they start with github_pat_). Nothing was changed.")
                return 1
        say("\n● The ships\n  What the token reaches, and what each ship's CI would do with a crew/ branch:")
        if not ships_report(out, cfg, token, say):
            say("No ship can get fixes yet (above: why). Nothing was changed.")
            return 1
    version = 0 if dry else systemd_version(out)
    if 0 < version < ONSUCCESS:
        say(f"The Engineer's tests run in a unit systemd starts when its run has stopped (OnSuccess=), which needs systemd "
            f"{ONSUCCESS} or newer; this machine has {version}. Nothing was changed.")
        return 1
    owner = getpass.getuser()
    if not sandbox.LOGIN.match(owner):
        say("Your user name holds a character a login name cannot have. Nothing was changed.")
        return 1
    have_bwrap = dry or sandbox_programs(out)
    restricted = dry or _read(out, sandbox.RESTRICTED_USERNS).strip() == "1"
    drafts = folder / "setup"
    if not dry:
        shutil.rmtree(drafts, ignore_errors=True)
        drafts.mkdir(mode=0o700, parents=True)
        (drafts / "mothership-bwrap").write_text(sandbox.apparmor_text(place))
    root = ["-o", "root", "-g", "root"]
    try:
        runner_step = next(c for what, _, c in sandbox.steps(place, "nobody", drafts, have_user=True, install_agent=False)
                           if what == "The runner")
        say("\n● The runner\n  Its new files (the Engineer's workshop and the two roles' prompts), root's like the rest.")
        if not connect.do(out, say, runner_step, dry):
            return 1
        wrap = False
        if not have_bwrap:
            have_bwrap = install_bwrap(out, say, ask, yes, dry)
        if have_bwrap:
            say("\n● The crew's own bubblewrap\n  A copy only root and the sandbox's group can run, so the permission below is "
                "for the crew alone and every other program on the machine stays as restricted as before.")
            if not connect.do(out, say, [["install", "-d", "-m", "750", "-o", "root", "-g", crew.USER, str(place.bwrap.parent)],
                                         ["install", "-m", "750", "-o", "root", "-g", crew.USER, sandbox.BWRAP, str(place.bwrap)]], dry):
                return 1
            if restricted:
                say("\n● bubblewrap's AppArmor profile\n  This machine lets no unprivileged program make user namespaces "
                    "unless an AppArmor profile allows it (Ubuntu 23.10 and later). This profile allows it for the crew's own copy above, nothing else.")
                if not connect.do(out, say, [["install", "-m", "644", *root, str(drafts / "mothership-bwrap"), str(sandbox.APPARMOR)],
                                             ["apparmor_parser", "-r", str(sandbox.APPARMOR)]], dry):
                    return 1
            say("\n● A test of bubblewrap\n  As the sandbox user, with the Engineer's unit's rules: does it make its sandbox?")
            wrap = probe(out, dry, say)
            say("  It works." if wrap and not dry else "" if dry else "  It does not.")
        if not wrap and not dry:
            say("\n" + WEAKER)
            chosen = yes and cfg["crew"]["bubblewrap"] is False         # --yes keeps an earlier no, never makes one
            if not chosen and ask("Let the Engineer run without bubblewrap? [y/N] ").strip().lower() not in ("y", "yes"):
                say("Nothing more was changed; the mode stays as it was.")
                return 1
        if not dry:
            set_bubblewrap(folder, wrap)
            (drafts / "shell.conf").write_text(sandbox.shell_text(wrap))
            (drafts / crew.TEST_UNIT).write_text(sandbox.test_unit_text(place))
        say("\n● The Engineer's units\n  Its run: longer and larger than a reading run" + (", and what bubblewrap needs."
            if wrap or dry else ".") + "\n  Its tests: after the run has stopped, the ship's test command runs in a unit of its own, "
            "with a network that holds nothing but its own loopback and no credential. Its verdict goes to a file of yours "
            f"({place.tested}) that systemd opens for it, so the tests cannot write it.")
        if not connect.do(out, say, [["install", "-d", "-m", "755", *root, str(sandbox.SHELL_UNIT.parent)],
                                     ["install", "-m", "644", *root, str(drafts / "shell.conf"), str(sandbox.SHELL_UNIT)],
                                     ["install", "-m", "640", "-o", owner, "-g", crew.USER, "/dev/null", str(place.tested)],
                                     ["install", "-m", "644", *root, str(drafts / crew.TEST_UNIT), str(sandbox.test_unit_file())],
                                     ["systemctl", "daemon-reload"]], dry):
            return 1
        say("\n● The timers\n  The Engineer and the Gunner look for a job every minute, like the Lookout.")
        if not connect.do(out, say, sandbox.timer_steps(True, crew.FIXERS), dry):
            return 1
    finally:
        if not dry:
            shutil.rmtree(drafts, ignore_errors=True)
    if dry:
        say("\n● The mode\n  mode = \"full\" in your config.\n\nUndo: ./mothership claude --fixes --off")
        return 0
    write_secret(folder, shipyard.TOKEN_KEY, token)
    connect.set_mode(folder, "full")
    caps = crew.caps(config.load(folder))
    say(f"\nFixes are on: mode = \"full\". The crew may spend ${caps['day_usd']:.2f} a day and ${caps['week_usd']:.2f} a week; "
        f"an Engineer run ${caps['engineer_usd']:.2f}, a review ${caps['gunner_usd']:.2f}.\n"
        "  ./mothership fix <id>            let the Engineer fix an incident the Lookout judged fixable\n"
        "  ./mothership claude --fixes --off back to the Lookout alone")
    return 0


def off(folder: Path, out, say, dry: bool = False) -> int:
    if not dry:
        connect.set_mode(folder, "lookout")
        say("mode = \"lookout\": no fix is started from now on. (A run that is going finishes; open pull requests stay open.)")
    if service.has_systemd(out) or dry:
        say("Turning the Engineer's and the Gunner's timers off needs root:")
        if not connect.do(out, say, sandbox.timer_steps(False, crew.FIXERS), dry):
            return 1
    say("The token stays in secrets.env (GITHUB_TOKEN): delete that line, and the token at GitHub, if you are done with it.")
    return 0


def _read(out, path: str) -> str:
    try:
        return Path(path).read_text() if out.exists(path) else ""
    except OSError:
        return ""


# ---------------------------------------------------------------- for doctor

def check(folder: Path, out, cfg: dict) -> list[tuple[str, str, str]]:
    """What fixes need, when the mode is full or a token is stored. No call is made to the code host."""
    OK, NOTE, BAD = "ok", "note", "PROBLEM"
    token = shipyard.token(folder)
    if cfg["mode"] != "full":
        return [(NOTE, "a GitHub token is stored, but fixes are off (mode is not \"full\")", "./mothership claude --fixes")] if token else []
    again = "./mothership claude --fixes   (safe to repeat)"
    found = [(OK, "a fine-grained GitHub token is stored (its value is never shown)", "") if codehost.TOKEN.match(token)
             else (BAD, "no fine-grained GitHub token in secrets.env (GITHUB_TOKEN), so no pull request can be opened", again)]
    for ship in cfg["ships"]:
        if not ship["repo"] or ship["fixes"] == "off":
            continue
        remote = codehost.remote_of(out, ship["repo"])
        if remote is None:
            found.append((BAD, f"{ship['name']}: the checkout's origin is not git@github.com:owner/name (or an ssh alias of it)",
                          f"git -C {ship['repo']} remote -v   (or fixes = \"off\" for this ship)"))
            continue
        files = ciguard.workflows(out, ["-C", ship["repo"]], "HEAD")
        problems = ["its workflows could not be read"] if files is None else ciguard.check(files)
        found.append((BAD, f"{ship['name']}: a crew branch would run its CI ({'; '.join(problems[:2])}): the clerk refuses to push",
                      f"add to every job:  {ciguard.LINE}") if problems else
                     (OK, f"{ship['name']}: {remote[1]}/{remote[2]}, its CI skips crew branches", ""))
        if shipyard.identity(out, ship["repo"]) is None:
            found.append((BAD, f"{ship['name']}: git has no user.name and user.email to commit as", "git config --global user.name \"…\" "
                          "and user.email"))
    wrap = cfg["crew"]["bubblewrap"]
    if wrap and not out.exists(str(out.place.bwrap)):
        found.append((BAD, "the crew's own copy of bubblewrap is missing", again))
    elif wrap and not out.exists(sandbox.BWRAP):
        found.append((BAD, "bubblewrap is not installed, and the config wants it for the Engineer", "sudo apt install bubblewrap, then " + again))
    elif wrap and not out.exists(sandbox.SOCAT):
        found.append((BAD, "socat is not installed: the agent program's sandbox needs it, or the Engineer has no shell",
                      "sudo apt install socat"))
    elif wrap and _read(out, sandbox.RESTRICTED_USERNS).strip() == "1" and not out.exists(str(sandbox.APPARMOR)):
        found.append((BAD, "this machine restricts user namespaces and bubblewrap has no profile that allows them", again))
    elif not wrap:
        found.append((NOTE, "the Engineer runs without bubblewrap ([crew] bubblewrap = false): its shell can read the model "
                      "credential (docs/SECURITY.md)", ""))
    try:
        current = sandbox.SHELL_UNIT.read_text() if out.exists(str(sandbox.SHELL_UNIT)) else ""
    except OSError:
        current = ""
    found.append((OK, "the Engineer's unit drop-in is this version's", "") if current == sandbox.shell_text(wrap) else
                 (BAD, "the Engineer's unit drop-in is missing or not the one this config needs", again))
    try:
        unit = sandbox.test_unit_file().read_text() if sandbox.test_unit_file().exists() else ""
    except OSError:
        unit = ""
    try:
        st = os.lstat(out.place.tested)
        verdicts = stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o640
    except OSError:
        verdicts = False
    for ship in cfg["ships"]:
        if ship["test_env"] and ship["fixes"] != "off":
            why = testenv.check(ship["test_env"], out.crew_uid(), {out.root, os.getuid()})
            found.append((BAD, f"{ship['name']}: its test environment is refused, so every fix stops before the Engineer "
                          f"starts: {why}", f"./mothership testenv {ship['name']}   (or make it root's and read-only)") if why else
                         (OK, f"{ship['name']}: its test environment is root's and read-only", ""))
    version = systemd_version(out)
    if 0 < version < ONSUCCESS:
        found.append((BAD, f"systemd {version} cannot start the sealed test run (OnSuccess= needs {ONSUCCESS}): every fix "
                      "ends with its tests not run", "a newer distribution, or fixes = \"off\""))
    elif unit != sandbox.test_unit_text(out.place) or not verdicts:
        found.append((BAD, "the sealed test unit, or the file its verdicts go to, is missing or not this version's", again))
    else:
        found.append((OK, "the Engineer's tests run in a unit of their own, with a network that holds only its own loopback", ""))
    return found
