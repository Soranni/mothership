"""install.sh, run with sh in a made-up home against a local clone source: the clone, the link, an
update, local changes left alone, root refused, the uninstall."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"


def git(*args, cwd=None):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main",
                    "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True)


@unittest.skipUnless(shutil.which("git") and shutil.which("sh"), "git and sh are needed")
class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        # The source: a bare repository with this checkout's mothership script and code in it.
        work = self.tmp / "work"
        work.mkdir()
        shutil.copy(ROOT / "mothership", work / "mothership")
        shutil.copytree(ROOT / "src", work / "src", ignore=shutil.ignore_patterns("__pycache__"))
        git("init", "-q", str(work))
        git("add", "-A", cwd=work)
        git("commit", "-qm", "first", cwd=work)
        self.work = work
        self.bare = self.tmp / "source.git"
        git("clone", "-q", "--bare", str(work), str(self.bare))
        git("remote", "add", "origin", str(self.bare), cwd=work)
        # The python3 found on PATH is the one running the tests (3.11 or newer).
        self.tools = self.tmp / "tools"
        self.tools.mkdir()
        (self.tools / "python3").symlink_to(sys.executable)
        self.dir = self.home / ".local/share/mothership"
        self.link = self.home / ".local/bin/mothership"

    def env(self, **more):
        """This environment (a Python from actions/setup-python needs its LD_LIBRARY_PATH), with the made-up home."""
        env = {k: v for k, v in os.environ.items() if k not in ("XDG_DATA_HOME", "MOTHERSHIP_HOME", "MOTHERSHIP_REF")}
        return env | {"HOME": str(self.home), "LANG": "C"} | more

    def install(self, *args, path_extra="", shell=None):
        env = self.env(PATH=f"{path_extra}{self.tools}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                       MOTHERSHIP_REPO=self.bare.as_uri(), **({"SHELL": shell} if shell else {}))
        # A new session has no terminal, as under `curl | sh` from a cron job: nothing is asked.
        return subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL, start_new_session=True)

    def test_it_clones_links_and_a_second_run_updates(self):
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.dir / ".git").is_dir())
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(self.link.resolve(), (self.dir / "mothership").resolve())
        self.assertIn("mothership init", done.stdout)
        self.assertIn("not on your PATH", done.stdout)
        # Run through the link, it finds its code beside the real file.
        ran = subprocess.run([str(self.link), "version"], capture_output=True, text=True, timeout=60,
                             env=self.env(PATH=f"{self.tools}:/usr/bin:/bin"))
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("mothership", ran.stdout)

        (self.work / "NEW").write_text("x\n")
        git("add", "NEW", cwd=self.work)
        git("commit", "-qm", "second", cwd=self.work)
        git("push", "-q", "origin", "HEAD", cwd=self.work)
        done = self.install(path_extra=f"{self.home}/.local/bin:")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Updating", done.stdout)
        self.assertTrue((self.dir / "NEW").exists())
        self.assertNotIn("not on your PATH", done.stdout)

    def test_the_path_line_names_the_users_own_shell_file(self):
        # a Mac's zsh reads ~/.zshrc, not ~/.profile
        for shell, rc in (("/bin/zsh", ".zshrc"), ("/usr/bin/bash", ".bashrc"), ("/usr/bin/fish", ".profile")):
            done = self.install(shell=shell)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"Add this line to {self.home}/{rc},", done.stdout, shell)

    def test_local_changes_are_never_written_over(self):
        self.assertEqual(self.install().returncode, 0)
        (self.dir / "mothership").write_text("# mine\n")
        done = self.install()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("local changes", done.stderr)
        self.assertEqual((self.dir / "mothership").read_text(), "# mine\n")

    def test_a_folder_that_is_not_a_clone_is_left_alone(self):
        self.dir.mkdir(parents=True)
        (self.dir / "keep").write_text("x")
        done = self.install()
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue((self.dir / "keep").exists())

    def test_root_is_refused(self):
        (self.tools / "id").write_text("#!/bin/sh\necho 0\n")
        (self.tools / "id").chmod(0o755)
        done = self.install()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not as root", done.stderr)
        self.assertFalse(self.dir.exists())

    def test_uninstall_asks_and_keeps_the_config(self):
        self.assertEqual(self.install().returncode, 0)
        done = self.install("--uninstall")                       # no terminal to say yes: nothing goes
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue(self.dir.exists())
        done = self.install("--uninstall", "--yes")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.link.is_symlink())
        self.assertIn(".mothership", done.stdout)

    def test_a_truncated_download_does_nothing(self):
        text = SCRIPT.read_text()
        self.assertEqual(text.rstrip().splitlines()[-1], 'main "$@"')
        cut = self.tmp / "cut.sh"
        cut.write_text(text[:text.index("main() {")])
        done = subprocess.run(["sh", str(cut)], env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "")},
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, "")
        self.assertFalse((self.home / ".local").exists())

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck is not installed")
    def test_shellcheck_is_content(self):
        done = subprocess.run(["shellcheck", "--shell=sh", str(SCRIPT)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout)


if __name__ == "__main__":
    unittest.main()
