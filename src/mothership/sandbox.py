"""The sandbox an agent run lives in: the unit, the steps that set it up as root, and its checks.

Everything here that needs root is one step with a reason and a list of commands, each an
argument list handed to sudo: no shell, and no text in it that anyone but this program chose,
except the name of the user who runs it (checked against the characters a login name has). The
same list is what `./mothership claude --dry-run` prints, so what would run can be read first.
Every step can be run again: `install -d` puts an existing folder's owner and mode right.

The unit is the proven one this grew out of, with one thing taken away: a run reaches nothing on
this machine's own loopback. The Lookout has no tools service to call, so the one address range it
is allowed is the model API's.
"""

import hashlib
import ipaddress
import os
import re
import stat
from pathlib import Path

from . import crew, runner

API_HOST = "api.anthropic.com"
API_RANGE = ipaddress.ip_network("160.79.104.0/23")    # what the model API's name resolves into (Anthropic publishes it)
API_FALLBACK = "160.79.104.10"
INSTALLER = "https://claude.ai/install.sh"             # the agent program's official installer
ROOT_AGENT = "/root/.local/bin/claude"                 # where that installer puts it for root
SYSTEMD = Path("/etc/systemd/system")
LOGIN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\$?$")
FORBIDDEN_GROUPS = ("docker", "sudo", "wheel", "admin", "root", "lxd", "libvirt", "systemd-journal", "adm", "disk")
RUNNER_FILES = ("runner.py", "safefile.py", "workshop.py", "tester.py", "testenv.py", "roles/lookout.md", "roles/engineer.md", "roles/gunner.md")
# Flags of the agent program that its own --help lists; a version that lacks one cannot run a job.
FLAGS = ("--restricted", "--tools", "--allowedTools", "--permission-mode", "--settings", "--setting-sources",
         "--strict-mcp-config", "--output-format", "--no-session-persistence", "--add-dir", "--max-budget-usd",
         "--append-system-prompt", "--disable-slash-commands", "--verbose", "--model")
# What a run must not see even where the file's own mode would let any user read it.
HIDDEN = ("/etc/mothership", "/root", "/boot", "/opt", "/srv", "/mnt", "/media", "/var/www", "/var/log", "/var/backups", "/var/mail",
          "/var/lib/docker", "/var/lib/containerd", "/var/lib/postgresql", "/var/lib/mysql", "/var/lib/redis",
          "/run/docker.sock", "/run/containerd", "/run/podman", "/etc/ssh", "/etc/ssl/private", "/etc/letsencrypt",
          "/etc/wireguard", "/etc/cloudflared", "/etc/sudoers.d", "/etc/cron.d", "/var/spool")


# What every unit of the crew's has, the run's and the tests': no privilege to gain, and the kernel's
# and the machine's settings out of reach.
HARDENING = (("NoNewPrivileges", "yes"), ("CapabilityBoundingSet", ""), ("AmbientCapabilities", ""), ("RestrictSUIDSGID", "yes"),
             ("LockPersonality", "yes"), ("RestrictNamespaces", "yes"), ("RestrictRealtime", "yes"),
             ("SystemCallFilter", "@system-service"), ("SystemCallArchitectures", "native"), ("PrivateTmp", "yes"),
             ("PrivateDevices", "yes"), ("ProtectHome", "yes"), ("ProtectSystem", "strict"), ("ProtectKernelTunables", "yes"),
             ("ProtectKernelModules", "yes"), ("ProtectKernelLogs", "yes"), ("ProtectControlGroups", "yes"), ("ProtectClock", "yes"),
             ("ProtectHostname", "yes"),
             # The machine's own IPC and /dev/shm stay outside, and what a run leaves there goes with
             # it: the host's /dev/shm was shared, so a run could fill the machine's memory or leave a
             # file for the next run (the outside review of 26 Nov).
             ("PrivateIPC", "yes"), ("RemoveIPC", "yes"),
             # … its own, writable (a test suite may need it: multiprocessing, a browser), small, gone at the end
             ("TemporaryFileSystem", "/dev/shm:mode=1777,size=256M,nosuid,nodev,noexec"),
             # An empty /run: the machine's Unix sockets (Tailscale's, journald's, snapd's, …) are out
             # of reach. The address filter does not see AF_UNIX, and a run could talk to tailscaled.
             ("TemporaryFileSystem", "/run:ro"))
# No resolver of the machine's: systemd-resolved's sockets, the system D-Bus and nscd (all AF_UNIX,
# which an address filter does not see) are hidden.
NO_RESOLVER = (("TemporaryFileSystem", "/run/systemd/resolve:ro"),
               ("InaccessiblePaths", "-/run/dbus/system_bus_socket -/run/nscd -/run/systemd/private"))


def hidden_lines() -> list[str]:
    """InaccessiblePaths= for HIDDEN, five a line (each with -: it need not exist)."""
    return [f"InaccessiblePaths={' '.join('-' + p for p in HIDDEN[i:i + 5])}" for i in range(0, len(HIDDEN), 5)]


def unit_text(place: crew.Place = crew.Place()) -> str:
    """mothership-run@.service: one run for the role named by the instance."""
    lib = place.lib
    return "\n".join([
        "# One agent run for the role named by the instance: mothership-run@lookout.service runs",
        "# `runner.py lookout`. Started every minute by mothership-run@<role>.timer; the runner is out at",
        "# once when the queue holds nothing for its role. The clerk takes a run's result only when this",
        "# unit is inactive again, so no process of the run is left to change it.",
        "# Written by `./mothership claude`; docs/SECURITY.md explains every line.",
        "[Unit]",
        "Description=Mothership crew: one %i run",
        "After=network-online.target",
        "Wants=network-online.target",
        f"ConditionPathExists=!{place.stop}",
        "",
        "[Service]",
        "# exec, not oneshot: «active» while it runs, «inactive» after, and RuntimeMaxSec applies.",
        "Type=exec",
        f"User={crew.USER}",
        f"Group={crew.USER}",
        f"EnvironmentFile={place.credential}",
        "WorkingDirectory=/",
        "# -I: no user site folder (a .pth file there would run), no PYTHON* variable, no script folder on the path.",
        f"ExecStart=/usr/bin/python3 -I {lib}/runner.py %i",
        "# The result: the runner's stdout, appended by systemd as root to a file in no folder a run may",
        "# write. Nothing a run starts can add to it or change it (runner.result_of).",
        f"StandardOutput=append:{place.ran}",
        "StandardError=journal",
        "UMask=0077",
        "# The agent's 20 minutes (runner.ROLES) with room to start and to write the result.",
        "RuntimeMaxSec=25min",
        "MemoryMax=3G",
        "TasksMax=512",
        "CPUQuota=200%",
        "Nice=10",
        "",
        *[f"{k}={v}" for k, v in HARDENING],
        "# Other users' processes are invisible. If the agent program fails to start, try ProcSubset= first.",
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "",
        "# The whole disk is read-only to a run (ProtectSystem=strict) except results/, and /var/tmp and",
        "# /tmp are its own and gone when it stops. The places where a machine keeps other things are",
        "# hidden outright, whatever their files' modes say (each with -: it need not exist).",
        *hidden_lines(),
        f"ReadWritePaths={place.results}",
        f"ReadOnlyPaths={place.queue} {place.cases} {place.mirror}",
        "",
        "# The network: the model API and nothing else. Not the LAN, not the internet, and not this",
        "# machine's own loopback: the Lookout has no local service to call, so whatever listens on",
        "# 127.0.0.1 here (an app's admin port, a database) is out of a run's reach.",
        "#",
        "# No resolver. A run that can look a name up can send anything out inside the names it asks for:",
        "# - loopback is denied, which leaves out systemd-resolved's 127.0.0.53 and 127.0.0.54;",
        "# - resolved's own sockets, the system D-Bus and nscd (all AF_UNIX, which the address filter",
        "#   does not see) are hidden;",
        "# - /etc/hosts is the file the setup wrote, naming the model API and nothing else, and",
        "#   resolv.conf names an address that leads nowhere (192.0.2.1, inside IPAddressDeny).",
        "#",
        "# What this file cannot do: the address filter knows no ports and no accounts, so the model",
        "# API's range is open to a run with any key, not only yours (docs/SECURITY.md, «What is open»).",
        "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
        "IPAddressDeny=any",
        f"# The model API's addresses: {API_HOST} resolves inside this range. The setup looks the",
        "# name up, refuses an address outside the range, and `./mothership doctor` checks it again.",
        f"IPAddressAllow={API_RANGE}",
        f"{NO_RESOLVER[0][0]}={NO_RESOLVER[0][1]}",
        f"BindReadOnlyPaths={place.net}/hosts:/etc/hosts",
        f"BindReadOnlyPaths={place.net}/resolv.conf:/run/systemd/resolve/stub-resolv.conf",
        f"BindReadOnlyPaths={place.net}/resolv.conf:/run/systemd/resolve/resolv.conf",
        f"{NO_RESOLVER[1][0]}={NO_RESOLVER[1][1]}",
        ""])


def test_props(place: crew.Place = crew.Place()) -> list[tuple[str, str]]:
    """The sealed test unit's sandbox, as (key, value): what mothership-test.service has, and what
    the transient unit of `./mothership testenv`'s check is given. The run's unit's file rules, and
    a network of its own instead of the model API: PrivateNetwork= gives the unit a loopback of its
    own and nothing else (no LAN, no internet, not the machine's 127.0.0.1, no resolver). It holds
    no credential (no EnvironmentFile=) and may write nothing that outlives it."""
    return [("User", crew.USER), ("Group", crew.USER), ("WorkingDirectory", "/"), ("UMask", "0077"),
            ("RuntimeMaxSec", "15min"), ("MemoryMax", "4G"), ("TasksMax", "1024"), ("CPUQuota", "200%"), ("Nice", "10"),
            # ProcSubset=all: test runners read /proc/cpuinfo and /proc/meminfo to size their workers.
            *HARDENING, ("ProtectProc", "invisible"), ("ProcSubset", "all"),
            *[("InaccessiblePaths", line.partition("=")[2]) for line in hidden_lines()],
            ("ReadOnlyPaths", f"{place.queue} {place.results} {place.mirror}"),
            ("InaccessiblePaths", f"-{place.cases} -{place.net}"),
            ("PrivateNetwork", "yes"), ("RestrictAddressFamilies", "AF_UNIX AF_INET AF_INET6"),
            ("IPAddressDeny", "any"), ("IPAddressAllow", "localhost"), *NO_RESOLVER]


def test_unit_text(place: crew.Place = crew.Place()) -> str:
    """mothership-test.service: the Engineer's tests, after its run, in a network of their own."""
    return "\n".join([
        "# The ship's tests on the Engineer's patch, in a network of their own: tester.py. Started by",
        "# systemd when mothership-run@engineer.service has stopped (OnSuccess= in its drop-in), so no",
        "# process of the agent's run is left; skipped at once when no patch waits.",
        "# Written by `./mothership claude --fixes`; docs/SECURITY.md, «The sealed test run», explains it.",
        "[Unit]",
        "Description=Mothership crew: the ship's tests after an Engineer run, in a sealed network",
        f"ConditionPathExists=!{place.stop}",
        f"ConditionPathExistsGlob={place.results}/*.patch",
        "",
        "[Service]",
        "Type=exec",
        f"ExecStart=/usr/bin/python3 -I {place.lib}/tester.py",
        "# The verdict: opened by systemd as root before the tester starts. The tests get no handle to",
        "# it, and it lies in no folder this unit may write.",
        f"StandardOutput=append:{place.tested}",
        "StandardError=journal",
        "# PrivateNetwork=: a loopback of the unit's own, so a test may start a server on 127.0.0.1 and",
        "# reach nothing else. The address filter and the hidden resolver sockets stay, as in the run's unit.",
        *[f"{k}={v}" for k, v in test_props(place)],
        ""])


SHELL_UNIT = SYSTEMD / "mothership-run@engineer.service.d" / "shell.conf"


def test_unit_file() -> Path:
    return SYSTEMD / crew.TEST_UNIT
APPARMOR = Path("/etc/apparmor.d/mothership-bwrap")
RESTRICTED_USERNS = "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
BWRAP = "/usr/bin/bwrap"
# The agent program's sandbox on Linux needs socat beside bubblewrap; without it the Engineer's shell
# does not start at all (the first real fix, 26 Nov: «the shell failed to start (sandbox needs
# socat)»), and it reads and edits with no way to run the tests.
SOCAT = "/usr/bin/socat"
# What bubblewrap needs from the unit to make its sandbox (the agent program's, for the shell):
# user, mount, PID and network namespaces, the mount system calls, and a /proc no part of which is
# covered (the kernel refuses a new /proc in a user namespace otherwise), and a netlink socket: it
# brings up the loopback of its own network namespace through one (NETLINK_ROUTE). Without it the
# Engineer's unit refused bubblewrap on the first real machine while the probe, which did not
# filter address families, said it worked. Netlink opens no connection (the address filter still
# allows the model API only) and changes nothing without CAP_NET_ADMIN; what it gives a run is a
# read of this machine's interfaces, routes and sockets (docs/SECURITY.md, «What is open»).
# ProtectHostname= off: in a unit with mounts of its own systemd lays a read-only copy over
# /proc/sys/kernel/hostname, and the kernel refuses a new /proc where one is covered (found on the
# first real machine by trying each rule). What it guarded (changing the machine's name) needs
# CAP_SYS_ADMIN, which a run never has, and bubblewrap gives the shell a hostname of its own.
BWRAP_UNIT = (("RestrictNamespaces", "no"), ("SystemCallFilter", "@mount"), ("ProtectKernelTunables", "no"),
              ("ProtectKernelLogs", "no"), ("ProcSubset", "all"), ("RestrictAddressFamilies", "AF_UNIX AF_INET AF_INET6 AF_NETLINK"),
              ("ProtectHostname", "no"))


def shell_text(bubblewrap: bool) -> str:
    """The Engineer's drop-in: longer and larger than a reading run, the sealed test unit started
    when it has stopped, and with bubblewrap, what bubblewrap needs. Everything else of the unit
    stays as it is."""
    lines = ["# The Engineer's run: a shell and its own copy of the code. When it has stopped, the ship's tests",
             "# run in mothership-test.service, in a network of their own.",
             "# Written by `./mothership claude --fixes`; docs/SECURITY.md, «The Engineer», explains it.",
             "[Unit]", f"OnSuccess={crew.TEST_UNIT}",
             "", "[Service]", "# 30 minutes for the agent, and room for the copy and the patch.",
             "RuntimeMaxSec=40min", "MemoryMax=4G", "TasksMax=1024"]
    if bubblewrap:
        lines += ["# bubblewrap: the agent program runs the shell in a sandbox of its own, where the shell cannot read",
                  "# the credential from the agent's environment. bubblewrap needs namespaces and the mount calls,",
                  "# and a /proc it can mount anew. Without bubblewrap none of these lines is written.",
                  *[f"{k}={v}" for k, v in BWRAP_UNIT]]
    return "\n".join(lines + [""])


def apparmor_text(place: crew.Place = crew.Place()) -> str:
    """The AppArmor profile that lets bubblewrap make user namespaces where the machine restricts
    them (Ubuntu 23.10 and later). It names the crew's own copy of bubblewrap, which only root and
    the sandbox's group can run, never /usr/bin/bwrap: a profile on that one lifted Ubuntu's
    restriction for every user of the machine (the outside review of 26 Nov)."""
    return f"""# Lets the crew's own bubblewrap ({place.bwrap}) make user namespaces on a machine that restricts
# them (Ubuntu 23.10 and later), for Mothership's Engineer. Nothing else on the machine is changed.
# Written by `./mothership claude --fixes`; `--remove` takes it away.
abi <abi/4.0>,
include <tunables/global>

profile mothership-bwrap {place.bwrap} flags=(unconfined) {{
  userns,

  include if exists <local/mothership-bwrap>
}}
"""


def probe_command(place: crew.Place = crew.Place()) -> list[str]:
    """bubblewrap tried as the sandbox user with the Engineer's unit's rules (what can be given to a
    transient unit): the setup's test, before the Engineer is turned on."""
    # The unit's own hardening and network rules with the drop-in's changes on top: a probe with
    # fewer rules than the unit passed on the first real machine while the unit refused bubblewrap.
    merged = dict(HARDENING)
    for key, value in BWRAP_UNIT:
        merged[key] = f"{merged[key]} {value}" if key == "SystemCallFilter" else value
    props = [f"User={crew.USER}", *[f"{k}={v}" for k, v in merged.items()], "ProtectProc=invisible",
             "IPAddressDeny=any", f"IPAddressAllow={API_RANGE}"]
    return ["systemd-run", "--wait", "--pipe", "--quiet", "--collect", *[part for p in props for part in ("-p", p)],
            str(place.bwrap), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-all", "--die-with-parent", "/bin/true"]


def timer_text() -> str:
    return "\n".join([
        "# Looks for a %i job every minute: starts mothership-run@%i.service, which is out at once when",
        "# there is none. A timer never starts its service while it is still active.",
        "# Written by `./mothership claude`.",
        "[Unit]",
        "Description=Mothership crew: look for a %i job every minute",
        "",
        "[Timer]",
        "OnCalendar=*:*:20",
        "AccuracySec=1s",
        "",
        "[Install]",
        "WantedBy=timers.target",
        ""])


def hosts_text(addresses: list[str]) -> str:
    """A run's whole /etc/hosts. Only addresses inside the model API's range; with none, the published one."""
    good = sorted({a for a in addresses if in_range(a)}) or [API_FALLBACK]
    return "\n".join(["# All a Mothership run knows of names. Written by `./mothership claude`.", "127.0.0.1 localhost",
                      *[f"{a} {API_HOST}" for a in good], ""])


RESOLV = "# No resolver for a Mothership run: this address leads nowhere.\nnameserver 192.0.2.1\noptions timeout:1 attempts:1\n"


def in_range(address: str) -> bool:
    try:
        return ipaddress.ip_address(address) in API_RANGE
    except ValueError:
        return False


def source(name: str) -> Path:
    return Path(runner.__file__).resolve().parent / name


# ---------------------------------------------------------------- the steps that need root

def steps(place: crew.Place, owner: str, drafts: Path, *, have_user: bool, install_agent: bool) -> list[tuple[str, str, list[list[str]]]]:
    """(what, why it needs root, the commands) in order. `owner` runs the watch and so the clerk;
    `drafts` is a folder of the owner's holding the files to put in place (the units, hosts, the installer)."""
    if not LOGIN.match(owner):
        raise ValueError("the user name holds a character a login name cannot have")
    root, mine = ["-o", "root", "-g", "root"], ["-o", owner, "-g", crew.USER]
    d = ["install", "-d"]
    found = []
    if not have_user:
        found.append(("The sandbox user", f"Agent runs get a user of their own, {crew.USER}: no login, no password, no sudo, "
                      "not in the docker group. Making a user needs root.",
                      [["useradd", "--system", "--user-group", "--home-dir", str(place.home), "--no-create-home",
                        "--shell", "/usr/sbin/nologin", crew.USER]]))
    found.append(("The crew's folders", f"Under {place.base}: you write the jobs and the case files, a run may only read them "
                  "and add its result. Their owners and modes are what keeps a run from changing anything.",
                  [[*d, "-m", "751", *mine, str(place.base)],
                   [*d, "-m", "2750", *mine, str(place.queue)],
                   [*d, "-m", "3770", *mine, str(place.results)],      # yours, sticky: a run adds files, removes only its own
                   [*d, "-m", "2750", *mine, str(place.cases)],
                   [*d, "-m", "2750", *mine, str(place.mirror)],
                   [*d, "-m", "555", *root, str(place.home)],          # the sandbox user's home on paper: empty, not writable
                   [*d, "-m", "755", *root, str(place.net)],
                   ["install", "-m", "644", *root, str(drafts / "hosts"), str(place.net / "hosts")],
                   ["install", "-m", "644", *root, str(drafts / "resolv.conf"), str(place.net / "resolv.conf")],
                   ["install", "-m", "640", *mine, "/dev/null", str(place.ran)]]))       # the runs' results, see the unit
    found.append(("The runner", f"A copy of the three files a run executes, owned by root in {place.lib}, so that nothing a run "
                  "or your own account does later can change what the next run executes.",
                  [[*d, "-m", "755", *root, str(place.lib)], [*d, "-m", "755", *root, str(place.lib / "roles")],
                   [*d, "-m", "755", *root, str(place.agent.parent)],
                   *[["install", "-m", "644", *root, str(source(name)), str(place.lib / name)] for name in RUNNER_FILES]]))
    if install_agent:
        found.append(("The agent program", "Claude Code, from its official installer (downloaded just now over HTTPS to "
                      f"{drafts / 'install.sh'}; read it first if you like). It is installed for root and the one program file "
                      f"copied to {place.agent}, root's: a run can start it and never change it.",
                      [["-H", "env", "CLAUDE_INSTALL_ALLOW_SUDO=1", "bash", str(drafts / "install.sh")],
                       ["install", "-m", "755", *root, ROOT_AGENT, str(place.agent)]]))
    found.append(("The run's unit", "Two systemd files: the sandbox itself (no network but the model API, a read-only disk, "
                  "a private /tmp) and a timer that looks for a job every minute.",
                  [["install", "-m", "644", *root, str(drafts / "mothership-run@.service"), str(SYSTEMD / "mothership-run@.service")],
                   ["install", "-m", "644", *root, str(drafts / "mothership-run@.timer"), str(SYSTEMD / "mothership-run@.timer")],
                   ["systemctl", "daemon-reload"]]))
    return found


def credential_steps(place: crew.Place) -> list[list[str]]:
    """The file is made empty with its mode first; the value then goes in on stdin (`tee`), so it
    is never on a command line, in a draft file or in the shell's history."""
    return [["install", "-d", "-m", "755", "-o", "root", "-g", "root", str(place.etc)],
            ["install", "-m", "600", "-o", "root", "-g", "root", "/dev/null", str(place.credential)],
            ["tee", str(place.credential)]]


def timer_steps(on: bool, roles: tuple = crew.ROLES) -> list[list[str]]:
    return [["systemctl", "enable" if on else "disable", "--now", crew.timer(role)] for role in roles]


def remove_steps(place: crew.Place, have_user: bool, apparmor: bool = False) -> list[list[str]]:
    """Everything `./mothership claude` made, and nothing else: fixed paths, no pattern."""
    found = timer_steps(False) + [["systemctl", "stop", crew.unit(role)] for role in crew.ROLES]
    found += [["systemctl", "stop", crew.TEST_UNIT],
              ["rm", "-f", str(SYSTEMD / "mothership-run@.service"), str(SYSTEMD / "mothership-run@.timer"), str(test_unit_file())],
              ["rm", "-rf", "--one-file-system", str(SHELL_UNIT.parent)], ["systemctl", "daemon-reload"],
              ["rm", "-rf", "--one-file-system", str(place.etc), str(place.base), str(place.lib)]]
    if apparmor:                       # only when the fixes' setup put a profile there
        found += [["apparmor_parser", "-R", str(APPARMOR)], ["rm", "-f", str(APPARMOR)]]
    return found + ([["userdel", crew.USER]] if have_user else [])


# ---------------------------------------------------------------- the checks, for doctor

def sha(path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def folders(place: crew.Place) -> list[tuple[Path, int, str]]:
    return [(place.base, 0o751, "owner"), (place.queue, 0o2750, "owner"), (place.results, 0o3770, "owner"),
            (place.cases, 0o2750, "owner"), (place.mirror, 0o2750, "owner"), (place.home, 0o555, "root"), (place.net, 0o755, "root")]


def check(out, place: crew.Place, mode: str) -> list[tuple[str, str, str]]:
    """Every finding about the crew's setup as (ok | note | PROBLEM, what, the fix). Nothing is changed."""
    OK, NOTE, BAD = "ok", "note", "PROBLEM"
    root = out.root
    again = "./mothership claude   (sets it up again; safe to repeat)"
    wanted = mode != "watch"
    if not place.base.exists() and not wanted:
        return [(NOTE, "the crew is not set up: the watch works alone, with no AI (`./mothership claude` connects your Claude)", "")]
    found = []
    if not (out.has("systemctl") and out.exists("/run/systemd/system")):
        return [(BAD if wanted else NOTE, "the crew needs Linux with systemd (the sandbox is systemd's); the watch works here",
                 "set mode = \"watch\" in the config: ./mothership claude --off" if wanted else "")]
    uid, me = out.crew_uid(), os.getuid()
    if uid is None:
        return [(BAD, f"there is no sandbox user ({crew.USER}), so no run can start", again)]
    groups = out.run(["id", "-nG", crew.USER])[1].split()
    risky = sorted(set(groups) & set(FORBIDDEN_GROUPS))
    found.append((BAD, f"the sandbox user is in the group {', '.join(risky)}: a run could then do what that group can",
                  f"sudo gpasswd -d {crew.USER} {risky[0]}") if risky else (OK, f"the sandbox user {crew.USER} is in no group but its own", ""))
    wrong = []
    for path, bits, who in folders(place):
        try:
            st = os.lstat(path)
            good = stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == bits and st.st_uid == (me if who == "owner" else root)
        except OSError:
            good = False
        if not good:
            wrong.append(str(path))
    found.append((BAD, f"{len(wrong)} of the crew's folders are missing or have another owner or mode than the sandbox needs: "
                  + ", ".join(wrong[:3]), again) if wrong else (OK, "the crew's folders have the owners and modes the sandbox needs", ""))
    try:
        st = os.lstat(place.ran)
        good = stat.S_ISREG(st.st_mode) and st.st_uid == me and stat.S_IMODE(st.st_mode) == 0o640
    except OSError:
        good = False
    found.append((OK, "the runs' results file is yours, and no run can write it", "") if good else
                 (BAD, f"the runs' results file {place.ran} is missing, or not yours with mode 640: no result would be taken", again))
    try:
        runner.find_agent(place.agent, owner=root)
        code, said, _ = out.run([str(place.agent), "--version"], timeout=30)
        _, helped, _ = out.run([str(place.agent), "--help"], timeout=30)
        missing = [f for f in FLAGS if f not in helped]
        if code != 0:
            found.append((BAD, "the agent program is there but does not start", again + ", and say yes to installing it again"))
        elif missing:
            found.append((BAD, f"the agent program ({said.strip()[:40]}) does not know {', '.join(missing[:3])}: it is too old to run a job",
                          again + ", and say yes to installing it again"))
        else:
            found.append((OK, f"the agent program is root's alone: {said.strip()[:40]}", ""))
    except RuntimeError:
        found.append((BAD, f"the agent program is not at {place.agent}, or it or its folder is not root's alone", again))
    stale = [name for name in RUNNER_FILES if sha(place.lib / name) != sha(source(name))]
    owned = all(_roots(place.lib / name, root) for name in RUNNER_FILES) and _roots(place.lib, root)
    if stale:
        found.append((BAD, f"root's copy of the runner differs from this version ({', '.join(stale)}): after an update it must be put in place again", again))
    elif not owned:
        found.append((BAD, f"the runner's copy in {place.lib} can be written by someone other than root", again))
    else:
        found.append((OK, "root's copy of the runner is this version's", ""))
    try:
        st = os.lstat(place.credential)
        good = stat.S_ISREG(st.st_mode) and st.st_uid == root and stat.S_IMODE(st.st_mode) == 0o600
        found.append((OK, "the credential is stored where only root reads it (its value is never shown)", "") if good else
                     (BAD, f"the credential file {place.credential} is not root's alone (it must be root's, mode 600)", again))
        if good and st.st_size < 20:
            found.append((BAD, "the credential file is empty: no credential was stored", again))
    except OSError:
        found.append((BAD, "no credential is stored: a run has nothing to reach the model with", again))
    try:
        named = [line.split()[0] for line in (place.net / "hosts").read_text().splitlines() if line.strip().endswith(API_HOST)]
    except OSError:
        named = []
    if not named or not all(in_range(a) for a in named) or not _roots(place.net / "hosts", root) or not (place.net / "resolv.conf").is_file():
        found.append((BAD, "a run's hosts file is missing, not root's, or names an address outside the model API's range", again))
    else:
        now = [a for a in out.resolve(API_HOST) if in_range(a)]
        found.append((NOTE, f"{API_HOST} now resolves to another address than the one a run was given ({', '.join(named)}); "
                      "if runs fail with no output, this is why", again) if now and not set(now) & set(named) else
                     (OK, f"a run knows one name, {API_HOST}, and has no resolver", ""))
    texts = ((SYSTEMD / "mothership-run@.service", unit_text(place)), (SYSTEMD / "mothership-run@.timer", timer_text()))
    if any(not out.exists(str(p)) for p, _ in texts):
        found.append((BAD, "the run's systemd unit is not installed", again))
    else:
        differs = [p.name for p, text in texts if _read(p) not in ("", text)]
        found.append((BAD, f"the installed {differs[0]} is not the one this version writes (the sandbox's rules are in it)", again)
                     if differs else (OK, "the run's unit is this version's sandbox", ""))
        for role in crew.ROLES:
            active = out.run(["systemctl", "is-active", crew.timer(role)])[1].strip() == "active"
            if role not in crew.roles(mode):
                if active:
                    found.append((NOTE, f"the {role}'s timer is on, though the mode is {mode}: it finds no job", ""))
            elif wanted and not active:
                found.append((BAD, f"the {role}'s timer is off, so no job would ever start", f"sudo systemctl enable --now {crew.timer(role)}"))
            elif active:
                found.append((OK if wanted else NOTE, f"the {role}'s timer is on" + ("" if wanted else ", though the mode is watch: it finds no job"), ""))
    if place.stop.exists():
        found.append((NOTE, "the crew is STOPPED: no new run starts", "./mothership start"))
    return found


def _roots(path, root: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return st.st_uid == root and not st.st_mode & 0o022 and not stat.S_ISLNK(st.st_mode)


def _read(path) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""
