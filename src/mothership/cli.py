"""The commands: `./mothership <command>`.

Each one is a small function that returns its exit code. Whatever goes wrong ends by pointing at
`./mothership doctor`, which says what is wrong and how to fix it.
"""

import argparse
import os
import signal
import sys
import time

from . import (__version__, alert, armory, budget, clerk, clock, config, connect, discover, doctor, door, envs, fixes, ledger, outside,
               page, service, status, watch)

EVERY = 60                 # seconds between passes
POINTER = "  ./mothership doctor   checks everything and says how to fix what it finds"

ABOUT = """\
Mothership watches the apps you run on this machine: it reads their logs, their health and their
web errors every minute and turns what it finds into incidents, one per cause, levelled from S1
(down, users notice) to S4 (noise). No AI is involved, and nothing leaves the machine except the
alarms you ask for. `./mothership claude` adds your own Claude, if you want it: a sandboxed,
read-only Lookout that investigates the serious incidents and reports.

  first time     ./mothership init      looks at the machine and writes the config
                 ./mothership doctor    checks everything, with the fix for each problem
                 ./mothership up        starts the watch as a service (init offers it; or: run, in this terminal)
  every day      ./mothership status    what the watch sees right now
                 ./mothership page      the same as a picture: where the ship page is, and its login link
  just looking   ./mothership demo      the ship page with a made-up fleet; installs and reads nothing
"""


def fail(*lines: str) -> int:
    for line in lines:
        print(f"mothership: {line}", file=sys.stderr)
    print(POINTER, file=sys.stderr)
    return 1


def colour() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def opened(folder):
    """(the config, the ledger). The ledger is made on first use, so `status` works before the first pass."""
    cfg = config.load(folder)
    return cfg, ledger.connect(folder / "ledger.db")


# ---------------------------------------------------------------- the commands

def cmd_init(args, folder) -> int:
    """The config, then the offer to start the watch as a service (what `up` does)."""
    asking = not args.yes and sys.stdin.isatty()
    out = outside.Outside()
    code = discover.init(folder, out, input, print, yes=not asking)
    if code or not service.offer(out, input, print, asking, args.service, args.user, bool(config.load(folder)["ships"])):
        return code
    return cmd_up(args, folder)


def cmd_doctor(args, folder) -> int:
    try:
        out = outside.real(config.load(folder))
    except config.ConfigError:
        out = outside.Outside()
    found = doctor.check(folder, out, send=args.send)
    print(doctor.report(found, colour()))
    return 1 if any(state == doctor.BAD for state, _, _ in found) else 0


def cmd_watch(args, folder) -> int:
    if not args.once:
        return cmd_run(args, folder)
    cfg = config.load(folder)
    code = watch.once(folder, cfg, outside.real(cfg))
    if code == 0:
        print("One pass done. `./mothership status` shows what it saw.")
    return code


def cmd_run(args, folder) -> int:
    """A pass a minute, in the foreground, until it is stopped. The config is read again before
    every pass, so an edit needs no restart; a broken one is said once and the watch waits."""
    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    said, seen = None, None
    print(f"Mothership is watching (home: {folder}). A pass every minute; Ctrl-C stops it.", flush=True)
    open_page(folder)
    try:
        while True:
            started = time.monotonic()
            try:
                cfg = config.load(folder)
                said = None
            except config.ConfigError as e:
                if e.problems != said:
                    said = e.problems
                    fail("the config has problems, so nothing is watched until they are fixed:", *[f"  {p}" for p in e.problems])
                cfg = None
            if cfg:
                watch.once(folder, cfg, outside.real(cfg))
                seen = tell_new(folder, cfg, seen)
            time.sleep(max(1.0, EVERY - (time.monotonic() - started)))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


def open_page(folder) -> None:
    """The ship page, served by the process that runs the watch. A page that cannot start is said
    and the watch goes on: the page is the view, never the thing that must not fail."""
    try:
        conf = config.load(folder)["page"]
    except config.ConfigError:
        conf = config.check({})[0]["page"]              # the page still says what is wrong with the config
    if not conf["enabled"]:
        return
    try:
        page.start(folder, conf)
    except OSError as e:
        print(f"mothership: the ship page could not start on {page.address(conf)} ({e.strerror or e}); "
              f"another program has the port? Set another under [page] in the config. The watch goes on.", file=sys.stderr, flush=True)
        return
    print(f"The ship page is at {page.address(conf)}  (the login link: ./mothership page)", flush=True)


def cmd_page(args, folder) -> int:
    """Where the page is, the link that logs a browser in, and how a tool sends an alert."""
    conf = config.load(folder)["page"]
    config.ensure_home(folder)
    at = page.address(conf)
    print(f"The ship page:  {at}" + ("" if conf["enabled"] else "   (off: [page] enabled = false)"))
    print(f"Log in with:    {at}/login?token={door.token(folder, door.PAGE_TOKEN, new=args.new)}")
    print("                The link is the key: a browser that opens it stays logged in for 30 days."
          + (" Every earlier login is now shut out." if args.new else " `page --new` makes a new one."))
    door.token(folder, door.ALERT_TOKEN, new=args.new)
    secret_file = folder / door.ALERT_TOKEN
    print(f"\nAlerts in:      curl -H \"Authorization: Bearer $(cat {secret_file})\" \\")
    print(f"                     -d ship=<name> -d level=<down|error|warning> -d 'text=what happened' {at}/alert")
    print(f"                The secret is in {secret_file} (yours alone); it is not shown, so it is in no history.")
    if conf["listen"] not in ("127.0.0.1", "::1"):
        print("\nThe page listens beyond this machine and speaks plain HTTP: the link and the cookie can be read on\n"
              "the way. Reach it through an SSH tunnel, Tailscale or a reverse proxy with TLS (docs/GUIDE.md).")
    else:
        print(f"\nFrom another machine:  ssh -L {conf['port']}:127.0.0.1:{conf['port']} <this machine>   then open the link there.")
    return 0


def cmd_demo(args, folder) -> int:
    from . import demo                                   # only this command needs the made-up fleet
    return demo.run(args.port, args.speed, print)


def tell_new(folder, cfg: dict, seen: int | None) -> int:
    """Prints what happened since the last pass (the same lines `status` shows under LATEST)."""
    db = ledger.connect(folder / "ledger.db")
    try:
        last = db.execute("select coalesce(max(id), 0) from events").fetchone()[0]
        if seen is not None:
            now = time.time()
            for e in db.execute("select * from events where id > ? order by id", (seen,)):
                print(f"{clock.short(e['at'], now, cfg['timezone'])}  {e['ship'] or '-'}  {e['text']}", flush=True)
        return last
    finally:
        db.close()


def cmd_up(args, folder) -> int:
    cfg = config.load(folder)            # a service that cannot read its config would only fail in a loop
    code = service.up(folder, outside.Outside(), print, as_user=args.user)
    if code == 0 and cfg["page"]["enabled"]:
        print(f"  ./mothership page       the ship page ({page.address(cfg['page'])}) and its login link")
    return code


def cmd_down(args, folder) -> int:
    return service.down(outside.Outside(), print)


def cmd_status(args, folder) -> int:
    cfg, db = opened(folder)
    try:
        print(status.status(db, cfg, time.time(), colour()))
    finally:
        db.close()
    return 0


def cmd_incidents(args, folder) -> int:
    cfg, db = opened(folder)
    try:
        if args.ship and args.ship not in [s["name"] for s in cfg["ships"]]:
            return fail(f"there is no ship called '{args.ship}'; the ships are: {', '.join(s['name'] for s in cfg['ships']) or 'none yet'}")
        print(status.incidents(db, time.time(), args.ship or "", args.all, colour()))
    finally:
        db.close()
    return 0


def cmd_incident(args, folder) -> int:
    cfg, db = opened(folder)
    try:
        shown = status.incident(db, cfg, args.id, time.time(), colour())
    finally:
        db.close()
    if shown is None:
        return fail(f"there is no incident #{args.id}; `./mothership incidents --all` lists them")
    print(shown)
    return 0


def by_hand(folder, number: int, act) -> int:
    """close, reopen and ignore: one change to one incident, under the lock a pass holds."""
    _, db = opened(folder)
    held = watch.lock(folder / "watch.lock", wait=15)
    try:
        if held is None:
            return fail("a pass of the watch has held the ledger for over 15 seconds; try again in a moment")
        said = act(db, number, time.time())
        db.commit()
    finally:
        db.close()
        if held:
            held.close()
    if said is None:
        return fail(f"there is no incident #{number}; `./mothership incidents --all` lists them")
    print(said)
    return 0


def cmd_close(args, folder) -> int:
    return by_hand(folder, args.id, lambda db, n, now: alert.close(db, n, args.fixed, now))


def cmd_reopen(args, folder) -> int:
    return by_hand(folder, args.id, alert.reopen)


def cmd_ignore(args, folder) -> int:
    return by_hand(folder, args.id, alert.ignore)


def cmd_alert(args, folder) -> int:
    cfg, db = opened(folder)
    held = None
    try:
        ship = next((s for s in cfg["ships"] if s["name"] == args.ship), None)
        if ship is None:
            return fail(f"there is no ship called '{args.ship}'; the ships are: {', '.join(s['name'] for s in cfg['ships']) or 'none yet'}")
        message = " ".join(args.text).strip()
        if not message:
            return fail("an alert needs a text: ./mothership alert shop error \"the nightly backup failed\"")
        held = watch.lock(folder / "watch.lock", wait=15)
        if held is None:
            return fail("a pass of the watch has held the ledger for over 15 seconds; try again in a moment")
        number, level, alarm = alert.raise_alert(db, outside.real(cfg), cfg, ship, args.level, message, time.time())
    finally:
        db.close()
        if held:
            held.close()
    print(f"Incident #{number} on {args.ship}, S{level}." + (f" {alarm}." if alarm else ""))
    return 0


def cmd_claude(args, folder) -> int:
    out = outside.Outside()
    if args.fixes:
        if args.remove:
            return fail("--remove takes everything away, the fixes included: ./mothership claude --remove")
        return armory.off(folder, out, print, dry=args.dry_run) if args.off else \
            armory.run(folder, out, input, print, dry=args.dry_run, yes=args.yes)
    if args.off:
        return connect.off(folder, out, print, dry=args.dry_run)
    if args.remove:
        return connect.remove(folder, out, input, print, dry=args.dry_run, yes=args.yes)
    return connect.run(folder, out, input, print, dry=args.dry_run, yes=args.yes)


def cmd_fix(args, folder) -> int:
    """The owner's go-ahead: the Engineer may write a fix for this incident."""
    cfg, db = opened(folder)
    held = watch.lock(folder / "watch.lock", wait=15)
    try:
        if held is None:
            return fail("a pass of the watch has held the ledger for over 15 seconds; try again in a moment")
        ok, said = fixes.go_ahead(db, cfg, folder, args.id, time.time())
        db.commit()
    finally:
        db.close()
        if held:
            held.close()
    if not ok:
        return fail(f"no fix for #{args.id}: {said}")
    print(said)
    return 0


def cmd_testenv(args, folder) -> int:
    return envs.run(folder, outside.Outside(), print, args.ship, args.req or [], args.add or [], dry=args.dry_run,
                    check=not args.no_check, only_check=args.check)


def crew_switch(folder, go: bool) -> int:
    """stop and start: one file that the clerk and every run look for."""
    _, db = opened(folder)
    place = outside.Outside().place
    try:
        if not place.base.is_dir():
            print("The crew is not set up on this machine, so there is nothing to stop: no agent runs. (`./mothership claude` sets it up.)")
            return 0 if not go else 1
        if go:
            clerk.start(db, place, time.time())
            print("The crew may go on: the next pass of the watch queues what is waiting.")
        else:
            clerk.stop(db, place, "by the owner (./mothership stop)", time.time())
            print("The crew is stopped: no new run starts, from this moment. `./mothership start` lets it go on.\n"
                  "A run that is going now finishes (25 minutes at most); to end it at once:\n"
                  "  sudo systemctl stop 'mothership-run@*'")
        db.commit()
    except OSError as e:
        return fail(f"the stop file {place.stop} could not be changed ({e.strerror})")
    finally:
        db.close()
    return 0


def cmd_stop(args, folder) -> int:
    return crew_switch(folder, False)


def cmd_start(args, folder) -> int:
    return crew_switch(folder, True)


def cmd_usage(args, folder) -> int:
    cfg, db = opened(folder)
    try:
        print(budget.usage(db, cfg, time.time(), clerk.stopped(outside.Outside().place)))
    finally:
        db.close()
    return 0


def cmd_fixes(args, folder) -> int:
    try:
        cfg = config.load(folder)
    except config.ConfigError as e:
        return fail(*e.problems)
    known = {s["name"] for s in cfg["ships"]}
    unknown = [n for n in args.ship if n not in known]
    if unknown:
        return fail(f"no ship called {', '.join(unknown)}; the ships are: {', '.join(sorted(known)) or 'none yet'}")
    try:
        changed = config.set_ships(folder, "fixes", args.how, args.ship or None)
    except config.ConfigError as e:
        return fail("nothing was changed:", *e.problems)
    said = {"auto": "a high-confidence verdict of a bug in its own code starts the Engineer by itself",
            "ask": "a fix starts when you say so (./mothership fix <id>, or the page)", "off": "no fixes"}[args.how]
    print(f'fixes = "{args.how}" for {", ".join(changed) or "no ship"}: {said}.')
    if cfg["mode"] != "full":
        print("It takes effect in full mode: ./mothership claude --fixes")
    return 0


def cmd_version(args, folder) -> int:
    print(f"mothership {__version__}")
    return 0


# ---------------------------------------------------------------- the command line

def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="./mothership", description=ABOUT, formatter_class=argparse.RawDescriptionHelpFormatter,
                                  epilog="Everything Mothership keeps is in ~/.mothership (or $MOTHERSHIP_HOME).")
    sub = top.add_subparsers(dest="command", metavar="<command>", title="commands")

    def add(name: str, run, summary: str, more: str = ""):
        p = sub.add_parser(name, help=summary, description=summary + ("\n\n" + more if more else ""),
                           formatter_class=argparse.RawDescriptionHelpFormatter)
        p.set_defaults(run=run)
        return p

    p = add("init", cmd_init, "Look at this machine and write the config.",
            "Finds the running Docker containers and proposes a ship per app (one per Compose project).\n"
            "Asks one thing: where alarms should go. An existing config is never written over.\n"
            "Then, on Linux with systemd, offers to start the watch as a service (what `up` does).")
    p.add_argument("--yes", action="store_true", help="ask nothing (no notifier is set up; no service unless --service)")
    p.add_argument("--service", action=argparse.BooleanOptionalAction, default=None,
                   help="start the watch as a service at the end without asking (--no-service: never)")
    p.add_argument("--user", action="store_true", help="the service as a user unit (systemctl --user): no sudo")
    p = add("doctor", cmd_doctor, "Check everything, and say how to fix what is wrong.",
            "The config, every log source, the notifiers, the folder's permissions and the service.\n"
            "Exit code 1 when something is broken.")
    p.add_argument("--send", action="store_true", help="also send a test message through every notifier")
    add("up", cmd_up, "Start the watch as a service that survives a reboot.",
        "Installs a systemd unit that runs `./mothership run` as you. This needs sudo once (it says so\n"
        "before it asks); with --user it needs no root at all.").add_argument(
        "--user", action="store_true", help="a user unit (systemctl --user) instead of a system one: no sudo")
    add("down", cmd_down, "Stop the service (nothing is deleted).")
    add("run", cmd_run, "Run the watch in this terminal: a pass every minute until Ctrl-C.",
        "The same thing the service runs. Good for trying it out, and the way to run it on macOS.")
    add("watch", cmd_watch, "Run the watch; with --once, one pass and out.").add_argument(
        "--once", action="store_true", help="one pass, then stop (for trying it, or for a cron job of your own)")
    add("status", cmd_status, "What the watch sees: ships, open incidents, the latest events, the notifiers.")
    p = add("incidents", cmd_incidents, "List the open incidents, worst first.")
    p.add_argument("ship", nargs="?", help="only this ship's")
    p.add_argument("--all", action="store_true", help="also the S4 ones and those that are closed, quiet or ignored")
    add("incident", cmd_incident, "Show one incident: its evidence, its counts, what the watch did.").add_argument("id", type=int)
    p = add("close", cmd_close, "Close an incident: it is dealt with.",
            "The same thing later opens it again. With --fixed you say the cause is gone: if it comes\n"
            "back then, it comes back as S2 or worse, whatever it was.")
    p.add_argument("id", type=int)
    p.add_argument("--fixed", action="store_true", help="the cause is fixed: tell me loudly if it comes back")
    p = add("fixes", cmd_fixes, "Say how fixes start, for every ship or the ones named.",
            "auto: a high-confidence verdict of a bug in the ship's own code starts the Engineer by itself.\n"
            "ask (the default): only when you say so. off: never. It writes `fixes = ...` into each [[ship]]\n"
            "of the config. A ship with auto_merge = true cannot be auto: a fix nobody asked for is never merged by itself.")
    p.add_argument("how", choices=("auto", "ask", "off"))
    p.add_argument("ship", nargs="*", help="only these ships (default: all of them)")
    add("reopen", cmd_reopen, "Open a closed or ignored incident again.").add_argument("id", type=int)
    add("ignore", cmd_ignore, "Call an incident noise: it is still counted, and never raised again.",
        "`./mothership reopen <id>` takes it back. For a whole kind of line, a [[ship.noise]] rule in\n"
        "the config does the same.").add_argument("id", type=int)
    p = add("alert", cmd_alert, "Raise an incident from a script or a cron job.",
            "The text is treated like a log line: redacted, grouped with earlier alerts that differ only\n"
            "in their numbers, and levelled by the ship's weight.\n\n"
            "  ./mothership alert shop down \"the health check got no answer\"\n"
            "  ./mothership alert shop error \"the nightly backup failed with code 3\"")
    p.add_argument("ship", help="the ship's name, as in the config")
    p.add_argument("level", choices=alert.WHATS, help="down: users notice · error · warning")
    p.add_argument("text", nargs="+", help="what happened, in a line")
    p = add("page", cmd_page, "Where the ship page is, and the link that logs you in.",
            "The page is served by the watch (`up` or `run`), on this machine only unless [page] listen\n"
            "says otherwise. The link carries the login token; the browser keeps a cookie after that.\n"
            "Also shows the secret a tool sends with an alert (POST /alert).")
    p.add_argument("--new", action="store_true", help="make a new token and alert secret: every browser and tool has to get them again")
    p = add("demo", cmd_demo, "Show the ship page with a made-up fleet: nothing is installed or read.",
            "Six invented ships and a story a few minutes long, on a loop: incidents appear, an alarm\n"
            "goes out, the Lookout investigates, an incident closes by itself. No config, no home\n"
            "folder, no Docker; it reads and changes nothing on this machine.")
    p.add_argument("--port", type=int, default=7374, help="the port on 127.0.0.1 (default 7374)")
    p.add_argument("--speed", type=float, default=1.0, help="the story's pace: 2 is twice as fast (default 1)")
    p = add("claude", cmd_claude, "Connect your own Claude and turn on the Lookout.",
            "Asks for a credential (a subscription token or an API key), sets up the sandbox agent runs live\n"
            "in (this needs sudo; every command is shown), runs one harmless test investigation and shows\n"
            "what it cost, and only then sets mode = \"lookout\". Safe to run again. Needs Linux with systemd.")
    p.add_argument("--dry-run", action="store_true", help="print every step and command; run nothing, change nothing")
    p.add_argument("--off", action="store_true", help="back to watch mode (the sandbox stays)")
    p.add_argument("--remove", action="store_true", help="take the sandbox, the credential and its user away")
    p.add_argument("--fixes", action="store_true", help="also let the crew write fixes as pull requests (mode = \"full\"); "
                   "with --off: back to the Lookout alone")
    p.add_argument("--yes", action="store_true", help="keep what is there without asking (a stored credential, the agent program)")
    p = add("fix", cmd_fix, "Let the Engineer write a fix for an incident, as a pull request.",
            "Only for an incident the Lookout judged fixable by a code change, on a ship with a repo, in\n"
            "mode = \"full\". The Engineer writes it in its sandbox; Mothership checks it, has the Gunner\n"
            "review it, and opens the pull request only when the Gunner approves. Merging stays yours (unless the ship has auto_merge).")
    p.add_argument("id", type=int)
    p = add("testenv", cmd_testenv, "Build a ship's Python test environment, for the Engineer and its tests.",
            "A virtualenv at /usr/local/lib/mothership-crew/envs/<ship>, built as root (sudo; every command is\n"
            "shown) from the requirement files of the checkout's HEAD: plain name==version lines only, wheels\n"
            "only, from PyPI. pip is taken out and every file made root's and read-only. Then the ship's test\n"
            "command runs once as the sandbox user, the way the crew runs it. Run it again after a requirement\n"
            "changes. Another ecosystem: docs/GUIDE.md, «Tests that need packages».")
    p.add_argument("ship", help="the ship's name, as in the config")
    p.add_argument("--req", action="append", metavar="FILE", help="a requirement file in the repository (default requirements.txt; "
                   "may be given more than once)")
    p.add_argument("--add", action="append", metavar="NAME==VERSION", help="one more package, like pytest==8.3.3 (more than once)")
    p.add_argument("--dry-run", action="store_true", help="print every command; run nothing, change nothing")
    p.add_argument("--no-check", action="store_true", help="build it, but do not run the tests afterwards")
    p.add_argument("--check", action="store_true", help="only run the tests with the environment that is there")
    add("stop", cmd_stop, "Stop the crew: no new agent run starts until `start`.")
    add("start", cmd_start, "Let the crew go on after `stop` (or after it stopped itself).")
    add("usage", cmd_usage, "What the crew has spent and may spend: today, this week, per period.")
    add("version", cmd_version, "Print the version.")
    return top


def main(argv: list[str] | None = None) -> int:
    top = parser()
    args = top.parse_args(argv)
    if not args.command:
        top.print_help()
        return 0
    folder = config.home()
    try:
        return args.run(args, folder)
    except config.ConfigError as e:
        return fail(*e.problems)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0
    except Exception as e:
        return fail(f"that did not work ({watch.said(e)})")
