"""`./mothership testenv <ship>`: builds a ship's Python test environment, for the Engineer's
shell and the sealed test run (testenv.py says what they check before they use it).

    ./mothership testenv shop                                 requirements.txt at the checkout's HEAD
    ./mothership testenv shop --req requirements-dev.txt --add pytest==8.3.3

Every line of the requirement files must be a plain `name==version` (testenv.requirement): no
option (-i, -e, -r, --index-url, --hash), no URL, path, marker or range. They are read from the
copy of the committed code (mirror/<ship>), never from the working checkout. Then, with sudo and
each command shown, at /usr/local/lib/mothership-crew/envs/<ship>:

  a virtualenv with copies, not links (python3 -m venv --copies), in an empty environment;
  pip install with wheels only (--only-binary=:all:: no package's build code runs as root), from
  PyPI only, no cache, no config (--isolated, env -i);
  FROZEN.txt, what was installed; then pip itself is taken out, every file made root's and
  read-only, and the old environment replaced only once the new one is whole;
  last, the ship's test command once, in a transient unit with the sealed test unit's rules, on
  the code as it is: does it pass with this environment?

Another ecosystem (node_modules, a toolchain) is a folder you build yourself the same way, root's
and read-only, and name in `test_env`: docs/GUIDE.md, «Tests that need packages».
"""

import json
import os
import re
import shutil
from pathlib import Path

from . import config, connect, crew, ledger, mirror, sandbox, service, tester, testenv, watch

INDEX = "https://pypi.org/simple"
PYTHON = "/usr/bin/python3"
FILE = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9_.@+/-]{1,120}$")
REQ_MAX = 64 * 1024
CLEAN = ["env", "-i", "PATH=/usr/bin:/bin", "HOME=/nonexistent", "LANG=C.UTF-8"]
CHECK_MINUTES = 15


def target(place: crew.Place, name: str) -> Path:
    return place.lib / "envs" / name


def requirements(code: Path, files: list[str], adds: list[str]) -> tuple[list[str] | None, str]:
    """(the requirement lines, "") or (None, why): every line of the files, then the added ones."""
    found = []
    for name in files:
        if not FILE.match(name):
            return None, f"{name}: name a file inside the repository, like requirements.txt"
        path = code / name
        if path.is_symlink() or not path.is_file():
            return None, f"{name}: no such file in the committed code"
        if path.stat().st_size > REQ_MAX:
            return None, f"{name}: larger than {REQ_MAX // 1024} KB"
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            try:
                got = testenv.requirement(line)
            except ValueError as e:
                return None, f"{name}, line {n}: {e}"
            if got:
                found.append(got)
    for line in adds:
        try:
            got = testenv.requirement(line)
        except ValueError as e:
            return None, f"--add {line[:60]}: {e}"
        if got:
            found.append(got)
    return found, ""


def build_steps(env: Path, drafts: Path) -> list[list[str]]:
    """The commands, as root, that build the environment beside its place. FROZEN.txt and the
    lock-down come after (they need the output of `pip freeze`)."""
    new = env.parent / f".{env.name}.new"
    python, pip = str(new / "bin" / "python"), [*CLEAN, str(new / "bin" / "python"), "-I", "-m", "pip"]
    return [["install", "-d", "-m", "755", "-o", "root", "-g", "root", str(env.parent)],
            ["rm", "-rf", "--one-file-system", str(new)],
            [*CLEAN, PYTHON, "-I", "-m", "venv", "--copies", str(new)],
            [*pip, "install", "--isolated", "--no-input", "--disable-pip-version-check", "--no-cache-dir",
             "--only-binary=:all:", "--index-url", INDEX, "-r", str(drafts / "requirements.txt")]]


def finish_steps(env: Path, replace: bool) -> list[list[str]]:
    new, old = env.parent / f".{env.name}.new", env.parent / f".{env.name}.old"
    python = [*CLEAN, str(new / "bin" / "python"), "-I"]
    found = [[*python, "-m", "pip", "uninstall", "--isolated", "-y", "-q", "pip"],
             [*python, "-m", "compileall", "-q", str(new)],
             ["chown", "-R", "--no-dereference", "root:root", str(new)],
             ["chmod", "-R", "a-w,a+rX", str(new)]]
    if replace:
        found += [["rm", "-rf", "--one-file-system", str(old)], ["mv", "-T", str(env), str(old)]]
    found.append(["mv", "-T", str(new), str(env)])
    if replace:
        found.append(["rm", "-rf", "--one-file-system", str(old)])
    return found


def check_command(place: crew.Place) -> list[str]:
    """The ship's test command once, as the sandbox user, under the sealed test unit's rules."""
    props = [part for k, v in sandbox.test_props(place) for part in ("-p", f"{k}={v}")]
    return ["systemd-run", "--wait", "--pipe", "--quiet", "--collect", f"--unit={tester.CHECK_UNIT}", *props,
            PYTHON, "-I", str(place.lib / "tester.py"), "check"]


def code_now(folder: Path, out, ship: dict, say) -> Path | None:
    """The committed code of the ship's checkout, written to mirror/<ship> while the watch's lock is
    held and no run is going (a run must never see the copy change under it)."""
    db = ledger.connect(folder / "ledger.db")
    try:
        if db.execute("select 1 from runs where state in ('queued', 'running')").fetchone():
            say("A crew run is going right now; try again when it has finished (./mothership usage).")
            return None
    finally:
        db.close()
    name, _, why = mirror.refresh(out, out.place, folder, ship)
    if not name:
        say(f"There is no copy of {ship['name']}'s code: {why}.")
        return None
    return out.place.mirror / name


def read_requirements(folder: Path, out, ship: dict, files: list[str], adds: list[str], say) -> tuple[list[str] | None, str]:
    """The requirement lines from the committed code, read while the watch's lock is held."""
    held = watch.lock(folder / "watch.lock", wait=90)
    if held is None:
        return None, "the watch has held its lock for over 90 seconds; try again in a moment"
    try:
        code = code_now(folder, out, ship, say)
        if code is None:
            return None, ""
        return requirements(code, files or ["requirements.txt"], adds)
    finally:
        held.close()


def run(folder: Path, out, say, name: str, files: list[str], adds: list[str], *, dry: bool = False, check: bool = True,
        only_check: bool = False) -> int:
    if not dry and not service.has_systemd(out):
        say(connect.NOT_HERE)
        return 1
    cfg = config.load(folder)
    ship = next((s for s in cfg["ships"] if s["name"] == name), None)
    if ship is None:
        say(f"There is no ship called {name!r} in the config.")
        return 1
    env = target(out.place, name)
    if only_check and ship["test_env"]:
        return check_env(folder, out, say, ship, Path(ship["test_env"]), dry)
    if ship["test_env"] and ship["test_env"] != str(env):
        say(f"{name}'s test_env is {ship['test_env']}; this command builds only {env}. Point test_env there, "
            "or build your own folder yourself (docs/GUIDE.md, «Tests that need packages»).")
        return 1
    if not ship["repo"]:
        say(f"{name} names no repo: the requirement files are read from its committed code.")
        return 1
    if not dry and out.crew_uid() is None:
        say("The crew is not set up: ./mothership claude (and claude --fixes) come first.")
        return 1
    if only_check:
        return check_env(folder, out, say, ship, env, dry)
    if dry:
        say(f"DRY RUN: nothing below is run. The lines of {', '.join(files or ['requirements.txt'])} at the checkout's HEAD "
            f"(each a plain name==version) go into {folder / 'setup' / 'requirements.txt'}.")
        lines = ["(dry run)"]
    else:
        lines, why = read_requirements(folder, out, ship, files, adds, say)
        if lines is None:
            if why:
                say(f"Nothing was built: {why}.")
            return 1
        if not lines:
            say("Nothing was built: the requirement files name no package.")
            return 1
        say(f"{name}: {len(lines)} packages, from {', '.join(files or ['requirements.txt'])} at the checkout's HEAD"
            + (f" and {len(adds)} added" if adds else "") + ".")
    say(f"The environment: {env}, root's and read-only. Each command is shown.")
    drafts = folder / "setup"
    if not dry:
        shutil.rmtree(drafts, ignore_errors=True)
        drafts.mkdir(mode=0o700, parents=True)
    try:
        if not dry:
            (drafts / "requirements.txt").write_text("".join(f"{line}\n" for line in lines))
        say("● The virtualenv and its packages (wheels only, from PyPI)")
        if not connect.do(out, say, build_steps(env, drafts), dry):
            return 1
        new = env.parent / f".{env.name}.new"
        freeze = [*CLEAN, str(new / "bin" / "python"), "-I", "-m", "pip", "freeze", "--isolated", "--disable-pip-version-check"]
        made = ["install", "-m", "644", "-o", "root", "-g", "root", "/dev/null", str(new / "FROZEN.txt")]
        say(connect.shown(freeze))
        say(connect.shown(made))
        say(connect.shown(["tee", str(new / "FROZEN.txt")]) + "      (what pip freeze said, on stdin)")
        if not dry:
            code_, frozen, _ = out.run(connect.sudo(freeze), timeout=120)
            if code_ != 0 or out.interactive(connect.sudo(made)) != 0 or \
                    out.feed(connect.sudo(["tee", str(new / "FROZEN.txt")]), frozen) != 0:
                say("  pip freeze did not work; nothing was replaced.")
                return 1
        say("● pip taken out, every file root's and read-only, then put in place")
        if not connect.do(out, say, finish_steps(env, dry or out.exists(str(env))), dry):
            return 1
    finally:
        if not dry:
            shutil.rmtree(drafts, ignore_errors=True)
    if not ship["test_env"]:
        say(f"\nAdd this to {name}'s [[ship]] in {folder / config.FILE}, so the crew uses it:\n    test_env = \"{env}\"")
    if not check or not ship["test"]:
        say("" if ship["test"] else f"{name} has no test command (test = \"...\"), so nothing was checked.")
        return 0
    return check_env(folder, out, say, ship, env, dry)


def check_env(folder: Path, out, say, ship: dict, env: Path, dry: bool) -> int:
    """The ship's test command once on its committed code, as the sandbox user, in a transient
    unit with the sealed test unit's rules: what the crew will see."""
    command = check_command(out.place)
    say(f"\n● The check\n  {ship['name']}'s test command, as {crew.USER}, with the sealed test unit's rules, on its code as it is:")
    say(connect.shown(command))
    if dry:
        return 0
    why = testenv.check(str(env), out.crew_uid(), {out.root, os.getuid()})
    if why:
        say(f"  The environment is not sound: {why}.")
        return 1
    held = watch.lock(folder / "watch.lock", wait=90)
    if held is None:
        say("  The watch has held its lock for over 90 seconds; run this again to check.")
        return 1
    if os.geteuid() != 0 and out.interactive(["sudo", "-v"]) != 0:      # the check's output is read, so sudo asks first
        held.close()
        return 1
    asked = out.place.queue / tester.CHECK
    try:
        if code_now(folder, out, ship, say) is None:
            return 1
        fd = os.open(asked, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o640)
        with os.fdopen(fd, "w") as f:
            os.fchmod(fd, 0o640)        # the sandbox's group reads it, as it reads a job
            f.write(json.dumps({"ship": ship["name"], "test": ship["test"], "test_env": str(env)}))
        _, said, _ = out.run(connect.sudo(command), timeout=CHECK_MINUTES * 60)
    finally:
        asked.unlink(missing_ok=True)
        held.close()
    try:
        got = json.loads(said.strip().splitlines()[-1])
    except (ValueError, IndexError):
        got = {}
    if got.get("ok") is True:
        say("  The tests pass. The crew uses this environment from the next fix on.")
        return 0
    say("  The tests did not pass" + (f": {got['why']}" if isinstance(got.get("why"), str) and got.get("why") else "")
        + f". Run it yourself to see why:\n    sudo {' '.join(command)}")
    return 1
