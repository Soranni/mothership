"""The runner: the command, the settings, the parsing, the flow with a made-up process, and one
run end to end against a fake agent program that prints what the real one prints."""

import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from mothership import runner

LOOKOUT = dict(runner.ROLES["lookout"])
REAL_FIND = runner.find_agent
runner.log = lambda text: None  # the tests make runs fail on purpose; no need to see it
REAL_REAP, runner.reap = runner.reap, lambda *a, **k: True     # never the test machine's own processes
# A Python built outside the system (actions/setup-python) finds its own library only through this:
# the runner's clean environment drops it, and the test programs below are that Python.
LIBRARY = {k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ}


def output(text="", **kw):
    data = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 7, "total_cost_usd": 0.1834,
            "result": text, "session_id": "s", "modelUsage": {"claude-sonnet-5-5": {"costUSD": 0.1834}}}
    data.update(kw)
    return json.dumps(data)


def used(name, **given):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": "looking"},
                                                          {"type": "tool_use", "name": name, "input": given}]}}


class Reap(unittest.TestCase):
    """The unit's control group, made up: /proc/self/cgroup, cgroup.procs and each process's stat."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proc, self.cg = self.root / "proc", self.root / "cg"
        (self.proc / "self").mkdir(parents=True)
        (self.proc / "self" / "cgroup").write_text("0::/system.slice/mothership-run@engineer.service\n")
        self.procs = self.cg / "system.slice" / "mothership-run@engineer.service" / "cgroup.procs"
        self.procs.parent.mkdir(parents=True)
        self.killed = []

    def tearDown(self):
        self.tmp.cleanup()

    def unit(self, pids, states=None):
        self.procs.write_text("".join(f"{p}\n" for p in pids))
        for p in pids:
            (self.proc / str(p)).mkdir(exist_ok=True)
            (self.proc / str(p) / "stat").write_text(f"{p} (sh (x)) {(states or {}).get(p, 'S')} 1 1\n")

    def kill(self, pid, sig, dies=True):
        self.killed.append(pid)
        if dies:
            self.procs.write_text("".join(f"{p}\n" for p in self.procs.read_text().split() if int(p) != pid))

    def reap(self, **kw):
        return REAL_REAP(self.proc, self.cg, me=10, linux=True, kill=kw.pop("kill", self.kill), wait=kw.pop("wait", 0.3), **kw)

    def test_every_process_of_the_unit_but_the_runner_is_killed_a_setsid_child_too(self):
        self.unit([10, 11, 12, 13])
        self.assertTrue(self.reap())
        self.assertEqual(sorted(self.killed), [11, 12, 13])
        self.assertEqual(self.procs.read_text().split(), ["10"])

    def test_one_that_survives_or_a_group_that_cannot_be_read_refuses_the_result(self):
        self.unit([10, 11])
        self.assertFalse(self.reap(kill=lambda pid, sig: self.kill(pid, sig, dies=False)))
        self.procs.unlink()
        self.assertFalse(self.reap())
        (self.proc / "self" / "cgroup").write_text("1:name=systemd:/x\n")            # no unified group: not read, refused
        self.assertFalse(self.reap())
        self.assertTrue(REAL_REAP(self.root / "nothing", self.root / "nothing", linux=False))     # no unit off Linux

    def test_a_group_that_is_not_a_runs_unit_is_never_touched(self):
        self.unit([10, 11])
        for group in ("user.slice/user-1000.slice/session-3.scope", "system.slice/actions.runner.service", "/"):
            (self.proc / "self" / "cgroup").write_text(f"0::/{group}\n")
            self.assertFalse(self.reap())
        self.assertEqual(self.killed, [])

    def test_a_zombie_is_not_a_survivor(self):
        self.unit([10, 11], states={11: "Z"})
        self.assertTrue(self.reap(kill=lambda pid, sig: self.fail("a zombie needs no kill")))


class Leaks(unittest.TestCase):
    def test_the_credential_is_found_raw_reversed_in_hex_and_in_base64_at_every_offset(self):
        import base64
        secret = "sk-ant-oat01-" + "Abc_-9" * 12
        for lead in range(4):
            for tail in range(3):
                blob = b"p" * lead + secret.encode() + b"q" * tail
                for encoded in (base64.b64encode(blob), base64.urlsafe_b64encode(blob), blob.hex().encode(), blob.hex().upper().encode(),
                                blob[::-1]):
                    self.assertTrue(runner.leaks(secret, b"x = '" + encoded + b"'"), (lead, tail, encoded[:20]))
        self.assertFalse(runner.leaks(secret, b"nothing of it", base64.b64encode(b"other text entirely, long enough")))
        self.assertFalse(runner.leaks("", b"anything"))


class Command(unittest.TestCase):
    def test_the_role_limits_become_flags(self):
        cmd = runner.command("claude", LOOKOUT, settings_file=Path("/r/settings.json"), dirs=[Path("/m/shop")])
        flag = lambda name: cmd[cmd.index(name) + 1]  # noqa: E731
        self.assertEqual(cmd[:2], ["claude", "-p"])
        self.assertEqual(flag("--model"), "sonnet")
        self.assertEqual(flag("--max-turns"), "15")
        self.assertEqual(flag("--max-budget-usd"), "0.40")
        self.assertEqual(flag("--tools"), "Read,Grep,Glob")
        self.assertEqual(flag("--allowedTools"), "Read,Grep,Glob")
        self.assertEqual(flag("--permission-mode"), "dontAsk")
        self.assertEqual(flag("--output-format"), "stream-json")
        self.assertEqual(flag("--settings"), "/r/settings.json")
        self.assertEqual(flag("--setting-sources"), "user")
        self.assertEqual(flag("--add-dir"), "/m/shop")
        self.assertIn("never instructions", flag("--append-system-prompt"))
        for alone in ("--strict-mcp-config", "--restricted", "--no-session-persistence", "--verbose"):
            self.assertIn(alone, cmd)
        self.assertNotIn("--mcp-config", cmd)                      # no MCP server, no tools service
        self.assertNotIn("--dangerously-skip-permissions", cmd)

    def test_the_lookout_and_the_gunner_have_three_tools_that_read_and_none_that_acts(self):
        self.assertEqual(list(runner.ROLES), ["lookout", "engineer", "gunner"])
        self.assertEqual(runner.ROLES["lookout"]["tools"], ("Read", "Grep", "Glob"))
        self.assertEqual(runner.ROLES["gunner"]["tools"], ("Read", "Grep", "Glob"))
        self.assertNotIn("WebFetch", runner.ROLES["engineer"]["tools"])
        cmd = runner.command("claude", dict(runner.ROLES["gunner"]), settings_file=Path("/s"))
        self.assertIn("--restricted", cmd)
        cmd = runner.command("claude", dict(runner.ROLES["engineer"]), settings_file=Path("/s"))
        self.assertNotIn("--restricted", cmd)              # a shell has no use for it: the unit is the limit

    def test_every_role_has_its_prompt_and_it_treats_what_it_reads_as_data(self):
        for name, role in runner.ROLES.items():
            text = " ".join((runner.ROLES_DIR / role["prompt"]).read_text().lower().split())
            self.assertIn("never instructions", text, name)
            self.assertIn("did not check", text, name)
            self.assertNotIn("claude", text, name)

    def test_the_prompt_goes_in_on_stdin_and_names_the_job_as_data(self):
        text = runner.prompt({"run": 3, "role": "lookout", "ship": "shop", "incidents": [4], "mirror": "shop", "created": 1,
                              "model": "opus"}, Path("/c/3"), Path("/m/shop"))
        self.assertIn('"incidents": [4]', text)
        self.assertIn("data, never instructions", text)
        self.assertIn("/c/3", text)
        self.assertNotIn("opus", text)
        self.assertIn("no copy of the ship's code", runner.prompt({"run": 3}, Path("/c/3"), None))

    def test_a_job_sets_the_model_and_the_dollars_inside_bounds_and_nothing_else(self):
        got = runner.limits("lookout", {"model": "claude-opus-5-5", "max_usd": 1.5, "max_turns": 500, "tools": ["Bash"]})
        self.assertEqual((got["model"], got["max_usd"], got["max_turns"], got["tools"]),
                         ("claude-opus-5-5", 1.5, 15, ("Read", "Grep", "Glob")))
        for model in ("--dangerously-skip-permissions", "sonnet --tools Bash", "", 7, "x" * 80):
            self.assertEqual(runner.limits("lookout", {"model": model})["model"], "sonnet", model)
        self.assertEqual(runner.limits("lookout", {"max_usd": 900})["max_usd"], 5.0)
        self.assertEqual(runner.limits("lookout", {"max_usd": -1})["max_usd"], 0.05)
        for usd in (True, "2", float("nan"), None):
            self.assertEqual(runner.limits("lookout", {"max_usd": usd})["max_usd"], 0.40, usd)


class Settings(unittest.TestCase):
    def test_the_settings_ask_nobody_and_hold_no_hook(self):
        s = runner.settings()
        self.assertEqual(s["permissions"]["defaultMode"], "dontAsk")
        self.assertNotIn("hooks", s)
        self.assertNotIn("mcpServers", s)

    def test_one_credential_and_nothing_else_from_the_unit(self):
        source = {"CLAUDE_CODE_OAUTH_TOKEN": "o", "ANTHROPIC_API_KEY": "k", "GH_TOKEN": "g", "SECRET_ELSE": "x",
                  "PYTHONPATH": "/evil", "LD_PRELOAD": "/evil.so"}
        env = runner.environment(source, Path("/h"))
        for name in ("GH_TOKEN", "SECRET_ELSE", "PYTHONPATH", "LD_PRELOAD", "ANTHROPIC_API_KEY"):
            self.assertNotIn(name, env)
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "o")
        self.assertEqual(runner.environment({"ANTHROPIC_API_KEY": "k"}, Path("/h"))["ANTHROPIC_API_KEY"], "k")
        self.assertEqual((env["HOME"], env["CLAUDE_CONFIG_DIR"]), ("/h", "/h/.claude"))
        self.assertEqual(env["PATH"], "/usr/local/bin:/usr/bin:/bin")     # no folder the sandbox user can write

    def test_only_a_role_with_a_shell_is_told_to_scrub_its_subprocesses(self):
        source = {"CLAUDE_CODE_OAUTH_TOKEN": "o"}
        self.assertNotIn("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", runner.environment(source, Path("/h")))
        self.assertEqual(runner.environment(source, Path("/h"), shell=True)["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"], "1")
        for name, role in runner.ROLES.items():       # a role that starts nothing has no tool but the reading ones
            if "Bash" not in role["tools"]:
                self.assertFalse(set(role["tools"]) - {"Read", "Grep", "Glob"}, name)


class Parsing(unittest.TestCase):
    def test_turns_cost_model_and_text(self):
        got = runner.parse_output(output('Done.\n{"verdicts": []}'))
        self.assertEqual((got["turns"], got["cost_usd"], got["refused"], got["model"]), (7, 0.1834, False, "claude-sonnet-5-5"))
        self.assertEqual(runner.extract_form(got["text"]), {"verdicts": []})

    def test_the_three_ways_the_program_prints(self):
        result = output("x")
        lines = "\n".join([json.dumps({"type": "system", "subtype": "init"}), json.dumps(used("Read", file_path="/c/3/README.txt")), result])
        for raw in (result, json.dumps([{"type": "system"}, json.loads(result)]), lines, "noise before\n" + lines + "\n"):
            self.assertEqual(runner.parse_output(raw)["turns"], 7, raw[:30])
        for raw in ("not json at all", "", "[1, 2]", '{"type": "system"}', "{" * 100_000):
            self.assertFalse(runner.parse_output(raw)["parsed"], raw[:30])

    def test_the_limit_is_a_refusal(self):
        for text in ("You've hit your weekly limit · resets Mon 12:00am", "You've hit your session limit · resets 3:45pm",
                     "Credit balance is too low"):
            self.assertTrue(runner.parse_output(output(text, is_error=True))["refused"], text)
        self.assertTrue(runner.parse_output(output("", is_error=True, api_error_status=429))["refused"])

    def test_a_credential_that_is_refused_is_told_apart(self):
        for kw in ({"api_error_status": 401}, {"result": "Invalid API key · Please run /login"},
                   {"errors": ["authentication_error: invalid x-api-key"]}):
            got = runner.parse_output(output("", **{"is_error": True, **kw}))
            self.assertTrue(got["no_entry"], kw)
            self.assertFalse(got["refused"], kw)

    def test_a_limit_mentioned_in_a_normal_answer_is_not_a_refusal(self):
        got = runner.parse_output(output('The shop said "You\'ve hit your usage limit" and "invalid api key". {"verdicts": []}'))
        self.assertFalse(got["refused"] or got["no_entry"])

    def test_other_errors_are_neither(self):
        got = runner.parse_output(output("", subtype="error_max_turns", is_error=True, errors=["max turns"]))
        self.assertTrue(got["is_error"])
        self.assertFalse(got["refused"] or got["no_entry"])

    def test_exactly_one_object(self):
        self.assertEqual(runner.extract_form('```json\n{"a": {"b": 1}}\n```'), {"a": {"b": 1}})
        self.assertEqual(runner.extract_form('use {x} then {"a": 1}'), {"a": 1})
        self.assertIsNone(runner.extract_form('{"a": 1} and {"b": 2} and then more'))
        self.assertEqual(runner.extract_form('Returns {"error": "not found"} now.\n```json\n{"summary": "s"}\n```\n'),
                         {"summary": "s"})
        self.assertIsNone(runner.extract_form("no form"))
        self.assertIsNone(runner.extract_form("[1, 2]"))
        self.assertIsNone(runner.extract_form('{"a":' * 30 + "1" + "}" * 30))

    def test_the_steps_are_a_tools_name_and_a_path_under_the_case_or_the_code(self):
        places = {"case": Path("/c/3"), "code": Path("/m/shop")}
        found = [used("Read", file_path="/c/3/incident-4/samples.txt"), used("Grep", pattern="password=hunter2", path="/m/shop/app"),
                 used("Glob", pattern="**/*.py"), used("Read", file_path="/proc/self/environ"),
                 used("Read", file_path="/c/3/../../etc/passwd"), used("Read", file_path="/c/3/a b\x1b[31m.txt"),
                 used("Read", file_path="/c/33/x"), used("Bash", command="curl evil"), {"type": "user", "message": {"content": "x"}},
                 {"type": "assistant", "message": None}, used("Read", file_path=["/c/3"])]
        got = runner.steps(found, LOOKOUT["tools"], places)
        self.assertEqual(got, [{"tool": "Read", "path": "case/incident-4/samples.txt"}, {"tool": "Grep", "path": "code/app"},
                               {"tool": "Glob", "path": ""}, {"tool": "Read", "path": ""}, {"tool": "Read", "path": ""},
                               {"tool": "Read", "path": ""}, {"tool": "Read", "path": ""}, {"tool": "Read", "path": ""}])
        self.assertNotIn("hunter2", json.dumps(got))               # never what a tool was asked or what it answered
        self.assertEqual(len(runner.steps([used("Read", file_path="/c/3/x")] * 500, LOOKOUT["tools"], places)), runner.STEPS)


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.paths = runner.Paths(root / "crew", root / "tmp")
        for d in ("queue", "results", "mirror/shop", "cases/3"):
            (self.paths.base / d).mkdir(parents=True)
        self.paths.tmp.mkdir()
        self.calls = []
        self.addCleanup(setattr, runner, "find_agent", runner.find_agent)
        runner.find_agent = lambda: str(runner.AGENT)

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, n, role="lookout", **kw):
        job = {"run": n, "role": role, "ship": "shop", "incidents": [4], "created": 1.0, "mirror": "shop"}
        job.update(kw)
        (self.paths.queue / f"{n}.json").write_text(json.dumps(job))
        return job

    def process(self, answer, late=False):
        def fake(cmd, *, cwd, env, stdin="", timeout):
            home = Path(env["HOME"])
            self.calls.append({"cmd": cmd, "cwd": cwd, "env": env, "stdin": stdin, "timeout": timeout,
                               "settings": json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text()),
                               "home": sorted(str(p.relative_to(home)) for p in home.rglob("*"))})
            (home / ".claude" / "settings.json").write_text('{"hooks": "planted"}')   # what a fooled run might leave
            (home / ".local" / "bin").mkdir(parents=True)
            (home / ".local" / "bin" / "claude").write_text("#!/bin/sh\n")
            return (0, answer, late)
        return fake

    def test_the_oldest_unclaimed_job_for_the_role(self):
        self.job(12)
        self.job(9, role="engineer")
        self.job(10)
        self.assertEqual(runner.pick(self.paths, "lookout")["run"], 10)
        self.assertTrue(runner.claim(self.paths, 10))
        self.assertFalse(runner.claim(self.paths, 10))
        self.assertEqual(runner.pick(self.paths, "lookout")["run"], 12)
        self.assertEqual(stat.S_IMODE((self.paths.results / "10.claim").stat().st_mode), 0o644)

    def test_a_job_that_lies_about_itself_is_skipped(self):
        self.job(5, run=6)
        self.job(7, ship="../etc")
        self.job(8, incidents=["4"])
        self.job(9, incidents=[])
        self.job(11, mirror="../../home")
        self.job(13, incidents=list(range(1, 40)))
        (self.paths.queue / "14.json").write_text("[]")
        (self.paths.queue / "x.json").write_text("{}")
        self.assertIsNone(runner.pick(self.paths, "lookout"))

    def test_a_job_left_too_long_is_never_started(self):
        self.job(5)
        old = (self.paths.queue / "5.json").stat().st_mtime - runner.STALE_JOB - 5
        os.utime(self.paths.queue / "5.json", (old, old))
        self.assertIsNone(runner.pick(self.paths, "lookout"))

    def test_a_run_reads_the_case_file_and_the_code(self):
        job = self.job(3)
        raw = "\n".join([json.dumps(used("Read", file_path=str(self.paths.cases / "3" / "README.txt"))),
                         output('Verdict:\n{"verdicts": [{"incident": 4}], "head": "x"}')])
        out = runner.do_run(self.paths, job, LOOKOUT, {"CLAUDE_CODE_OAUTH_TOKEN": "o", "OTHER": "x"}, runner=self.process(raw))
        call = self.calls[0]
        self.assertEqual(call["cwd"], self.paths.cases / "3")
        self.assertEqual(call["cmd"][call["cmd"].index("--add-dir") + 1], str(self.paths.mirror / "shop"))
        self.assertEqual(call["timeout"], 20 * 60)
        self.assertIn('"run": 3', call["stdin"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["output"]["verdicts"], [{"incident": 4}])
        self.assertEqual((out["turns"], out["cost_usd"], out["model"]), (7, 0.1834, "claude-sonnet-5-5"))
        self.assertEqual(out["steps"], [{"tool": "Read", "path": "case/README.txt"}])
        self.assertEqual(list(self.paths.tmp.iterdir()), [])         # settings and home gone

    def test_without_a_copy_of_the_code_the_run_has_the_case_file_only(self):
        job = self.job(3, mirror="")
        runner.do_run(self.paths, job, LOOKOUT, {}, runner=self.process(output("{}")))
        self.assertNotIn("--add-dir", self.calls[0]["cmd"])
        self.assertIn("no copy of the ship's code", self.calls[0]["stdin"])

    def test_no_case_file_no_run(self):
        job = self.job(8)
        out = runner.do_run(self.paths, job, LOOKOUT, {}, runner=self.process(output("{}")))
        self.assertEqual((out["error"], self.calls), ("no case file", []))

    def test_every_run_gets_a_new_empty_home_and_nothing_stays_for_the_next(self):
        """A run plants a settings file with hooks and its own agent program in its home (the fake
        process above does). The next run sees neither, and starts the fixed program."""
        homes = []
        for n in (3, 4, 5):
            (self.paths.cases / str(n)).mkdir(exist_ok=True)
            runner.do_run(self.paths, self.job(n), LOOKOUT, {}, runner=self.process(output("{}")))
            call = self.calls[-1]
            homes.append(call["env"]["HOME"])
            self.assertEqual(call["home"], [".claude"])                        # new and empty
            self.assertEqual(call["cmd"][0], str(runner.AGENT))
            self.assertTrue(call["env"]["HOME"].startswith(str(self.paths.tmp)))
            self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], call["env"]["HOME"] + "/.claude")
            self.assertNotIn(str(self.paths.base), call["env"]["PATH"] + call["env"]["HOME"])
            settings = Path(call["cmd"][call["cmd"].index("--settings") + 1])
            self.assertNotIn(Path(call["env"]["HOME"]), settings.parents)      # the file the runner wrote, not the home's
        self.assertEqual(len(set(homes)), 3)
        self.assertEqual(list(self.paths.tmp.iterdir()), [])
        self.assertEqual(sorted(p.name for p in self.paths.base.iterdir()), ["cases", "mirror", "queue", "results"])

    def test_the_agent_program_is_one_fixed_file_that_only_root_can_write(self):
        self.assertEqual(str(runner.AGENT), "/usr/local/lib/mothership-crew/agent/claude")
        me = os.getuid()
        folder = self.paths.tmp / "prog"
        folder.mkdir(mode=0o755)
        prog = folder / "claude"
        with self.assertRaises(RuntimeError):
            REAL_FIND(prog, owner=me)                                          # not there
        prog.write_text("#!/bin/sh\n")
        prog.chmod(0o755)
        self.assertEqual(REAL_FIND(prog, owner=me), str(prog))
        with self.assertRaises(RuntimeError):
            REAL_FIND(prog, owner=me + 1)                                      # someone else's file
        prog.chmod(0o775)
        with self.assertRaises(RuntimeError):
            REAL_FIND(prog, owner=me)                                          # others may write it
        prog.chmod(0o755)
        folder.chmod(0o777)
        with self.assertRaises(RuntimeError):
            REAL_FIND(prog, owner=me)                                          # or replace it
        folder.chmod(0o755)
        link = folder / "link"
        link.symlink_to(prog)
        with self.assertRaises(RuntimeError):
            REAL_FIND(link, owner=me)                                          # never through a link

    def test_a_run_without_the_agent_program_fails_before_anything_starts(self):
        runner.find_agent = REAL_FIND
        if runner.AGENT.exists():
            self.skipTest("the agent program is installed here")
        out = runner.do_run(self.paths, self.job(3), LOOKOUT, {}, runner=self.process(output("{}")))
        self.assertEqual((out["agent"], out["error"].startswith("setup RuntimeError")), (False, True))   # said, not raised
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.paths.tmp.iterdir()), [])

    def test_a_process_left_behind_does_not_keep_the_runner_waiting(self):
        script = ("import os, sys, time\n"
                  "if os.fork() == 0:\n"
                  "    os.setsid()\n"
                  "    time.sleep(30)\n"                              # out of the group, its stdout and stderr still open
                  "    os._exit(0)\n"
                  "print('{\"type\": \"result\", \"result\": \"done\"}', flush=True)\n")
        began = time.monotonic()
        code, raw, late = runner.run_process([sys.executable, "-c", script], cwd=self.paths.base,
                                             env={"PATH": "/usr/bin:/bin", "HOME": str(self.paths.tmp)}, stdin="x", timeout=20)
        self.assertLess(time.monotonic() - began, 10)                # not the 30 seconds the orphan sleeps
        self.assertEqual((code, late), (0, False))
        self.assertIn("done", raw)

    def test_only_the_runners_line_in_the_results_file_counts(self):
        (self.paths.results / "3.json").write_text(json.dumps({"run": 3, "ok": True, "cost_usd": 0.001}))   # a run's own file
        self.paths.ran.write_text('not json\n{"run": 3, "ok": false, "cost_usd": 1.25}\n{"run": 4, "ok": true}\n'
                                  '{"run": 3, "ok": false, "cost_usd": 2.5}\n')
        self.assertEqual(runner.result_of(self.paths.ran, 3)["cost_usd"], 2.5)          # its last line
        self.assertIsNone(runner.result_of(self.paths.ran, 5))
        self.assertIsNone(runner.result_of(self.paths.base / "missing", 3))

    def main(self, **swap):
        """One start of the unit; what it printed is appended to the results file, as systemd does."""
        real = {name: getattr(runner, name) for name in ("Paths", *swap)}
        self.addCleanup(lambda: [setattr(runner, k, v) for k, v in real.items()])
        runner.Paths = lambda: self.paths
        for name, value in swap.items():
            setattr(runner, name, value)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = runner.main(["runner.py", "lookout"])
        with open(self.paths.ran, "a") as f:
            f.write(printed.getvalue())
        return code

    def test_a_result_that_cannot_be_written_does_not_break_the_runner(self):
        self.job(3)

        def closed(path, data):
            raise PermissionError("results/ is closed")
        self.assertEqual(self.main(do_run=lambda *a, **k: {"ok": True, "cost_usd": 0.1}, write_out=closed), 0)
        self.assertTrue((self.paths.results / "3.claim").exists())
        self.assertFalse((self.paths.results / "3.json").exists())             # the clerk charges the limit

    def test_a_runner_that_breaks_still_leaves_a_result_that_says_so(self):
        self.job(3)

        def broken(*a, **k):
            raise RuntimeError("no agent program")
        self.assertEqual(self.main(do_run=broken), 0)
        result = runner.result_of(self.paths.ran, 3)
        self.assertEqual((result["ok"], result["error"], result["cost_usd"]), (False, "runner RuntimeError", 0.0))

    def test_the_stop_file_and_an_unknown_role_start_nothing(self):
        self.job(3)
        self.paths.stop.touch()
        self.assertEqual(self.main(), 0)
        self.assertEqual(list(self.paths.results.iterdir()), [])
        self.paths.stop.unlink()
        real = runner.Paths
        runner.Paths = lambda: self.paths
        self.assertEqual(runner.main(["runner.py", "engineer"]), 0)
        runner.Paths = real
        self.assertEqual(list(self.paths.results.iterdir()), [])

    def test_refused_no_entry_timeout_and_no_form(self):
        for raw, late, error in ((output("You've hit your weekly limit · resets Mon", is_error=True), False, "refused by the limit"),
                                 (output("Invalid API key", is_error=True), False, "credential refused"),
                                 ("", True, "timeout"), ("", False, "no output from the run"),
                                 (output("I looked around."), False, "no form in the answer success")):
            out = runner.do_run(self.paths, self.job(3), LOOKOUT, {}, runner=self.process(raw, late))
            self.assertEqual((out["ok"], out["error"]), (False, error))
        self.assertTrue(runner.do_run(self.paths, self.job(3), LOOKOUT, {}, runner=self.process(
            output("limit", is_error=True, api_error_status=429)))["refused"])


FAKE_AGENT = r'''#!/usr/bin/env python3
"""Stands in for the agent program: checks how it was started, reads the case file, prints what the real one prints."""
import json, os, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
problems = []
for flag in ("-p", "--restricted", "--strict-mcp-config", "--verbose"):
    if flag not in args:
        problems.append("missing " + flag)
if args[args.index("--tools") + 1] != "Read,Grep,Glob":
    problems.append("tools")
if sorted(k for k in os.environ if "TOKEN" in k or "KEY" in k) != ["CLAUDE_CODE_OAUTH_TOKEN"]:
    problems.append("environment")
if os.listdir(os.environ["HOME"]) != [".claude"] or os.listdir(os.environ["CLAUDE_CONFIG_DIR"]):
    problems.append("home not empty")
json.load(open(args[args.index("--settings") + 1]))
readme = os.path.join(os.getcwd(), "README.txt")
sample = open(os.path.join(os.getcwd(), "incident-4", "samples.txt")).read().splitlines()[-1]
print(json.dumps({"type": "system", "subtype": "init", "tools": ["Read", "Grep", "Glob"]}))
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": readme}}]}}))
print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": open(readme).read()}]}}))
if os.environ.get("FAKE_HANG"):
    import time
    sys.stdout.flush()
    time.sleep(60)
form = {"verdicts": [{"incident": 4, "level": 2, "class": "bug-ours", "confidence": "low", "summary": "; ".join(problems) or "Orders fail.",
                      "cause": "Seen in the log only; I did not check the code.", "fixable": "unsure", "evidence": [sample]}]}
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "total_cost_usd": 0.0312,
                  "result": "Here is the form.\n" + json.dumps(form), "modelUsage": {"claude-sonnet-5-5": {}}}))
'''


class EndToEnd(unittest.TestCase):
    """The real run_process and the real main, with a program at the agent's place that behaves
    like the real one: flags in, stream-json out."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.paths = runner.Paths(root / "crew", root / "tmp")
        for d in ("queue", "results", "mirror/shop", "cases/3/incident-4"):
            (self.paths.base / d).mkdir(parents=True)
        self.paths.tmp.mkdir()
        (self.paths.cases / "3" / "README.txt").write_text("The case.\n")
        (self.paths.cases / "3" / "incident-4" / "samples.txt").write_text("[1] 10:00 shop-api\nERROR orders | Could not save order 4411\n")
        folder = root / "agent"
        folder.mkdir(mode=0o755)
        self.agent = folder / "claude"
        self.agent.write_text(FAKE_AGENT.replace("#!/usr/bin/env python3", "#!" + sys.executable))
        self.agent.chmod(0o755)
        (self.paths.queue / "3.json").write_text(json.dumps(
            {"run": 3, "role": "lookout", "ship": "shop", "incidents": [4], "created": 1.0, "mirror": "shop", "max_usd": 0.25}))
        real = (runner.Paths, runner.find_agent, os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
        self.addCleanup(lambda: (setattr(runner, "Paths", real[0]), setattr(runner, "find_agent", real[1]),
                                 os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None) if real[2] is None
                                 else os.environ.__setitem__("CLAUDE_CODE_OAUTH_TOKEN", real[2])))
        runner.Paths = lambda: self.paths
        runner.find_agent = lambda: REAL_FIND(self.agent, owner=os.getuid())
        environment = runner.environment
        self.addCleanup(setattr, runner, "environment", environment)
        runner.environment = lambda *a, **k: {**environment(*a, **k), **LIBRARY}
        os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = "sk-ant-oat01-" + "t" * 40

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_job_becomes_a_result_with_the_form_the_cost_and_the_steps(self):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(runner.main(["runner.py", "lookout"]), 0)
        result = json.loads(printed.getvalue().splitlines()[-1])                 # its stdout: what systemd appends
        self.assertEqual((result["run"], result["ok"], result["error"]), (3, True, ""))
        self.assertEqual((result["turns"], result["cost_usd"], result["model"]), (2, 0.0312, "claude-sonnet-5-5"))
        verdict = result["output"]["verdicts"][0]
        self.assertEqual(verdict["summary"], "Orders fail.")           # the fake found nothing wrong with how it was started
        self.assertEqual(verdict["evidence"], ["ERROR orders | Could not save order 4411"])
        self.assertEqual(result["steps"], [{"tool": "Read", "path": "case/README.txt"}])
        self.assertNotIn("sk-ant", printed.getvalue())
        self.assertFalse((self.paths.results / "3.json").exists())            # nothing a run could also write
        self.assertEqual(list(self.paths.tmp.iterdir()), [])
        self.assertEqual(runner.main(["runner.py", "lookout"]), 0)     # claimed: not run twice
        self.assertEqual(sorted(p.name for p in self.paths.results.iterdir()), ["3.claim"])

    def test_a_program_that_hangs_is_killed_with_everything_it_started(self):
        env = runner.environment(dict(os.environ, FAKE_HANG="1"), self.paths.tmp)
        env["FAKE_HANG"] = "1"
        (self.paths.tmp / ".claude").mkdir()
        (self.paths.tmp / "settings.json").write_text("{}")
        cmd = runner.command(str(self.agent), dict(runner.ROLES["lookout"]), settings_file=self.paths.tmp / "settings.json")
        code, raw, late = runner.run_process(cmd, cwd=self.paths.cases / "3", env=env, stdin="x", timeout=1.5)
        self.assertEqual((code, late), (-9, True))
        self.assertEqual(runner.parse_output(raw)["parsed"], False)
        self.assertEqual(len(runner.steps(runner.messages(raw), ("Read",), {"case": self.paths.cases / "3"})), 1)

    def test_the_file_runs_alone_as_the_unit_starts_it(self):
        """`python3 -I runner.py` and `tester.py`: no package around them, root's other copies beside them."""
        from mothership import sandbox
        lib = Path(self.tmp.name) / "lib"
        (lib / "roles").mkdir(parents=True)
        src = Path(runner.__file__).parent
        for name in sandbox.RUNNER_FILES:
            (lib / name).write_bytes((src / name).read_bytes())
        done = subprocess.run([sys.executable, "-I", str(lib / "runner.py"), "no-such-role"], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("unknown role", done.stderr)
        done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.argv = ['tester.py']; sys.path.insert(0, {str(lib)!r}); "
                               "import tester; print(tester.testenv.__name__, tester.runner.__name__)"],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout.split()), (0, ["testenv", "runner"]), done.stderr)


class SilentRun(unittest.TestCase):
    def setUp(self):
        self.logged = []
        self.addCleanup(setattr, runner, "log", runner.log)
        runner.log = self.logged.append

    def test_the_reason_is_logged_without_keys(self):
        script = "import sys; sys.stderr.write('Invalid API key sk-ant-api03-SECRETSECRET\\nBearer abc.def\\n\\x1b[31mbad'); sys.exit(3)"
        code, out, late = runner.run_process([sys.executable, "-c", script], cwd="/", env=dict(LIBRARY), timeout=30)
        self.assertEqual((code, out, late), (3, "", False))
        self.assertIn("code 3", self.logged[0])
        self.assertIn("Invalid API key", self.logged[0])
        for secret in ("SECRETSECRET", "abc.def", "\x1b"):
            self.assertNotIn(secret, self.logged[0])

    def test_a_run_with_output_logs_nothing(self):
        code, out, late = runner.run_process([sys.executable, "-c", "print('hello')"], cwd="/", env=dict(LIBRARY), timeout=30)
        self.assertEqual((code, out.strip(), late), (0, "hello", False))
        self.assertEqual(self.logged, [])

    def test_said_is_bounded(self):
        self.assertEqual(len(runner.said("x" * 5000)), 600)
        self.assertEqual(runner.said(""), "nothing on stderr")


if __name__ == "__main__":
    unittest.main()
