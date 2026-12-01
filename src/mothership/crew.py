"""The crew's place on the machine, and the numbers it runs by.

The watch lives in the owner's home folder. Agent runs are another user's, in a systemd unit, so
what the two share lies outside any home, with the owners the security model needs
(docs/SECURITY.md, "The sandbox"; `./mothership claude` makes all of it):

    /var/lib/mothership/            owner:crew 751    (owner: whoever runs the watch, the "clerk's user")
        queue/      owner:crew 2750   job files, written by the clerk, read by a run
        results/    owner:crew 3770   claims and patches, written by a run; emptied by the clerk
                                      (the owner's folder, sticky: a run adds files, removes only its own)
        cases/      owner:crew 2750   the case file of the run that is going, read-only to it
        mirror/     owner:crew 2750   a copy of each ship's code, without its history, read-only to a run
        home/       root:root 555     empty; the sandbox user's home on paper
        net/        root:root 755     hosts and resolv.conf for a run: the model API's address, no resolver
        STOP        while it exists the clerk queues nothing and no run starts
        tested      owner:crew 640    the sealed test run's verdicts: systemd opens it for the test
                                      unit's output, so nothing the tests run can write it (tester.py)
    /etc/mothership/crew.env        root:root 600 in a 700 folder: the credential, handed to a run by systemd
    /usr/local/lib/mothership-crew/ root:root: runner.py, safefile.py, roles/, and agent/claude (the agent program)
"""

from dataclasses import dataclass
from pathlib import Path

USER = "mothership-crew"           # the sandbox user: no login, no sudo, not in the docker group
ROLES = ("lookout", "engineer", "gunner")    # runner.ROLES holds each one's tools and limits
FIXERS = ("engineer", "gunner")    # the roles that only run in full mode
DAY_USD, WEEK_USD, S1_RESERVE_USD = 4.0, 15.0, 1.0
FULL_DAY_USD, FULL_WEEK_USD = 8.0, 30.0     # in full mode: a fix (Engineer and Gunner, twice) fits in a day
RUN_USD = {"lookout": 0.40, "engineer": 2.00, "gunner": 0.50}
FIX_ROUNDS = 2                     # Engineer and Gunner, at most this many times per incident; then the owner
OPEN_PRS = 3                       # crew pull requests open at once, on the whole machine
NIGHT = (23, 7)                    # on the owner's clock: S3 batches wait for the morning, reports are quiet
BATCH_EVERY = 3600                 # one S3 batch per ship an hour
BATCH_MAX = 5                      # incidents in one batch
STALE_QUEUED = 3 * 3600            # a job nobody started


@dataclass(frozen=True)
class Place:
    base: Path = Path("/var/lib/mothership")
    etc: Path = Path("/etc/mothership")
    lib: Path = Path("/usr/local/lib/mothership-crew")

    queue = property(lambda self: self.base / "queue")
    results = property(lambda self: self.base / "results")
    cases = property(lambda self: self.base / "cases")
    mirror = property(lambda self: self.base / "mirror")
    net = property(lambda self: self.base / "net")
    home = property(lambda self: self.base / "home")
    stop = property(lambda self: self.base / "STOP")
    tested = property(lambda self: self.base / "tested")
    ran = property(lambda self: self.base / "ran")
    bwrap = property(lambda self: self.lib / "bin" / "bwrap")   # the crew's own copy, the one the AppArmor profile names      # the runs' results, appended by systemd (runner.result_of)
    credential = property(lambda self: self.etc / "crew.env")
    agent = property(lambda self: self.lib / "agent" / "claude")


def unit(role: str) -> str:
    return f"mothership-run@{role}.service"


TEST_UNIT = "mothership-test.service"      # the Engineer's tests, after its run, in a network of their own


def timer(role: str) -> str:
    return f"mothership-run@{role}.timer"


def roles(mode: str) -> tuple:
    """The roles whose timers are on in a mode."""
    return ROLES if mode == "full" else ("lookout",)


def caps(cfg: dict) -> dict:
    """What the crew may spend, from [budget], with the start values for what it leaves out."""
    budget = cfg.get("budget", {})
    full = cfg.get("mode") == "full"
    day = budget.get("day_usd", FULL_DAY_USD if full else DAY_USD)
    return {"day_usd": day, "week_usd": budget.get("week_usd", FULL_WEEK_USD if full else WEEK_USD),
            "s1_reserve_usd": min(budget.get("s1_reserve_usd", S1_RESERVE_USD), day),
            "run_usd": budget.get("run_usd", RUN_USD["lookout"]), "engineer_usd": budget.get("engineer_usd", RUN_USD["engineer"]),
            "gunner_usd": budget.get("gunner_usd", RUN_USD["gunner"])}


def run_usd(cfg: dict, role: str) -> float:
    """One run's limit for a role."""
    return caps(cfg)["run_usd" if role == "lookout" else f"{role}_usd"]
