# Mothership

A watch for the apps you run yourself. It reads their logs every minute and tells you what is
actually wrong: one incident per cause, sorted by how much it matters.

<img src="docs/img/ship.avif" width="880" alt="The ship page: a mothership with a docked ship per app, the watch walking its round, the crew investigating an incident and writing its fix">

```
curl -fsSL https://raw.githubusercontent.com/Soranni/mothership/main/install.sh | sh
mothership init        # finds your apps (Docker, systemd), writes the config, starts the watch
mothership status      # what it sees, in the terminal
```

Python 3.11 or newer and git. The script needs no root: it clones into your home folder and adds
the `mothership` command (`--uninstall` removes it). `mothership demo` shows the page above with a
made-up fleet, without reading anything real. Step by step, with pictures: [the guide](docs/GUIDE.md).
It runs on the machine your apps run on: a Linux server gets everything, a Mac the watch and the
page ([where to run it](docs/GUIDE.md#where-to-run-it)).

- **One incident per cause.** The same error with other numbers is counted, not repeated.
- **Levels, S1 to S4,** by how much the app matters. Only S1 reaches your phone.
- **Small incidents close themselves** when the cause is gone.
- **Any app:** Docker, systemd services or plain log files.
- **Any channel, or none:** ntfy, Discord, Slack, Telegram, e-mail, a webhook.

**Claude is optional.**

- **Without it** you have all of the above and the ship page: no AI, no account, and nothing
  leaves the machine but the alarms you ask for.
- **`mothership claude`** adds the Lookout: your own Claude, sandboxed and read-only, investigates
  S1 and S2 incidents (S3 in hourly batches, by day) and writes a verdict: what happened, why,
  what to do. Linux with systemd, your own subscription token or API key, and a budget ($4 a day,
  $15 a week unless you set another).
- **`mothership claude --fixes`** adds the Engineer, who writes the fix with a test, and the
  Gunner, who reviews it before anything is pushed; only then is it a pull request. The app's
  tests run in a sealed step of their own, with the packages from its test environment
  (`mothership testenv <ship>`). You merge; auto-merge is per ship and off by default.
  `mothership fixes auto` lets a sure verdict start the fix by itself.

![The crew as the ship page draws them, each with its job: the Watch, the Lookout, the Engineer, the Gunner; below, ideas not built yet: a Tester, a Navigator, a Quartermaster, a Medic](docs/img/crew.png)

Something not working? `mothership doctor` says what, and how to fix it.

<img src="docs/img/ship-panel.png" width="420" alt="A ship's panel: its containers, the commit it runs, its open incidents">

**The ship page** is all of it as a picture, on `127.0.0.1:7373` behind a login link (`mothership page`).

## Commands

`mothership <command> --help` says more about each one.

**Setting up**

| Command | What it does |
|---|---|
| `mothership init` | Finds your apps (Docker, systemd), lets you pick which to watch, writes the config and offers to start the watch |
| `mothership doctor` | Checks everything and says how to fix what is wrong (`--send`: also a test message to every notifier) |
| `mothership up` | Starts the watch as a service that survives a reboot (`--user`: without sudo) |
| `mothership down` | Stops the service; nothing is deleted |
| `mothership run` | Runs the watch in this terminal until Ctrl-C (the way on macOS) |
| `mothership watch --once` | One pass, then out: for trying it, or a cron job of your own |
| `mothership demo` | Shows the ship page with a made-up fleet; installs and reads nothing |
| `mothership version` | Prints the version |

**Every day**

| Command | What it does |
|---|---|
| `mothership status` | What the watch sees now: ships, open incidents, the latest events |
| `mothership page` | Where the ship page is, and the link that logs you in (`--new`: a new link, every earlier login shut out) |
| `mothership incidents [ship]` | The open incidents, worst first (`--all`: also closed, quiet and ignored ones) |
| `mothership incident <id>` | One incident: its evidence, its counts, the verdict, the fix |
| `mothership close <id>` | It is dealt with (`--fixed`: tell me loudly if it comes back) |
| `mothership ignore <id>` | It is noise: still counted, never raised again |
| `mothership reopen <id>` | Opens a closed or ignored incident again |
| `mothership alert <ship> <down\|error\|warning> <text>` | Raises an incident from a script or a cron job |

**The crew (optional, your own Claude)**

| Command | What it does |
|---|---|
| `mothership claude` | Connects your Claude and turns on the Lookout, after a harmless test run (`--dry-run`: only show the steps) |
| `mothership claude --fixes` | Adds the Engineer and the Gunner: fixes as pull requests |
| `mothership claude --fixes --off` | Back to the Lookout alone |
| `mothership claude --off` | Back to the watch alone; the sandbox stays |
| `mothership claude --remove` | Takes the sandbox, the credential and its user away |
| `mothership fix <id>` | Lets the Engineer write a fix for an incident the Lookout judged fixable |
| `mothership fixes <auto\|ask\|off> [ship…]` | How fixes start, for every ship or the ones named: by themselves, when you say so, or never |
| `mothership testenv <ship>` | Builds the packages a ship's tests need, read-only, for the Engineer and the sealed test run |
| `mothership usage` | What the crew has spent and may spend: today, this week |
| `mothership stop` | No new agent run starts from this moment |
| `mothership start` | Lets the crew go on after `stop`, or after it stopped itself |

`python3 tools/realcheck.py` (in the clone) tries to break the crew's sandbox on your own machine and says what held.

Apache License 2.0 ([LICENSE](LICENSE)). More: [guide](docs/GUIDE.md) · [every setting](docs/CONFIG.md) · [security](docs/SECURITY.md) · [design](docs/DESIGN.md)
