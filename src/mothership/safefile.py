"""Reads a file another, possibly hostile, user may have written: a run's claim and its result.

Never blocks, never follows a link, never reads more than the cap. A FIFO, a device, a symlink, a
hard link to someone else's file, a file of the wrong owner, one older than its job or one over
the cap is refused with a reason; JSON nested deeper than DEPTH is refused too.

Standard library only, and no import from the rest of Mothership: the run's unit starts the
runner from a copy of this file that root owns.
"""

from __future__ import annotations      # the unit starts this with the system's python3, whatever its age

import json
import os
import stat

DEPTH = 20
FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)


def read(path, limit: int, uid: int | None = None, since: float | None = None) -> tuple[bytes | None, str]:
    """(bytes, "") or (None, why). uid: the owner the file must have (None: any). since: the file
    must have been written at or after this time (a file planted before its job is refused; its
    owner can set the mtime but not the ctime, so both are asked)."""
    try:
        fd = os.open(path, FLAGS)
    except OSError:
        return None, "cannot open"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "not a regular file"
        if uid is not None and st.st_uid != uid:
            return None, "wrong owner"
        if st.st_nlink != 1:
            return None, "linked elsewhere"
        if since is not None and min(st.st_mtime, st.st_ctime) < since:
            return None, "older than its job"
        if st.st_size > limit:
            return None, "too large"
        chunks, left = [], limit + 1
        while left > 0:
            chunk = os.read(fd, min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limit:
            return None, "too large"
        return data, ""
    except OSError:
        return None, "cannot read"
    finally:
        os.close(fd)


def depth(value, limit: int = DEPTH) -> bool:
    """True when the value nests no deeper than the limit (checked without recursion)."""
    stack = [(value, 1)]
    while stack:
        item, level = stack.pop()
        if level > limit:
            return False
        if isinstance(item, dict):
            stack.extend((v, level + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, level + 1) for v in item)
    return True


def load_json(path, limit: int, uid: int | None = None, since: float | None = None) -> tuple[dict | None, str]:
    """A JSON object from such a file, or (None, why)."""
    data, why = read(path, limit, uid, since)
    if data is None:
        return None, why
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "not JSON"
    if not isinstance(value, dict):
        return None, "not an object"
    if not depth(value):
        return None, "nested too deep"
    return value, ""
