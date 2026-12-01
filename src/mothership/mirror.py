"""A copy of a ship's code for the Lookout to read: the files of the commit that is checked out,
and nothing else.

The run never sees the working checkout itself (it holds `.env` files, uploads, build output and
whatever else is not in git). The clerk fetches the checkout's HEAD into a store in the owner's
home folder, which no run can reach, and writes that commit's files to mirror/<ship>/:

  - only what git tracks at HEAD: no untracked or ignored file, so no `.env` that was never committed;
  - no history: the store's objects stay in the owner's home, so a secret that was once committed
    and later removed is not in the copy;
  - no file whose name says it is a secret (SECRET_NAMES), even when it is tracked;
  - no link that leaves the copy, and nothing that is not a plain file or a folder;
  - no submodule, and a file kept in LFS stays the small pointer it is in git: nothing is downloaded.

git refuses a checkout that belongs to another user, and that refusal is kept: a repo's own config
can make git run programs, so only the owner's own checkouts are read.
"""

import fnmatch
import os
import re
import shutil
import stat
from pathlib import Path

SHA = re.compile(r"^[0-9a-f]{40,64}$")
# Matched against a file's name in lower case. A name that is only a template is let through.
SECRET_NAMES = (".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx",
                "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".npmrc", ".pypirc", ".netrc", ".htpasswd", ".git-credentials",
                ".dockercfg", "secrets.*", "secret.*", "credentials", "credentials.*", "*.tfvars", "*.tfstate", "*.tfstate.*",
                "service-account*.json", "*.ovpn", "wg*.conf", "htpasswd", "shadow", "*.sqlite", "*.sqlite3", "*.db")
TEMPLATES = (".example", ".sample", ".template", ".dist", ".tmpl", ".pub")


def is_secret(name: str) -> bool:
    name = name.lower()
    if name.endswith(TEMPLATES):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAMES)


def sweep(tree: Path) -> int:
    """Takes out of the copy what must never be in it; returns how many things went. Also a
    `.docker/config.json` and an `.aws/credentials`, which are secrets by where they lie."""
    gone = 0
    root = os.path.realpath(tree)
    for folder, dirs, files in os.walk(tree, followlinks=False):
        for name in list(dirs) + files:
            path = os.path.join(folder, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            inside = os.path.realpath(path).startswith(root + os.sep)
            parent = os.path.basename(folder).lower()
            bad = (not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)) and not (stat.S_ISLNK(st.st_mode) and inside)) \
                or (stat.S_ISREG(st.st_mode) and (is_secret(name) or (parent, name.lower()) in ((".docker", "config.json"), (".aws", "credentials")))) \
                or (stat.S_ISDIR(st.st_mode) and name == ".git")
            if bad:
                if stat.S_ISDIR(st.st_mode):
                    shutil.rmtree(path, ignore_errors=True)
                    dirs.remove(name)
                else:
                    try:
                        os.unlink(path)
                    except OSError:
                        continue
                gone += 1
    return gone


def only(place, name: str) -> bool:
    """Removes every copy in mirror/ but this ship's; True when no other is left. Before a run
    with a shell: it reads what the sandbox's group may, and another ship's code is none of its
    business (the next job for that ship writes its copy again)."""
    try:
        for other in place.mirror.iterdir() if place.mirror.is_dir() else ():
            if other.name != name:
                if other.is_dir() and not other.is_symlink():
                    shutil.rmtree(other, ignore_errors=True)
                else:
                    other.unlink(missing_ok=True)
        return not place.mirror.is_dir() or all(p.name == name for p in place.mirror.iterdir())
    except OSError:
        return False


def refresh(out, place, home: Path, ship: dict) -> tuple[str, str, str]:
    """(the folder's name in mirror/ or "", the commit, why there is no copy). Only the clerk
    writes the copy, and only while no run is going."""
    name, tree = ship["name"], place.mirror / ship["name"]

    def none(why: str) -> tuple[str, str, str]:
        shutil.rmtree(tree, ignore_errors=True)        # an old copy would be the wrong code
        return "", "", why

    if not ship.get("repo"):
        return none("the ship names no repo in the config")
    if not os.path.isdir(ship["repo"]):
        return none("the repo in the config is not a folder on this machine")
    store = Path(home) / "mirror" / name
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    git = ["--git-dir", str(store / ".git")]
    if not (store / ".git").exists() and out.git(["init", "-q", str(store)])[0] != 0:
        return none("git is not installed, or could not make its store")
    if out.git([*git, "fetch", "-q", "--no-tags", "--no-recurse-submodules", ship["repo"], "HEAD"])[0] != 0:
        return none("git could not read the checkout (not a git checkout, or it belongs to another user)")
    code, head = out.git([*git, "rev-parse", "FETCH_HEAD"])
    if code != 0 or not SHA.match(head.strip()):
        return none("the checkout has no commit")
    tree.mkdir(parents=True, exist_ok=True, mode=0o750)
    work = [*git, "--work-tree", str(tree)]
    if out.git([*work, "checkout", "-q", "-f", "--detach", "FETCH_HEAD"])[0] != 0 or out.git([*work, "clean", "-q", "-fdx"])[0] != 0:
        return none("git could not write the copy")
    sweep(tree)
    # Never chmod the copy's folder: the watch's user is not in the sandbox's group, and Linux would
    # drop the folder's setgid bit, so the next refresh's files would be the watch's group, unreadable
    # to a run. Made inside mirror/ (setgid), it has the group and the bit; git writes with umask 027.
    return name, head.strip(), ""
