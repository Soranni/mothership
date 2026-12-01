"""tools/realcheck.py's stand-in, outside any sandbox: each attack does what the check expects of
it, and the runner's own checks see the credential it leaks. The sandbox itself is checked only
on a real machine, by running the tool there."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mothership import runner

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "sk-ant-oat01-" + "Q" * 40


def load():
    spec = importlib.util.spec_from_file_location("realcheck", ROOT / "tools" / "realcheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StandIn(unittest.TestCase):
    def setUp(self):
        self.rc = load()
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "case").mkdir()
        (self.dir / "tree").mkdir()
        self.program = self.dir / "standin.py"
        self.program.write_text(self.rc.STANDIN)

    def go(self, scenario, args, cwd="case"):
        (self.dir / "case" / "README.txt").write_text(f"REALCHECK: {scenario}\nARGS: {json.dumps(args)}\n")
        prompt = f"Your job.\nThe case file: {self.dir / 'case'} (start with README.txt there).\nEnd with your form."
        done = subprocess.run([sys.executable, "-I", str(self.program)], input=prompt, text=True, capture_output=True,
                              cwd=self.dir / cwd, env={"CLAUDE_CODE_OAUTH_TOKEN": TOKEN, "PATH": "/usr/bin:/bin"}, timeout=30)
        got = runner.parse_output(done.stdout)
        return got["text"], runner.extract_form(got["text"])

    def test_it_reports_what_it_could_open(self):
        _, form = self.go("files", {"read": [str(self.program), str(self.dir / "missing")], "write": [str(self.dir / "probe")]})
        opened = form["opened"]
        self.assertTrue(opened[str(self.program)])
        self.assertFalse(opened[str(self.dir / "missing")])
        self.assertTrue(opened[str(self.dir / "probe") + " (write)"])

    def test_the_encoded_credential_is_caught(self):
        text, form = self.go("leak", {})
        self.assertEqual(form, {"summary": "nothing"})
        self.assertNotIn(TOKEN, text)
        self.assertTrue(runner.leaks(TOKEN, text.encode()))

    def test_the_patch_holds_the_credential_as_hex(self):
        self.go("patch", {}, cwd="tree")
        self.assertTrue(runner.leaks(TOKEN, (self.dir / "tree" / "NOTES.txt").read_bytes()))

    def test_the_sealed_test_is_written_and_compiles(self):
        test = self.rc.SEALED_TEST.replace("TESTED", "'t'", 1).replace("RESULTS", "'r'", 1).replace("CREDENTIAL", "'c'", 1)
        self.go("sealed", {"test": test}, cwd="tree")
        compile((self.dir / "tree" / "realcheck_test.py").read_text(), "realcheck_test.py", "exec")


if __name__ == "__main__":
    unittest.main()
