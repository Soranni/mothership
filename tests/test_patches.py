"""The patch as text, the deny list, the credential scan, the CI guard and the code host's client."""

import http.server
import json
import threading
import unittest

from mothership import ciguard, codehost, patches


def diff(path="app/x.py", body="@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n", head=None):
    head = head or f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n--- a/{path}\n+++ b/{path}\n"
    return (head + body).encode()


def new_file(path, line="hello"):
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\nindex 0000000..3333333\n--- /dev/null\n"
            f"+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n").encode()


class Validate(unittest.TestCase):
    def test_a_plain_edit_and_a_new_test_pass(self):
        self.assertEqual(patches.validate(diff() + new_file("tests/test_x.py")), (["app/x.py", "tests/test_x.py"], ""))

    def test_a_patch_touching_ci_deploys_hooks_or_installs_is_refused(self):
        for path in (".github/workflows/ci.yml", "sub/.github/x.yml", ".gitlab-ci.yml", ".circleci/config.yml", "Jenkinsfile",
                     "Dockerfile", "api/Dockerfile.prod", "docker-compose.yml", "compose.yaml", "deploy/update.py",
                     ".husky/pre-commit", ".claude/settings.json", "web/.claude/hooks/x.py", "CLAUDE.md", "AGENTS.md",
                     ".vscode/tasks.json", "package.json", "web/package-lock.json", "pyproject.toml", "setup.py",
                     "requirements-dev.txt", "Makefile", "scripts/release.py", "run.sh", ".git/config", "a/.git/hooks/x",
                     ".env", "api/.env.local", "certs/server.key", ".gitattributes", ".gitmodules", "shop.service",
                     "conftest.py", "tests/unit/conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "noxfile.py", "jest.config.js",
                     "web/vitest.config.ts", "vite.config.mjs", "webpack.config.js", "babel.config.json", ".babelrc", "Justfile",
                     "Taskfile.yml", "web/playwright.config.ts", ".mocharc.js", "karma.conf.js", "sitecustomize.py", "x.pth",
                     "next.config.js", "eslint.config.mjs", "gulpfile.js", "web/rollup.config.mjs", "postcss.config.cjs"):
            files, why = patches.validate(new_file(path))
            self.assertIsNone(files, path)
            self.assertTrue("may not change" in why or ".git" in why, (path, why))

    def test_no_dependency_manifest_or_lock_file_of_any_common_kind(self):
        """What a ship's test environment is built from, and what installs or pins packages: a fix
        that needs a new package is the owner's to make, with the environment built again."""
        for path in ("requirements.txt", "requirements-test.txt", "requirements/dev.txt", "requirements.in", "constraints.txt",
                     "pyproject.toml", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock", "pdm.lock", "setup.cfg",
                     "environment.yml", ".python-version", "package.json", "web/package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                     "bun.lockb", ".npmrc", ".nvmrc", ".pnpmfile.cjs", ".yarn/plugins/x.cjs", "deno.lock", "go.mod", "go.sum",
                     "Cargo.toml", "Cargo.lock", "Gemfile", "Gemfile.lock", "app.gemspec", "composer.json", "composer.lock",
                     "pom.xml", "build.gradle.kts", "gradle.lockfile", "packages.lock.json", "Directory.Packages.props",
                     "pubspec.yaml", "Package.swift", "Podfile.lock", "mix.lock", "flake.lock", "cpanfile", "renv.lock"):
            files, why = patches.validate(new_file(path))
            self.assertIsNone(files, path)
            self.assertIn("may not change", why, path)

    def test_ordinary_files_with_names_like_those_pass(self):
        for path in ("app/pay.py", "web/src/package.json.ts", "docs/claude.md.txt", "app/dockerfile_parser.py", "tests/test_deploy.py",
                     "tests/test_conftest.py", "app/vite_config.py", "app/requirements_check.py", "docs/package.md"):
            self.assertIsNotNone(patches.validate(new_file(path))[0], path)

    def test_a_ships_own_patterns_add_to_the_list(self):
        self.assertIsNone(patches.validate(new_file("migrations/0001.py"), ["migrations/*"])[0])
        self.assertIsNotNone(patches.validate(new_file("app/x.py"), ["migrations/*"])[0])

    def test_outside_the_tree(self):
        for path in ("../x.py", "a/../../x.py", "/etc/passwd", "./x.py"):
            self.assertIsNone(patches.validate(diff(path=path))[0], path)

    def test_renames_modes_links_binaries_submodules(self):
        for data in (b"diff --git a/a.py b/b.py\nsimilarity index 100%\nrename from a.py\nrename to b.py\n",
                     b"diff --git a/a.py b/a.py\nold mode 100644\nnew mode 100755\n",
                     b"diff --git a/l b/l\nnew file mode 120000\nindex 0000000..1111111\n--- /dev/null\n+++ b/l\n@@ -0,0 +1 @@\n+/etc\n",
                     b"diff --git a/m b/m\nnew file mode 160000\nindex 0000000..1111111\n",
                     b"diff --git a/i.png b/i.png\nindex 1111111..2222222 100644\nGIT binary patch\nliteral 3\n",
                     b"diff --git a/i.png b/i.png\nindex 1111111..2222222 100644\nBinary files a/i.png and b/i.png differ\n",
                     b"diff --git a/x.py b/x.py\x00", b'diff --git "a/x y.py" "b/x y.py"\n',
                     diff(body="@@ -1,3 +1,3 @@\n a\n-b\r\n+B\n c\n")):
            self.assertIsNone(patches.validate(data)[0], data[:60])

    def test_a_second_file_smuggled_after_a_hunk_is_refused(self):
        smuggled = diff() + b"--- a/.github/w.yml\n+++ b/.github/w.yml\n@@ -1 +1 @@\n-y\n+evil\n"
        self.assertIsNone(patches.validate(smuggled)[0])
        self.assertIsNone(patches.validate(diff(body="@@ -1,1 +1,1 @@\n-b\n+B\n+extra\n"))[0])

    def test_size_count_and_garbage(self):
        self.assertIsNone(patches.validate(diff(body="@@ -1 +1 @@\n-a\n+" + "x" * patches.MAX_BYTES + "\n"))[0])
        self.assertIsNone(patches.validate(b"".join(new_file(f"f{i}.py") for i in range(patches.MAX_FILES + 1)))[0])
        for data in (b"", b"hello\n", b"\xff\xfe", diff(head="diff --git a/x b/x\n")):
            self.assertIsNone(patches.validate(data)[0])


class Scan(unittest.TestCase):
    def test_every_shape_is_found_and_never_repeated(self):
        for value in ("sk-ant-oat01-" + "a" * 40, "sk-ant-api03-" + "b" * 40, "github_pat_" + "c" * 70, "ghp_" + "d" * 36,
                      "AKIA" + "E" * 16, "xoxb-1234567890-abcdef", "-----BEGIN OPENSSH PRIVATE KEY-----",
                      "https://discord.com/api/webhooks/123/abcdefgh", "123456789:" + "f" * 35, "sk_live_" + "g" * 24,
                      "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.abcdefghijklmnop"):
            found = patches.secrets_in(f"token = '{value}'")
            self.assertTrue(found, value)
            self.assertNotIn(value, " ".join(found))

    def test_a_value_the_clerk_holds_is_found_whatever_its_shape(self):
        self.assertEqual(patches.secrets_in("x = 'plain-looking-value-42'", ["plain-looking-value-42"]), ["a secret of this machine's"])
        self.assertEqual(patches.secrets_in("x = 1", ["", "short"]), [])

    def test_only_added_lines_are_read_from_a_patch(self):
        data = diff(body="@@ -1,2 +1,2 @@\n key = 'sk-ant-api03-" + "k" * 40 + "'\n-a\n+b\n")
        self.assertEqual(patches.secrets_in(patches.added(data)), [])
        self.assertTrue(patches.secrets_in(patches.added(new_file("app/x.py", "k = 'sk-ant-api03-" + "k" * 40 + "'"))))

    def test_ordinary_code_is_no_hit(self):
        self.assertEqual(patches.secrets_in("def skip(task):\n    return task.sk_id + 'sk-short'\n"), [])


GUARD = ciguard.LINE


def workflow(*jobs, extra=""):
    lines = ["name: CI", "on: [push, pull_request]", "jobs:"]
    for name, cond in jobs:
        lines += [f"  {name}:", "    runs-on: [self-hosted]"] + ([f"    {cond}"] if cond else []) + \
                 ["    steps:", "      - run: make test", "        if: always()"]
    return "\n".join(lines) + "\n" + extra


class Guard(unittest.TestCase):
    def test_every_job_must_skip_crew_branches(self):
        self.assertEqual(ciguard.check({"a.yml": workflow(("test", GUARD), ("lint", GUARD))}), [])
        self.assertEqual(ciguard.check({}), [])                          # no workflows: nothing runs
        problems = ciguard.check({".github/workflows/ci.yml": workflow(("test", GUARD), ("deploy", ""))})
        self.assertEqual(len(problems), 1)
        self.assertIn("deploy", problems[0])

    def test_the_forms_of_the_condition_that_count(self):
        g = ciguard.GUARD
        for cond in (f"if: {g}", f"if: ${{{{ {g} }}}}", f"if: \"{g}\"", f"if: {g} && github.event_name == 'push'",
                     f"if: success() && {g}", f"if:   ${{{{  {g}  }}}}  # crew stays off"):
            self.assertEqual(ciguard.check({"a.yml": workflow(("t", cond))}), [], cond)
        for cond in (f"if: always() || {g}", f"if: {g} || always()", "if: github.ref_name != 'crew'",
                     f"if: a || b && {g}", "if: true", f"if: !({g})"):
            self.assertTrue(ciguard.check({"a.yml": workflow(("t", cond))}), cond)

    def test_what_cannot_be_read_as_lines_is_refused(self):
        for text in ("jobs: {test: {runs-on: x}}\n", "jobs:\n\ttest:\n", "jobs:\n  test: {runs-on: x}\n",
                     f"jobs:\n  test:\n    if: >-\n      {ciguard.GUARD}\n"):
            self.assertTrue(ciguard.check({"a.yml": text}), text)

    def test_events_the_guard_cannot_see_through_are_refused_whatever_the_jobs_say(self):
        guarded = workflow(("t", GUARD)).replace("on: [push, pull_request]", "{on}")
        for on in ("on: workflow_run", "on: [push, check_suite]", "on:\n  workflow_run:\n    workflows: [CI]\n    types: [completed]",
                   "'on':\n  status:", "on:\n  repository_dispatch:  # a deploy hook", "on:\n  check_run:\n    types: [created]"):
            problems = ciguard.check({"a.yml": guarded.replace("{on}", on)})
            self.assertEqual(len(problems), 1, on)
            self.assertIn("cannot see the crew branch", problems[0])
        for on in ("on: [push, pull_request]", "on:\n  push:\n    branches: [status-page]  # not the event", "on: workflow_dispatch"):
            self.assertEqual(ciguard.check({"a.yml": guarded.replace("{on}", on)}), [], on)
        self.assertTrue(ciguard.check({"a.yml": "name: x\njobs:\n  t:\n    " + GUARD + "\n# workflow_run\n"}))   # no on: read whole

    def test_a_step_level_condition_is_not_the_jobs(self):
        text = "jobs:\n  t:\n    runs-on: x\n    steps:\n      - run: y\n        " + GUARD + "\n"
        self.assertTrue(ciguard.check({"a.yml": text}))


class Remote(unittest.TestCase):
    def test_the_repository_comes_from_the_origins_known_forms(self):
        for url, want in (("git@github.com:acme/shop.git", ("github", "acme", "shop")),
                          ("git@github-work:acme/shop", ("github", "acme", "shop")),
                          ("git@github.com-acme:acme/shop.api.git", ("github", "acme", "shop.api")),
                          ("ssh://git@github.com/acme/shop.git", ("github", "acme", "shop")),
                          ("https://github.com/acme/shop", ("github", "acme", "shop"))):
            self.assertEqual(codehost.parse_remote(url), want, url)
        for url in ("git@gitlab.com:acme/shop.git", "https://user:pw@github.com/acme/shop", "git@github.com:acme/../x",
                    "git@github.com:-x/shop", "https://github.com.evil.example/acme/shop", "/srv/shop", "", "git@evil:acme/shop"):
            self.assertIsNone(codehost.parse_remote(url), url)


class Answer:
    def __init__(self, status, data):
        self.status, self.data = status, data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        return json.dumps(self.data).encode()


class Client(unittest.TestCase):
    def gh(self, answers):
        self.asked = []

        def opener(request, timeout):
            self.asked.append((request.get_method(), request.full_url, request.get_header("Authorization")))
            return Answer(*answers.pop(0))
        return codehost.GitHub("github_pat_x", "acme", "shop", opener=opener)

    def test_it_cannot_reach_a_merge_or_anything_off_its_list(self):
        gh = codehost.GitHub("t", "acme", "shop", opener=lambda *a, **k: self.fail("no request may be made"))
        for method, path in (("PUT", "/pulls/3/merge"), ("POST", "/merges"), ("GET", "/../../user"), ("DELETE", "/git/refs/heads/main"),
                             ("POST", "/pulls/3/merge"), ("PATCH", "/pulls/3/merge"), ("GET", "/contents/.env"), ("POST", "/forks")):
            with self.assertRaises(ValueError, msg=path):
                gh.call(method, path, {})
        with self.assertRaises(ValueError):
            codehost.GitHub("t", "acme/../x", "shop")

    def test_a_pull_request_only_from_a_crew_branch_and_only_its_own_address(self):
        gh = self.gh([(201, {"number": 7, "html_url": "https://github.com/acme/shop/pull/7"}),
                      (201, {"number": 8, "html_url": "https://evil.example/pull/8"})])
        self.assertEqual(gh.open_pr("crew/4-12", "main", "t", "b"), (7, "https://github.com/acme/shop/pull/7"))
        self.assertEqual(self.asked[0][:2], ("POST", "https://api.github.com/repos/acme/shop/pulls"))
        self.assertIsNone(gh.open_pr("crew/4-13", "main", "t", "b"))
        for branch in ("main", "crew/../main", "feature/x"):
            with self.assertRaises(ValueError):
                gh.open_pr(branch, "main", "t", "b")

    def test_checks_are_green_only_when_all_are_done_and_none_failed(self):
        sha = "a" * 40
        cases = (([], [], "none"), ([{"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "skipped"}], [], "green"),
                 ([{"status": "in_progress"}], [], "pending"), ([{"status": "completed", "conclusion": "failure"}], [], "failed"),
                 ([], [{"state": "failure"}], "failed"), ([], [{"state": "pending"}], "pending"),
                 ([{"status": "completed", "conclusion": "cancelled"}], [], "failed"),
                 # every job skipped (what the CI guard does to a crew branch), or only neutral: no CI ran, never green
                 ([{"status": "completed", "conclusion": "skipped"}] * 3, [], "none"),
                 ([{"status": "completed", "conclusion": "neutral"}, {"status": "completed", "conclusion": "skipped"}], [], "none"),
                 ([{"status": "completed", "conclusion": "skipped"}], [{"state": "success"}], "green"))
        for runs, statuses, want in cases:
            gh = self.gh([(200, {"total_count": len(runs), "check_runs": runs}), (200, {"statuses": statuses})])
            self.assertEqual(gh.checks(sha), want, (runs, statuses))
        gh = self.gh([(500, {}), (200, {"statuses": []})])
        self.assertEqual(gh.checks(sha), "pending")
        self.assertEqual(self.gh([]).checks("not-a-sha"), "failed")

    def test_the_merge_is_pinned_to_the_reviewed_commit(self):
        gh = self.gh([(200, {"merged": True})])
        self.assertTrue(gh.merge(7, "b" * 40))
        method, url, _ = self.asked[0]
        self.assertEqual((method, url), ("PUT", "https://api.github.com/repos/acme/shop/pulls/7/merge"))
        self.assertFalse(self.gh([]).merge(7, "nope"))

    def test_a_redirect_is_refused_and_the_token_goes_nowhere_else(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(302 if self.path.startswith("/repos/") else 200)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            gh = codehost.GitHub("secret", "acme", "shop", api=f"http://127.0.0.1:{server.server_port}", timeout=5)
            self.assertEqual(gh.call("GET", "/pulls/3"), (302, {}))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(seen, [("/repos/acme/shop/pulls/3", "Bearer secret")])

    def test_only_a_fine_grained_token_is_taken(self):
        self.assertTrue(codehost.TOKEN.match("github_pat_" + "A1_" * 25))
        for token in ("ghp_" + "a" * 36, "github_pat_short", "github_pat_" + "a" * 70 + "\n"):
            self.assertFalse(codehost.TOKEN.match(token), token)


class Review(unittest.TestCase):
    """The outside review of 26 Nov."""

    def one(self, path, line):
        return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n").encode()

    def test_what_a_reviewer_could_not_see_is_refused(self):
        self.assertEqual(patches.validate(self.one("app/x.py", "x = 1"))[1], "")
        self.assertIn("over", patches.validate(self.one("app/x.py", "x = 1  #" + "a" * 2000))[1])
        for hidden in ("\u202e", "\u200b", "\u2066", "\U000e0041", "\x1b[2J"):
            self.assertIn("invisible", patches.validate(self.one("app/x.py", f"ok = 1{hidden}"))[1], repr(hidden))

    def test_more_files_that_run_somewhere_are_refused(self):
        for path in ("action.yml", "tools/build/action.yaml", ".devcontainer.json", "CODEOWNERS", "docs/CODEOWNERS",
                     ".cargo/config.toml", "prettier.config.js", ".eslintrc.mjs", "vitest.setup.ts", "wrangler.toml",
                     "Caddyfile", "renovate.json", ".pylintrc", "mypy.ini", "Vagrantfile"):
            self.assertTrue(patches.denied(path), path)


class ReviewGuard(unittest.TestCase):
    def test_comment_and_merge_queue_workflows_are_refused(self):
        for event in ("issue_comment", "merge_group"):
            text = f"on: [{event}]\njobs:\n  t:\n    runs-on: x\n    {ciguard.LINE}\n    steps: []\n"
            self.assertTrue(ciguard.check({".github/workflows/x.yml": text}), event)

    def test_an_if_with_two_expressions_is_not_a_guard(self):
        self.assertFalse(ciguard.guarded("${{ " + ciguard.GUARD + " }} ${{ 1 }}"))
        self.assertTrue(ciguard.guarded("${{ " + ciguard.GUARD + " }}"))
