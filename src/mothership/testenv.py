"""A ship's test environment: a folder (a Python virtualenv, a node_modules, a toolchain) whose bin/
goes first on PATH for the Engineer's shell and the sealed test run, and that the sandbox may use
but never change.

    check()          before every Engineer run and every test run, and in doctor: the folder and
                     everything in it is root's or the owner's, writable by nobody else, and holds
                     no link that leaves it. Anything else refuses it (a test run would trust what
                     the sandbox user could have planted for the next one)
    requirement()    one line of a requirement file, as `./mothership testenv` takes it: a name and
                     an exact version, nothing else (no option, URL, path or marker)

Standard library only, and nothing from the rest of Mothership: the run's units use root's copy.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

LIMIT = 300_000                    # files and folders in one environment
PATH = re.compile(r"^/(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9_.@+/-]{1,200}$")
# name, optional extras, and == one exact version: what pip installs as it is written
REQUIREMENT = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?(?:\[[A-Za-z0-9._-]{1,40}(?:,[A-Za-z0-9._-]{1,40}){0,9}\])?"
                         r"==[0-9][0-9A-Za-z.+!_-]{0,40}$")
ACL = "system.posix_acl_access"


def _sound(path: str, st: os.stat_result, owners: set) -> str:
    """Why this one entry is not sound, or ""."""
    if st.st_uid not in owners:
        return f"{path} belongs to another user"
    if not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022:
        return f"{path} can be written by its group or by anyone"
    if not (stat.S_ISLNK(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        return f"{path} is not a file, a folder or a link"
    try:
        if ACL in os.listxattr(path, follow_symlinks=False):
            return f"{path} has an access list"
    except (AttributeError, OSError):        # no extended attributes here (macOS, some file systems)
        pass
    return ""


def check(path: str, sandbox_uid: int | None, owners: set, limit: int = LIMIT) -> str:
    """"" when the environment is sound, else why not. `owners`: who may own its files (root and
    the owner); never the sandbox user, whatever the caller says. The folders above it must not be
    the sandbox's to change either, or the whole folder could be swapped."""
    owners = {o for o in owners if o is not None and o != sandbox_uid}
    if not isinstance(path, str) or not PATH.match(path):
        return "the test environment is not a full, plain path"
    top = os.path.normpath(path)
    try:
        parts = Path(top).parts
        for i in range(1, len(parts) + 1):
            here = os.path.join(*parts[:i])
            st = os.lstat(here)
            if stat.S_ISLNK(st.st_mode):
                return f"{here} is a link"
            if st.st_uid not in owners | {0}:
                return f"{here} belongs to another user"
            if st.st_mode & 0o022 and not (st.st_mode & stat.S_ISVTX and i < len(parts)):
                return f"{here} can be written by its group or by anyone"
        if not stat.S_ISDIR(os.lstat(top).st_mode):
            return f"{top} is not a folder"
        if not os.path.isdir(os.path.join(top, "bin")) or os.path.islink(os.path.join(top, "bin")):
            return f"{top} has no bin/ folder"
        seen = 0
        for folder, dirs, files in os.walk(top):
            for name in dirs + files:
                seen += 1
                if seen > limit:
                    return f"{top} holds more than {limit} files"
                full = os.path.join(folder, name)
                st = os.lstat(full)
                why = _sound(full, st, owners)
                if why:
                    return why
                if stat.S_ISLNK(st.st_mode):
                    target = os.path.normpath(os.path.join(folder, os.readlink(full)))
                    if not target.startswith(top + os.sep):
                        return f"{full} is a link that leaves the environment"
    except OSError:
        return f"there is no test environment at {path}, or it cannot be read"
    return ""


def requirement(line: str) -> str:
    """The requirement a line holds ("" for a blank or comment line), or ValueError."""
    text = re.sub(r"(^|\s)#.*$", "", line).strip()
    if not text:
        return ""
    if not REQUIREMENT.match(text):
        raise ValueError("not a plain name==version requirement (no option, URL, path, marker or range)")
    return text
