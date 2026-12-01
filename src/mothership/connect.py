"""`./mothership claude`: connects the owner's own Claude and turns the Lookout on, in one command.

It says what it will do before each step that needs root, shows every command, and can be run
again at any time (after an update, to change the credential, to repair what `doctor` found).
`--dry-run` prints every step and command and runs none of them. The Lookout is turned on only
after one harmless test investigation, a drill, has gone the whole way: a made-up incident, a real
sandboxed run, a checked verdict.

    ./mothership claude            set up, drill, turn on
    ./mothership claude --off      back to watch mode (everything stays in place)
    ./mothership claude --remove   take the sandbox, the credential and the user away

The credential is read without echo, checked for its shape, and written by `sudo tee` from this
program's memory straight into a file only root reads. It is never printed, logged, put on a
command line or in an error, and it is not kept in the owner's own secrets.env: the runs are
another user, who gets it from systemd.
"""

import getpass
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from . import clerk, config, crew, ledger, runner, sandbox, service, watch

SHAPES = {"1": ("CLAUDE_CODE_OAUTH_TOKEN", re.compile(r"^sk-ant-oat\d{2}-[A-Za-z0-9_-]{40,400}$"), "a subscription token"),
          "2": ("ANTHROPIC_API_KEY", re.compile(r"^sk-ant-(?!oat)[a-z]{2,6}\d{2}-[A-Za-z0-9_-]{40,400}$"), "an API key")}
DRILL_WAIT = 300           # seconds the drill may take: a minute for the timer, the rest for the run
DRILL_LINES = ("DRILL 2026-01-01 12:00:00 ERROR checkout | made-up line 1 of 2, written by Mothership's own setup to test the Lookout",
               "DRILL 2026-01-01 12:00:05 ERROR checkout | made-up line 2 of 2: nothing is wrong on this machine")
NOT_HERE = ("The crew needs Linux with systemd: an agent run is sandboxed by a systemd unit, and this machine has none.\n"
            "The watch works here as it is:  ./mothership run\n"
            "To read what the setup would do on a Linux machine:  ./mothership claude --dry-run")
ABOUT = """\
This connects your own Claude to Mothership and turns on the Lookout: when the watch finds a
serious incident (S1 or S2; small ones in an hourly batch), a sandboxed agent reads the case and
reports what happened and why. It can only read: no shell, no way to change, restart or deploy
anything, and no network but the model's API.

What happens now, in order:
  1. you choose a credential and paste it (it is not shown);
  2. with sudo, saying why each time: the sandbox user, the folders, the runner, the agent
     program, the run's systemd unit, the credential's file;
  3. one harmless test investigation of a made-up incident, to see the whole way works, and what it cost;
  4. only if that worked: mode = "lookout" in your config.
"""
CHOICE = """\
Which credential should the runs use?
  1  A subscription token (Pro, Max, Team). On your own computer run:  claude setup-token
     and paste what it prints. Runs draw on the same limits as your own use of Claude.
  2  An API key from console.anthropic.com. Billed per use. This is the route Anthropic
     documents for automated use.
Whether a subscription's terms allow an unattended agent like this one is for you to check with
Anthropic's terms: Mothership offers both and decides nothing for you."""


class Quiet:
    """The outside world with the notifiers taken away: the drill's report is shown here, not sent."""

    def __init__(self, out):
        self._out = out

    def __getattr__(self, name):
        return getattr(self._out, name)

    def send(self, text, level):
        return []


def sudo(command: list[str]) -> list[str]:
    """The command as root runs it: through sudo, or as it is when we already are root."""
    if os.geteuid() != 0:
        return ["sudo", *command]
    return command[1:] if command[0] == "-H" else command


def shown(command: list[str]) -> str:
    return "    $ sudo " + " ".join(command)


def do(out, say, commands: list[list[str]], dry: bool) -> bool:
    for command in commands:
        say(shown(command))
        if not dry and out.interactive(sudo(command)) != 0:
            say("  That command failed. Nothing after it was done; when it is put right, run `./mothership claude` again.")
            return False
    return True


def set_mode(folder: Path, mode: str) -> None:
    """Writes mode = "<mode>" into the config, where the line is or at the top, and nothing else."""
    path = folder / config.FILE
    before = path.read_text()
    line = f'mode = "{mode}"'
    head, bracket, rest = before.partition("\n[")
    if re.search(r"(?m)^mode\s*=.*$", head):
        head = re.sub(r"(?m)^mode\s*=\s*(\"[^\"\n]*\"|'[^'\n]*')", line, head, count=1)
    else:
        head = line + "\n" + head
    path.write_text(head + bracket + rest)
    try:
        if config.load(folder)["mode"] != mode:
            raise config.ConfigError(["the mode line could not be changed"])
    except config.ConfigError:
        path.write_text(before)
        raise


def agent_sound(out) -> bool:
    """The agent program is in its place and root's alone."""
    try:
        runner.find_agent(out.place.agent, owner=out.root)
        return True
    except RuntimeError:
        return False


def credential_sound(out) -> bool:
    """The credential's file is a file of root's that nobody else reads, and not empty. (Its value cannot be read from here.)"""
    try:
        st = os.lstat(out.place.credential)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_uid == out.root and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size >= 20


def ask_credential(ask, secret, say) -> tuple[str, str] | None:
    """(the variable's name, the value), or None when none was given. The value is never said back."""
    say(CHOICE)
    choice = ask("1 or 2 (Enter stops here): ").strip()
    if choice not in SHAPES:
        return None
    name, shape, what = SHAPES[choice]
    other = SHAPES["2" if choice == "1" else "1"]
    for _ in range(3):
        value = secret(f"Paste {what} (it is not shown): ").strip().strip("\"'")
        if shape.match(value):
            return name, value
        if not value:
            return None
        say(f"  That does not look like {what}" + (f"; it looks like {other[2]} (choice {'2' if choice == '1' else '1'})"
            if other[1].match(value) else " (they start with sk-ant-)") + ". Nothing was stored; try again, or Enter to stop.")
    return None


# ---------------------------------------------------------------- the drill

def drill(folder: Path, out, say) -> tuple[bool, float]:
    """One made-up incident through the real sandbox, in a scratch ledger: (it worked, what it cost).
    The watch's lock is held meanwhile, so the watch's own clerk does not tidy the drill's files away."""
    held = watch.lock(folder / "watch.lock", wait=90)
    if held is None:
        say("  The watch has held its lock for over 90 seconds; try again in a moment.")
        return False, 0.0
    scratch = Path(tempfile.mkdtemp(prefix="drill-", dir=folder))
    real = ledger.connect(folder / "ledger.db")
    db = ledger.connect(scratch / "ledger.db")
    try:
        if real.execute("select 1 from runs where state in ('queued', 'running')").fetchone():
            say("  An investigation is going right now; try again when it has finished (./mothership usage).")
            return False, 0.0
        now = out.now()
        cfg, _ = config.check({"mode": "lookout", "timezone": "UTC", "ship": [{"name": "drill", "weight": "low"}]})
        cfg["budget"] = dict(config.load(folder)["budget"])
        cfg["crew"] = config.load(folder)["crew"]
        db.execute("insert into incidents (ship, fingerprint, kind, title, level, first_seen, last_seen, count, updated) "
                   "values ('drill', 'drill', 'alert', 'DRILL: a made-up error, written by the setup to test the Lookout', 3, ?, ?, 2, ?)",
                   (now - 300, now - 60, now))
        for n, line in enumerate(DRILL_LINES):
            db.execute("insert into samples (incident_id, ts, source, line) values (1, ?, 'drill', ?)", (now - 300 + n * 240, line))
        db.execute("insert into wakes (incident_id, at, level, action, reason) values (1, ?, 3, 'lookout', 'the setup''s drill')", (now,))
        ctx = clerk.Ctx(db, Quiet(out), cfg, scratch, now)
        run = clerk.queue(ctx, "lookout", "drill", [1], drill=True)
        db.commit()
        if run is None:
            say(f"  The results folder ({out.place.results}) could not be emptied, so no run was started.")
            return False, 0.0
        say("  The job is queued. The run's timer looks for one every minute; a run takes a minute or two…")
        waited = 0
        while waited < DRILL_WAIT:
            out.sleep(5)
            waited += 5
            ctx.now = out.now()
            clerk.sweep(ctx)
            clerk.take_results(ctx)
            db.commit()
            row = db.execute("select * from runs where id = ?", (run,)).fetchone()
            if row["state"] not in ("queued", "running"):
                break
        row = db.execute("select * from runs where id = ?", (run,)).fetchone()
        inc = db.execute("select * from incidents where id = 1").fetchone()
        real.execute("insert into runs (role, ship, state, created, started, ended, turns, cost_usd, model, result) "
                     "values ('lookout', 'drill', ?, ?, ?, ?, ?, ?, ?, '{\"job\": {\"drill\": true}}')",
                     (row["state"] if row["state"] in ("done", "failed", "refused") else "failed", row["created"], row["started"],
                      row["ended"] or ctx.now, row["turns"], row["cost_usd"], row["model"]))
        ledger.event(real, "crew", f"The setup's drill: {row['state']}, ${row['cost_usd']:.2f}", at=ctx.now)
        real.commit()
        if row["state"] == "done":
            say(f"  It worked. The Lookout's verdict on the made-up incident, checked by the clerk:")
            if inc["class"]:
                say(f"    class {inc['class']}, confidence {inc['confidence']}, level S{inc['level']}, fixable {inc['fixable']}")
                say(f"    cause, in its words: {inc['cause'][:300]}")
            else:
                said = db.execute("select text from events where incident_id = 1 and text like 'the Lookout could not tell%' "
                                  "order by id desc").fetchone()
                words = said[0] if said else ""
                if "permission denied" in words.lower() or "could not read" in words.lower():
                    say(f"  The run worked, but the Lookout could not read its case: {words[:300]}")
                    say("  That is a fault in the sandbox's folders, not in your Claude. `./mothership doctor` checks them.")
                    return False, row["cost_usd"]
                say(f"    it could not tell, which for two made-up lines is a fair answer: {words[:240]}")
            say(f"  Cost: ${row['cost_usd']:.2f}, {row['turns']} turns, model {row['model'] or 'not named'}.")
            return True, row["cost_usd"]
        why = db.execute("select text from events where kind = 'run-end' order by id desc").fetchone()
        if row["state"] == "queued":
            say("  No run started within five minutes. `systemctl status mothership-run@lookout.timer` and "
                "`journalctl -u mothership-run@lookout -n 30` say why.")
        elif row["state"] == "running":
            say("  The run did not finish within five minutes. `journalctl -u mothership-run@lookout -n 30` shows it.")
        else:
            say(f"  The drill did not work: {why[0] if why else row['state']}.")
            say("  `journalctl -u mothership-run@lookout -n 30` has the run's own words.")
        return False, row["cost_usd"]
    finally:
        db.close()
        real.close()
        clerk.wipe(out.place.results)
        clerk.wipe(out.place.cases)
        clerk.wipe(out.place.queue)
        shutil.rmtree(scratch, ignore_errors=True)
        held.close()


# ---------------------------------------------------------------- the three commands

def run(folder: Path, out, ask, say, *, dry: bool = False, yes: bool = False) -> int:
    if not dry and not service.has_systemd(out):
        say(NOT_HERE)
        return 1
    cfg = None if dry and not (folder / config.FILE).exists() else config.load(folder)
    target = "full" if cfg and cfg["mode"] == "full" else "lookout"      # set up again in full mode: it stays full
    place, owner = out.place, getpass.getuser()
    say(ABOUT)
    if dry:
        say("DRY RUN: nothing below is run, nothing is asked, nothing is changed.\n")
    have_user = out.crew_uid() is not None
    keep = False
    if not dry and out.exists(str(place.credential)) and not credential_sound(out):
        say("The stored credential's file is not as it should be (empty, or not root's alone), so the credential is asked for again.\n")
    elif not dry and out.exists(str(place.credential)):
        keep = yes or ask("A credential is already stored. Keep it? [Y/n] ").strip().lower() not in ("n", "no")
    credential = None
    if dry:
        say(CHOICE + "\n")
    elif not keep:
        credential = ask_credential(ask, out.secret, say)
        if credential is None:
            say("No credential, so nothing was set up and nothing was changed.")
            return 1
    install_agent = dry or not agent_sound(out) or (
        not yes and ask("The agent program is installed. Download and install its newest version? [y/N] ").strip().lower() in ("y", "yes"))

    drafts = folder / "setup"
    if not dry:
        shutil.rmtree(drafts, ignore_errors=True)
        drafts.mkdir(mode=0o700, parents=True)
        (drafts / "hosts").write_text(sandbox.hosts_text(out.resolve(sandbox.API_HOST)))
        (drafts / "resolv.conf").write_text(sandbox.RESOLV)
        (drafts / "mothership-run@.service").write_text(sandbox.unit_text(place))
        (drafts / "mothership-run@.timer").write_text(sandbox.timer_text())
        if install_agent:
            try:
                (drafts / "install.sh").write_bytes(out.fetch(sandbox.INSTALLER))
            except Exception:
                say(f"The agent program's installer could not be downloaded from {sandbox.INSTALLER}. Nothing was changed.")
                return 1
    try:
        if os.geteuid() != 0:
            say(f"The next steps need root. sudo may ask for your password; each command is shown as it runs.\n"
                f"You stay the owner of everything the watch uses; runs get their own user, {crew.USER}.\n")
        for what, why, commands in sandbox.steps(place, owner, drafts, have_user=have_user, install_agent=install_agent):
            say(f"● {what}\n  {why}")
            if not do(out, say, commands, dry):
                return 1
            if what == "The sandbox user" and not dry:
                risky = sorted(set(out.run(["id", "-nG", crew.USER])[1].split()) & set(sandbox.FORBIDDEN_GROUPS))
                if risky:
                    say(f"  {crew.USER} is in the group {', '.join(risky)}. A run must not be: sudo gpasswd -d {crew.USER} {risky[0]}, then run this again.")
                    return 1
        steps = sandbox.credential_steps(place)
        if dry or credential:
            say(f"● The credential\n  One file, {place.credential}, that only root reads. systemd hands it to a run's unit; neither you nor "
                f"the watch can read it back.\n  The value goes in on the last command's stdin: it is on no command line.")
            if not do(out, say, steps[:2], dry):
                return 1
            say(shown(steps[2]) + "      (the credential on stdin, its output thrown away)")
            if not dry and out.feed(sudo(steps[2]), f"{credential[0]}={credential[1]}\n") != 0:
                say("  The credential could not be stored. Run `./mothership claude` again.")
                return 1
        credential = None
        say("● The timer\n  Looks for a job every minute. With no job it does nothing, and in watch mode there never is one.")
        if not do(out, say, sandbox.timer_steps(True, crew.roles(target)), dry):
            return 1
    finally:
        if not dry:
            shutil.rmtree(drafts, ignore_errors=True)
    if dry:
        say("\n● The drill\n  One made-up incident through the real sandbox, in a scratch ledger. Its verdict and cost are shown.\n"
            "● The mode\n  Only if the drill worked: mode = \"lookout\" is written to your config.\n\n"
            "Undo: ./mothership claude --off (back to watch mode) · ./mothership claude --remove (everything above, taken away)")
        return 0
    bad = [(what, fix) for state, what, fix in sandbox.check(out, place, target) if state == "PROBLEM"]
    if bad:
        say("\nThe sandbox is not right yet, so no run is started and the mode stays as it was:")
        for what, fix in bad:
            say(f"  PROBLEM  {what}")
        return 1
    say("\n● The drill\n  One harmless test investigation: a made-up incident (two lines that say they are made up), "
        "the real sandbox, a real run.")
    worked, _ = drill(folder, out, say)
    if not worked:
        say(f"\nThe Lookout is NOT turned on: the mode stays \"{cfg['mode']}\". `./mothership doctor` checks every part; "
            "then run `./mothership claude` again.")
        return 1
    set_mode(folder, target)
    db = ledger.connect(folder / "ledger.db")
    try:
        ledger.set_meta(db, "paused_until", "0")
        ledger.set_meta(db, "lookout_since", str(out.now()))
        ledger.event(db, "crew", f"The Lookout is on: mode = {target}, set by `./mothership claude`", at=out.now())
        db.commit()
    finally:
        db.close()
    caps = crew.caps(config.load(folder))
    say(f"\nThe Lookout is on: mode = \"{target}\" is in {folder / config.FILE}.\n"
        f"From now on an S1 or S2 incident is investigated once, and reported to your notifiers and in `status`.\n"
        f"It may spend ${caps['day_usd']:.2f} a day and ${caps['week_usd']:.2f} a week, ${caps['run_usd']:.2f} at most on one "
        f"investigation ([budget] in the config).\n"
        f"  ./mothership usage         what it has spent\n"
        f"  ./mothership stop          no new run from this moment (start: go on)\n"
        f"  ./mothership claude --off  back to watch mode")
    if place.stop.exists():
        say("Note: the crew is STOPPED (you stopped it earlier). `./mothership start` lets it go on.")
    return 0


def off(folder: Path, out, say, dry: bool = False) -> int:
    """Back to watch mode. The sandbox and the credential stay; with no job the timer does nothing, and it is turned off too."""
    if not dry:
        set_mode(folder, "watch")
        say(f"mode = \"watch\" is in {folder / config.FILE}: no investigation is started from now on. (One that is going finishes.)")
    if service.has_systemd(out) or dry:
        say("Turning the run's timer off needs root:")
        if not do(out, say, sandbox.timer_steps(False), dry):
            return 1
    say("The sandbox and the stored credential are still there: `./mothership claude` turns the Lookout on again,\n"
        "`./mothership claude --remove` takes them away.")
    return 0


def remove(folder: Path, out, ask, say, *, dry: bool = False, yes: bool = False) -> int:
    place = out.place
    say(f"This takes away everything `./mothership claude` made: the run's units, {place.etc} (the credential),\n"
        f"{place.base}, {place.lib} (the runner and the agent program) and the user {crew.USER}.\n"
        f"The watch, your config and the ledger with every verdict stay.")
    if not dry and not yes and ask("Remove it? [y/N] ").strip().lower() not in ("y", "yes"):
        say("Nothing was removed.")
        return 1
    if not dry:
        if (folder / config.FILE).exists():
            set_mode(folder, "watch")
        shutil.rmtree(folder / "mirror", ignore_errors=True)         # the store behind the copies of the code
        for kept in ("yard", "fixes"):                               # the clerk's clones and the fixes' diffs
            shutil.rmtree(folder / kept, ignore_errors=True)
    if not do(out, say, sandbox.remove_steps(place, dry or out.crew_uid() is not None, out.exists(str(sandbox.APPARMOR))), dry):
        return 1
    say("Gone. Two things are yours to do (three, if fixes were on: delete the GitHub token, GITHUB_TOKEN in secrets.env and at GitHub):\n"
        "  - revoke the credential where it was made (claude.ai settings for a subscription token, console.anthropic.com for a key);\n"
        "  - the installer also left Claude Code in root's home; if nothing else uses it:  sudo rm -rf /root/.local/bin/claude "
        "/root/.local/share/claude /root/.claude /root/.claude.json")
    return 0
