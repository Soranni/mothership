"""What the ship page shows that the ledger does not hold: this machine's load, memory and disk,
what each ship's containers, units and files are doing right now, and the commit its checkout is on.

All of it is looked at by a Probe, in the background and seldom: a request for the page's state
never waits for Docker or git, it gets what was last seen. Nothing is looked at while no page is open.

Git is only asked what it already knows (the commit, how far behind its upstream the checkout was
at the last fetch): never a fetch, each call with a short timeout, and with the two settings that
could make git run a program of the repository's choosing turned off.
"""

import os
import re
import threading
import time

from . import gather, text

SOURCES_EVERY = 10         # seconds between looks at the containers and units
MACHINE_EVERY = 5          # … at load, memory and disk
CHECKOUT_EVERY = 300       # … at each ship's checkout
GIT_TIMEOUT = 3            # seconds for one git call
SHA = re.compile(r"^[0-9a-f]{7,40}$")
# A link to a commit is only ever built for GitHub, from an owner and a repository name of these shapes.
GITHUB = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                    r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


def number(found: dict, key: str) -> int | None:
    try:
        return int(found[key].split()[0]) * 1024       # /proc/meminfo counts in kB
    except (KeyError, ValueError, IndexError):
        return None


def readings(proc: str = "/proc", sys: str = "/sys", root: str = "/") -> dict:
    """Load, memory, disk and temperature, each None where this machine does not say (macOS has no /proc)."""
    out = {"load": None, "cpus": os.cpu_count() or 1, "mem_used": None, "mem_total": None,
           "disk_used": None, "disk_total": None, "temp": None}
    try:
        with open(os.path.join(proc, "loadavg")) as f:
            out["load"] = float(f.read(64).split()[0])
    except (OSError, ValueError, IndexError):
        try:
            out["load"] = round(os.getloadavg()[0], 2)
        except OSError:
            pass
    try:
        with open(os.path.join(proc, "meminfo")) as f:
            found = dict(line.split(":", 1) for line in f.read(8000).splitlines() if ":" in line)
        total, free = number(found, "MemTotal"), number(found, "MemAvailable")
        if total and free is not None:
            out["mem_total"], out["mem_used"] = total, max(0, total - free)
    except OSError:
        pass
    try:
        st = os.statvfs(root)
        out["disk_total"] = st.f_blocks * st.f_frsize
        out["disk_used"] = (st.f_blocks - st.f_bavail) * st.f_frsize
    except OSError:
        pass
    try:
        with open(os.path.join(sys, "class/thermal/thermal_zone0/temp")) as f:
            out["temp"] = round(int(f.read(16)) / 1000)
    except (OSError, ValueError):
        pass
    return out


def github(remote: str) -> dict | None:
    """{"owner", "name"} when the checkout's remote is a repository on GitHub, else None."""
    found = GITHUB.match(remote.strip()) if isinstance(remote, str) else None
    if not found or found[2] in (".", "..") or found[2].endswith(".git"):
        return None
    return {"owner": found[1], "name": found[2]}


def checkout(out, repo: str) -> dict:
    """The commit a checkout is on, its subject, how many commits its upstream is ahead (as of the
    last fetch somebody else made), and its repository on GitHub. Three short git calls."""
    found = {"version": "", "subject": "", "behind": None, "github": None}
    # Through out.git: no hook, fsmonitor, pager, signature check (log.showSignature would run the
    # repository's own gpg.program), filter or caller's environment. A checkout an app's container can
    # write must not be able to name a program the watch runs (outside review, 26 Nov).

    def ask(*args: str) -> str:
        try:
            code, said = out.git(["-C", repo, *args], timeout=GIT_TIMEOUT)
        except Exception:
            return ""
        return said[:2000] if code == 0 else ""

    sha, _, subject = ask("log", "-1", "--format=%h%x00%s").strip().partition("\x00")
    if not SHA.match(sha):
        return found
    found["version"], found["subject"] = sha[:12], text.clip(subject, 120)
    behind = ask("rev-list", "--count", "HEAD..@{upstream}").strip()
    if behind.isdigit():
        found["behind"] = min(int(behind), 9999)
    found["github"] = github(ask("config", "--get", "remote.origin.url"))
    return found


def sources(out, ship: dict) -> list[dict]:
    """What the ship is made of, as the page draws it: a compartment per container, unit and file pattern."""
    found = []
    states = gather.container_states(out, ship["docker"]) if ship["docker"] else {}
    for name in ship["docker"]:
        s = states.get(name)
        status = "missing" if s is None else str(s["status"])[:20]
        health = "" if s is None else str(s["health"])[:20]
        state = "ok" if status == "running" and health != "unhealthy" else "off" if s is None or (
            status in ("exited", "created") and s["exit_code"] == 0) else "bad"
        found.append({"name": name, "kind": "container", "status": status, "health": health, "state": state})
    units = gather.unit_states(out, ship["journald"]) if ship["journald"] else {}
    for name in ship["journald"]:
        s = units.get(name)
        status = "unknown" if s is None else s["status"]
        found.append({"name": name, "kind": "unit", "status": status, "health": "",
                      "state": {"running": "ok", "failed": "bad"}.get(status, "off")})
    for pattern in ship["files"]:
        wild = any(c in pattern for c in "*?[")
        there = [p for p in (out.glob(pattern)[:20] if wild else [pattern]) if out.file_id(p, wild)]
        found.append({"name": pattern, "kind": "file", "health": "", "state": "ok" if there else "off",
                      "status": "missing" if not there else f"{len(there)} files" if wild and len(there) > 1 else "there"})
    return found


class Probe:
    """Looks at the machine in the background and remembers what it saw. `kick` (called for every
    state request) starts a look when the last one is old; `ship` and `machine` answer at once."""

    def __init__(self, out):
        self.out = out
        self.seen: dict[str, dict] = {}          # ship name → {"sources": [...], "at": …, "checkout": {...}, "checkout_at": …}
        self.readings: dict = {}
        self.readings_at = 0.0
        self.busy = threading.Lock()

    def look(self, ships: list[dict], now: float) -> None:
        """One look at whatever is old. Never raises: a ship that cannot be looked at keeps what it had."""
        if not self.busy.acquire(blocking=False):
            return
        try:
            if now - self.readings_at >= MACHINE_EVERY:
                self.readings, self.readings_at = readings(), now
            for ship in ships:
                was = self.seen.get(ship["name"], {})
                made = dict(was)
                try:
                    if now - was.get("at", 0) >= SOURCES_EVERY:
                        made["sources"], made["at"] = sources(self.out, ship), now
                    if ship["repo"] and now - was.get("checkout_at", 0) >= CHECKOUT_EVERY:
                        made["checkout"], made["checkout_at"] = checkout(self.out, ship["repo"]), now
                except Exception:
                    made["at"] = now                  # not asked again at once; the page shows what it last knew
                self.seen[ship["name"]] = made
            for gone in set(self.seen) - {s["name"] for s in ships}:
                del self.seen[gone]
        finally:
            self.busy.release()

    def kick(self, ships: list[dict], now: float | None = None) -> None:
        now = time.time() if now is None else now
        old = now - self.readings_at >= MACHINE_EVERY or any(
            now - self.seen.get(s["name"], {}).get("at", 0) >= SOURCES_EVERY for s in ships)
        if old and not self.busy.locked():
            threading.Thread(target=self.look, args=(ships, now), daemon=True, name="mothership-probe").start()

    def ship(self, name: str) -> dict:
        return self.seen.get(name, {})

    def machine(self) -> dict:
        return self.readings
