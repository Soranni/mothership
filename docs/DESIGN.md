# Design

How Mothership works inside, for contributors. Using it: [GUIDE.md](GUIDE.md). Every setting:
[CONFIG.md](CONFIG.md). The security model: [SECURITY.md](SECURITY.md).

## What it is for

Someone who runs a handful of their own apps on one Linux machine and is the only one on call.
No Kubernetes, no monitoring stack. Four promises shape the code:

1. **Ten minutes to useful.** Clone, `init`, and the watch and the page run.
2. **Useful without AI.** Watch mode needs no account: incidents, levels, grouping, quiet
   incidents that close themselves, a morning summary, the ship page.
3. **AI by choice, in steps.** `watch` → `lookout` (read-only investigation) → `full` (fix pull
   requests). Each step is one command, and each can be stopped with one command.
4. **Safe by construction.** A run is sandboxed, cannot merge or deploy, and everything it hands
   back is checked by a program.

Mothership never deploys. The one thing it does to a running system is the capped restart, done
by the watch, never by an agent.

## The code

Python 3.11+, standard library only. `./mothership` at the root runs the package in `src/mothership`
(`PYTHONPATH=src python3 -m mothership` is the same). Tests: `python3 -m unittest discover -s tests -t .`.

| Part | Modules |
|---|---|
| The watch | `watch` (one pass), `sources` (Docker, journald, files, access logs), `parse`, `text` (redaction, fingerprint, title), `gather`, `levels`, `restart`, `alert`, `outside` (everything outside the ledger, behind one object for tests) |
| Storage | `ledger` (one SQLite file), `config`, `clock` |
| Telling you | `notify`, `tell`, `summary`, `status` |
| Setup | `cli`, `discover` (`init`), `doctor`, `service` (`up`/`down`) |
| The page | `page` (HTTP server), `door` (login), `press` (buttons, `POST /alert`), `view`, `machine`, `web/ship.html`, `web/ship.js`, `demo` |
| The crew | `clerk`, `crew`, `budget`, `casefile`, `mirror`, `forms`, `report`, `runner`, `safefile`, `sandbox`, `connect` (`claude`), `roles/*.md` (the prompts) |
| Fixes | `fixes`, `fixnotes`, `workshop` (the Engineer's copy, inside a run), `tester` (the sealed test run), `testenv` (a test environment's checks), `envs` (`./mothership testenv`), `patches`, `shipyard`, `ciguard`, `codehost`, `armory` (`claude --fixes`) |

## The watch

A pass a minute. For each ship it reads new lines from every source (from a cursor per source; a
new source starts at its end), parses them, redacts them, and folds problems into incidents by
fingerprint: the redacted message with numbers and ids taken out, or a `[[ship.group]]` pattern's
named groups. Containers and units are also checked for down, unhealthy and restarted.

- A file's lines are stamped with the file's last write; files have no time of their own.
- The journal's priority counts only when the line names no level.
- A down container or unit that is up again closes its own incident (a container after five
  minutes running). Log incidents at S1 and S2 stay open until you close them; S3 and S4 become
  `quiet` after 24 quiet hours.
- `close` means dealt with; `close --fixed` means the cause is gone, and only then is a return a
  regression (at least S2). `ignore` is noise by fingerprint.
- The numbers the watch runs by are constants ([CONFIG.md](CONFIG.md#not-in-the-config)).
- `init` proposes ships from Docker only (one per Compose project, `repo` from the Compose
  folder's checkout) and makes every ship `medium`: how much an app matters only you know.

## Levels

What the watch makes of an incident, by the ship's weight. Pure functions in `levels.py`, one test
per row.

| What was seen | high | medium | low |
|---|---|---|---|
| A container or unit is down, or an alert says "down" | S1 | S1 | S2 |
| Unhealthy (for 5 minutes on a high ship: S1) | S2 → S1 | S2 | S2 |
| Ten 5xx answers in 5 minutes | S1 | S2 | S3 |
| An error holding one of the ship's critical words | S1 | as any error | as any error |
| An error | S2 | S2 when new or 5 in 15 min, else S3 | S3 |
| A warning (20 in 15 minutes: S3) | S4 | S4 | S4 |
| The app's own 4xx answer, logged as a line (`ERROR 429: GET …`, `401 - …`): a refused request, whatever words it holds (20 in 15 minutes: S3, someone guessing) | S4 | S4 | S4 |

Then: 50 of one error or warning in 5 minutes is a burst, one level up (to S1 at most on high and
medium, S2 on low), so refused logins by the hundred reach S2. Something closed as fixed that comes
back is at least S2. A noise rule, an ignored incident, or a test copy repeating its app's trouble
is S4. A line that only holds a 4xx number elsewhere («the partner answered 429») is no refusal.

Built-in noise rules hold on every ship: a visitor hanging up on Python's own web server (the
traceback's `socketserver.py` frame with `ConnectionResetError: [Errno 104]` or `BrokenPipeError:
[Errno 32]`; the same error from a call the app makes stays an incident), and Caddy's error logger
waiting for an app that restarts during a deploy (`dial tcp` … `connect: connection refused`,
`dial tcp: lookup` … `server misbehaving`); an app really down is still caught by its container
and its 5xx answers.

What each level does: S1 sends the alarm (once per incident in 6 hours, three an hour in all) and
wakes the Lookout; S2 wakes the Lookout (once a day per incident); S3 goes to its hourly batch; S4
is only counted. Notifiers get S1 alarms, restarts, the morning summary and crew reports.

## Notifiers

A notifier is one function: text and a level in, sent or not out. It is on when its address is
known, in the config or `secrets.env`. A message may quote one thing from a log, the incident's
title, made harmless first ([SECURITY.md](SECURITY.md#the-watch)).

## The crew

- **The clerk** runs in the watch's process after each pass, under the same lock. It turns wakes
  into jobs, writes the case file, checks results and reports. It never starts a run: each role's
  unit has a timer that looks for a job every minute (the watch is not root).
- **A run** is one start of `mothership-run@<role>.service` as the user `mothership-crew`:
  `runner.py` takes one job, starts Claude Code headless (`claude -p`) with the role's tools from
  `runner.ROLES`, and writes one result. Tools and limits never come from a job. The runner is one
  module behind a small interface (a job in, a form and a cost out), so another agent program can
  be added without touching the rest.
- **A case file, not a tools service.** The Lookout reads a folder of text files the clerk
  prepared (`casefile.py`): no local port, and the unit drops loopback. The cost: it cannot ask
  for more than it was given.
- **The copy of the code** (`mirror.py`) is the committed files of the checkout's HEAD, without
  `.git` or secret-named files.
- **Fixed paths**: `/var/lib/mothership` (queue, results, cases, mirror), `/etc/mothership` (the
  credential), `/usr/local/lib/mothership-crew` (root-owned copies of the runner, the prompts and
  Claude Code). One install per machine. `doctor` says when an update made the copy stale.
- **Only wakes after `lookout_since` become jobs**, so turning the Lookout on does not spend a
  backlog.
- **The drill** runs a made-up incident on a scratch ledger; its cost is recorded in the real
  ledger as ship `drill`.
- **The Lookout's level** holds while the incident is open, never below the table's S1, and is
  forgotten when the incident comes back. A lowering is always reported. A report goes to the
  notifiers for S1/S2 or when something is asked of you; S3 batches only to events; by night one
  step quieter.
- **One look per case.** A judged incident is not investigated again for a week unless it became
  ten times as frequent, is S1, or was undecided.
- **A refused credential** pauses the crew until `claude` or `start`. **A refused limit** costs
  nothing and waits longer each time (1, 2, 4, 8, then 12 hours), said once.
- **Tool steps** are read after the run from the program's `stream-json` output.

## Fixes

- A fix starts on your go-ahead, for an incident the Lookout judged `fixable = yes` on a ship with
  a `repo`. `fixes = "auto"` also needs `class = bug-ours` and `confidence = high`.
- The fix's state is its own table (`fixes`); the incident stays `reported`, and `holder` says
  whose turn it is.
- The Engineer works in a throwaway copy of the mirror. The runner (not the agent) makes the patch
  from a git folder it creates after the agent's processes are gone (base: the read-only copy;
  change: the Engineer's folder).
- The ship's `test` runs after that, in `mothership-test.service` (`tester.py`): systemd starts it
  when the Engineer's unit stops, on a fresh copy with the patch applied, with a loopback of its
  own (tests that start a local server work) and nothing else. Its verdict names the run and the
  patch's SHA-256; the clerk waits for it before it takes the run.
- A ship's `test_env` (`testenv.py`) is a root-owned, read-only folder whose `bin/` is first on
  `PATH` for the Engineer's shell and the tests; checked before each use. `./mothership testenv`
  (`envs.py`) builds a Python one; other ecosystems bring their own folder.
- The clerk checks the patch (`patches.py`), builds a local commit on a fresh clone of the base
  commit in `~/.mothership/yard/`, checks the CI guard, and keeps the patch and diff in
  `~/.mothership/fixes/`. The Gunner reviews that diff. Only on approval does the clerk check the
  kept patch again (same SHA-256), push `crew/<incident>-<run>` to the default branch's repository
  and open the pull request.
- Two rounds (`crew.FIX_ROUNDS`): Engineer, Gunner, and once more with the Gunner's problems. Then
  you decide. A refused patch, a credential, the CI guard or a code-host error stop at once.
- At most three crew changes open machine-wide (`crew.OPEN_PRS`); a Gunner job goes before a new
  Engineer job.
- The Gunner's findings go to your notifiers and the ledger, not onto the pull request. Commit
  messages and PR titles are the clerk's own words.
- The clerk looks at a waiting pull request every 15 minutes and records a merge or close.
  Auto-merge: pending checks get six hours.
- GitHub only; another host is a class with the same six calls (`codehost.py`).

## The ship page

- Served by the watch's own process on `127.0.0.1:7373`; a page that cannot start is said on
  stderr and the watch goes on. No TLS in Mothership.
- A room is drawn only when Mothership has something true to show in it. The crew's two
  compartments stay sealed until a crew is connected.
- A ship's colour is what its containers and units are doing; incidents are the heat and squares
  around it. Yellow: the checkout is behind its upstream.
- The page can do to an incident what the commands can (close, close as fixed, ignore, reopen,
  fix), nothing else.
- The collector looks only while a page is open: containers and units every 10 seconds, each
  checkout every 5 minutes (never a fetch), the machine every 5.
- Commit links only for GitHub remotes.
- The login link answers with a page that goes on by itself, not a redirect (a strict cookie is
  not sent along a cross-site redirect).
- Wrong tokens are counted for everyone together (no client address can be trusted behind a
  proxy); the right token is always let in.
- The crew's tables and columns are read where they exist and never made by the page.
- **The demo** is the real page over a temporary ledger written by a scripted story (190 seconds a
  loop; `--speed` changes the pace), with made-up crew tables. No login, no `/alert`.

## The ledger contract

What the page (and anything else that reads `ledger.db`) may rely on. A reader opens it read-only
and tolerates more columns, kinds and keys than listed. `meta.schema_version` is the number of
schema steps applied (`ledger.MIGRATIONS`); this is version 2. `tests/test_ledger.py` holds the
contract.

- **`incidents`**: the watch's columns, and `class` (`bug-ours` | `external` | `server` | `data` |
  `security` | `noise`, empty before a verdict), `confidence` (`high` | `medium` | `low`), `cause`
  (redacted, with `(file:line)` at its end when named), `fixable` (`yes` | `no` | `unsure`),
  `needs` (one per line), `holder` (`lookout` | `engineer` | `gunner` | `owner` | empty),
  `level_by` (`rule` | `lookout`). States: `open` → `investigating` → `reported`, and `quiet`,
  `closed`, `noise`. The first three are all "still open".
- **`runs`**: `id`, `role` (`lookout` | `engineer` | `gunner`), `incident_id` (the job's first;
  none for the drill), `ship` (`drill` for the drill), `state` (`queued` | `running` | `done` |
  `failed` | `refused`), `created`, `started`, `ended` (Unix seconds, null until known), `turns`,
  `cost_usd`, `model`, `result` (JSON: `job`, and `form` or `error`; an Engineer run also `patch`
  and `scrub`).
- **`events`**: `id`, `at`, `kind`, `ship`, `incident_id`, `run_id`, `text` (our own words, 200
  characters at most). Crew kinds: `run-start`, `run-end`, `tool` (`Read case/…`, `Grep code/…` or
  the tool's name), `verdict`, `needs-owner`, `report`, `crew`, `fix`, `pr`, `review`, `merge`.
- **`meta`**: key/value. `mode`, `stopped` (`1`/`0`), `day_usd`, `week_usd`, `spent_day`,
  `spent_week` (written by the clerk after every pass), `lookout_since`, `paused_until`,
  `noise:<incident>` (a proposed rule: JSON `contains`, `reason`).
- **`fixes`**: `incident_id`, `ship`, `state` (`asked` | `review` | `waiting` | `merged` |
  `closed` | `stopped`), `asked_by` (`owner` | `auto`), `created`, `updated`, `attempts`,
  `reviews`, `repo` (`owner/name`), `branch`, `pr`, `pr_url`, `base`, `head`, `files` (JSON:
  `files`, `summary`, `test_added`), `tests` (`passed` | `failed` | `not run…`), `verdict`
  (`approve` | `changes` | `unsure` | empty), `problems` (JSON list), `checked`, `why`.

## Pictures

`docs/img/src/` regenerates the pictures: `capture.cjs` (Playwright) makes `crew.png` from
`crew.html`, `ship-panel.png` and the frames of one demo loop at speed 3, and `anim.py` (Pillow)
turns the frames into the README's `ship.avif`. Instructions are at the top of each file. The
`guide-*.png` screenshots are taken from the demo.

## How it compares

The parts exist; the combination for one person with one machine does not.

| | What it is | What Mothership does differently |
|---|---|---|
| LoggiFly | Docker logs, keyword match, notifications, restarts | Incidents, levels, grouping; then investigation and fixes |
| HolmesGPT, K8sGPT | AI investigation of alerts, for Kubernetes and cloud teams | Starts from raw logs on one box; no monitoring stack needed |
| Sentry Seer | Error to a drafted pull request; hosted, needs the SDK in your app | Nothing to wire into the app; runs on your machine |
| Homelab self-healers | A model reads logs and restarts things | The model never acts; sandboxed, checked, fixes as pull requests |

## Platform

Linux with systemd for the service and anything that runs agents (the sandbox is systemd's). The
watch, the page and the demo also run on macOS.
