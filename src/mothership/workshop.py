"""The Engineer's workshop, inside a run: the throwaway copy it edits, and what the runner does
after the agent is gone (the patch, the test command). Also the bubblewrap probe.

    prepare()      a copy of the ship's code (mirror/<ship>, read-only to the run) in the run's own
                   folder; for a second attempt, with the earlier attempt's diff applied
    make_patch()   the change as a git patch, made AFTER the agent's processes are killed, by a git
                   repository this script creates then, from the read-only copy as the base. Nothing
                   the agent could have prepared (a .git folder, a config, a hook) is read: the git
                   folder is new, and global and system config are switched off
    apply()        a patch onto a fresh copy, the same way (the sealed test run, tester.py)
    run_tests()    the ship's own `test` command, bounded, with an environment that holds no credential
    bubblewrap()   whether bubblewrap can make a sandbox inside this unit: the agent program only
                   keeps the credential out of the agent's shell when it can

Standard library only, and nothing from the rest of Mothership: the unit runs a copy root owns.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import signal
import stat
import subprocess
from pathlib import Path

# The crew's own copy beside root's copy of these files (crew.Place.bwrap); the machine's elsewhere,
# where it then works only if the machine does not restrict user namespaces.
_OWN = Path(__file__).resolve().parent / "bin" / "bwrap"
BWRAP = str(_OWN) if _OWN.exists() else "/usr/bin/bwrap"
GIT = "/usr/bin/git"
PATCH_MAX = 200 * 1024             # the clerk refuses more anyway (patches.MAX_BYTES)
TEST_MINUTES = 10
SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "diff.external=", "-c", "core.pager=cat",
        "-c", "core.attributesFile=/dev/null", "-c", "core.excludesFile=/dev/null", "-c", "protocol.allow=never",
        "-c", "safe.directory=*", "-c", "user.name=crew", "-c", "user.email=crew@localhost"]


def git_env(home: Path) -> dict:
    """git with nothing of anyone's: no system or global config, no prompt, a home of its own."""
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}


def own_git_files(code: Path, tree: Path) -> None:
    """What git itself reads from the tree is the code's own, whatever the agent left: every
    .gitattributes and .gitignore is put back as the code has it (or removed when the code has
    none), and a .git the agent made is removed. So no attribute it planted shapes the patch and no
    ignore rule hides a file from it (outside review, 26 Nov; git's attr.tree would do the first,
    but git 2.43 aborts on it outside a repository)."""
    for top, dirs, files in os.walk(tree):
        rel = Path(top).relative_to(tree)
        for d in list(dirs):
            if d == ".git":
                shutil.rmtree(Path(top) / d, ignore_errors=True)
                dirs.remove(d)
        dirs[:] = [d for d in dirs if not (Path(top) / d).is_symlink()]
        for name in files:
            if name not in (".gitattributes", ".gitignore", ".git"):
                continue
            mine, theirs = code / rel / name, Path(top) / name
            if name != ".git" and mine.is_file() and not mine.is_symlink():
                theirs.unlink(missing_ok=True)
                shutil.copyfile(mine, theirs)
            else:
                theirs.unlink(missing_ok=True)


def git(args: list, env: dict, cwd=None, timeout: float = 300, program: str | None = None) -> tuple[int, bytes]:
    try:
        done = subprocess.run([program or (GIT if os.path.exists(GIT) else "git"), *SAFE, *map(str, args)], cwd=cwd, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        return done.returncode, done.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, b""


def copy_code(code: Path, tree: Path) -> None:
    """The copy of the code as the run's own files: contents and the executable bit only. Not
    shutil.copytree, which copies each folder's mode: the copy's folders are setgid (that is how the
    sandbox's group can read them), the run's unit forbids setting setgid (RestrictSUIDSGID), and on
    the first real machine every folder failed with «Operation not permitted»."""
    tree.mkdir(mode=0o700)
    for top, dirs, files in os.walk(code):
        rel = Path(top).relative_to(code)
        for d in dirs:
            src, dst = Path(top) / d, tree / rel / d
            if src.is_symlink():
                os.symlink(os.readlink(src), dst)
            else:
                dst.mkdir(mode=0o700)
        for f in files:
            src, dst = Path(top) / f, tree / rel / f
            if src.is_symlink():
                os.symlink(os.readlink(src), dst)
                continue
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o700 if os.stat(src).st_mode & 0o100 else 0o600)
        dirs[:] = [d for d in dirs if not (Path(top) / d).is_symlink()]


def prepare(code: Path, case: Path, rundir: Path, earlier: bool) -> Path:
    """rundir/tree: the copy the Engineer edits. Links inside the copy stay links (the mirror has none
    that leave it); for a second attempt the earlier diff from the case file is applied first."""
    tree = rundir / "tree"
    copy_code(code, tree)
    if earlier:
        diff = case / "fix" / "earlier.diff"
        home = rundir / "githome"
        home.mkdir(exist_ok=True)
        if not diff.is_file() or git(["apply", "--whitespace=nowarn", str(diff)], git_env(home), cwd=tree)[0] != 0:
            raise RuntimeError("the earlier attempt does not apply")
    return tree


# What the agent program's sandbox covers besides dotfiles (its own list, read from the program on
# 26 Nov): package manager files. Empty, none of them is ever a real change.
COVERED = frozenset({"bunfig.toml", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml"})


def drop_mount_points(code: Path, tree: Path) -> list[str]:
    """Removes the empty files the agent program's own sandbox left in the tree, and says which.
    Under bubblewrap it covers files it protects (.env and its kin, .gitconfig, .bashrc, .mcp.json,
    .npmrc …) with an empty one, and where such a file does not exist bubblewrap makes an empty file
    to mount on, which stays after the run. On the first real fix (26 Nov) an empty .env in the
    patch got it refused as a secret file, and on the next an empty bunfig.toml. Only a new, empty
    file whose name starts with a dot or is in COVERED goes: never one the code has, never one with
    content, and an empty __init__.py stays."""
    gone = []
    for top, dirs, files in os.walk(tree):
        dirs[:] = [d for d in dirs if d != ".git" and not (Path(top) / d).is_symlink()]
        for name in files:
            path = Path(top) / name
            rel = path.relative_to(tree)
            try:
                st = path.lstat()
            except OSError:
                continue
            if (name.startswith(".") or name in COVERED) and stat.S_ISREG(st.st_mode) and st.st_size == 0 and not os.path.lexists(code / rel):
                path.unlink()
                gone.append(rel.as_posix())
    return sorted(gone)


def make_patch(code: Path, tree: Path, rundir: Path) -> tuple[bytes | None, str]:
    """(the patch, "") or (None, why). The base is the read-only copy, every file in it; the change
    is every tracked file changed and every new file the tree's .gitignore does not leave out, less
    the empty files the agent program's sandbox left (drop_mount_points)."""
    drop_mount_points(code, tree)
    own_git_files(code, tree)
    home, store = rundir / "githome", rundir / "check"
    home.mkdir(exist_ok=True)
    env = git_env(home)
    shutil.rmtree(store, ignore_errors=True)
    if git(["init", "-q", str(store)], env)[0] != 0:
        return None, "git could not start"
    at = ["--git-dir", str(store / ".git")]
    if git([*at, "--work-tree", str(code), "add", "-A", "-f", "."], env, cwd=code)[0] != 0:
        return None, "git could not read the base"
    code_, base = git([*at, "--work-tree", str(code), "write-tree"], env, cwd=code)
    base = base.decode().strip()
    if code_ != 0 or not base:
        return None, "git could not read the base"
    if git([*at, "--work-tree", str(tree), "add", "-A", "."], env, cwd=tree)[0] != 0:
        return None, "git could not read the change"
    code_, data = git([*at, "--work-tree", str(tree), "diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv",
                       "--no-color", base], env, cwd=tree)
    if code_ != 0:
        return None, "git could not make the patch"
    if not data.strip():
        return None, "no change"
    if len(data) > PATCH_MAX:
        return None, "the patch is too large"
    return data, ""


def apply(tree: Path, patch: Path, rundir: Path) -> bool:
    """The patch applied to the tree by git, with nothing of anyone's config: True when it applied."""
    home = rundir / "githome"
    home.mkdir(exist_ok=True)
    return git(["apply", "--whitespace=nowarn", str(patch)], git_env(home), cwd=tree)[0] == 0


def bounded(cmd: list, *, cwd, env: dict, timeout: float) -> tuple[int, bool]:
    """(exit code, timed out). Output thrown away; the whole process group killed at the end."""
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return 127, False
    late = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        late = True
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
    return (-9 if late else proc.returncode), late


def bubblewrap(timeout: float = 20) -> bool:
    """Whether bubblewrap makes a sandbox here: a new user, mount, PID and network namespace."""
    if not os.path.exists(BWRAP):
        return False
    code, _ = bounded([BWRAP, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-all", "--die-with-parent",
                       "/bin/true"], cwd="/", env={"PATH": "/usr/bin:/bin"}, timeout=timeout)
    return code == 0


def run_tests(tree: Path, command: str, rundir: Path, minutes: float = TEST_MINUTES, test_env: str = "") -> dict:
    """{"ran": bool, "ok": bool}: the ship's test command in the tree, bounded, with an environment
    that holds nothing but fixed values. tester.py runs it in the sealed test unit (no network but
    its own loopback, no credential anywhere in the unit); the agent's own test runs are its word only.
    test_env: the ship's test environment, checked by the caller: its bin/ first on PATH, and TEST_ENV."""
    if not command:
        return {"ran": False, "ok": False}
    home, tmp = rundir / "testhome", rundir / "testtmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    env = {"HOME": str(home), "PATH": (f"{test_env}/bin:" if test_env else "") + "/usr/local/bin:/usr/bin:/bin",
           "LANG": "C.UTF-8", "CI": "1", "TMPDIR": str(tmp), **({"TEST_ENV": test_env} if test_env else {})}
    code, late = bounded(["/bin/sh", "-c", command], cwd=tree, env=env, timeout=minutes * 60)
    return {"ran": True, "ok": code == 0 and not late}


def undumpable() -> None:
    """This process's memory and environment (which holds the credential) unreadable to the other
    processes of the same user: the agent's shell and the tests run as that user too. Linux only;
    nothing happens elsewhere. It does not reach the agent program itself, a new process."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)     # PR_SET_DUMPABLE, 0
    except (OSError, AttributeError):
        pass
