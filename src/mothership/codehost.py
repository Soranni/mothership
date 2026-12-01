"""The code host: where a fix goes as a pull request. GitHub first, behind a small interface.

A host is bound to one repository, which comes from the ship's checkout's `origin` (never from
anything a run wrote), and does exactly these things with the owner's token:

    info()              the repository's default branch, whether the token may push, and whether it is private
    open_pr(...)        a pull request from a crew branch
    pr(number)          a pull request's state, head and whether it can be merged
    checks(sha)         "green", "failed", "pending" or "none" (no check ran) for a commit
    merge(number, sha)  the one call that merges, made only by the clerk's auto-merge, pinned to a commit
    push_url            where git pushes (https, with the token from a credential helper)

The client refuses redirects (the token would travel along), any method and path not on its
list, and any path that merges, except inside merge() itself. Another host adds a class with the
same methods and a line in parse_remote().
"""

import json
import re
import urllib.error
import urllib.request

API = "https://api.github.com"
OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\Z")
NAME = re.compile(r"^(?!\.\.?$)[A-Za-z0-9._-]{1,100}\Z")
BRANCH = re.compile(r"^(?!.*\.\.)(?!/)(?!.*/$)(?!.*\.lock$)[A-Za-z0-9._/-]{1,100}\Z")
SHA = re.compile(r"^[0-9a-f]{40}\Z")
TOKEN = re.compile(r"^github_pat_[A-Za-z0-9_]{60,255}\Z")       # a fine-grained token, nothing broader
# git@github.com:owner/name, an ssh alias like git@github-work:owner/name, ssh:// and https:// forms
REMOTES = (re.compile(r"^git@(github\.com|github(?:\.com)?-[A-Za-z0-9_.-]{1,40}):([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"),
           re.compile(r"^ssh://git@(github\.com)(?::22)?/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"),
           re.compile(r"^https://(github\.com)/([^/\s@:]+)/([^/\s@]+?)(?:\.git)?/?$"))


def parse_remote(url: str) -> tuple[str, str, str] | None:
    """("github", owner, name) from a checkout's origin, or None for anything else."""
    url = (url or "").strip()
    for pattern in REMOTES:
        m = pattern.match(url)
        if m and OWNER.match(m[2]) and NAME.match(m[3]):
            return "github", m[2], m[3]
    return None


def remote_of(out, repo: str) -> tuple[str, str, str] | None:
    """The host, owner and name of a checkout's origin; None when it has none we know."""
    code, said = out.git(["-C", repo, "remote", "get-url", "origin"], timeout=10)
    return parse_remote(said.splitlines()[0] if code == 0 and said.strip() else "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: urllib would carry the token along to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHub:
    """One repository on GitHub, with a fine-grained token (Contents and Pull requests, read and write)."""

    kind = "github"

    def __init__(self, token: str, owner: str, name: str, opener=None, timeout: float = 20, api: str = API):
        if not OWNER.match(owner) or not NAME.match(name):
            raise ValueError("not a repository name")
        self.token, self.owner, self.name, self.timeout, self.api = token, owner, name, timeout, api
        self.opener = opener or urllib.request.build_opener(NoRedirect).open
        self.base = f"/repos/{owner}/{name}"
        self.push_url = f"https://github.com/{owner}/{name}.git"

    # The calls the clerk makes, and only these. A merge is not among them.
    ALLOWED = (("GET", re.compile(r"^$")), ("POST", re.compile(r"^/pulls$")), ("GET", re.compile(r"^/pulls/[1-9][0-9]{0,9}$")),
               ("PATCH", re.compile(r"^/pulls/[1-9][0-9]{0,9}$")), ("GET", re.compile(r"^/commits/[0-9a-f]{40}/(?:check-runs|status)$")))

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        """(status, the answer's JSON) for one allowed call under this repository; (0, {}) when it failed to happen."""
        if "merge" in path.lower() or not any(method == m and p.fullmatch(path) for m, p in self.ALLOWED):
            raise ValueError("not a call the clerk makes")
        return self._send(method, self.base + path, body)

    def _send(self, method: str, path: str, body: dict | None) -> tuple[int, object]:
        if not self.token:
            return 0, {}
        request = urllib.request.Request(
            self.api + path, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "mothership", "Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=self.timeout) as answer:
                raw = answer.read(2_000_000)
                return answer.status, json.loads(raw or b"{}")
        except urllib.error.HTTPError as ex:
            ex.close()
            return ex.code, {}
        except (OSError, ValueError, RecursionError):
            return 0, {}

    # ------------------------------------------------------------ what the clerk asks

    def info(self) -> dict | None:
        """{"default_branch": …, "push": bool, "private": True|False|None} or None when the token does
        not reach the repository. "private" is None when the answer does not say."""
        status, data = self.call("GET", "")
        if status != 200 or not isinstance(data, dict) or not BRANCH.match(str(data.get("default_branch", ""))):
            return None
        perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
        private = data.get("private") if isinstance(data.get("private"), bool) else None
        return {"default_branch": data["default_branch"], "push": perms.get("push") is True, "private": private}

    def open_pr(self, branch: str, base: str, title: str, body: str) -> tuple[int, str] | None:
        """(its number, its address) or None. The address is checked to be this repository's."""
        if not branch.startswith("crew/") or not BRANCH.match(branch) or not BRANCH.match(base):
            raise ValueError("not a crew branch")
        status, data = self.call("POST", "/pulls", {"title": title, "head": branch, "base": base, "body": body,
                                                    "maintainer_can_modify": False, "draft": False})
        number = data.get("number") if isinstance(data, dict) else None
        url = data.get("html_url") if isinstance(data, dict) else None
        if status != 201 or not isinstance(number, int) or isinstance(number, bool) or url != self.pr_url(number):
            return None
        return number, url

    def pr_url(self, number: int) -> str:
        return f"https://github.com/{self.owner}/{self.name}/pull/{number}"

    def pr(self, number: int) -> dict | None:
        """{"state": open|closed, "merged": bool, "head": sha, "branch": …, "mergeable": True|False|None}."""
        status, data = self.call("GET", f"/pulls/{int(number)}")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("head"), dict):
            return None
        head = data["head"]
        return {"state": "open" if data.get("state") == "open" else "closed", "merged": data.get("merged") is True,
                "head": head.get("sha") if SHA.match(str(head.get("sha", ""))) else "",
                "branch": str(head.get("ref", ""))[:100], "mergeable": data.get("mergeable") if isinstance(data.get("mergeable"), bool) else None}

    def checks(self, sha: str) -> str:
        """What the commit's checks say: "green" (all done, none failed, and at least one ran and
        succeeded), "failed", "pending", or "none": no check at all, or only skipped and neutral
        ones. The CI guard makes every job skip a crew branch, so an all-skipped commit is one no CI
        ran on, never a green one."""
        if not SHA.match(sha):
            return "failed"
        s1, runs = self.call("GET", f"/commits/{sha}/check-runs")
        s2, combined = self.call("GET", f"/commits/{sha}/status")
        if s1 != 200 or s2 != 200 or not isinstance(runs, dict) or not isinstance(combined, dict):
            return "pending"                    # not known: never read as green
        found = runs.get("check_runs") if isinstance(runs.get("check_runs"), list) else []
        statuses = combined.get("statuses") if isinstance(combined.get("statuses"), list) else []
        if not found and not statuses:
            return "none"
        if (runs.get("total_count") or 0) > len(found):
            return "pending"                    # more than one page: not all of it was seen
        ran = False
        for run in found:
            if not isinstance(run, dict):
                return "failed"
            if run.get("status") != "completed":
                return "pending"
            if run.get("conclusion") not in ("success", "skipped", "neutral"):
                return "failed"
            ran = ran or run.get("conclusion") == "success"
        for status in statuses:
            state = status.get("state") if isinstance(status, dict) else "error"
            if state in ("failure", "error"):
                return "failed"
            if state != "success":
                return "pending"
            ran = True
        return "green" if ran else "none"

    def merge(self, number: int, sha: str) -> bool:
        """The one merge: of this pull request, only while its head is still `sha`. Made by the
        clerk's auto-merge alone, after every condition in fixes.may_merge has held."""
        if not SHA.match(sha):
            return False
        status, data = self._send("PUT", f"{self.base}/pulls/{int(number)}/merge", {"sha": sha, "merge_method": "merge"})
        return status == 200 and isinstance(data, dict) and data.get("merged") is True


def host(kind: str, token: str, owner: str, name: str):
    """The client for a parsed remote."""
    if kind == "github":
        return GitHub(token, owner, name)
    raise ValueError("no such code host")
