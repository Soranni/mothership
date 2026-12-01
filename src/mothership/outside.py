"""The world outside the ledger, behind one object: Docker, systemd, files, the clock, the notifiers.

Everything the watch, `init` and `doctor` ask of the machine goes through Outside, so the tests
hand in their own and need no Docker, no network and no root. Every command is an argument list
(never a shell), has a timeout, and gets names that the config check already limited to the
characters a container, a unit or a path may have.
"""

import glob as globbing
import json
import os
import getpass
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.request

from . import crew, notify

TIMEOUT = 20               # seconds for one command; past it that ship's read counts as failed
LINE_CHARS = 16_000        # one log line, as read
ENTRY_CHARS = 64_000       # one journal entry as JSON, as read (its message is cut after parsing)


class Timeout(Exception):
    """A command did not answer in time: the ship's read this pass counts as failed, its cursors stay."""


class Outside:
    def __init__(self, notifiers: list | None = None):
        self.notifiers = notifiers or []
        self.trouble: list[str] = []      # what could not be read this pass, for `status`
        self.place = crew.Place()         # where the crew's folders are
        self.root = 0                     # who owns what a run must not be able to change

    def now(self) -> float:
        return time.time()

    def warn(self, message: str) -> None:
        self.trouble.append(message)
        print(f"mothership: {message}", file=sys.stderr, flush=True)

    # ------------------------------------------------------------ commands

    def run(self, args: list[str], timeout: float = TIMEOUT) -> tuple[int, str, str]:
        """(exit code, stdout, stderr) of one command. 127 when the program is not installed;
        Timeout when it does not answer."""
        try:
            done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout,
                                  stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            return 127, "", f"{args[0]} is not installed"
        except subprocess.TimeoutExpired as e:
            raise Timeout(f"{' '.join(args[:2])} took over {timeout} s") from e
        except OSError as e:
            return 126, "", e.strerror or e.__class__.__name__
        return done.returncode, done.stdout, done.stderr

    def interactive(self, args: list[str]) -> int:
        """A command the person at the terminal may have to answer (sudo asking for a password)."""
        try:
            return subprocess.call(args)
        except OSError:
            return 127

    def stream(self, args: list[str], chars: int, errors_too: bool):
        """A command's output line by line, each cut to `chars`. Streamed, so the caller can stop
        after its cap without the command writing its whole backlog first. Killed after TIMEOUT
        seconds, which raises Timeout."""
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                    stderr=subprocess.STDOUT if errors_too else subprocess.DEVNULL)
        except OSError as e:
            raise OSError(f"{args[0]} could not be started ({e.strerror or e.__class__.__name__})") from None
        late = threading.Event()

        def kill():
            late.set()
            proc.kill()

        timer = threading.Timer(TIMEOUT, kill)
        timer.start()
        try:
            while not late.is_set():
                raw = proc.stdout.readline(chars + 1)       # never a whole huge line in memory
                if not raw:
                    break
                if not raw.endswith(b"\n"):                # the rest of an over-long line is skipped
                    while (more := proc.stdout.readline(65536)) and not more.endswith(b"\n"):
                        pass
                yield raw[:chars].decode("utf-8", "replace").rstrip("\r\n")
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.wait()
        if late.is_set():
            raise Timeout(f"{' '.join(args[:2])} took over {TIMEOUT} s")

    # ------------------------------------------------------------ Docker

    def logs(self, container: str, since: str):
        """The container's lines since `since`, stdout and stderr, each `<timestamp> <text>`."""
        return self.stream(["docker", "logs", "--since", since, "--timestamps", container], LINE_CHARS, True)

    def inspect(self, containers: list[str]) -> list[dict]:
        """`docker inspect` of those that exist (a missing one is left out)."""
        _, out, _ = self.run(["docker", "inspect", *containers])
        try:
            found = json.loads(out or "[]")
        except (ValueError, RecursionError):
            return []
        return found if isinstance(found, list) else []

    def docker_running(self) -> list[dict] | None:
        """`docker inspect` of every running container; None when Docker is not there or says no."""
        code, out, _ = self.run(["docker", "ps", "--quiet", "--no-trunc"])
        if code != 0:
            return None
        ids = [i for i in out.split() if i.isalnum()][:500]
        return self.inspect(ids) if ids else []

    def docker_problem(self) -> str:
        """"" when this user can talk to Docker; else what is in the way, in a word doctor understands."""
        code, _, err = self.run(["docker", "version", "--format", "{{.Server.Version}}"])
        if code == 0:
            return ""
        if code == 127:
            return "missing"
        return "permission" if "permission denied" in err.lower() else "stopped"

    def docker_events(self, container: str, since: float, until: float) -> list[str] | None:
        """What Docker was asked to do to the container in that time (`kill`, `stop`: someone stopped
        it), or None when Docker did not say."""
        try:
            code, out, _ = self.run(["docker", "events", "--since", f"{since:.0f}", "--until", f"{until:.0f}",
                                     "--filter", f"container={container}", "--filter", "event=kill",
                                     "--filter", "event=stop", "--format", "{{.Action}}"])
        except Timeout:
            return None
        return out.split() if code == 0 else None

    def docker_start(self, container: str) -> bool:
        try:
            return self.run(["docker", "start", container], timeout=60)[0] == 0
        except Timeout:
            return False

    # ------------------------------------------------------------ systemd

    def journal(self, unit: str, position: str):
        """The unit's journal entries after `position` (`c:<cursor>` or `t:<unix time>`), one JSON object a line."""
        where = f"--after-cursor={position[2:]}" if position.startswith("c:") else f"--since=@{position[2:]}"
        return self.stream(["journalctl", "--unit", unit, "--output=json", "--no-pager", "--quiet",
                            "--output-fields=MESSAGE,PRIORITY", where], ENTRY_CHARS, False)

    def unit_state(self, unit: str) -> dict | None:
        """{"active": "active|inactive|failed|…", "restarts": n, "load": "loaded|not-found|…"}, or None without systemd."""
        code, out, _ = self.run(["systemctl", "show", unit, "--property=ActiveState,NRestarts,LoadState"])
        if code != 0:
            return None
        found = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        restarts = found.get("NRestarts", "0")
        return {"active": found.get("ActiveState", ""), "restarts": int(restarts) if restarts.isdigit() else 0,
                "load": found.get("LoadState", "")}

    def services(self) -> list[dict] | None:
        """The running system services as `systemctl show` describes them ({"Id", "ExecStart",
        "WorkingDirectory"}), or None without systemd. No sudo: any user may ask."""
        code, out, _ = self.run(["systemctl", "list-units", "--type=service", "--state=running",
                                 "--no-legend", "--plain", "--no-pager"])
        if code != 0:
            return None
        units = [line.split()[0] for line in out.splitlines() if line.split()][:300]
        units = [u for u in units if not u.startswith("-")]
        if not units:
            return []
        code, out, _ = self.run(["systemctl", "show", "--no-pager", "--property=Id,ExecStart,WorkingDirectory", "--", *units])
        if code != 0:
            return []
        found, one = [], {}
        for line in out.splitlines() + [""]:
            if not line.strip():
                if one:
                    found.append(one)
                one = {}
            elif "=" in line:
                key, value = line.split("=", 1)
                one[key] = value
        return found

    def journal_problem(self, unit: str) -> str:
        """"" when this user can read the unit's journal; else "missing", "permission" or "failed"."""
        code, _, err = self.run(["journalctl", "--unit", unit, "--lines=0", "--no-pager"])
        if code == 127:
            return "missing"
        if "not seeing messages from other users" in err or "permission" in err.lower():
            return "permission"
        return "" if code == 0 else "failed"

    def has(self, program: str) -> bool:
        return shutil.which(program) is not None

    # ------------------------------------------------------------ the crew

    def feed(self, args: list[str], data: str) -> int:
        """A command given `data` on its stdin and nothing of it anywhere else (a credential into
        `sudo tee`): not on the command line, not echoed, its output thrown away."""
        try:
            return subprocess.run(args, input=data.encode(), stdout=subprocess.DEVNULL, timeout=120).returncode
        except (OSError, subprocess.TimeoutExpired):
            return 127

    def secret(self, prompt: str) -> str:
        """A line typed at the terminal without being shown."""
        return getpass.getpass(prompt)

    def resolve(self, host: str) -> list[str]:
        """The IPv4 addresses a name has now; [] when it cannot be looked up."""
        try:
            return sorted({info[4][0] for info in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
        except OSError:
            return []

    def fetch(self, url: str, most: int = 2_000_000) -> bytes:
        """A file over HTTPS, bounded. Used for one thing: the agent program's official installer."""
        if not url.startswith("https://"):
            raise OSError("only https")
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mothership"}), timeout=30) as answer:
            if not answer.url.startswith("https://"):
                raise OSError("redirected off https")
            data = answer.read(most + 1)
        if not data or len(data) > most:
            raise OSError("empty or too large")
        return data

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def unit_active(self, unit: str) -> bool:
        """Whether a run's unit still runs. Anything but a clear «inactive» or «failed» counts as
        running, so a result is never taken while a process of the run could still write."""
        try:
            return self.run(["systemctl", "is-active", unit], timeout=10)[1].strip() not in ("inactive", "failed")
        except Timeout:
            return True

    def crew_uid(self) -> int | None:
        """The sandbox user's number, or None when there is no such user."""
        try:
            return pwd.getpwnam(crew.USER).pw_uid
        except KeyError:
            return None

    def git(self, args: list[str], timeout: float = 120) -> tuple[int, str]:
        """(exit code, stdout) of one git command, with nothing of the caller's environment, no
        prompt, no hook, no pager, no filter that fetches, and files made readable by the group
        (a run reads the mirror as the folder's group)."""
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/nonexistent"), "LANG": "C.UTF-8",
               "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        safe = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.pager=cat",
                "-c", "log.showSignature=false", "-c", "filter.lfs.smudge=", "-c", "filter.lfs.process=",
                "-c", "filter.lfs.required=false", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always"]
        try:
            done = subprocess.run(["git", *safe, *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  errors="replace", timeout=timeout, umask=0o027)
        except (OSError, subprocess.TimeoutExpired):
            return 1, ""
        return done.returncode, done.stdout

    def git_net(self, args: list[str], token: str, timeout: float = 120) -> tuple[int, str]:
        """(exit code, stdout) of a git command that talks to the code host: https only, no
        redirect, no config of the owner's or the system's (no insteadOf, no proxy, no stored
        credential), and the token from a helper that reads it from this command's environment,
        so it is on no command line."""
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8", "GIT_TERMINAL_PROMPT": "0",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ASKPASS": "", "SSH_ASKPASS": "",
               "MOTHERSHIP_PUSH_TOKEN": token}
        helper = '!f() { test "$1" = get && echo username=x-access-token && echo "password=$MOTHERSHIP_PUSH_TOKEN"; }; f'
        safe = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.allow=never",
                "-c", "protocol.https.allow=always", "-c", "http.followRedirects=false", "-c", "credential.helper=",
                "-c", f"credential.helper={helper}", "-c", "credential.interactive=false", "-c", "core.askPass="]
        try:
            done = subprocess.run(["git", *safe, *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  errors="replace", timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return 1, ""
        return done.returncode, done.stdout

    def code_host(self, kind: str, token: str, owner: str, name: str):
        """The client for one repository on the code host (codehost.py)."""
        from . import codehost
        return codehost.host(kind, token, owner, name)

    def window(self, kind: str, name: str, start: float, end: float):
        """A source's own lines between two moments, for a case file: a container's or a unit's.
        (A plain file's lines carry no time; the caller reads its end instead.)"""
        if kind == "docker":
            return self.stream(["docker", "logs", "--since", f"{start:.0f}", "--until", f"{end:.0f}", "--timestamps", name],
                               LINE_CHARS, True)
        return self.stream(["journalctl", "--unit", name, f"--since=@{start:.0f}", f"--until=@{end:.0f}", "--output=short-iso",
                            "--no-pager", "--quiet"], LINE_CHARS, False)

    def port_free(self, listen: str, port: int) -> bool:
        """Whether a server could listen there now (for doctor: is the ship page's port taken?)."""
        try:
            with socket.socket(socket.AF_INET6 if ":" in listen else socket.AF_INET) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((listen, port))
            return True
        except OSError:
            return False

    # ------------------------------------------------------------ files

    def glob(self, pattern: str) -> list[str]:
        return sorted(globbing.glob(pattern))

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    def file_id(self, path: str, nofollow: bool = False) -> tuple[str, int, float] | None:
        """("device.inode", size, modified) of a regular file, or None when it is not one we read.
        nofollow: a path that came from a * is not followed through a link (an app that can write
        in its log folder must not be able to point the watch at another file)."""
        try:
            st = os.lstat(path) if nofollow else os.stat(path)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return f"{st.st_dev}.{st.st_ino}", st.st_size, st.st_mtime

    def read_bytes(self, path: str, start: int, limit: int, nofollow: bool = False) -> bytes:
        """At most `limit` bytes from `start`. Opened without waiting (a pipe put where the log was
        must not hang the watch) and read only if it is a regular file."""
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | (os.O_NOFOLLOW if nofollow else 0)
        fd = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return b""
            os.lseek(fd, start, os.SEEK_SET)
            parts, left = [], limit
            while left > 0:
                part = os.read(fd, left)
                if not part:
                    break
                parts.append(part)
                left -= len(part)
            return b"".join(parts)
        finally:
            os.close(fd)

    # ------------------------------------------------------------ notifiers

    def send(self, text: str, level: int) -> list[tuple[str, bool, str]]:
        """The message to every notifier that is on: (name, sent, why not). Never raises."""
        return [(n.name, n.send(text, level), n.why) for n in self.notifiers]


def real(cfg: dict) -> Outside:
    """The real world, with the config's notifiers."""
    return Outside(notify.build(cfg["notify"]))
