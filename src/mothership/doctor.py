"""`doctor`: checks everything, and for each problem says what is wrong and the exact fix.

Python, the home folder's permissions, the config, every source (Docker reachable and readable,
each container there; each unit's journal readable; each file there and readable), every notifier
(with `--send`, by sending a test message), and the service. Nothing here changes anything except
the test message.
"""

import getpass
import stat
import sys
from pathlib import Path

from . import armory, clock, config, door, ledger, sandbox, service, status, tell

OK, NOTE, BAD = "ok", "note", "PROBLEM"


def _mode(path: Path, most: int, found: list, what: str) -> None:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return
    if mode & ~most:
        found.append((BAD, f"{what} can be read by other users of this machine ({path}, mode {mode:o})",
                      f"chmod {most:o} {path}"))
    else:
        found.append((OK, f"{what} is yours alone", ""))


def _docker(cfg: dict, out, found: list) -> None:
    ships = [s for s in cfg["ships"] if s["docker"]]
    if not ships:
        return
    problem = out.docker_problem()
    if problem:
        what, fix = {
            "missing": ("Docker is not installed (or not on this user's PATH), and the config lists containers",
                        "install Docker, or take the containers out of logs.docker in the config"),
            "permission": (f"Docker is here, but {getpass.getuser()} may not use it",
                           f"sudo usermod -aG docker {getpass.getuser()}   then log out and in again "
                           f"(know that this group can do anything root can)"),
            "stopped": ("Docker does not answer", "sudo systemctl start docker"),
        }[problem]
        found.append((BAD, what, fix))
        return
    found.append((OK, "Docker answers", ""))
    for ship in ships:
        there = {str(d.get("Name", "")).lstrip("/"): d for d in out.inspect(ship["docker"])}
        for name in ship["docker"]:
            if name not in there:
                found.append((BAD, f"ship '{ship['name']}': there is no container called '{name}'",
                              "`docker ps -a --format '{{.Names}}'` lists the real names; correct logs.docker in the config"))
            else:
                found.append((OK, f"ship '{ship['name']}': container {name} is there", ""))
                policy = ((there[name].get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name", "")
                if ship["restart"] and policy not in ("", "no"):
                    found.append((NOTE, f"ship '{ship['name']}': restart = true does nothing for {name}: Docker restarts it "
                                        f"itself (its restart policy is '{policy}'), and the watch leaves such a container alone", ""))


def _journald(cfg: dict, out, found: list) -> None:
    for ship in cfg["ships"]:
        for unit in ship["journald"]:
            problem = out.journal_problem(unit)
            state = out.unit_state(unit) if not problem else None
            if problem == "missing":
                found.append((BAD, f"ship '{ship['name']}': this machine has no journalctl, and the config lists the unit '{unit}'",
                              "watch its log file instead: logs = { files = [\"/var/log/...\"] }"))
            elif problem == "permission":
                found.append((BAD, f"ship '{ship['name']}': {getpass.getuser()} may not read the journal of '{unit}'",
                              f"sudo usermod -aG systemd-journal {getpass.getuser()}   then log out and in again"))
            elif problem:
                found.append((BAD, f"ship '{ship['name']}': journalctl could not read '{unit}'", f"journalctl --unit {unit} --lines=1"))
            elif state and state["load"] == "not-found":
                found.append((BAD, f"ship '{ship['name']}': systemd knows no unit called '{unit}'",
                              "`systemctl list-units --type=service` lists the real names; correct logs.journald in the config"))
            else:
                found.append((OK, f"ship '{ship['name']}': the journal of {unit} is readable", ""))


def _files(cfg: dict, out, found: list) -> None:
    for ship in cfg["ships"]:
        paths = [(p, any(c in p for c in "*?[")) for p in ship["files"]]
        if ship["web"]:
            paths.append((ship["web"]["path"], False))
        for pattern, wild in paths:
            matches = out.glob(pattern) if wild else [pattern]
            readable = 0
            for path in matches[:20]:
                if out.file_id(path, wild) is None:
                    if not wild:
                        found.append((BAD, f"ship '{ship['name']}': {path} is not there (or is not a plain file)",
                                      f"ls -l {path}   and correct the path in the config"))
                    continue
                try:
                    out.read_bytes(path, 0, 1, wild)
                    readable += 1
                except OSError:
                    found.append((BAD, f"ship '{ship['name']}': {getpass.getuser()} may not read {path}",
                                  f"sudo setfacl -m u:{getpass.getuser()}:r {path}   (or add {getpass.getuser()} to the group that owns it: ls -l {path})"))
            if wild and not matches:
                found.append((NOTE, f"ship '{ship['name']}': {pattern} matches no file right now; it is read when one appears", ""))
            elif readable:
                found.append((OK, f"ship '{ship['name']}': {pattern} is readable" + (f" ({readable} file{'' if readable == 1 else 's'})" if wild else ""), ""))


def _notifiers(cfg: dict, out, db, send: bool, now: float, found: list) -> None:
    if not cfg["notify"]:
        found.append((NOTE, "no notifier is set up: alarms and the morning summary are only shown by `./mothership status`", ""))
        return
    if send:
        text = "Test from Mothership: alarms and the morning summary arrive here."
        results = out.send(text, 3)
        if db:
            tell.record(db, results, now)
        for name, sent, why in results:
            if sent:
                found.append((OK, f"{name}: the test message was sent; look for it", ""))
            else:
                found.append((BAD, f"{name}: the test message did not go out: {why}",
                              f"check its value in [notify] in the config, or in {cfg['home'] / config.SECRETS}"))
        return
    for name in cfg["notify"]:
        h = tell.health(db, name) if db else {"ok": 0, "failed": 0, "why": ""}
        if h["failed"] > h["ok"]:
            found.append((BAD, f"{name}: the last message did not go out ({clock.short(h['failed'], now, cfg['timezone'])}): {h['why']}",
                          "./mothership doctor --send   tries it now"))
        else:
            found.append((OK, f"{name}: set up" + ("" if h["ok"] else "; nothing sent yet (`./mothership doctor --send` tries it)"), ""))


def _service(cfg: dict, out, db, now: float, found: list) -> None:
    at = float(ledger.get_meta(db, "watch_at", "0") or 0) if db else 0.0
    fresh = at and now - at <= status.STALE
    if not service.has_systemd(out):
        found.append((OK if fresh else NOTE, "no systemd here, so no service: the watch runs while `./mothership run` does"
                      + (" (it is running now)" if fresh else ""), ""))
        return
    scope = service.installed(out)
    if not scope:
        found.append((NOTE, "the service is not installed" + (" (but a watch is running now)" if fresh else ""),
                      "./mothership up" if not fresh else ""))
    elif not service.active(out, scope):
        found.append((BAD, "the service is installed but not running",
                      "./mothership up   (and `journalctl -u mothership -n 30` says why it stopped)"))
    elif not fresh:
        found.append((BAD, "the service runs, but no pass has finished in the last few minutes", "journalctl -u mothership -n 30"))
    else:
        found.append((OK, f"the service is running; last pass {clock.ago(now - at)} ago", ""))


def _page(cfg: dict, out, db, now: float, found: list) -> None:
    """The ship page: its port, and the plain warning when it listens beyond this machine."""
    conf = cfg["page"]
    if not conf["enabled"]:
        found.append((NOTE, "the ship page is off ([page] enabled = false)", ""))
        return
    at = door.address(conf)
    watching = db is not None and now - float(ledger.get_meta(db, "watch_at", "0") or 0) <= status.STALE
    free = out.port_free(conf["listen"], conf["port"])
    if watching and not free:
        found.append((OK, f"the ship page is served at {at} (`./mothership page` prints the login link)", ""))
    elif watching:
        found.append((NOTE, f"a pass ran lately, but nothing answers at {at}: the page is served by `up` and `run` "
                            f"(not by `watch --once`), and says on stderr when it cannot start", ""))
    elif not free:
        found.append((BAD, f"port {conf['port']} is taken by another program, so the ship page cannot start",
                      f"set another under [page] in {cfg['home'] / config.FILE}, like port = {conf['port'] + 1}"))
    else:
        found.append((OK, f"port {conf['port']} is free for the ship page ({at})", ""))
    if conf["listen"] not in ("127.0.0.1", "::1"):
        found.append((NOTE, f"the ship page listens on {conf['listen']}, beyond this machine, and speaks plain HTTP (no TLS): "
                            f"the login link and the cookie can be read on the way",
                      "listen = \"127.0.0.1\" and an SSH tunnel, or Tailscale, or a reverse proxy with TLS in front (docs/GUIDE.md)"))


def check(folder: Path, out, send: bool = False) -> list[tuple[str, str, str]]:
    """Every finding as (ok | note | PROBLEM, what, the fix)."""
    found: list[tuple[str, str, str]] = []
    if sys.version_info < (3, 11):
        found.append((BAD, f"Python {sys.version_info.major}.{sys.version_info.minor} is too old; 3.11 or newer is needed",
                      "install a newer python3 (on Debian/Ubuntu: sudo apt install python3.11)"))
    else:
        found.append((OK, f"Python {sys.version_info.major}.{sys.version_info.minor}", ""))
    if not folder.exists():
        found.append((BAD, f"there is no home folder yet ({folder})", "./mothership init"))
        return found
    _mode(folder, 0o700, found, "the home folder")
    _mode(folder / config.SECRETS, 0o600, found, "secrets.env")
    _mode(folder / "ledger.db", 0o600, found, "the ledger")
    _mode(folder / door.PAGE_TOKEN, 0o600, found, "the ship page's login token")
    _mode(folder / door.ALERT_TOKEN, 0o600, found, "the alert secret")
    try:
        cfg = config.load(folder)
    except config.ConfigError as e:
        found += [(BAD, problem, f"edit {folder / config.FILE}" if "init" not in problem else "./mothership init") for problem in e.problems]
        return found
    found.append((OK, f"the config is valid: {len(cfg['ships'])} ship{'' if len(cfg['ships']) == 1 else 's'}", ""))
    if not cfg["ships"]:
        found.append((NOTE, "the config has no ship yet, so nothing is watched", f"add a [[ship]] to {folder / config.FILE} (docs/GUIDE.md shows one)"))
    now = out.now()
    db = ledger.connect(folder / "ledger.db") if (folder / "ledger.db").exists() else None
    try:
        for part in (lambda: _docker(cfg, out, found), lambda: _journald(cfg, out, found), lambda: _files(cfg, out, found),
                     lambda: _notifiers(cfg, out, db, send, now, found), lambda: _service(cfg, out, db, now, found),
                     lambda: _page(cfg, out, db, now, found),
                     lambda: found.extend(sandbox.check(out, out.place, cfg["mode"])),
                     lambda: found.extend(armory.check(folder, out, cfg))):
            try:
                part()
            except Exception as e:
                found.append((BAD, f"a check could not finish ({e.__class__.__name__})", "run it again; if it stays, the command it uses hangs"))
        if db:
            db.commit()
    finally:
        if db:
            db.close()
    return found


def report(found: list[tuple[str, str, str]], colour: bool = False) -> str:
    paint = status.Paint(colour)
    lines = []
    for state, what, fix in found:
        mark = {OK: paint("32", "  ok     "), NOTE: paint("33", "  note   "), BAD: paint("1;31", "  PROBLEM")}[state]
        lines.append(f"{mark}  {what}")
        if fix:
            lines.append(f"           fix: {fix}")
    bad = sum(1 for state, _, _ in found if state == BAD)
    lines += ["", "Everything is in order." if not bad else f"{bad} problem{'' if bad == 1 else 's'} to fix (each has its fix under it)."]
    return "\n".join(lines)
