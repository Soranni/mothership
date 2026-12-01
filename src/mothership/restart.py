"""The one thing Mothership does to a running system: start a Docker container that crashed.

Off unless the ship says `restart = true`, done by the watch (never by anything that reads log
text), at most CAP times per container in 24 hours, and always recorded and told. It is kept
narrow on purpose, because starting something its owner stopped is worse than leaving it down:

  - only a container the watch has itself seen running;
  - only one that is `exited` with an exit code that means a crash: not 0, and not what a stop
    leaves behind (130 and 143 are Ctrl-C and SIGTERM; 137 is a kill, unless Docker says the
    kernel killed it for memory);
  - only when Docker was not asked to stop or kill it (its own event log says so; if Docker
    cannot be asked, nothing is started);
  - only when Docker has no restart policy for it: with `always`, `unless-stopped` or
    `on-failure` Docker is already in charge, and a container it left down is down on purpose;
  - a container that is missing, dead, created or restarting is never touched.

The attempt is counted in the ledger before `docker start` runs, so a crash of the watch itself
can never make the count forget one.
"""

import json

from . import ledger, tell

CAP = 3                    # starts per container …
PER = 24 * 3600            # … in this long
STOPPED = (0, 130, 143)    # exit codes a stop leaves behind


def running(db, name: str, now: float) -> None:
    """The watch saw the container running: from here on, a crash of it may be answered."""
    ledger.set_cursor(db, f"ran:{name}", repr(now), now)
    ledger.drop_cursor(db, f"verdict:{name}")


def crashed(db, out, name: str, state: dict, now: float) -> bool:
    if state["status"] != "exited" or state["exit_code"] in STOPPED:
        return False
    if state["exit_code"] == 137 and not state["oom"]:
        return False
    if state["policy"] not in ("", "no"):
        return False
    ran = ledger.get_cursor(db, f"ran:{name}")
    if ran is None:
        return False
    asked = out.docker_events(name, float(ran) - 5, now + 1)
    return asked is not None and not asked


def judge(db, out, name: str, state: dict, now: float) -> None:
    """Called the first time a container is seen down, while Docker still remembers what was asked
    of it. The verdict is kept: Docker forgets its events long before a day has passed."""
    ledger.set_cursor(db, f"verdict:{name}", "crashed" if crashed(db, out, name, state, now) else "left", now)


def wanted(db, name: str) -> bool:
    return ledger.get_cursor(db, f"verdict:{name}") == "crashed"


def start(db, out, ship: str, name: str, state: dict, now: float) -> None:
    """Starts the container, unless the cap is used up. Called after the pass has committed."""
    try:
        made = [t for t in json.loads(ledger.get_cursor(db, f"started:{name}") or "[]") if now - float(t) < PER]
    except (ValueError, TypeError):
        made = []
    if len(made) >= CAP:
        said = ledger.get_cursor(db, f"gaveup:{name}")
        if said is None or now - float(said) >= PER:
            ledger.set_cursor(db, f"gaveup:{name}", repr(now), now)
            label = tell.deliver(db, out, f"RESTART – {ship}: container {name} is down again and was already started "
                                          f"{CAP} times in 24 hours. It is left down.", 1, now)
            ledger.event(db, "restart", f"Container {name} left down: started {CAP} times in 24 h already; {label}", ship=ship, at=now)
        return
    made.append(now)
    ledger.set_cursor(db, f"started:{name}", json.dumps(made), now)
    db.commit()                                         # counted before it is done
    went = out.docker_start(name)
    # Whatever happens next is judged afresh: the next time it is seen down, Docker is asked again.
    for key in ("down", "verdict"):
        ledger.drop_cursor(db, f"{key}:{name}")
    if went:
        ledger.set_cursor(db, f"ran:{name}", repr(now), now)
    how = "was started again" if went else "could not be started (`docker start` failed)"
    count = f"{len(made)} of {CAP} in 24 hours"
    label = tell.deliver(db, out, f"RESTART – {ship}: container {name} was down (exit code {state.get('exit_code', '?')}) "
                                  f"and {how}. Start {count}.", 2, now)
    ledger.event(db, "restart", f"Container {name} was down and {how} ({count}); {label}"[:ledger.EVENT_TEXT], ship=ship, at=now)
