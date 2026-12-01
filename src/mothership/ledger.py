"""The ledger: one SQLite file with every incident, its evidence, and what the watch did about it.

It lives in the home folder (`ledger.db`), readable by its owner only: the evidence lines are
redacted, but they are still lines from someone's logs. Rollback journal on purpose: a reader on a
read-only mount (the ship page, later) cannot use WAL's shared file.

The schema grows by ordered steps (MIGRATIONS): `meta.schema_version` says how many a ledger has
had, and `connect` applies the rest in one transaction, so a ledger made by an older version is
brought up to date the first time a newer one opens it. What the ship page may rely on is written
down in docs/DESIGN.md ("The ledger contract").
"""

import os
import sqlite3
import time
from pathlib import Path

# open: being seen. quiet: nothing was fixed; the owner closed it, or it closed itself after a day
# without a line. closed: the owner says it is fixed, so coming back is a regression. noise: ignored.
# investigating: the Lookout has it now. reported: the Lookout's verdict is on it; it rests there
# (also while a fix is made for it: the fixes table and `holder` say how far that is).
STATES = ("open", "investigating", "reported", "quiet", "closed", "noise")
LIVE = "state in ('open', 'investigating', 'reported')"      # still someone's to look at (SQL)
EVENTS = ("incident", "quiet", "recovered", "level", "alarm", "skipped", "restart", "owner", "summary",
          "run-start", "run-end", "tool", "verdict", "needs-owner", "report", "crew",
          "fix", "pr", "review", "merge")
RUN_STATES = ("queued", "running", "done", "failed", "refused")
EVENT_TEXT = 200       # characters of an event's text: a label we wrote, never log text
SAMPLE_TEXT = 260      # characters of one evidence line
SAMPLES = 10           # evidence lines kept per incident

SCHEMA = """
create table if not exists cursors (
    source text primary key, position text not null, updated real not null);
create table if not exists incidents (
    id integer primary key, ship text not null, fingerprint text not null, kind text not null,
    title text not null, level integer not null, state text not null default 'open',
    first_seen real not null, last_seen real not null, count integer not null default 0,
    updated real not null, unique (ship, fingerprint));
create table if not exists samples (
    incident_id integer not null references incidents(id), ts real not null, source text not null, line text not null);
create index if not exists samples_incident on samples(incident_id);
create table if not exists hourly (
    incident_id integer not null references incidents(id), hour integer not null, n integer not null,
    primary key (incident_id, hour));
create table if not exists wakes (
    id integer primary key, incident_id integer not null references incidents(id), at real not null,
    level integer not null, action text not null, reason text not null default '');
create index if not exists wakes_incident on wakes(incident_id, at);
create table if not exists events (
    id integer primary key autoincrement, at real not null, kind text not null,
    ship text not null default '', incident_id integer, text text not null default '');
create table if not exists noise (
    id integer primary key, ship text not null, kind text not null, pattern text not null,
    reason text not null default '', added real not null);
create table if not exists meta (key text primary key, value text not null);
"""

# One tuple of statements per step, in order, never edited once released: a new change is a new
# step. SCHEMA above stays what watch mode first made, so a new ledger and an old one take the
# same road.
MIGRATIONS = (
    # 1: the crew. The Lookout's verdict on an incident, who has it now, and the agent runs.
    ("alter table incidents add column level_by text not null default 'rule'",
     "alter table incidents add column holder text not null default ''",
     "alter table incidents add column class text not null default ''",
     "alter table incidents add column confidence text not null default ''",
     "alter table incidents add column cause text not null default ''",
     "alter table incidents add column fixable text not null default ''",
     "alter table incidents add column needs text not null default ''",
     "create table runs (id integer primary key, role text not null, incident_id integer, ship text not null default '', "
     "state text not null default 'queued', created real not null, started real, ended real, "
     "turns integer not null default 0, cost_usd real not null default 0, model text not null default '', "
     "result text not null default '')",
     "create index runs_state on runs(state)",
     "alter table events add column run_id integer"),
    # 2: fixes. One row per incident the Engineer was told to fix: where its pull request stands.
    ("create table fixes (incident_id integer primary key references incidents(id), ship text not null, "
     "state text not null, asked_by text not null default '', created real not null, updated real not null, "
     "attempts integer not null default 0, reviews integer not null default 0, repo text not null default '', "
     "branch text not null default '', pr integer, pr_url text not null default '', base text not null default '', "
     "head text not null default '', files text not null default '', tests text not null default '', "
     "verdict text not null default '', problems text not null default '', checked real not null default 0, "
     "why text not null default '')",),
)


def version(db: sqlite3.Connection) -> int:
    value = get_meta(db, "schema_version", "0")
    return int(value) if value.isdigit() else 0


def migrate(db: sqlite3.Connection) -> None:
    """Applies the steps this ledger has not had, all or none. Two programs opening an old ledger
    at once: the second waits for the first, looks again and finds nothing left to do."""
    if version(db) >= len(MIGRATIONS):
        return
    db.execute("begin immediate")
    try:
        for step in MIGRATIONS[version(db):]:
            for statement in step:
                db.execute(statement)
        set_meta(db, "schema_version", str(len(MIGRATIONS)))
        db.execute("commit")
    except BaseException:
        db.execute("rollback")
        raise


def connect(path: Path | str) -> sqlite3.Connection:
    """The ledger, made if it is not there, for its owner's eyes only."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))      # made with its mode, never opened up for a moment
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("pragma busy_timeout = 5000")
    db.execute("pragma foreign_keys = on")
    try:
        db.executescript(SCHEMA)
        migrate(db)
    except BaseException:
        db.close()
        raise
    return db


def event(db: sqlite3.Connection, kind: str, text: str = "", *, ship: str = "", incident: int | None = None,
          run: int | None = None, at: float | None = None) -> int:
    """One line of the log `status` shows. The text is a label we wrote ourselves; it is cut, never trusted to be short."""
    if kind not in EVENTS:
        raise ValueError(f"unknown event kind: {kind}")
    cur = db.execute("insert into events (at, kind, ship, incident_id, run_id, text) values (?, ?, ?, ?, ?, ?)",
                     (time.time() if at is None else at, kind, ship[:32], incident, run, text[:EVENT_TEXT]))
    return cur.lastrowid or 0


def set_state(db: sqlite3.Connection, incident: int, state: str, now: float, holder: str = "") -> None:
    """The state, and who has the incident now: "lookout", "owner", or nobody."""
    if state not in STATES:
        raise ValueError(f"unknown incident state: {state}")
    db.execute("update incidents set state = ?, holder = ?, updated = ? where id = ?", (state, holder[:20], now, incident))


def spent(db: sqlite3.Connection, since: float) -> float:
    """What the runs that began at or after `since` cost, as the clerk recorded it."""
    return db.execute("select coalesce(sum(cost_usd), 0) from runs where coalesce(started, created) >= ?", (since,)).fetchone()[0]


def set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    """A small fact the watch keeps for `status` (when the last pass ran, each notifier's health)."""
    db.execute("insert into meta (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
               (key[:64], str(value)[:500]))


def get_meta(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("select value from meta where key = ?", (key,)).fetchone()
    return row[0] if row else default


def get_cursor(db: sqlite3.Connection, source: str) -> str | None:
    """Where the watch is in one source (a log, a counting window), or None the first time."""
    row = db.execute("select position from cursors where source = ?", (source,)).fetchone()
    return row[0] if row else None


def set_cursor(db: sqlite3.Connection, source: str, position: str, now: float) -> None:
    db.execute("insert into cursors (source, position, updated) values (?, ?, ?) "
               "on conflict(source) do update set position = excluded.position, updated = excluded.updated",
               (source, position, now))


def drop_cursor(db: sqlite3.Connection, source: str) -> None:
    db.execute("delete from cursors where source = ?", (source,))
