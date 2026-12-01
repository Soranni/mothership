# The config, key by key

`~/.mothership/mothership.toml` (or `$MOTHERSHIP_HOME/mothership.toml`). `./mothership init`
writes it, `./mothership doctor` checks it, and the running watch reads it again on every pass.
An unknown key is an error, not skipped.

## At the top

| Key | Values | Meaning |
|---|---|---|
| `mode` | `"watch"` (default), `"lookout"`, `"full"` | `lookout`: your Claude investigates serious incidents; set by `./mothership claude` after its drill. `full`: the crew also writes fixes; set by `./mothership claude --fixes`. By hand it works only once the sandbox exists (`doctor` says what is missing) |
| `timezone` | a zone like `"Europe/Berlin"` | The clock for the morning summary, the budget day and the times shown. Default: the machine's |

## `[[ship]]`: one per app

| Key | Values | Meaning |
|---|---|---|
| `name` | a–z, 0–9, `-`, `_`; 32 at most | Required |
| `weight` | `"high"`, `"medium"` (default), `"low"` | How loud its trouble is ([the level table](DESIGN.md#levels)) |
| `logs` | `{ docker = [...], journald = [...], files = [...] }` | Where its lines come from; any mix. A ship with none takes only alerts |
| `web` | `{ caddy = "<log>", host = "shop.example" }`, `{ nginx = "<log>" }` or `{ apache = "<log>" }` | Optional: ten 5xx answers in five minutes is an incident |
| `repo` | a full path | Optional: the app's checkout. The crew reads a copy of its committed files; in full mode its `origin` (`git@github.com:owner/name`, an ssh alias of it, or `https://github.com/owner/name`) is where fixes go |
| `test` | a command | Optional: run after a fix, from a clean copy of the code with the patch applied, in a sealed unit (no network but its own `127.0.0.1`), 10 minutes at most. Failing tests: no pull request. Without it the pull request says no tests ran, and `auto_merge` never merges |
| `test_env` | a full path | Optional: the ship's test environment, a folder whose `bin/` comes first on `PATH` (and `$TEST_ENV`) for the Engineer's shell and the tests. Root's and read-only, or every fix stops before it starts. `./mothership testenv <ship>` builds a Python one at `/usr/local/lib/mothership-crew/envs/<ship>` ([GUIDE.md](GUIDE.md#tests-that-need-packages)) |
| `fixes` | `"ask"` (default), `"auto"`, `"off"` | Full mode. `ask`: a fix starts when you say so (`./mothership fix <id>` or the page). `auto`: also by itself, for a high-confidence verdict of a bug in the app's own code. `off`: never |
| `auto_merge` | `true` / `false` (default) | Full mode. Mothership merges a crew pull request itself when every condition in [SECURITY.md](SECURITY.md#auto-merge) holds. Refused together with `fixes = "auto"` |
| `fix_deny` | patterns, like `["migrations/*"]` | Full mode: paths a fix may never touch, on top of the built-in list ([SECURITY.md](SECURITY.md#what-the-clerk-checks)) |
| `copy_of` | another ship's name | A test copy: trouble the other ship had in the last hour is S4 here |
| `restart` | `true` / `false` (default) | Start a crashed Docker container again ([below](#restart--true)) |
| `critical_words` | a list of words | On a `high` ship, an error holding one (whole word, any case) is S1 |

`logs`:

- `docker`: container names as `docker ps` shows them. The watch's user must be allowed to use
  Docker. Also watched: down, unhealthy, restarted.
- `journald`: system unit names like `shop.service`. The watch's user needs the
  `systemd-journal` group. Also watched: failed, restarted. `init` proposes the running services
  whose program or working folder is under /opt, /srv, /home, /usr/local or /var/www.
- `files`: full paths; `*`, `?` and `[...]` match up to 20 files per pattern. Read from a byte
  offset per file, so rotation by rename and truncation both work. Compressed files (`.gz`, `.xz`,
  `.bz2`, `.zst`, `.zip`, `.lz4`) are skipped. A file a `*` matched is not followed if it is a
  link; a path written out in full may be one.

A container, unit or file pattern belongs to one ship only. A new source is read from its end:
history is not replayed.

`web`: Caddy's JSON access log holds every site, so `host` (one or a list; subdomains count) picks
this ship's requests. nginx and Apache "combined" logs name no host: the file is the site.

### `[[ship.noise]]`: lines to count but never raise

```toml
[[ship.noise]]
contains = "rate limited by the partner"
reason = "their limit, known"        # optional, for you
```

A line that holds the text is S4. `all = ["…", "…"]` in place of `contains` needs every piece in
the line, as in `all = ["socketserver.py", "BrokenPipeError"]`. A line is its first lines and, for a
traceback, its exception. An incident is noise only when every one of its lines is.
`./mothership ignore <id>` does the same for one incident.

Some rules are built in, on every ship: a visitor hanging up on Python's own web server, and Caddy
waiting for an app that restarts during a deploy ([DESIGN.md](DESIGN.md#levels)).

### `[[ship.group]]`: many lines, one cause

```toml
[[ship.group]]
name = "poll failed"
pattern = 'poll failed \(\d+x\): (?P<why>[A-Za-z]+)'
```

Matching lines are one incident per value of the named groups: thirty feeds failing with
`ReadTimeout` are one incident, `HTTPStatusError` another.

### `[[ship.parse]]`: a log of another shape

Not needed for JSON lines (`level`/`severity`/`lvl` and `message`/`msg`), a level word among the
first words (`2026-11-21 10:00:00 ERROR …`), `[error]`, logfmt `level=error`, .NET (`fail:`),
Next.js (`⨯`), Python tracebacks, bare exceptions (`TypeError: …`) or Go panics.

```toml
[[ship.parse]]
sources = ["shop-db"]               # as written under logs; default ["*"]
format = "text"
pattern = '^\S+ \S+ \[\d+\] (?P<level>[A-Z]+):\s+(?P<message>.*)$'     # level required, message optional

[[ship.parse]]
sources = ["shop-api"]
format = "json"
level_key = "lvl"                   # default "level"
message_key = "text"                # default "message"
```

Errors: error, err, fail, failed, crit, critical, fatal, panic, alert, emerg, severe, or a number
≥ 50. Warnings: warn, warning, or ≥ 40. The first rule naming the source wins; a line it does not
match falls back to the built-in shapes.

### `restart = true`

The watch runs `docker start <container>` only when all of this holds:

- it has itself seen the container running;
- it is `exited` with a code that is not 0, 130 or 143, and not 137 unless Docker says the kernel
  killed it for memory;
- Docker's event log shows nobody asked to stop or kill it (if Docker cannot be asked: no start);
- Docker has no restart policy for it (with one, Docker is in charge);
- it has been down for two passes;
- fewer than three starts were made for it in the last 24 hours.

Each start, and giving up, is an event in `status` and a message to the notifiers.

## `[notify]`

All optional; several can be on at once. Each value may instead be a line `NAME=value` in
`~/.mothership/secrets.env` (mode 600); the config wins where both have one.

| Key | Value | In `secrets.env` |
|---|---|---|
| `ntfy` | `"https://ntfy.sh/your-topic"` (any ntfy server), or `{ url = "...", token = "tk_..." }` for a protected topic | `NTFY`, `NTFY_TOKEN` |
| `discord` | a webhook URL (channel settings → Integrations → Webhooks). Only an alarm pings | `DISCORD` |
| `slack` | an incoming webhook URL; anything speaking Slack's format (Mattermost) works | `SLACK` |
| `telegram` | `{ token = "123456:ABC...", chat = "123456789" }`: the token from @BotFather; the chat number from `https://api.telegram.org/bot<token>/getUpdates` after you write to the bot | `TELEGRAM_TOKEN`, `TELEGRAM_CHAT` |
| `email` | `{ smtp = "smtp.example.com", user = "...", to = "..." }`; also `port` (587, STARTTLS; or 465), `password`, `from` (default `user`); `to` may be a list. Nothing is sent unencrypted | `SMTP_PASSWORD` |
| `webhook` | a URL; gets a JSON POST `{"source": "mothership", "level": 1, "text": "..."}` | `WEBHOOK` |

## `[budget]`

What the crew may spend. Nothing is spent in watch mode. `./mothership usage` shows where it stands.

| Key | Default | Meaning |
|---|---|---|
| `day_usd` | 4.0 (8.0 in full mode) | A day's dollars, from midnight on your clock |
| `week_usd` | 15.0 (30.0 in full mode) | A week's, from Monday. Used up: only S1 incidents are investigated |
| `s1_reserve_usd` | 1.0 | Kept back for S1: anything else stops at `day_usd` minus this |
| `run_usd` | 0.40 | The most one investigation may cost (0.05 to 5). A run that dies, times out or reports no cost is charged this |
| `engineer_usd` | 2.00 | The most one Engineer run may cost (0.5 to 10). Always charged in full |
| `gunner_usd` | 0.50 | The most one review may cost (0.05 to 5) |

A fix is at most two Engineer runs and two reviews; with the full-mode defaults that fits in a day
beside the S1 reserve. A run's cost is the agent program's own figure. With a subscription token
no money changes hands per run: the dollars are an estimate, and the caps limit how much of your
subscription the crew uses.

## `[crew]`

| Key | Default | Meaning |
|---|---|---|
| `model` | `"sonnet"` | `"sonnet"`, `"opus"`, `"haiku"` (the newest of each), or a full model name |
| `bubblewrap` | `true` | The Engineer's shell runs inside bubblewrap, so it cannot read the model credential; if bubblewrap does not work the run stops. `false` is written by `./mothership claude --fixes` only after you said yes ([SECURITY.md](SECURITY.md#without-bubblewrap)) |

## `[page]`

| Key | Values | Meaning |
|---|---|---|
| `enabled` | `true` (default) / `false` | `false`: no page and no `POST /alert` |
| `port` | 1024–65535, default `7373` | |
| `listen` | `"127.0.0.1"` (default), `"0.0.0.0"` or an address of the machine | Anything but the default is plain HTTP on your network; `doctor` says so |
| `hosts` | names, like `["ship.example"]` | Names the page answers to besides addresses, `localhost` and the machine's name. Needed behind a reverse proxy |

`port` and `listen` are read when the watch starts (`./mothership up` again after a change).

## Not in the config

Constants in the code, on purpose: a pass a minute; 2,000 lines and 2 MB per source per pass;
five new incidents per ship per pass (more fold into one); three alarms an hour, one per incident
every six hours; ten evidence lines per incident; events kept 30 days. The crew: one run at a
time; the Lookout 15 turns and 20 minutes, the Engineer 60 turns and 30 minutes (then 10 for the
tests), the Gunner 20 turns and 15 minutes; one look per incident per day; an S3 batch of five per
ship per hour, none between 23 and 07; two Engineer–Gunner rounds per fix; three crew changes open
at once.

The GitHub token is not in the config: `./mothership claude --fixes` puts it in `secrets.env` as
`GITHUB_TOKEN` (fine-grained only).
