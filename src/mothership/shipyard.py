"""The shipyard: where the clerk turns an Engineer's patch into a branch and a pull request, and
where the one merge Mothership may make is made. It runs as the watch's user, in the watch's
process, with the code host's token; no run ever sees the token or any of this.

Nothing leaves the machine before the Gunner has approved. In two steps:

check() takes the patch the runner left (a claim), and in this order: reads it as a file the
sandbox user wrote after the job began; checks it as text (patches.validate: plain edits, nothing
on the deny list); scans what it adds for credentials; takes the sealed test run's word on that
very patch; and builds it
(below) without pushing. It keeps the patch and the diff of the commit it made, in the owner's
home folder: the diff is what the Gunner reviews.

send(), after the Gunner approved that diff, takes the kept patch, checks it again the same way,
builds it again, pushes `crew/<incident>-<run>` and opens the pull request with a title and body
the clerk writes.

Building: finds the repository from the checkout's `origin`; refuses a public repository when the
Engineer's shell ran without bubblewrap (it could have read the model credential); applies the
patch to a fresh clone of the job's commit in a folder only this user writes, and checks git
touched exactly the files the patch names, with no mode or link; commits as the owner's git
identity; reads the CI workflows of that commit and of the branch the pull request goes into
(ciguard). Any step that says no ends it with a kind and a reason in our own words.
"""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from . import ciguard, codehost, config, patches, safefile, text

TOKEN_KEY = "GITHUB_TOKEN"            # in secrets.env, the watch's user's own file
DIFF_MAX = 300 * 1024
SHA = re.compile(r"^[0-9a-f]{40}\Z")
BRANCH = re.compile(r"^crew/[1-9][0-9]{0,11}-[1-9][0-9]{0,11}\Z")
IDENTITY = re.compile(r"^[^\x00-\x1f<>]{1,100}\Z")
EMAIL = re.compile(r"^[^\s<>@]{1,64}@[^\s<>@]{1,200}\Z")


def token(home: Path) -> str:
    return config.read_secrets(Path(home) / config.SECRETS).get(TOKEN_KEY, "")


def known_secrets(home: Path, cfg: dict) -> list[str]:
    """Every secret value the clerk could leak by mistake: the scan looks for each of them as it is."""
    found = [v for v in config.read_secrets(Path(home) / config.SECRETS).values() if len(v) >= 12]
    for conf in cfg.get("notify", {}).values():
        found += [v for k, v in conf.items() if k in ("url", "token", "password") and isinstance(v, str) and len(v) >= 12] \
            if isinstance(conf, dict) else []
    return found


def host_for(out, home: Path, ship: dict):
    """The code host's client for the ship's repository, or (None, why)."""
    if not ship.get("repo"):
        return None, "the ship names no repo"
    remote = codehost.remote_of(out, ship["repo"])
    if remote is None:
        return None, "the checkout's origin is not a GitHub address Mothership knows (doctor)"
    secret = token(home)
    if not secret:
        return None, "no code host token is stored (./mothership claude --fixes)"
    return out.code_host(remote[0], secret, remote[1], remote[2]), ""


def identity(out, repo: str) -> tuple[str, str] | None:
    """The owner's git name and e-mail as the checkout sees them."""
    name = out.git(["-C", repo, "config", "--get", "user.name"], timeout=10)[1].strip()
    email = out.git(["-C", repo, "config", "--get", "user.email"], timeout=10)[1].strip()
    return (name, email) if IDENTITY.match(name) and EMAIL.match(email) else None


def for_host(value, limit: int) -> str:
    """Agent text for a pull request: redacted, one line, no link, no mention, no markup, and no
    #number (GitHub would link it to an issue, and a keyword before it could close one)."""
    return re.sub(r"#(?=\d)", "# ", text.plain(str(value), limit))


def title(inc: int, ship: str) -> str:
    return f"Fix proposed by Mothership for incident {int(inc)} on {ship}"


def body(i, ship: dict, form: dict, files: list, tests: str, auto: bool) -> str:
    test = form.get("test_added", "")
    lines = [
        f"Proposed by Mothership's crew for incident {int(i['id'])} on {ship['name']} (S{int(i['level'])}, "
        f"{for_host(i['class'] or 'not classified', 20)}). The crew merges nothing and deploys nothing"
        + (" (this ship has auto-merge on: it is merged only after a second agent approves it, the checks are green "
           "and every check below passed)." if auto else "; it waits for you."),
        "",
        f"**The incident**, as the Lookout reported it (its words, not checked): {for_host(i['cause'], 500)}",
        "",
        f"**The change**, as the Engineer describes it (its words, not checked): {for_host(form.get('summary', ''), 500)}",
        "",
        "**Files**, checked by Mothership: plain text edits inside the repository; no CI, deploy, install, hook, editor "
        "or secret file; no binary, mode or link change; nothing shaped like a credential: " + ", ".join(f"`{f}`" for f in files),
        "",
        "**New test:** " + (f"`{test}`" if test in files else "none in the patch"),
        "",
        "**Tests:** the ship's test command, run by Mothership in a sealed sandbox after the change: " + tests
        + ". That is the sandbox's word, not proof: your CI and your review decide.",
        "",
        "**Reviewed before it was pushed:** a second agent, the Gunner, read this diff and approved it (an assessment, "
        "not a guarantee). **Not checked by anyone:** that the cause is the right one, that the new test fails without the "
        "change, and anything outside the files above.",
        "",
        "**CI:** the branch starts with `crew/`, and every job of this repository's workflows skips such branches.",
    ]
    return "\n".join(lines)


def tests_word(tests: dict, command: str) -> str:
    if not command:
        return "not run (the ship names no test command)"
    if not tests.get("ran"):
        return f"not run ({tests['why']})" if tests.get("why") else "not run"
    return "passed" if tests.get("ok") else "failed"


def patch_path(home: Path, inc: int) -> Path:
    return Path(home) / "fixes" / f"{int(inc)}.patch"


def checked(ctx, raw: bytes, ship: dict) -> tuple[str, object]:
    """("ok", the files) or (kind, why): the patch as text, and the scan of what it adds."""
    files, why = patches.validate(raw, ship.get("fix_deny", []))
    if files is None:
        return "refused", f"the patch was refused: {why}"
    hits = patches.secrets_in(patches.added(raw), known_secrets(ctx.home, ctx.cfg))
    if hits:
        return "secret", "the patch adds " + ", ".join(hits[:3])
    return "ok", files


def check(ctx, row, job: dict, form: dict, data: dict, ship: dict) -> tuple[str, object]:
    """The Engineer's patch, checked and built but not pushed: ("ok", what the Gunner reviews) or
    (kind, why), kind being refused | secret | tests | untested | guard | host."""
    inc, run = int(form["incident"]), int(row["id"])
    raw, why = safefile.read(ctx.place.results / f"{run}.patch", patches.MAX_BYTES, ctx.out.crew_uid(), since=row["created"])
    if raw is None:
        return "refused", f"no patch from the run ({why})"
    if hashlib.sha256(raw).hexdigest() != data.get("patch_sha256"):
        return "refused", "the patch file is not the one the runner wrote"
    kind, files = checked(ctx, raw, ship)
    if kind != "ok":
        return kind, files
    tests = data.get("tests") if isinstance(data.get("tests"), dict) else {}
    same = tests.get("sha256") == hashlib.sha256(raw).hexdigest()       # the sealed test run's word on this very patch
    why = tests.get("why") if same and isinstance(tests.get("why"), str) else "" if same else "no verdict on this patch"
    tests = {"ran": tests.get("ran") is True and same, "ok": tests.get("ok") is True and same, "why": text.plain(why, 80)}
    word = tests_word(tests, job.get("test", ""))
    if job.get("test") and word != "passed":
        # Failed: the Engineer may try again. Not run: another try would not run them either.
        return "tests" if tests["ran"] else "untested", f"the ship's tests {word} after the change"
    # The job's word only: a run writes its own result, and «scrub» there would lift the rule that
    # nothing from a shell without bubblewrap reaches a public repository (outside review).
    scrub = job.get("scrub") is True
    kind, got = build(ctx, ship, inc, f"crew/{inc}-{run}", str(job.get("base", "")), raw, files, scrub)
    if kind != "ok":
        return kind, got
    keep(patch_path(ctx.home, inc), raw)
    keep(diff_path(ctx.home, inc), got["diff"][:DIFF_MAX].encode())
    got.update(files=files, tests=word, scrub=scrub, sha256=hashlib.sha256(raw).hexdigest())
    return "ok", got


def send(ctx, fix, ship: dict, i) -> tuple[str, object]:
    """The Gunner approved: the kept patch, checked and built again, pushed, and the pull request
    opened. ("ok", what was pushed) or (kind, why)."""
    try:
        raw = patch_path(ctx.home, fix["incident_id"]).read_bytes()[:patches.MAX_BYTES + 1]
        claim = json.loads(fix["files"])
    except (OSError, ValueError):
        return "refused", "the reviewed patch is not on record"
    kind, files = checked(ctx, raw, ship)
    if kind != "ok":
        return kind, files
    if files != claim.get("files") or hashlib.sha256(raw).hexdigest() != claim.get("sha256"):
        return "refused", "the patch is not the one that was reviewed"
    return build(ctx, ship, int(fix["incident_id"]), fix["branch"], fix["base"], raw, files, claim.get("scrub") is True,
                 pr={"i": i, "form": claim, "tests": fix["tests"]})


def build(ctx, ship: dict, inc: int, branch: str, base: str, raw: bytes, files: list, scrub: bool,
          pr: dict | None = None) -> tuple[str, object]:
    """The patch as a commit on the job's commit, with the CI guard checked; pushed, and the pull
    request opened, only with `pr` (what its body says)."""
    host, why = host_for(ctx.out, ctx.home, ship)
    if host is None:
        return "host", why
    info = host.info()
    if info is None:
        return "host", f"the token does not reach {host.owner}/{host.name}, or the code host did not answer"
    if not scrub and info.get("private") is not True:
        # Without bubblewrap the Engineer's shell could read the model credential; a public
        # repository would show whatever it hid in the change to everyone. Unknown counts as public.
        return "refused", (f"{host.owner}/{host.name} is public (or the code host did not say), and the Engineer's shell ran "
                           "without bubblewrap: nothing from it is pushed to a public repository")
    who = identity(ctx.out, ship["repo"])
    if who is None:
        return "host", "the checkout has no git user.name and user.email to commit as (git config --global user.name …)"
    run = branch.partition("-")[2]
    if not SHA.match(base) or not BRANCH.match(branch) or not branch.startswith(f"crew/{inc}-"):
        return "host", "the job has no commit to start from"
    yard = Path(ctx.home) / "yard"
    yard.mkdir(mode=0o700, parents=True, exist_ok=True)
    tree, pfile = yard / run, yard / f"{run}.patch"
    shutil.rmtree(tree, ignore_errors=True)
    pfile.write_bytes(raw)
    git, store = ctx.out.git, Path(ctx.home) / "mirror" / ship["name"] / ".git"
    try:
        for step in (["clone", "-q", "--no-hardlinks", "--no-checkout", str(store), str(tree)],
                     ["-C", str(tree), "checkout", "-q", "--detach", base],
                     ["-C", str(tree), "apply", "--index", "--whitespace=nowarn", str(pfile)]):
            if git(step)[0] != 0:
                return "refused", f"the patch does not apply to the commit the Engineer had ({step[2] if step[0] == '-C' else step[0]})"
        code, listed = git(["-C", str(tree), "diff", "--cached", "--raw", "--no-renames", base])
        touched = {}
        for line in listed.splitlines():
            m = re.fullmatch(r":(\d{6}) (\d{6}) [0-9a-f]+ [0-9a-f]+ ([AMD])\t(.+)", line)
            if not m or {m[1], m[2]} - {"000000", "100644"}:
                return "refused", "the applied patch changes a mode or makes a link"
            touched[m[4]] = m[3]
        if code != 0 or set(touched) != set(files):
            return "refused", "the applied patch touches other files than it names"
        if git(["-C", str(tree), "-c", f"user.name={who[0]}", "-c", f"user.email={who[1]}", "-c", "commit.gpgsign=false",
                "commit", "-q", "--no-verify", "-m", f"Fix for incident {inc} on {ship['name']}",
                "-m", "Proposed by Mothership's crew; the pull request says what was checked and what was not."])[0] != 0:
            return "host", "the commit could not be made"
        head = git(["-C", str(tree), "rev-parse", "HEAD"])[1].strip()
        if not SHA.match(head):
            return "host", "the commit could not be made"
        if ctx.out.git_net(["-C", str(tree), "fetch", "-q", "--no-tags", host.push_url, f"refs/heads/{info['default_branch']}"],
                           host.token)[0] != 0:
            return "host", f"the branch {info['default_branch']} could not be fetched to check its CI"
        problems = guard(ctx.out, tree, ("HEAD", "FETCH_HEAD"))
        if problems:
            return "guard", "; ".join(problems)[:300]
        if git(["-C", str(tree), "merge-base", "--is-ancestor", base, "FETCH_HEAD"])[0] != 0:
            # The checkout's commit is not on the code host's branch: a push would publish commits
            # made only on this machine (a hotfix, a committed secret) as the crew branch's history.
            return "host", (f"the checkout's commit {base[:12]} is not on {info['default_branch']} at the code host: "
                            "push or drop the local commits first, nothing was pushed")
        diff = git(["-C", str(tree), "diff", "--text", "--no-ext-diff", "--no-textconv", "--no-color", base, head])[1]
        if pr is not None and ctx.out.git_net(["-C", str(tree), "push", "-q", host.push_url, f"HEAD:refs/heads/{branch}"],
                                              host.token)[0] != 0:
            return "host", "the push was refused (the token needs Contents: read and write on this repository)"
    finally:
        shutil.rmtree(tree, ignore_errors=True)
        pfile.unlink(missing_ok=True)
    got = {"repo": f"{host.owner}/{host.name}", "branch": branch, "base": base, "head": head, "diff": diff,
           "into": info["default_branch"]}
    if pr is None:
        return "ok", got
    opened = host.open_pr(branch, info["default_branch"], title(inc, ship["name"]),
                          body(pr["i"], ship, pr["form"], files, pr["tests"], ship.get("auto_merge") is True))
    if opened is None:
        # The branch is on the code host by now: say so, not «nothing was pushed» (the test bed, 26 Nov).
        return "pr", (f"the branch {branch} is pushed, but the pull request was not opened (the token needs Pull requests: "
                      "read and write; open it by hand from that branch, or fix the token and ask for the fix again)")
    got.update(pr=opened[0], pr_url=opened[1])
    return "ok", got


def guard(out, tree: Path, revs: tuple) -> list[str]:
    """What keeps the workflows of these commits from skipping crew branches; [] when nothing does."""
    problems = []
    for rev in revs:
        found = ciguard.workflows(out, ["-C", str(tree)], rev)
        if found is None:
            return [f"the workflows of {rev} could not be read"]
        problems += [p for p in ciguard.check(found) if p not in problems]
    return problems


def diff_path(home: Path, inc: int) -> Path:
    return Path(home) / "fixes" / f"{int(inc)}.diff"


def keep(path: Path, data: bytes) -> None:
    """The patch and the diff of a change, in the owner's home: the diff is the Gunner's to read and
    the next attempt's to start from; the patch is what send() pushes once the Gunner approved."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def guard_now(ctx, ship: dict, host, branch: str) -> list[str]:
    """The CI guard on the branch a merge goes into, as it is now (for the auto-merge)."""
    yard = Path(ctx.home) / "yard" / "guard"
    shutil.rmtree(yard, ignore_errors=True)
    yard.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if ctx.out.git(["init", "-q", str(yard)])[0] != 0 or \
                ctx.out.git_net(["-C", str(yard), "fetch", "-q", "--no-tags", host.push_url, f"refs/heads/{branch}"], host.token)[0] != 0:
            return [f"the branch {branch} could not be fetched"]
        problems = guard(ctx.out, yard, ("FETCH_HEAD",))
        files = ciguard.workflows(ctx.out, ["-C", str(yard)], "FETCH_HEAD") or {}
        if any("self-hosted" in text for text in files.values()):
            # A merge runs the change in the branch's own CI, unread by anyone: never on a machine
            # of the owner's (outside review, 26 Nov). Such a pull request waits for a person.
            problems.append(f"a workflow on {branch} runs on a self-hosted runner, so a merge would run the change there "
                            "unread: merge it yourself")
        return problems
    finally:
        shutil.rmtree(yard, ignore_errors=True)
