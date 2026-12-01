"""The CI guard: a crew branch must not run on the owner's CI runners.

Many people who run their own apps also run their own CI runners, on the same machine or next to
it. A workflow started by a push of a `crew/` branch, or by the pull request from it, would run
code an agent wrote, with whatever the runner can reach. So before the clerk pushes, it reads the
workflows (`.github/workflows/*.yml` and `*.yaml`) of the commit it pushes and of the branch the
pull request goes into (for a pull request GitHub takes the workflows of the merge), and refuses
unless every job of every workflow skips crew branches with exactly this condition:

    if: ${{ !startsWith(github.head_ref || github.ref_name, 'crew/') }}

`github.head_ref` is the pull request's branch (empty on a push); `github.ref_name` is the pushed
branch. The `${{ }}` may be left out, and the condition may be joined to others with `&&` (never
`||`). A repository without workflows passes.

Some events start a workflow with no branch of a pull request in `github.head_ref` and the default
branch in `github.ref_name` (workflow_run, check_run, check_suite, status, repository_dispatch):
for them the condition is always true, while the run they follow may be a crew branch's. A
workflow started by one of them is refused whatever its jobs say.

This reads YAML as lines, not with a parser (standard library only): a job is a key one step in
under `jobs:`, and its `if:` is a key one step in under the job, on one line. Anything it cannot
read that way (tabs, a flow mapping, a multi-line `if`) is refused, and `doctor` says which file
and which line to add.
"""

import re

GUARD = "!startsWith(github.head_ref || github.ref_name, 'crew/')"
LINE = f"if: ${{{{ {GUARD} }}}}"            # what the docs and doctor tell the owner to add
FOLDER = ".github/workflows/"
MOST = 256 * 1024                           # bytes of one workflow file read
# Events for which the guard reads the default branch, never the crew branch that led to them.
# issue_comment and merge_group too: a comment-ops workflow checks out the pull request's code on
# the default branch's terms, and a merge queue runs it under gh-readonly-queue/ (outside review).
BLIND = re.compile(r"(?<![\w.-])(workflow_run|check_run|check_suite|status|repository_dispatch|issue_comment|merge_group)(?![\w.-])")
KEY = re.compile(r"^( *)([A-Za-z0-9_.-]+|\"[^\"]{1,100}\"|'[^']{1,100}')\s*:(.*)$")


def _condition(value: str) -> str:
    """The `if:` value as one plain expression: quotes and ${{ }} taken off, spaces made single."""
    value = value.split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    value = value.strip()
    if value.startswith("${{") and value.endswith("}}"):
        value = value[3:-2]
    if "${{" in value or "}}" in value:
        return ""          # more than one ${{ }}: GitHub reads that as a string, and a string is true
    return re.sub(r"\s+", " ", value).strip()


def guarded(condition: str) -> bool:
    """The job's condition skips crew branches: the guard alone, or joined to others with && only."""
    value = _condition(condition)
    if value == GUARD:
        return True
    if value.startswith(GUARD + " && "):
        rest = value[len(GUARD) + 4:]
    elif value.endswith(" && " + GUARD):
        rest = value[:-len(GUARD) - 4]
    else:
        return False
    return "||" not in rest            # a || b && guard is a || (b && guard): b alone would run it


def jobs_unguarded(text: str) -> list[str] | None:
    """The jobs of one workflow that do not skip crew branches, or None when the file cannot be read
    as lines (and so is refused whole)."""
    if "\t" in text:
        return None
    lines = text.splitlines()
    start = next((n for n, line in enumerate(lines) if re.match(r"^jobs\s*:\s*(#.*)?$", line)), None)
    if start is None:
        return None if re.search(r"(?m)^jobs\s*:", text) else []      # a flow mapping, or no jobs at all
    jobs: dict[str, bool] = {}
    job_indent = child_indent = None
    current = None
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break                                       # the next top-level key: jobs: has ended
        m = KEY.match(line)
        if job_indent is None:
            if not m:
                return None
            job_indent = indent
        if indent == job_indent:
            if not m or (m.group(3).strip() and not m.group(3).strip().startswith("#")):
                return None                             # a job written on one line: not read
            current = m.group(2).strip("\"'")
            jobs[current] = False
            child_indent = None
            continue
        if indent < job_indent or current is None:
            return None
        if child_indent is None:
            child_indent = indent
        if indent == child_indent and m and m.group(2) == "if":
            value = m.group(3).strip()
            if value[:1] in ("|", ">"):
                return None                             # a multi-line condition: not read
            jobs[current] = guarded(value)
    if not jobs:
        return None
    return [name for name, ok in jobs.items() if not ok]


def blind_events(text: str) -> list[str]:
    """The events of the workflow's `on:` that the guard cannot see through. Without a top-level
    `on:` the whole file is read for them (it is never trusted to have none)."""
    lines = text.splitlines()
    start = next((n for n, line in enumerate(lines) if re.match(r"""^(?:on|"on"|'on')\s*:""", line)), None)
    if start is None:
        part = text
    else:
        part = [lines[start]]
        for line in lines[start + 1:]:
            if line.strip() and not line.startswith(" ") and not line.lstrip().startswith("#"):
                break
            part.append(line)
        part = "\n".join(line.split(" #", 1)[0] for line in part)
    return sorted(set(BLIND.findall(part)))


def check(files: dict[str, str]) -> list[str]:
    """{path: text} of the workflows → what keeps them from passing, one line each; [] when they all do."""
    problems = []
    for path, text in sorted(files.items()):
        bad, blind = jobs_unguarded(text), blind_events(text)
        if blind:
            problems.append(f"{path}: started by {', '.join(blind)}, where the guard cannot see the crew branch "
                            "(remove that trigger, or merge crew pull requests by hand)")
        elif bad is None:
            problems.append(f"{path}: could not be read job by job (tabs, a one-line mapping or a multi-line if)")
        elif bad:
            problems.append(f"{path}: job{'' if len(bad) == 1 else 's'} {', '.join(b[:40] for b in bad[:6])} without the crew guard")
    return problems


def workflows(out, git_dir: list[str], rev: str) -> dict[str, str] | None:
    """The workflow files at a commit, read with git (`git_dir`: the arguments that name the
    repository, like ["-C", path]). None when git cannot list them."""
    code, listed = out.git([*git_dir, "ls-tree", "--name-only", "-z", rev, "--", FOLDER])
    if code != 0:
        return None
    found = {}
    for path in listed.split("\0"):
        if path.startswith(FOLDER) and "/" not in path[len(FOLDER):] and path.endswith((".yml", ".yaml")):
            code, text = out.git([*git_dir, "cat-file", "blob", f"{rev}:{path}"])
            if code != 0:
                return None
            found[path] = text[:MOST]
        if len(found) > 50:
            return None
    return found
