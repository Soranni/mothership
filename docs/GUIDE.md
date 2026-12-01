# Guide

Install, run and use Mothership. Every setting is in [CONFIG.md](CONFIG.md); how it is kept safe
is in [SECURITY.md](SECURITY.md).

## Where to run it

On the machine your apps run on. Mothership reads their logs there (Docker, journald, files) and
never over the network, so it watches nothing on another machine. And it only watches while that
machine is on: a laptop that sleeps misses what happens meanwhile and sends no alarm.

| Your apps run on | Mothership |
|---|---|
| **A server or VPS** (Linux with systemd) | Everything: the watch as a service, the page, alarms, and the crew (`mothership claude`) |
| **Your own PC, Linux** | The same, while the PC is on. Fine for apps you run locally; for apps others use, run it on their server |
| **Your Mac** | The watch and the page, in a terminal (`mothership run`; no service, it stops with the terminal). Docker apps and log files. No crew: it needs Linux with systemd |
| **Windows** | Not natively. Inside WSL 2 (Ubuntu) it is Linux; not yet tested there |
| **Elsewhere** (another server, a cloud service) | Install it on that server. A platform without a shell of yours (Vercel, Heroku and the like): not supported |

Just looking needs nothing of the kind: `mothership demo` shows the page with a made-up fleet on
a Mac as well as Linux (on Windows, inside WSL).

## Step by step

**1. Get it.** Python 3.11 or newer and git. `mothership demo` shows the page with a
made-up fleet on `127.0.0.1:7374` and reads nothing on the machine.

```
curl -fsSL https://raw.githubusercontent.com/Soranni/mothership/main/install.sh | sh
```

It clones into `~/.local/share/mothership` and links `~/.local/bin/mothership` (as you, never
root; run again to update, `sh install.sh --uninstall` to remove). Or by hand:
`git clone https://github.com/Soranni/mothership && cd mothership`, then `./mothership` for `mothership`.

**2. `mothership init`.** It finds the running Docker containers and systemd services, proposes a
ship per Compose project, container or service (you pick which to watch: a machine often runs apps that are not for Mothership), writes `~/.mothership/mothership.toml` with comments, and asks where alarms go:

```
Found 3 ships from the running Docker containers and services:
  blog       blog, blog-db, repo /srv/blog
  shop       shop-api-1, shop-db-1, shop-web-1, repo /srv/shop
  shop-test  shop-test-api-1, a copy of shop

Where should alarms go? (`./mothership status` always shows them; this is for your phone.)
  1 ntfy   2 Discord   3 Slack   4 Telegram   5 a webhook of your own   Enter: nowhere for now
```

Every ship gets weight `medium` (a test copy `low`); set the ones that must not break to `high`.
A service is proposed when its program or working folder is under `/opt`, `/srv`, `/home`,
`/usr/local` or `/var/www` and it is not one of the system's own; others (nginx from the
distribution, say) and plain log files are added by hand ([the config](#the-config)).

**3. Start the watch.** On Linux with systemd, `init` offers to install the service (sudo once; the
watch runs as you, never as root). Later: `./mothership up` (`--user`: a user unit, no sudo).
`init --service` starts it without asking, `init --no-service` only prints the command. On macOS
there is no service: `./mothership run` in a terminal is the watch.

**4. Look.** `./mothership status` in the terminal, or the ship page (`./mothership page` prints
its address and a login link). Every app is a docked ship; an S1 alarm goes to your phone and
waits on the bridge.

![The ship page during an alarm: shop's database is down, two incidents wait for you](img/guide-page.png)

Click the radar for the open incidents, worst first; click one for its case.

<img src="img/guide-radar.png" width="360" alt="The radar: five open incidents from S2 to S4, each with Close, Close as fixed and Ignore">

**5. Optional: the Lookout.** `./mothership claude` connects your own Claude. A sandboxed,
read-only agent then investigates serious incidents and writes its verdict into the case and to
your notifiers. [Below](#connecting-claude-the-lookout).

<img src="img/guide-incident.png" width="360" alt="An incident's case with the Lookout's verdict: the cause, its confidence, what you need to do, the evidence lines">

**6. Optional: fixes.** `./mothership claude --fixes` adds a GitHub token. For an incident the
Lookout judged fixable, `./mothership fix 12` (or Fix it on the page) has the Engineer write the
fix; the Gunner reviews it, and only then is a pull request opened for you to merge.
[Below](#fixes-the-engineer-and-the-gunner).

<img src="img/guide-bridge.png" width="360" alt="The bridge: a pull request the Gunner approved, waiting for you">

`./mothership doctor` checks everything at any time and says how to fix what it finds.

## The commands

```
./mothership init                the config, then the service (asks; --service, --no-service, --user, --yes)
./mothership status              ships, open incidents, the latest events, the notifiers
./mothership incidents [ship]    the open incidents, worst first (--all: also S4 and closed ones)
./mothership incident 12         one incident: evidence, counts per hour, what was done
./mothership close 12            dealt with (--fixed: if it comes back, tell me loudly)
./mothership ignore 12           noise: still counted, never raised (reopen 12 takes it back)
./mothership alert shop down "the health check got no answer"     raise an incident from a script
./mothership doctor [--send]     check everything (--send: a test message through every notifier)
./mothership run                 the watch in this terminal  ·  watch --once: one pass
./mothership up | down           start or stop the service
./mothership page                the page's address, login link and alert secret (--new: new ones)
./mothership demo                the page with a made-up fleet (--port, --speed)
./mothership claude              connect your Claude, turn on the Lookout (--dry-run, --off, --remove, --yes)
./mothership claude --fixes      let the crew write fixes as pull requests (--dry-run, --off)
./mothership fix 12              the Engineer may write a fix for incident 12
./mothership testenv shop        a Python test environment for the crew (--req, --add, --check, --dry-run)
./mothership stop | start        halt and resume all agent work
./mothership usage               what the crew spent and may spend
```

Every command has `--help`. `alert` lets a tool you already trust (a cron job, an uptime check, a
CI run) raise an incident; its text is treated like a log line.

## The ship page

Served by the watch (`up` or `run`) on `http://127.0.0.1:7373`, this machine only. From your
laptop: `ssh -L 7373:127.0.0.1:7373 you@server`, then open the login link. Tailscale or a reverse
proxy with TLS work too (`listen`, `hosts` in [CONFIG.md](CONFIG.md#page)); the page has no TLS of
its own, so do not open it on a network you do not trust.

- **Login.** The link carries a token once; the browser keeps a cookie for 30 days.
  `./mothership page --new` logs every browser out. Where there is no address bar, paste the
  whole link into the field on the login page.
- **On your phone.** The phone needs a way in; Tailscale is the easy one. On the server,
  `sudo tailscale serve --bg --https=7373 http://127.0.0.1:7373` puts the page on
  `https://<machine>.<tailnet>.ts.net:7373` for your tailnet only (HTTPS on in the Tailscale admin);
  add that name to `[page] hosts`. Open it on the phone, then **iPhone:** Safari → Share → Add to
  Home Screen; **Android:** Chrome → ⋮ → Install app. It opens full screen with its own icon; the
  first time, paste the login link from `./mothership page` into the field it shows.
- **Ships.** Green: running. Yellow: the checkout (`repo`) is behind its upstream, as of the last
  fetch (Mothership never fetches). Red: a container or unit is down or unhealthy. Squares over a
  ship are its open incidents; a test copy (`copy_of`) hangs on the ship it copies.
- **Rooms.** Sensors (the watch's health), Radar (open incidents), Comms (notifiers), Hold (closed
  this week), Repair bay (restarts), Airlock (alerts in), Flight recorder (the ledger), Engine room
  (load, memory, disk), Bridge (what waits for you), Bunks (the crew).
- **An incident** opens as a case. Its buttons do what the commands do: Close, Close as fixed,
  Ignore, Open again, and Fix it when fixes are on.

### Alerts over HTTP

```
curl -H 'Authorization: Bearer <alert secret>' \
     -d ship=shop -d level=down -d 'text=the health check got no answer' \
     http://127.0.0.1:7373/alert
```

`./mothership page` shows the secret. `level` is `down`, `error` or `warning`; the body may be a
form or JSON, and the secret may be the field `secret` for a tool that cannot set a header. The
answer is `{"ok": true, "incident": 12, "level": 1}`; 30 alerts a minute are taken. The alert
secret cannot open the page.

## The config

One file, `~/.mothership/mothership.toml`. A complete example:

```toml
mode = "watch"                    # set by ./mothership claude, not by hand
timezone = "Europe/Berlin"          # optional; default: the machine's

[[ship]]
name = "shop"
weight = "high"                   # high | medium | low
logs = { docker = ["shop-api", "shop-web"] }        # and/or journald = ["shop.service"], files = ["/var/log/shop/*.log"]
web = { caddy = "/var/log/caddy/access.log", host = "shop.example" }    # optional: bursts of 5xx answers
repo = "/srv/shop"                # optional: the checkout, for the crew
restart = true                    # optional: start a crashed container again, 3 times a day at most
critical_words = ["payment", "login"]

[[ship]]
name = "shop-test"
weight = "low"
copy_of = "shop"
logs = { docker = ["shop-test-api"] }

[notify]
ntfy = "https://ntfy.sh/a-name-nobody-can-guess"
```

Most logs need nothing more: JSON lines, a level word near the start, `[error]`, `level=error`,
.NET, Python tracebacks and bare exceptions are understood as they are. Noise rules, grouping
and other log shapes: [CONFIG.md](CONFIG.md). The watch reads the file again on every pass, so an edit needs no
restart.

`restart = true` is the only thing Mothership ever does to a running system, and only for a crash
nobody asked for ([the conditions](CONFIG.md#restart--true)).

## Notifiers

ntfy, Discord, Slack, Telegram, e-mail or a webhook; several at once, or none. They get the S1
alarm at once, restarts, crew reports, and a morning summary (once a day, between 07 and 10).
`init` sets up one; the keys for all of them are in [CONFIG.md](CONFIG.md#notify).
`./mothership doctor --send` tries each one.

## Connecting Claude: the Lookout

Optional. It needs Linux with systemd, sudo, and a credential of your own:

```
./mothership claude --dry-run    every step and command, nothing run
./mothership claude              do it
```

It asks for a **subscription token** (`claude setup-token` on your own computer) or an **API key**
from console.anthropic.com. The API key is the route Anthropic documents for automated use;
whether your subscription's terms cover an unattended agent is yours to check. Then, with sudo and
saying why each time, it makes a sandbox user, a root-owned copy of the runner and of Claude Code,
and a systemd unit that is the sandbox. Last it runs a **drill**: a made-up incident through the
real sandbox, with its verdict and cost. Only if the drill works is `mode = "lookout"` written.

**What it does.** An S1 or S2 incident is investigated once a day at most; S3 incidents in
batches of five per ship, once an hour, by day. One run at a time. The agent reads a folder of
text files about the incident and a copy of the ship's code (if `repo` is set). It cannot run a
command, change a file, reach your network or restart anything.

**A report** (to your notifiers, and in `status`):

```
Lookout report – shop #12: S2 (as the watch had it), confidence high.
What happened: Saving an order fails when the cart holds a product that was deleted.
Cause: a bug in the app's own code. (app/orders.py:118)
Who notices: the app's users. Can a code change fix it: yes, a small one.
For you to do: 1. Decide whether carts should drop deleted products.
```

The Lookout may change an incident's level (never below an S1 the watch's own table found; a
lowering is always told) and propose a noise rule (nothing is muted until you accept it).

**Budget.** $4 a day and $15 a week by default ([CONFIG.md](CONFIG.md#budget)).
`./mothership usage` shows what was spent and what is left. When your subscription's or key's own
limit says no, the crew waits and says so once.

**Stopping it.** `./mothership stop` starts no new run until `./mothership start` (a running one
ends within 25 minutes; `sudo systemctl stop 'mothership-run@*'` ends it now).
`./mothership claude --off` goes back to watch mode and keeps the sandbox; `--remove` takes the
sandbox, the credential and the user away (then revoke the credential where you made it).

## Fixes: the Engineer and the Gunner

Optional, after the Lookout. Whole fixes have run on a real server with every part of the sandbox
in place; [SECURITY.md, «Tested for real»](SECURITY.md#tested-for-real) says what was checked, and
`python3 tools/realcheck.py` checks the sandbox on your own machine.

```
./mothership claude --fixes --dry-run
./mothership claude --fixes
```

It asks for a **fine-grained GitHub token**: Settings → Developer settings → Fine-grained tokens,
only your ships' repositories, permissions Contents and Pull requests, both "Read and write".
Nothing else. It tries the token on each ship with a `repo`, checks each repository's CI (below),
installs **bubblewrap** and **socat** for the Engineer's shell (and, on Ubuntu 23.10 and later, an AppArmor
profile it needs), and sets `mode = "full"`. If bubblewrap does not work it says what is weaker
without it and goes on only if you say so. The token is kept in your `secrets.env`, never where a
run can read it.

**How a fix goes.**

1. You say go on an incident the Lookout judged fixable: `./mothership fix 12` or Fix it on the
   page (`fixes = "auto"` on a ship: by itself, for a confident verdict).
2. **The Engineer** gets a copy of the committed code and the case, and a shell with no network
   but the model's API. It writes a failing test, fixes the cause, runs the tests.
3. **Mothership** takes the change as a patch, runs the ship's `test` on it in a sealed unit (no
   network but its own loopback, so a test may start a local server), checks the patch (plain
   text edits, at most 20 files, no CI, deploy, install, hook or secret file) and the CI guard.
4. **The Gunner** reviews the diff. On changes the Engineer gets one more round. Only on approve
   does Mothership commit as you, push `crew/<incident>-<run>` and open the pull request;
   otherwise the change stays in `~/.mothership/fixes/<incident>.diff`.
5. You get a note with the link. Merging and deploying are yours.

### Tests that need packages

The tests run on a clean copy of the code with no network, so what they import must already be
there. Give the ship a **test environment**: a folder whose `bin/` comes first on `PATH` (and
`$TEST_ENV` names it) for the Engineer's shell and the tests, which the crew may use but never
change.

**Python:**

```
./mothership testenv shop --req requirements.txt --req requirements-dev.txt
```

It reads those files from the checkout's last commit (each line a plain `name==version`: no
option, URL or range), builds a virtualenv as root at
`/usr/local/lib/mothership-crew/envs/shop` (wheels only, from PyPI), takes pip out, makes it
root's and read-only, runs the ship's `test` once the way the crew does, and tells you the line
for the config: `test_env = "/usr/local/lib/mothership-crew/envs/shop"`. Run it again when a
requirement changes; a fix may never change a manifest or lock file itself.

**Anything else** (Node, Go, Ruby …): build the folder yourself, as root, and name it in
`test_env`. Every file must be root's (or yours), not writable by group or others, with a `bin/`
and no link that leaves it; not under `/home`, `/opt`, `/srv` or `/tmp`, which the crew cannot
see. Before every fix it is checked, and a fix stops (at no cost) if it is not sound. Node, for
example:

```
sudo mkdir -p /usr/local/lib/mothership-crew/envs/web/bin && cd /usr/local/lib/mothership-crew/envs/web
sudo cp /srv/web/package.json /srv/web/package-lock.json . && sudo npm ci --ignore-scripts
sudo chown -R root:root . && sudo chmod -R a-w,a+rX .
```

with `test = "ln -s $TEST_ENV/node_modules node_modules && npx vitest run"` (`node_modules` is in
the repository's `.gitignore`, so the link is never part of a patch). `./mothership testenv web
--check` runs the tests with it the way the crew will.

### The CI guard

A branch an agent wrote must not run on your own CI runners. Before every push Mothership reads
the workflows of the commit and of the target branch, and refuses unless every job has:

```yaml
jobs:
  test:
    if: ${{ !startsWith(github.head_ref || github.ref_name, 'crew/') }}
    runs-on: [self-hosted]
```

The condition may be joined to others with `&&`, never `||`. A workflow started by `workflow_run`,
`check_run`, `check_suite`, `status` or `repository_dispatch` is refused whatever it says. A
repository without workflows passes. `doctor` names every workflow that would be refused.

**Auto-merge** (`auto_merge = true` per ship, off by default) lets Mothership merge a crew pull
request when the Gunner approved it, the tests passed and at least one real check passed. Read
[SECURITY.md](SECURITY.md#auto-merge) before turning it on.

**Cost.** An Engineer run is charged its whole limit ($2.00), a review up to $0.50; in full mode
the defaults are $8 a day and $30 a week.

**Stopping it.** `./mothership claude --fixes --off` goes back to the Lookout alone (open pull
requests stay). Delete `GITHUB_TOKEN` from `secrets.env` and revoke it at GitHub when done.

## Updating and removing

Update: `git pull`, then `./mothership up` (restarts the service on the new code); with the
Lookout on, `./mothership claude --yes` (renews root's copy of the runner); with fixes on,
`./mothership claude --fixes --yes` too. `doctor` says when the copy is stale.

Remove: with the Lookout set up, first `./mothership claude --remove`. Then `./mothership down`,
delete the unit file (`/etc/systemd/system/mothership.service` or
`~/.config/systemd/user/mothership.service`), the folder `~/.mothership` and the clone. Nothing
else was touched.

## Troubleshooting

- **Anything wrong:** `./mothership doctor` names it and the command that fixes it.
- **No messages arrive:** `./mothership doctor --send`. Only S1 alarms, restarts, crew reports and
  the morning summary are sent; the rest is in `status` and on the page.
- **A container or unit is not read:** the user running the watch needs the `docker` group, or
  `systemd-journal` for journald.
- **The page does not answer:** it runs inside the watch (`up` or `run`); `[page] enabled`,
  `port` and `listen` are read only when the watch starts.
- **The drill fails:** run `./mothership claude` again; it repairs what is missing. A crew that
  stopped itself shows STOPPED in `status` and told your notifiers why; `./mothership start` after
  you have looked.
- **No pull request after a fix:** the tests failed, the patch or the CI guard was refused, or the
  Gunner did not approve. `./mothership incident <id>` says which. Tests that fail for a missing
  package need a [test environment](#tests-that-need-packages).
