"""`up` and `down`: the watch as a systemd service that runs `mothership run` as the current user.

Two ways, the owner's choice:

    ./mothership up            a system unit (/etc/systemd/system/mothership.service). Needs sudo
                               once, to put the file there and start it; the watch itself runs as
                               the user, never as root.
    ./mothership up --user     a user unit (~/.config/systemd/user/). No root at all, but it only
                               keeps running after logout when lingering is on for the user.

On a machine without systemd (macOS) there is no service: `./mothership run` in a terminal is the watch.
"""

import getpass
import os
import sys
from pathlib import Path

UNIT = "mothership.service"
SYSTEM = Path("/etc/systemd/system") / UNIT


def user_unit() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT


def has_systemd(out) -> bool:
    return out.has("systemctl") and out.exists("/run/systemd/system")


def program() -> Path:
    """The `mothership` file at the root of the clone."""
    return Path(__file__).resolve().parents[2] / "mothership"


def unit_text(folder: Path, user: str | None) -> str:
    """The unit. `user` is who a system unit runs as; None makes a user unit."""
    quoted = [str(p).replace("%", "%%") for p in (Path(sys.executable), program(), folder)]
    if any(c in p for p in quoted for c in '"\\\n$'):
        raise ValueError("the path of Python, the clone or the home folder holds a character a unit file cannot carry")
    lines = ["[Unit]", "Description=Mothership: the watch over the apps on this machine",
             "After=network-online.target docker.service", "Wants=network-online.target", "",
             "[Service]", "Type=simple"]
    if user:
        lines.append(f"User={user}")
    lines += [f'Environment="MOTHERSHIP_HOME={quoted[2]}"', f'ExecStart="{quoted[0]}" "{quoted[1]}" run',
              "Restart=on-failure", "RestartSec=10",
              # the watch needs no more than it has: no new privileges, its own /tmp, the system folders read-only
              "NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=full", "",
              "[Install]", f"WantedBy={'multi-user.target' if user else 'default.target'}", ""]
    return "\n".join(lines)


def installed(out) -> str:
    """"system", "user" or "": where the unit file is."""
    return "system" if out.exists(str(SYSTEM)) else "user" if out.exists(str(user_unit())) else ""


def active(out, scope: str) -> bool:
    args = ["systemctl", "is-active", UNIT] if scope == "system" else ["systemctl", "--user", "is-active", UNIT]
    return out.run(args)[1].strip() == "active"


def _all(out, commands: list[list[str]], say) -> bool:
    for command in commands:
        say("  $ " + " ".join(command))
        if out.interactive(command) != 0:
            say(f"That command failed, so the service is not set up. Nothing else was changed.")
            return False
    return True


def up(folder: Path, out, say, as_user: bool) -> int:
    if not has_systemd(out):
        say("This machine has no systemd, so there is no service to install.")
        say("Run the watch in a terminal instead:  ./mothership run")
        return 1
    try:
        text = unit_text(folder, None if as_user else getpass.getuser())
    except ValueError as e:
        say(f"Cannot write the service: {e}.")
        return 1
    if as_user:
        path = user_unit()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        say(f"Wrote {path}")
        if not _all(out, [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", UNIT],
                          ["systemctl", "--user", "restart", UNIT]], say):
            return 1
        linger = out.run(["loginctl", "show-user", getpass.getuser(), "--property=Linger"])[1].strip()
        if linger != "Linger=yes":
            say("\nThe watch runs now, but it stops when you log out. To keep it going (asks for sudo once):")
            say(f"  sudo loginctl enable-linger {getpass.getuser()}")
    else:
        draft = folder / (UNIT + ".new")
        draft.write_text(text)
        root = os.geteuid() == 0
        sudo = [] if root else ["sudo"]
        if root:
            say("You are root, so the watch will run as root too. An ordinary user (in the docker group) is safer.")
        else:
            say(f"Installing the service needs root once, to put one file in /etc/systemd/system and start it.")
            say(f"The watch itself runs as {getpass.getuser()}, never as root. sudo may ask for your password now.")
        went = _all(out, [sudo + ["install", "-m", "644", str(draft), str(SYSTEM)], sudo + ["systemctl", "daemon-reload"],
                          sudo + ["systemctl", "enable", UNIT], sudo + ["systemctl", "restart", UNIT]], say)
        draft.unlink(missing_ok=True)
        if not went:
            return 1
    say("\nThe watch is running: a pass every minute, and again after a reboot.")
    say("  ./mothership status     what it sees")
    say("  ./mothership down       stops it")
    return 0


def offer(out, ask, say, asking: bool, want: bool | None, as_user: bool, ships: bool) -> bool:
    """The end of `init`: whether to go on with `up`. `want` is --service (True), --no-service
    (False) or neither; without a terminal nothing is asked and the command is only shown."""
    command = "./mothership up" + (" --user" if as_user else "")
    systemd = has_systemd(out)
    scope = installed(out) if systemd else ""
    if not systemd:
        say("\nThis machine has no systemd, so there is no service: `./mothership run` in a terminal is the watch.")
    elif scope and active(out, scope):
        say(f"\nThe watch already runs as a service; `{command}` restarts it on the new code.")
    elif not ships:
        say(f"\nOnce the config has a ship, `{command}` starts the watch as a service.")
    elif want is False or (want is None and not asking):
        say(f"       {command:<24}starts the watch as a service (or `./mothership run` in this terminal)")
    elif want or ask(f"\nStart the watch now, as a service that survives a reboot?{'' if as_user else ' (sudo, once)'} [Y/n] ").strip().lower() in ("", "y", "yes"):
        say("")
        return True
    else:
        say(f"Not started. `{command}` starts it whenever you like, or `./mothership run` in this terminal.")
    return False


def down(out, say) -> int:
    if not has_systemd(out):
        say("This machine has no systemd, so no service is running. A watch started with `run` stops with Ctrl-C.")
        return 1
    scope = installed(out)
    if not scope:
        say("The service is not installed, so there is nothing to stop.")
        return 0
    command = (["systemctl", "--user"] if scope == "user" else ([] if os.geteuid() == 0 else ["sudo"]) + ["systemctl"])
    if not _all(out, [command + ["disable", "--now", UNIT]], say):
        return 1
    say("The watch is stopped and will not start at boot. `./mothership up` starts it again; nothing was deleted.")
    return 0
