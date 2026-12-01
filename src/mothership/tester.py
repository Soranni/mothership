#!/usr/bin/env python3
"""The Engineer's tests, after its run, in a unit of their own:

    python3 -I tester.py            mothership-test.service: the patch that waits, if any
    python3 -I tester.py check      `./mothership testenv`: the ship's tests on its code as it is

systemd starts mothership-test.service when the Engineer's unit has stopped (OnSuccess= in its
drop-in), so every process of the agent's run is gone first. This unit holds no credential, has
its own network with nothing in it but its own loopback (PrivateNetwork=: a test may start a
server on 127.0.0.1, and reach nothing else), and may write nothing that outlives it: results/,
queue/ and mirror/ are read-only to it, and its /tmp and /var/tmp are its own.

It copies mirror/<ship> into its private /var/tmp, applies results/<run>.patch with git, runs the
ship's test command there (with the ship's test environment first on PATH, once it is found
sound: testenv.py), kills every other process of the unit, and prints one line:

    {"run": 12, "sha256": "<the patch's>", "ran": true, "ok": true, "why": ""}

Its stdout is `tested`, a file systemd opens as root before this starts (StandardOutput=append:).
The tests cannot write it: they run as the same user but get no handle to it, that file is in no
folder they may write, and this process is not dumpable, so its handles are not theirs to open
through /proc. The clerk takes a verdict only for the run and the very patch it names.

Standard library only, and nothing from the rest of Mothership but runner, safefile, testenv and workshop:
the unit runs root's copy of these files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

try:
    from . import runner, safefile, testenv, workshop
except ImportError:            # started as a file by the unit: the others lie beside this one
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import runner
    import safefile
    import testenv
    import workshop

UNIT = r"mothership-test\.service"
CHECK_UNIT = "mothership-test-check"     # the transient unit `./mothership testenv` starts for its check
CHECK = "check.json"               # queue/check.json: what `./mothership testenv` asks to be checked
TESTED_MAX = 64 * 1024             # of the verdicts file, the end the clerk reads
WHY = re.compile(r"^[a-z0-9 ,:()_-]{0,120}$")


def log(text: str) -> None:
    print(f"tester: {text}", file=sys.stderr, flush=True)


def waiting(paths) -> tuple[dict, bytes] | None:
    """(the job, its patch) of the Engineer run whose patch waits for its tests: a job the clerk
    wrote, its result and its patch both written by the runner after the job began."""
    for patch in sorted(paths.results.glob("*.patch")):
        if not re.fullmatch(r"[1-9][0-9]{0,9}", patch.stem):
            continue
        run = int(patch.stem)
        job, _ = safefile.load_json(paths.queue / f"{run}.json", runner.JOB_MAX)
        if not job or not runner.valid_job(job, run, "engineer"):
            continue
        created = float(job.get("created", 0) or 0)
        result = runner.result_of(paths.ran, run)
        data, _ = safefile.read(patch, workshop.PATCH_MAX, os.getuid(), since=created)
        if result and result.get("patch") is True and data and result.get("patch_sha256") == hashlib.sha256(data).hexdigest():
            return job, data
    return None


def verdicts(path: Path) -> list[dict]:
    """The verdicts in the file, oldest first (only its last TESTED_MAX bytes are read)."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - TESTED_MAX))
            raw = f.read(TESTED_MAX).decode("utf-8", "replace")
    except OSError:
        return []
    found = []
    for line in raw.splitlines():
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def verdict(path: Path, run: int, sha: str) -> dict | None:
    """{"ran", "ok", "why", "sha256"}: the last verdict on this run's patch, or None. Read by the
    clerk, and by this script so that a patch is tested once."""
    for v in reversed(verdicts(path)):
        if v.get("run") == run and v.get("sha256") == sha and isinstance(v.get("ran"), bool) and isinstance(v.get("ok"), bool):
            why = v.get("why") if isinstance(v.get("why"), str) and WHY.match(v["why"]) else ""
            return {"ran": v["ran"], "ok": v["ok"] and v["ran"], "why": why, "sha256": sha}
    return None


def test(paths, job: dict, patch: bytes | None, tmp: Path) -> dict:
    """{"ran", "ok", "why"}: the ship's test command on a fresh copy of its code, the patch applied."""
    rundir = Path(tempfile.mkdtemp(prefix="mothership-test-", dir=tmp))
    try:
        code = paths.mirror / job["ship"]
        if not code.is_dir():
            return {"ran": False, "ok": False, "why": "no copy of the code"}
        env = job.get("test_env") or ""
        if env:
            why = testenv.check(env, os.getuid(), {0, os.stat(paths.base).st_uid}) if isinstance(env, str) else "not a path"
            if why:
                log(f"the test environment is refused: {why}")
                return {"ran": False, "ok": False, "why": "the test environment is refused (doctor says why)"}
        tree = rundir / "tree"
        workshop.copy_code(code, tree)
        if patch is not None:
            (rundir / "change.patch").write_bytes(patch)
            if not workshop.apply(tree, rundir / "change.patch", rundir):
                return {"ran": False, "ok": False, "why": "the patch does not apply"}
        got = workshop.run_tests(tree, job.get("test", ""), rundir, test_env=env)
        return {**got, "why": "" if got["ran"] else "no test command"}
    finally:
        shutil.rmtree(rundir, ignore_errors=True)


def main(argv: list, paths=None, tmp: Path = runner.TMP, reaper=None) -> int:
    paths = paths or runner.Paths()
    reaper = reaper or (lambda: runner.reap(unit=UNIT if argv[1:2] != ["check"] else re.escape(CHECK_UNIT + ".service")))
    if paths.stop.exists() and argv[1:2] != ["check"]:
        return 0
    workshop.undumpable()      # nothing the tests start may open this process's stdout through /proc
    if argv[1:2] == ["check"]:
        job, _ = safefile.load_json(paths.queue / CHECK, runner.JOB_MAX)
        if not job or not runner.NAME.match(str(job.get("ship", ""))) or not isinstance(job.get("test"), str):
            print(json.dumps({"ran": False, "ok": False, "why": "no check asked for"}), flush=True)
            return 1
        got = test(paths, job, None, tmp)
        if not reaper():
            got = {"ran": got["ran"], "ok": False, "why": "processes outlived the tests"}
        print(json.dumps(got), flush=True)
        return 0 if got["ok"] else 1
    found = waiting(paths)
    if found is None:
        return 0
    job, data = found
    sha = hashlib.sha256(data).hexdigest()
    if verdict(paths.tested, job["run"], sha) is not None:
        return 0                   # tested already: started again by a later Engineer unit with nothing to do
    got = test(paths, job, data, tmp)
    if not reaper():                # what the tests started is gone before the verdict is said
        got = {"ran": got["ran"], "ok": False, "why": "processes outlived the tests"}
    print(json.dumps({"run": job["run"], "sha256": sha, **got}), flush=True)
    log(f"run {job['run']}: the tests {'passed' if got['ok'] else 'failed' if got['ran'] else 'did not run: ' + got['why']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
