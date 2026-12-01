"""The Engineer's patch, checked as text before git ever sees it, and the scan for credentials.

The patch is written by the runner as the sandbox user, after a run whose agent had a shell and
may have been fooled: it is a claim. validate() lets through only plain text edits of ordinary
files inside the repository: no binary, no mode change, no link, no rename or copy, no submodule,
no path outside the tree, and nothing on the deny list: the files that run on the owner's machine,
in CI or at deploy without anyone reading them as the app's code (DENIED), the files whose name
says they hold a secret (mirror.is_secret), and the ship's own `fix_deny` patterns.

secrets_in() looks for the shapes of credentials (and for the exact values the clerk itself
holds) in text a run handed back. A hit refuses the run: a key in a patch would be pushed to the
code host for anyone with read access to see.
"""

import fnmatch
import re

from . import mirror

MAX_BYTES = 150 * 1024     # under the case file's 200,000 bytes: the Gunner always reads all of it
MAX_FILES = 20
LINE_MOST = 1000           # characters of one added line: none hides past what a reviewer reads
# What a reviewer cannot see: control characters (a tab is fine), bidirectional controls, zero-width
# and other invisible characters. Text written with them reads one way and runs another.
UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")
PATH = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9_.@+-][A-Za-z0-9_./@+-]{0,199}\Z")
HEADER_OK = re.compile(r"^(?:index [0-9a-f]{7,64}\.\.[0-9a-f]{7,64}(?: 100644)?|new file mode 100644|deleted file mode 100644)$")
HUNK = re.compile(r"^@@ -(\d{1,9})(,\d{1,9})? \+(\d{1,9})(,\d{1,9})? @@")

# What a fix may never change, matched without regard to case. A pattern without "/" is a file's
# name anywhere in the tree; one with "/" is a path from the top or below any folder.
DENIED = (
    # the repository's own machinery, and CI of every common kind
    ".git", ".git/*", ".gitmodules", ".gitattributes", ".github/*", ".gitlab-ci.yml", ".gitlab/*", ".circleci/*",
    ".travis.yml", "jenkinsfile", "azure-pipelines.yml", ".buildkite/*", ".drone.yml", ".woodpecker.yml",
    ".woodpecker/*", "bitbucket-pipelines.yml", ".forgejo/*", ".gitea/*", "cloudbuild.yaml", "cloudbuild.yml",
    # containers and deploys
    "dockerfile", "dockerfile.*", "*.dockerfile", "containerfile", ".dockerignore", "docker-compose*.yml",
    "docker-compose*.yaml", "compose.yml", "compose.yaml", "compose.*.yml", "compose.*.yaml", "procfile", "fly.toml",
    "vercel.json", "netlify.toml", "render.yaml", "app.yaml", "*.service", "*.timer", "*.socket", "deploy/*", ".deploy/*",
    "k8s/*", "kubernetes/*", "helm/*", "charts/*", "terraform/*", "*.tf", "ansible/*", "*.nix",
    # hooks, and what an editor or an agent on the owner's machine runs or reads as instructions
    ".husky/*", ".githooks/*", ".pre-commit-config.yaml", "lefthook.yml", ".lefthook.yml", ".claude/*", "claude.md",
    "agents.md", ".cursor/*", ".cursorrules", ".vscode/*", ".idea/*", ".devcontainer/*", ".envrc", ".tool-versions",
    ".mise.toml", "mise.toml",
    # manifests and lock files: what installs and builds, and the scripts that run on install
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "pnpm-workspace.yaml",
    "bun.lockb", "bun.lock", ".npmrc", ".yarnrc", ".yarnrc.yml", "setup.py", "setup.cfg", "pyproject.toml",
    "requirements*.txt", "pipfile", "pipfile.lock", "poetry.lock", "uv.lock", "manifest.in", "gemfile", "gemfile.lock",
    "*.gemspec", "rakefile", "cargo.toml", "cargo.lock", "build.rs", "go.mod", "go.sum", "composer.json", "composer.lock",
    "makefile", "gnumakefile", "*.mk", "cmakelists.txt", "build.gradle", "build.gradle.kts", "settings.gradle",
    "settings.gradle.kts", "gradlew", "gradlew.bat", "gradle/*", "pom.xml", "mix.exs", "mix.lock", "*.csproj", "*.sln",
    "deno.json", "deno.jsonc", "deno.lock", "tox.ini", "noxfile.py",
    # … and more of them, so a patch never changes what the test environment was built from
    "pipfile*", "requirements/*", "requirements*.in", "constraints*.txt", "pdm.lock", "pixi.lock", "pixi.toml",
    "environment.yml", "environment.yaml", "conda-lock.yml", ".python-version", ".nvmrc", ".node-version", ".pnpmfile.cjs",
    ".yarn/*", "bunfig.toml", "gradle.lockfile", "packages.lock.json", "directory.packages.props", "nuget.config",
    "pubspec.yaml", "pubspec.lock", "package.swift", "package.resolved", "podfile", "podfile.lock", "cartfile*",
    "cpanfile", "cpanfile.snapshot", "renv.lock", "flake.lock", "vcpkg.json", "conanfile.txt", "conanfile.py",
    "rebar.config", "rebar.lock", "stack.yaml", "stack.yaml.lock", "*.cabal", "cabal.project*", "elm.json",
    "build.sbt", "project/*.sbt", "dune-project", "*.opam", "shard.yml", "shard.lock",
    # what a test run or a build loads and runs before or around the app's code: a test the
    # Engineer may add, but not the harness that decides how every test runs
    "conftest.py", "pytest.ini", ".coveragerc", "sitecustomize.py", "usercustomize.py", "*.pth", "justfile",
    "taskfile.yml", "taskfile.yaml", "taskfile.dist.yml", "jest.config.*", "vitest.config.*", "vitest.workspace.*",
    "vite.config.*", "webpack.config.*", "rollup.config.*", "babel.config.*", ".babelrc", ".babelrc.*", "karma.conf.*",
    "playwright.config.*", "cypress.config.*", ".mocharc.*", "jasmine.json", "gulpfile.*", "gruntfile.*",
    "next.config.*", "nuxt.config.*", "svelte.config.*", "astro.config.*", "postcss.config.*", "tailwind.config.*",
    "eslint.config.*", ".eslintrc.js", ".eslintrc.cjs",
    # scripts, which run on machines rather than in the app
    "scripts/*", "script/*", "bin/*", "*.sh", "*.bash", "*.zsh", "*.ps1", "*.bat", "*.cmd",
    # found by the outside review (26 Nov): local CI actions and other CI systems, what an editor or a
    # machine set-up runs, config that loads plugins or names a program, deploy and hosting files,
    # and the repository's own review rules
    "action.yml", "action.yaml", "appveyor.yml", ".appveyor.yml", ".cirrus.yml", ".semaphore/*", "buildspec.yml",
    "amplify.yml", ".devcontainer.json", ".cargo/*", "prettier.config.*", ".prettierrc*", ".eslintrc*",
    "stylelint.config.*", ".stylelintrc*", ".pylintrc", "pylintrc", "mypy.ini", ".mypy.ini", "lint-staged.config.*",
    ".lintstagedrc*", "commitlint.config.*", ".commitlintrc*", ".zed/*", ".fleet/*", ".gitpod.yml", ".gitpod.dockerfile",
    "vagrantfile", "tiltfile", "vitest.setup.*", "jest.setup.*", "setuptests.*", "src/setuptests.*", ".bazelrc",
    "workspace", "workspace.bazel", "module.bazel", "build.bazel", "build", "meson.build", "wrangler.toml",
    "wrangler.json", "wrangler.jsonc", "firebase.json", "serverless.yml", "serverless.yaml", "railway.toml",
    "railway.json", "nixpacks.toml", "heroku.yml", "app.json", "caddyfile", "nginx.conf", "*.nginx", ".htaccess",
    "crontab", "*.cron", "codeowners", "renovate.json", "renovate.json5", ".renovaterc*", ".lfsconfig",
    "dependabot.yml", ".editorconfig",
)


def denied(path: str, extra: tuple | list = ()) -> str:
    """The pattern that denies the path, or ""."""
    low = path.lower()
    parts = low.split("/")
    if ".git" in parts:
        return ".git"
    if mirror.is_secret(parts[-1]):
        return "a file whose name says it holds a secret"
    for pattern in (*DENIED, *(p.lower() for p in extra)):
        if "/" in pattern:
            if fnmatch.fnmatchcase(low, pattern) or fnmatch.fnmatchcase(low, "*/" + pattern):
                return pattern
        elif fnmatch.fnmatchcase(parts[-1], pattern):
            return pattern
    return ""


def validate(data: bytes, extra: tuple | list = ()) -> tuple[list[str] | None, str]:
    """(the files it touches, "") or (None, why). `extra`: the ship's own fix_deny patterns."""
    if len(data) > MAX_BYTES:
        return None, "the patch is too large"
    if b"\x00" in data:
        return None, "binary content"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "not UTF-8 text"
    if "\r" in text:
        return None, "a carriage return (a binary or a line-ending change)"
    files, path, seen_plus = [], None, False
    old_left = new_left = 0          # lines the current hunk still owes: counted, as git apply counts
    in_hunk = False
    for line in text.split("\n"):
        if in_hunk:
            if line.startswith("\\"):
                continue
            kind = line[:1]
            if kind == " " or line == "":
                old_left, new_left = old_left - 1, new_left - 1
            elif kind == "-":
                old_left -= 1
            elif kind == "+":
                new_left -= 1
                if len(line) > LINE_MOST + 1:
                    return None, f"an added line over {LINE_MOST} characters (a reviewer would not see all of it)"
                if UNSEEN.search(line):
                    return None, "an invisible or direction-changing character in an added line"
            else:
                return None, "a hunk shorter than it says"
            if old_left < 0 or new_left < 0:
                return None, "a hunk longer than it says"
            if old_left == 0 and new_left == 0:
                in_hunk = False
            continue
        if line.startswith("diff --git "):
            m = re.fullmatch(r"diff --git a/(\S+) b/(\S+)", line)
            if not m or m[1] != m[2]:
                return None, "a rename, a copy or a quoted path"
            path = m[1]
            if not PATH.match(path):
                return None, "a path outside the repository or with odd characters"
            why = denied(path, extra)
            if why:
                return None, f"a path the crew may not change ({why}): {path[:80]}"
            if path in files:
                return None, "one file twice"
            files.append(path)
            seen_plus = False
            continue
        if path is None:
            if line.strip():
                return None, "text before the first file"
            continue
        if line.startswith("--- "):
            if seen_plus or line not in (f"--- a/{path}", "--- /dev/null"):
                return None, "a header for another file"
        elif line.startswith("+++ "):
            if seen_plus or line not in (f"+++ b/{path}", "+++ /dev/null"):
                return None, "a header for another file"
            seen_plus = True
        elif HUNK.match(line):
            if not seen_plus:
                return None, "a hunk without headers"
            m = HUNK.match(line)
            old_left = int(m[2][1:]) if m[2] else 1
            new_left = int(m[4][1:]) if m[4] else 1
            in_hunk = old_left > 0 or new_left > 0
        elif line == "":
            continue
        elif seen_plus or not HEADER_OK.match(line):
            return None, "a mode change, a link, a submodule, a binary or a rename"
    if in_hunk:
        return None, "a hunk shorter than it says"
    if not files:
        return None, "an empty patch"
    if len(files) > MAX_FILES:
        return None, f"more than {MAX_FILES} files"
    return files, ""


def added(data: bytes) -> str:
    """The lines a patch adds, without their "+": what the scan reads (a line the patch only keeps
    as context was already in the repository)."""
    return "\n".join(line[1:] for line in data.decode("utf-8", "replace").split("\n")
                     if line.startswith("+") and not line.startswith("+++ "))


# The shapes of credentials. Bounded repeats only: the text scanned is a run's, and may be large.
SHAPES = (
    ("an Anthropic key or token", re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")),
    ("an sk- key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{24,}")),
    ("a Stripe key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("a GitHub token", re.compile(r"\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{30,})")),
    ("an AWS key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Google key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("a Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("a webhook address", re.compile(r"https://(?:(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks|hooks\.slack\.com)/\S{8,}")),
    ("a Telegram bot token", re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z0-9]{1,20} ){0,3}PRIVATE KEY-----")),
    ("a JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
)


def secrets_in(text: str, known: tuple | list = ()) -> list[str]:
    """What kinds of credential the text holds (never the value itself). `known`: exact values the
    clerk holds (the code host's token, the notifiers' secrets); one of them anywhere is a hit."""
    found = [what for what, shape in SHAPES if shape.search(text)]
    if any(value and len(value) >= 12 and value in text for value in known):
        found.append("a secret of this machine's")
    return found
