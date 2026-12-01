# Security

**Threat model.** The apps being watched are on the internet, so every log line is text an
attacker may have written. The config and `secrets.env` are trusted: whoever can write them is
already you. Log text is evidence, never instruction: it never reaches a command line, and it is
redacted, cut and stripped of control characters before it is stored or shown.

**What runs where.**

- **The watch** (always on, no AI) runs as you, never as root. Reading Docker needs the `docker`
  group, which is as good as root on that machine; journald and files need far less.
- **The ship page** is served by the watch on `127.0.0.1:7373`, behind a login token. No TLS: reach
  it through SSH, Tailscale or a proxy with TLS.
- **The crew** (only after `./mothership claude`) runs one agent at a time as the user
  `mothership-crew`, in a systemd unit, with your own Claude credential, which only root and the
  unit can read.

**What a crew run can reach.** The model API and nothing else on the network (not loopback, not
your LAN, no DNS). A read-only disk except its results folder; a case file of redacted log lines
and a copy of one ship's committed code without `.git` or secret-named files. The Lookout and the
Gunner can only read; the Engineer has a shell inside bubblewrap, in a throwaway copy. Its
tests run afterwards in a unit of their own, with no credential and no network but their own
loopback.

**What it cannot reach.** Your home folder, your checkouts, Docker, your apps, the GitHub token,
your notifiers. No run commits, pushes, merges, deploys or restarts anything. Everything a run
hands back is a claim, checked by the clerk; a patch is checked as text, reviewed by the Gunner,
and only then pushed by Mothership as a pull request for you to merge.

## The outside review (26 Nov 2026)

Three independent reviewers were given the code and this file and asked to break the system. What
they found that was real, and fixed the same day (with a test each, and `tools/realcheck.py` on a
real machine where it is about the machine): a result file the Engineer could write itself, and a
field in it that lifted the public-repository rule; a machine-wide AppArmor profile for
`/usr/bin/bwrap`; the machine's Unix sockets and `/dev/shm` within a run's reach; the Grep tool
not denied `/proc`; a Gunner shown redacted, clipped text instead of the change; auto-merge into a
repository whose CI runs on the owner's own runner; a deny list too short for CI actions, editor,
deploy and hosting files; `issue_comment` and `merge_group` workflows not counted as blind; local
commits pushed with a crew branch; the page's git probe able to run `gpg.program`; log alarms able
to hold back a container-down alarm; a forged log line able to take the watch's own incident;
one line able to make an incident noise for good; the first 20 log files by name instead of the
newest; one slow source blinding a whole ship; and smaller ones. What they found that is not fixed
is in «What is open».

## Reporting a vulnerability

Please do not open a public issue. Report it privately through GitHub: the repository's
**Security** tab → **Report a vulnerability** (private vulnerability reporting). Say what you
found and how to reproduce it; you will get an answer, and a fix is published as a security
advisory with credit if you want it.

The rest of this file is the detail behind the summary.

## The watch

- **Never an argument.** Every command is an argument list (no shell) with a timeout; the only
  names in it are container and unit names from the config, limited to the characters such names
  have (none can start with a dash).
- **Redacted before it is stored.** Webhook addresses, bearer tokens, `password=`/`token=`/`api_key=`
  values (also in JSON), passwords in URLs, well-known key shapes, JWTs and e-mail addresses are
  replaced before a line becomes a title or evidence. The fingerprint is made of the redacted
  text. This is pattern matching: a secret in an unknown shape gets through.
- **Bounded.** A line is cut at 16,000 characters, a message at 1,000, a title at 120, an evidence
  line at 260; ten evidence lines per incident, 2,000 lines and 2 MB per source per pass, five new
  incidents per ship per pass, three alarms an hour. Every regular expression has bounded repeats
  and runs on cut text; tests feed them hostile lines.
- **Nothing a terminal would act on.** Control characters, escape sequences, zero-width
  characters and direction overrides are removed before text is stored.
- **Notifications.** The headline is Mothership's own words. The one thing quoted from a log is
  the incident's title: redacted, cut at 160, marked as a quote, with `@` → `(at)`, `<` `>` and
  backticks replaced, `](` and `://` broken. Discord honours no mention and makes no preview,
  Slack gets escaped plain text, Telegram no parse mode, e-mail is plain text with a fixed subject.
- **Secrets.** The home folder is mode 700; the config, `secrets.env` and the ledger 600, and
  `doctor` reports wider ones. An address or token is never printed, logged or put in an error.
  No redirect is followed by anything that sends.
- **Files.** Opened without blocking and read only if regular (a pipe cannot hang the watch). A
  file a `*` matched is not followed through a link, so an app that writes its own log folder
  cannot point the watch elsewhere.
- **The restart** is decided from Docker's state and event log only, never from log text, and is
  capped at three per container in 24 hours ([CONFIG.md](CONFIG.md#restart--true)).
- **What lowers a level is read where a visitor cannot write.** A refused request (S4) is a line
  whose message *starts* with the app's own 4xx status; a 4xx number elsewhere keeps the line's
  level, and twenty refusals in 15 minutes (someone guessing) are S3, a burst S2. Caddy's built-in
  noise rules need its error logger's own `"logger":"http.log.error` (quotes a visitor's text
  cannot carry in Caddy's JSON), so an app's own `connection refused` stays an incident. An
  incident is noise only when every one of its lines is.
- **`alert`** is a local command; its text is treated as a log line.

## The ship page

**Someone on the network.**

- By default it listens on this machine only; any other `listen` is your choice, and `doctor`
  says each time that it is plain HTTP.
- Without the cookie every path answers 401, except the home-screen manifest and its three
  icons (fixed files that name nothing on the machine). The login token is 32 random bytes in `page.token`
  (mode 600); the cookie is an HMAC of it (`HttpOnly`, `SameSite=Strict`, `Secure` behind https).
  Comparisons take constant time. After ten wrong tokens in ten minutes, wrong ones are refused
  for everyone (no client address is believed); the right token is checked first and always let
  in, so guessing cannot lock you out.
- `POST /alert` needs the alert secret (its own file, `alert.token`), in a header or the body,
  never the address. Same ten-wrong rule; 30 alerts a minute.
- It cannot be held: one request per connection, ten seconds per read, twenty in all, sixteen at
  a time, bodies of 1 KB and 4 KB; nothing a client sends is logged or echoed. Only the files in
  one fixed table are served (the page, its script, the manifest, the icons).

**A hostile web page in your browser.** It cannot read the page (no CORS header; a request under
a name that is not this machine's or in `[page] hosts` is refused, which stops DNS rebinding) or
frame it (`frame-ancestors 'none'`). It cannot press a button: `POST /act` needs the cookie, the
page's own `Origin`, `Sec-Fetch-Site: same-origin` when sent, and the form token, and the press is
checked against the ledger. The buttons do only what the incident commands do.

**Hostile text in a log, shown on the page.** Cut again on the way out; written with
`textContent` or one escape function, never as markup (a test reads the script for a field that
skips it). The CSP allows no inline script, no `eval`, no other script, no request elsewhere.
Names are used as keys only after `Object.hasOwn`. The only links go to GitHub, built from parts
that each match a strict pattern.

**Git.** The page asks a ship's checkout for its commit, how far behind it is and its remote,
every five minutes: never a fetch, three seconds each, through the same guarded git as the crew
(no hook, fsmonitor, pager, signature check, filter or environment of the caller), so the
repository cannot name a program to run (until 26 Nov `log.showSignature` let it name `gpg.program`).

**The demo** has no login because it has nothing real; the Host check and form token still apply.

## The crew's sandbox

Only after `./mothership claude`. In watch mode none of it exists.

| User | Has | Runs |
|---|---|---|
| You | The config, the ledger, Docker or the journal, your checkouts | The watch, and inside it the clerk |
| `mothership-crew` (no login, no password, no sudo, no group but its own) | Nothing that stays: it may add files to one folder; each run has a private folder that goes with it | One agent run at a time, in a systemd unit |
| root | The credential's file, the root-owned copies of the runner and Claude Code, the units | Nothing of Mothership's; systemd hands the credential to the unit |

The line between you and `mothership-crew` is the security boundary. **Everything a run leaves
behind is a claim written by a possibly hostile process**: its result, its cost, its steps.
Nothing the clerk does depends on any of it being honest.

### A run

One start of `mothership-run@<role>.service`: `python3 -I runner.py <role>` → one job → Claude Code
(`claude -p`) → one result file. The Lookout's tools are `Read`, `Grep` and `Glob`: no shell, no
write, no web tool, no MCP server, no hook. It is started with `--tools` and `--allowedTools`
naming those three, `--permission-mode dontAsk`, `--strict-mcp-config` with no config,
`--setting-sources user` pointing at an empty folder, `--disable-slash-commands`,
`--no-session-persistence` and `--restricted` (file tools kept to the case file and the code).

The unit (`sandbox.unit_text`):

- **No network but the model API.** `IPAddressDeny=any` and one `IPAddressAllow=` for the range
  `api.anthropic.com` resolves into. Not loopback either: nothing on the machine listens for a run.
- **No resolver.** A run's `/etc/hosts` names the model API only; `resolv.conf` leads nowhere;
  systemd-resolved's sockets, the system D-Bus and nscd are hidden. (Names a run looks up could
  carry data out.)
- **A read-only disk.** `ProtectSystem=strict`, `ProtectHome=yes`; the one writable folder that
  outlives a run is `results/`. `PrivateTmp` per start, a private `/dev/shm` and IPC
  (`PrivateIPC`, `RemoveIPC`), and an empty `/run`, so none of the machine's Unix sockets
  (Tailscale's, journald's, snapd's) can be reached: the address filter does not see `AF_UNIX`. Hidden outright: `/opt`, `/srv`, `/mnt`,
  `/media`, `/var/www`, `/var/log`, `/var/backups`, Docker's and databases' folders and sockets,
  `/etc/ssh`, `/etc/letsencrypt`, `/etc/wireguard`, `/root`, the credential's folder.
- **No privileges to gain.** `NoNewPrivileges`, no capabilities, `RestrictSUIDSGID`,
  `RestrictNamespaces`, `SystemCallFilter=@system-service`, `PrivateDevices`, kernel tunables,
  modules, logs and control groups protected, other users' processes invisible.
- **Bounded.** 25 minutes, 3 GB, 512 tasks, two cores; the agent itself 20 minutes, 15 turns and
  `[budget] run_usd`.

### What the clerk does with a run's output

- **`results/` is yours** (`you:mothership-crew 3770`, sticky): a run adds files but cannot remove
  others'. The clerk empties it before every job and after every result; **if the wipe leaves
  anything, the crew stops** until you have looked.
- **The result is the runner's stdout**, appended by systemd as root to `ran`, a file of yours in a
  folder the sandbox user cannot write (`StandardOutput=append:`). Nothing a run starts can add a
  line or change one, so a result the run writes itself is never read (until 26 Nov the result was
  a file in `results/`, which an Engineer's shell could write and then kill the runner).
- **A patch counts only with the runner's checksum**: the result names the SHA-256 of the patch
  the runner made, and the tester, the clerk and the push refuse a patch file that differs.
- **A result is taken only when the unit is inactive**, so no process of the run is left.
- **Planted files are refused.** A claim or patch counts only when the sandbox user owns it, it
  has one link, it is a regular file, and its mtime and ctime are at or after the job's creation (an
  owner can set the first, never the second). A FIFO, link or device is refused without waiting.
- **Read with a size and depth cap**, must name its own run, checked field by field against the
  form; unknown fields are dropped.
- **Evidence must be stored samples**: a verdict may quote only lines the watch stored for that
  incident. A proposed noise rule must be text from a sample and is only a proposal. A named file
  must exist in the copy of the code.
- **A level may change, except an S1 from the table**, and a lowering is always told to you.
- **Every free-text field** is redacted before it is stored and made one line, without links or
  mentions, before it is sent.
- **Nothing a run writes is there for the next run**: its HOME and the agent's config are made new
  under the unit's private `/var/tmp`.
- **What runs is root's.** Claude Code is one fixed, root-owned file
  (`/usr/local/lib/mothership-crew/agent/claude`), checked for owner and mode before every run,
  never found through PATH. The runner, `safefile.py` and the prompts are root-owned copies.
  `python3 -I`: no user site folder, no `PYTHON*` variable.
- **Cost is self-reported**, so a run that died or reported nothing is charged its whole limit.
- **A job file lives only while its run does**, so it cannot run again outside the budget.
- **A run's environment** holds the credential and fixed values, nothing else.

### The credential

Read without echo, its shape checked, written by `sudo tee` into `/etc/mothership/crew.env`
(mode 600, root). Never on a command line, in a draft file, in shell history, in your
`secrets.env`, the ledger or an error. Neither you nor the watch can read it back; systemd puts it
in the unit's environment; the runner passes it to Claude Code only. `./mothership claude`
replaces it, `--remove` deletes it, and you revoke it where you made it.

A run does hold it: it calls the model with it. With `--restricted` the file tools cannot reach
`/proc/self/environ`; if they could, a fooled run could put it only in its form (redacted, and
seen by you alone) or send it to the model API (which has it already).

### Prompt injection

The case file is written by the clerk from the ledger and the ship's own sources: every line
redacted and cut as evidence is, control characters removed, every file bounded (300 lines a
window, 400 characters a line, 200 KB a file). The case's README and the prompt say it is data,
never instruction. That is framing, and framing can fail. At worst, a successful injection
can return a wrong verdict (never below a table S1; a lowering is always told), propose a noise
rule (muting is your act), put a few hundred characters of what it read into its fields (they
reach you, not the attacker), spend one run's limit once per incident per day, and send what it
reads to the model API under your account. Read a report as you would an e-mail from a stranger
who has read your logs. It cannot run a command, change a file, reach your network, apps, Docker,
the internet or the code host, or act on a running system.

### The copy of the code

A run never sees a working checkout. The clerk writes the committed files of the checkout's HEAD
to `mirror/<ship>/`: no untracked or ignored file (no uncommitted `.env`), no `.git` or history, no
submodule, no LFS download, no secret-named file (`.env*`, keys, certificates, `id_rsa*`, `.npmrc`,
`.netrc`, `credentials*`, `secrets.*`, Terraform state, database files; `mirror.SECRET_NAMES`), no
link that leaves the copy. What still gets in: a secret committed under an ordinary name. Leave
`repo` out of a ship whose code you would not show the model. Only your own checkouts are read
(git refuses others').

### The setup

Every privileged command is an argument list handed to sudo: no shell, no pipe, no text anyone
but the program chose except your login name (checked) and paths in your home. `--dry-run` prints
the list. One thing is downloaded: Claude Code's official installer, over HTTPS, to a file you can
read before it runs as root. Root's copies are made with `install`. `--remove` deletes fixed
paths only (`/etc/mothership`, `/var/lib/mothership`, `/usr/local/lib/mothership-crew`, the unit
files), the user and the mirror store; it says what stays (the ledger, Claude Code in root's home).

## The Engineer and the Gunner

Only in `mode = "full"`, after `./mothership claude --fixes`. Same unit template, same sandbox
user.

- **The Gunner** is the Lookout's twin (read-only tools, `--restricted`). Its case holds the
  change's diff as the clerk built it, never the Engineer's patch file. No branch or pull request
  exists until it approves.
- **The Engineer** has Read, Grep, Glob, Edit, Write and Bash; 60 turns, 30 minutes,
  `[budget] engineer_usd`. It works in a throwaway copy inside the run's private `/var/tmp`. Before
  its job the clerk removes every other ship's copy from `mirror/`, so it reads one ship's code.
  Its drop-in (`mothership-run@engineer.service.d/shell.conf`) allows 50 minutes, 4 GB, 1024
  tasks and, with bubblewrap, the namespaces, mount calls and `/proc` bubblewrap needs. All else
  stays as above.
- **No code-host credential exists anywhere a run can reach.** The GitHub token is in your
  `secrets.env`, hidden from every run by `ProtectHome=yes`.
- **The runner, not the agent, makes the patch**, after killing every other process in the unit's
  control group (not only the agent's process group; a run cannot leave the group). A process that
  survives, or a group that is not a `mothership-run@` unit, refuses the result. The patch comes
  from a git folder the runner creates; no git folder, config or hook the agent made is read. The
  runner makes itself non-dumpable. The tests run later, in their own unit (below).
- **The runner refuses a result that holds the model credential**, as it is, reversed, in hex,
  or base64 at any offset. The clerk then stops the crew and tells you at S1 to replace it. This is
  a backstop, not a control: a credential split up or in another encoding passes it (see «What
  is open»).
- **The clerk still treats it all as a claim**: it checks the patch as if the agent wrote it,
  says in the pull request that the test result is the sandbox's word, and always charges a role
  with a shell its whole limit.

### The sealed test run

A ship's tests often start their own server on `127.0.0.1`, and the run's unit denies loopback
on purpose. So the agent's unit never runs them: `mothership-test.service` does, after it.

- **Started by systemd when the Engineer's unit has stopped** (`OnSuccess=` in its drop-in;
  systemd 249 or newer), so every process of the agent's run is gone. Skipped at once when no
  patch waits. Nothing of the watch's starts it, and no sudo rule is needed.
- **A network of its own**: `PrivateNetwork=yes` gives it a loopback that is its own and nothing
  else. Not the machine's `127.0.0.1`, not the LAN, not the model API, no resolver (its sockets and
  D-Bus are hidden, as in the run's unit). `IPAddressDeny=any` with only `localhost` allowed, too.
- **No credential**: no `EnvironmentFile=`, and `/etc/mothership` is hidden.
- **The run's file rules**: the same user, `ProtectSystem=strict`, the same hidden paths and
  hardening; `queue/`, `results/` and `mirror/` read-only, `cases/` hidden, nothing writable that
  outlives it. 15 minutes, 4 GB.
- **It tests the patch, not the agent's folder**: a fresh copy of `mirror/<ship>` with
  `results/<run>.patch` applied by git, so no file the agent left beside its change is there.
- **A verdict the tests cannot write**: one JSON line naming the run and the patch's SHA-256,
  printed after every other process of the unit is killed, to `/var/lib/mothership/tested` (yours,
  640). systemd opens that file as root for the unit's stdout; the tests get no handle to it, it is
  in no folder they may write, and the tester is non-dumpable, so they cannot open its handle
  through `/proc`. The clerk takes a verdict only for that run and that exact patch; none within
  three minutes of the unit going idle means the tests did not run, and there is no pull request.
  The run's own result has no say on the tests.

### The test environment

`test_env` names a folder (a virtualenv, a `node_modules`, a toolchain) whose `bin/` goes first on
`PATH` in the Engineer's shell and in the sealed test run. The tests run what is in it, so a file
the sandbox user could change would be code the next run trusts. Before every Engineer run (a
refusal is a setup failure: the agent never starts, nothing is spent) and every test run
(`testenv.check`): the folder and each folder above it is root's or yours and not a link; every
file and folder in it is root's or yours, never the sandbox user's, not writable by group or
others, without an access list; it holds no device, FIFO or socket, and no link whose target
leaves it. `doctor` says the same. The config refuses a path under `/home`, `/opt`, `/srv`,
`/tmp` and the other places the units hide or make private.

`./mothership testenv <ship>` builds a Python one as root: the requirement files are read from the
committed code (mirror), never the working checkout, and every line must be `name==version` (no
`-r`, `-e`, `--index-url`, `--hash`, URL, path, marker or range); pip runs with `--isolated`,
`--only-binary=:all:` (no package's build code runs as root), PyPI only, no cache, in `env -i`;
the virtualenv has copies, not links; pip is uninstalled, every file made root's and read-only,
and the old one replaced only when the new one is whole. What it still trusts: the packages
themselves, from PyPI, as pinned in your repository; their code runs as the sandbox user in the
sealed unit, like any test. Each command is shown before it runs; `--dry-run` runs none.

A crew patch may not change any dependency manifest or lock file (`patches.DENIED`:
`requirements*.txt`, `requirements/`, `pyproject.toml`, `Pipfile*`, `poetry.lock`, `uv.lock`,
`package.json` and every JS lock file, `go.mod`/`go.sum`, `Cargo.*`, `Gemfile*` and others), so a
fix cannot ask for a package the environment does not have.

### With bubblewrap

The default (`[crew] bubblewrap = true`). The runner tests bubblewrap in the unit before the agent
starts; if it fails, the run ends. Claude Code runs with `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`:
every shell command runs in its own bubblewrap sandbox without the credential and without sight
of the agent's process. The cost: the drop-in allows user, mount, PID and network namespaces and
the mount calls, and relaxes `/proc` protection. On Ubuntu 23.10 and later an AppArmor profile
(`/etc/apparmor.d/mothership-bwrap`) lets `/usr/bin/bwrap` make user namespaces, for every user of
the machine. What stays reachable: Claude Code's own file tools in its own process; a
`Read(//proc/**)` deny rule is the program's promise, not the kernel's.

### Without bubblewrap

`[crew] bubblewrap = false`, written only after the setup told you what follows and you said yes.
A fooled Engineer can then read the credential from Claude Code's environment. What stands in the
way:

- every channel a run's output reaches (the patch's added lines, every field of every form) is
  scanned for credential shapes (Anthropic, GitHub, AWS, Google, Stripe, Slack, Telegram, webhooks,
  private keys, JWTs) and for the exact values the clerk holds (the GitHub token, every
  `secrets.env` value, every notifier address). A hit refuses the run, **stops the crew** and
  tells you at S1; nothing of the hit is stored or sent;
- the network rule (model API only, no resolver, no loopback);
- the patch cannot touch CI, deploy, install or hook files;
- the runner's own refusal of the credential in any encoding (above);
- **nothing is pushed to a public repository** (one GitHub does not say is private counts as
  public).

**What is weaker:** the model API takes any key. A fooled Engineer could call it with an
attacker's key and put your credential in that request. Use an API key with a spending limit, in
a workspace of its own, and replace it if the crew ever stops on a credential.

### What the clerk checks

**The patch** (`patches.validate`, as text, before git sees it): read with the same rules as a
result, 200 KB at most; UTF-8, no NUL, no carriage return; every `diff --git a/x b/x` with the same
path twice, no rename, copy or quoted path; only `index`, `new file mode 100644` and `deleted file
mode 100644` headers (no mode change, link, submodule or binary); hunks counted as git counts
them; at most 20 files, each once; every path inside the repository and off the deny list
(`patches.DENIED`): repository machinery and every common CI; containers, deploys and
infrastructure; Git hooks, editor and agent settings (`.claude/`, `CLAUDE.md`, `AGENTS.md`,
`.vscode/`, …); manifests and lock files of every common ecosystem; what a test run or build loads
around the code (`conftest.py`, `.pth` files, test-runner and bundler configs: a new test file is
allowed, the harness is not); scripts (`scripts/`, `bin/`, `*.sh`); secret-named files; and the
ship's `fix_deny`.

Then the added lines are scanned for credentials, and a ship with a `test` gets no pull request
unless it passed.

**Build, review, push** (`shipyard.py`). The clerk applies the patch with `git apply --index` to a
fresh clone of the job's commit in `~/.mothership/yard/`; git's list of changes must be exactly the
patch's files, each `100644`. The commit is made as your git identity, hooks and signing off, with
the clerk's own message. The CI guard is checked on that commit and on the freshly fetched target
branch. The patch and diff are kept in `~/.mothership/fixes/`, which no run can reach, and the
Gunner reviews the diff. Only on approval does the clerk check the kept patch again (same files,
same SHA-256, the text checks, the scan), build again and push: over HTTPS to the repository parsed
from the checkout's `origin`, redirects refused, no system or global git config, the token handed
to git by a credential helper (never on a command line). The branch is `crew/<incident>-<run>`.

**The pull request.** Title and headings are the clerk's; the body quotes two fields (the cause,
the Engineer's summary) made plain: redacted, one line, no link, mention, markup or `#number`. The
GitHub client can reach the repository, its pull requests and a commit's checks; any other path,
and any path holding "merge" outside the one merge call, is refused before a request is made.

**The Gunner's review** counts only from its own run, for the change its job named, with a form
that approves with something checked and no problem, or asks for changes with at least one. The
Engineer's form has no verdict field.

**The CI guard** (how to set it up: [GUIDE.md](GUIDE.md#the-ci-guard)). Every job of every workflow
must carry the `crew/` condition, alone or joined with `&&`; anything the line reader cannot read
is refused. Both branches are checked, since GitHub reads a pull request's workflows from their
merge. `workflow_run`, `check_run`, `check_suite`, `status` and `repository_dispatch` workflows are
refused: for those events the condition cannot see the crew branch. Not covered: a reusable
workflow in another repository, and CI outside GitHub Actions that builds every branch.

### Auto-merge

Off by default; `auto_merge = true` per ship. One merge call, pinned to the commit the Gunner
approved (if anyone pushed since, GitHub refuses it), made only when all of these hold: the Gunner
approved this commit; the tests passed in the sandbox; the patch passed every check; the pull
request is open, its head unchanged, and mergeable; its checks are done, none failed, and at least
one ran and succeeded (skipped and neutral say nothing, and the CI guard makes your own workflows
skip a crew branch, so a passing check must come from elsewhere); the CI guard holds on the target
branch now. Refused with `fixes = "auto"`: a fix started by log text alone always reaches you
first. A failed check, a changed head or a broken guard hands it to you for good; so do checks
pending after six hours. Merging deploys nothing itself.

What it means: a log line an attacker wrote can lead the Lookout, then the Engineer, to a change,
and two models reading attacker-influenced text are then all that decide whether it reaches your
main branch. Tests and patch checks bound its shape, not its meaning. Turn it on only where you
accept that.

## What is open

- **The model credential is in the agent program's own process**, as it must be to call the API.
  bubblewrap keeps it out of the Engineer's shell, the runner is not dumpable, and the Engineer's
  Read, Grep and Glob are denied `/proc` (checked on a real machine with the real tools), but the
  agent program itself can be dumped by its own user. The real fix is a proxy that holds the
  credential, so no run ever has it; not built.
- **The tests' verdict is the test command's exit code**, and the patch can add a test file: a
  test that exits 0 at import makes «passed». It says the change did not break the tests that ran,
  not that it is right; auto-merge also needs your own CI's checks to pass.
- **bubblewrap needs user namespaces** for the Engineer. The AppArmor profile that allows them on
  Ubuntu names the crew's own copy of bubblewrap (`/usr/local/lib/mothership-crew/bin/bwrap`,
  runnable by root and the sandbox's group only), so no other program on the machine is changed;
  but inside the crew a user namespace gives a kernel's namespaced code (nf_tables and the like)
  to a run, which is where local privilege escalations are found. Keep the kernel patched.
- **Abstract Unix sockets** (`@…`) belong to the network namespace, which the Engineer shares with
  the machine (it needs the model API). The ones on an ordinary server check who connects.
- **The Engineer can read the machine's network layout**: bubblewrap needs a netlink socket to make
  its own network namespace, so the Engineer's unit allows `AF_NETLINK`. It opens no connection
  (the address filter still allows only the model API) and changes nothing without
  `CAP_NET_ADMIN`, but a run can list this machine's interfaces, addresses, routes and sockets.
- **The model API takes any key**: the unit filters addresses, not accounts. Closing it needs a
  proxy that holds the credential; not built.
- **Prompt injection is bounded, not prevented.** A fix can be wrong or malicious and pass every
  check: the checks bound its shape; you and the Gunner judge its meaning. Data hidden in an
  encoding nobody scans for can pass a fooled review to a private repository's readers.
- **A crew branch's tests run when you run them.** No hook, editor task or install script can be
  in a patch, but a test file can: read a crew pull request before running it.
- **`--restricted` and the `Read(//proc/**)` rule are Claude Code's promises, not the kernel's.**
  Without them `Read` reaches what `mothership-crew` may read in the unit: world-readable files
  under `/etc` and `/usr`, and its own environment. With bubblewrap, a link the shell makes to
  `/proc/<pid>/environ` and the tool then reads may pass the rule; the runner's scan is the line
  behind it.
- **Redaction is pattern matching**: a secret in an unknown shape reaches the ledger and the model.
- **Whether a subscription token may drive an unattended agent** is for you to check against its
  terms; the API key is the documented route.
- **The test command must work offline from a clean copy**: what it needs beyond the code comes
  from the ship's `test_env`, or is not there.
- **A test runs code the agent wrote** as the sandbox user: it reads what that user may read, and
  its pass or fail is what leaves the unit. It has no network and no credential to send.
- **Disk.** Results and a run's private `/tmp` have no quota.
- **bubblewrap's AppArmor profile is machine-wide.**
- **The installer is trusted** as much as Claude Code itself, and runs as root once.
- **One install per machine**: the crew's paths are fixed.
- **The page speaks plain HTTP**; another user of the machine can reach `127.0.0.1:7373` (they
  still need the token). The CSP allows inline styles (the picture is drawn with them).
- **Notifications:** a bare domain in a quoted title may still become a link in the app that
  shows it. Plain `http://` notifier addresses are accepted (a local ntfy) and travel unencrypted.
- **A path written out in full in the config** is followed if it is a link.
- **A flood** can push real lines out of a pass: past ten minutes behind, the watch skips ahead and
  records it.
- **After a reboot** Docker has forgotten its events: a container with `restart = true` that exited
  with an error code is started.
- **The service's own hardening** (`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`) is light
  and not tested on many distributions.

## Tested for real

On a real Ubuntu 24.04 server: the watch, the page, `./mothership claude` with its drill, real
investigations, and a whole fix (Lookout, Engineer, a pull request on GitHub with a fine-grained
token, the Gunner's review, the merge). On 26 Nov 2026, on the same Ubuntu 24.04 server with
bubblewrap, `tools/realcheck.py` ran every check below through the real units and all held: the
runner's control-group kill (a setsid, double-forked process that rewrites the result as soon as it
appears was dead first), the network (the model API only: not the internet, not the machine's own
127.0.0.1 or LAN address with a listener on them, no resolver), the files (the credential file, the
owner's Mothership folder, `/etc/shadow`, the runner's environment through `/proc`, writes into the
queue and the code copy), the encoded credential in an answer and as hex in a patch (refused, no
tests run), and the sealed test run (`OnSuccess=` starting it, its own `127.0.0.1` working, the
verdict file and the tester's stdout out of a test's reach, no network, no credential, nothing
outliving it). The same day a whole fix ran there with bubblewrap: the Lookout's verdict, the
Engineer's patch, the sealed tests on it, the Gunner's approval before anything was pushed, and the
pull request; on the way it found that the Engineer's unit kept bubblewrap from working (netlink,
ProtectHostname), that the agent program's sandbox leaves empty files behind and needs socat, and
that a run refused before its agent started was charged. A second fix, with socat in place and
`fixes = "auto"`, went from the error to an approved pull request in four minutes with nobody asking,
the Engineer running the tests in its own shell under bubblewrap. `tools/realcheck.py --model` then
held all eight checks, the last one with the agent program's own Read tool: a link to
`/proc/self/environ` in the Engineer's working folder, read through the tool, brought no part of the
credential back. After the outside review's changes (below) the same server ran it all again:
`realcheck --model` held eleven checks (a forged result, the machine's Unix sockets and `/dev/shm`
among them, and the real Grep tool against `/proc`), and a third fix went through by itself, the
result by the runner's stdout: the Gunner sent the first attempt back for two faults in its test and
approved the second. Not yet run on a real machine: `./mothership testenv` and a fix that uses a
test environment. The setup's drill and `--dry-run` are the first checks on any
new machine.

`python3 tools/realcheck.py` (as the user who set the crew up) tries to break the sandbox on the machine it
runs on, with a hostile stand-in for the agent program and no model: a process escaping the run, the network,
the files, the credential in an answer or a patch, and the sealed test unit. It puts the real agent program
back at the end and says what held.
