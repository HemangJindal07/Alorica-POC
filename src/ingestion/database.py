"""
SQLite persistence, shared by the dashboard and the orchestrator.

The database file lives at  <project root>/data/acquisition.db  and is created
automatically on first run. Override the location with the environment
variable ACQUISITION_DB_PATH if needed.

Tables:
  clients            one row per client / feed (accepted file types, schedule, landing folder)
  runs               one row per acquisition run, manual or scheduled
  files              one row per file received from a client (type, status, validation checks)
  exceptions         failed / delayed ingestion activities, with retry and escalation state
  exception_events   the history of each exception (opened, retried, escalated, resolved)
  scheduler_status   heartbeat written by the orchestrator

All timestamps in `runs` and `scheduler_status` are UTC ISO-8601 strings.
"""

import json
import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import checks

# src/dashboard/database.py  ->  project root is two levels up from this folder
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("ACQUISITION_DB_PATH", PROJECT_ROOT / "data" / "acquisition.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    client_name     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    sharepoint_site TEXT NOT NULL,
    folder_path     TEXT NOT NULL,
    expected_file   TEXT NOT NULL DEFAULT '',   -- legacy, no longer used (replaced by file_types)
    frequency       TEXT NOT NULL,
    run_time        TEXT NOT NULL,              -- 24h "HH:MM"
    folder_name     TEXT,                       -- landing/<folder_name>/, set once at onboarding
    run_day         INTEGER,                    -- weekly: 0=Mon..6=Sun, monthly: day of month, daily: NULL
    auto_run        INTEGER NOT NULL DEFAULT 0, -- 1 = the orchestrator runs this client automatically
    file_types      TEXT,                       -- accepted types, comma-separated, e.g. 'Excel,PDF'
    sources         TEXT,                       -- where files come from, comma-separated: 'Shared folder,SharePoint'
    min_size_mb     REAL,                       -- validation: smallest acceptable file (NULL = no minimum)
    max_size_mb     REAL,                       -- validation: largest acceptable file (NULL = no maximum)
    expected_arrival TEXT,                      -- validation: files should arrive by this UTC time 'HH:MM' (NULL = not checked)
    arrival_tolerance_min INTEGER NOT NULL DEFAULT 15,   -- minutes of grace after expected_arrival
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP   -- UTC
);

CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    trigger       TEXT NOT NULL,                -- 'scheduled' | 'manual'
    scheduled_for TEXT,                         -- the schedule slot a scheduled run covers (UTC)
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,                -- running | success | partial | failed | error | missed
    processed     INTEGER NOT NULL DEFAULT 0,   -- files that passed every check
    failed        INTEGER NOT NULL DEFAULT 0,
    skipped       INTEGER NOT NULL DEFAULT 0,
    message       TEXT,
    details       TEXT                          -- JSON: {"source": ..., "files": [{name, status, detail}]}
);
CREATE INDEX IF NOT EXISTS idx_runs_client ON runs(client_id, id);
-- A schedule slot can be run (or marked missed) only once per client, even with several orchestrators.
CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_slot ON runs(client_id, scheduled_for) WHERE scheduled_for IS NOT NULL;

CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    run_id        INTEGER REFERENCES runs(id),
    source        TEXT,                         -- 'Shared folder' | 'SharePoint'
    source_key    TEXT,                         -- identifies the exact version at the source (skips re-downloads)
    original_name TEXT NOT NULL,                -- name as received from the source
    stored_name   TEXT NOT NULL,                -- current name on disk (renamed once processed)
    file_type     TEXT,                         -- 'Excel', 'PDF', ... (NULL if unrecognised)
    extension     TEXT,
    size_bytes    INTEGER,
    sha256        TEXT NOT NULL,                -- SHA-256 of the exact bytes
    content_hash  TEXT,                         -- what the file contains (see checks.content_fingerprint): used for duplicates
    status        TEXT NOT NULL,                -- raw | processed | failed
    stage         TEXT,                         -- first failed check: type_check | duplicate_check | size_check | arrival_check | format_check
    checks        TEXT,                         -- JSON: every validation check with expected / actual / result
    reason        TEXT,                         -- why it failed
    received_at   TEXT NOT NULL,                -- UTC
    updated_at    TEXT NOT NULL                 -- UTC
);
CREATE INDEX IF NOT EXISTS idx_files_lookup ON files(client_id, original_name, sha256);

CREATE TABLE IF NOT EXISTS exceptions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id          INTEGER NOT NULL REFERENCES clients(id),
    type               TEXT NOT NULL,           -- source_unavailable | authentication_failure | missing_file | transfer_failure
                                                -- | validation_failure | duplicate_file | configuration_error | unexpected_error
    file_name          TEXT,                    -- affected file (NULL for source-level problems)
    file_id            INTEGER REFERENCES files(id),
    source             TEXT,                    -- 'Shared folder' | 'SharePoint'
    reason             TEXT NOT NULL,
    recommended_action TEXT NOT NULL,
    retryable          INTEGER NOT NULL DEFAULT 0,
    status             TEXT NOT NULL,           -- open (flagged) | retrying | escalated | resolved
    attempts           INTEGER NOT NULL DEFAULT 0,   -- automatic retries made so far
    max_attempts       INTEGER NOT NULL DEFAULT 0,
    next_retry_at      TEXT,                    -- UTC
    run_id             INTEGER REFERENCES runs(id),  -- the run that first raised it
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    escalated_at       TEXT,
    resolved_at        TEXT,
    resolution         TEXT                     -- how it ended, e.g. 'Recovered on retry (run #12)'
);
CREATE INDEX IF NOT EXISTS idx_exceptions_client ON exceptions(client_id, status);

CREATE TABLE IF NOT EXISTS exception_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    exception_id INTEGER NOT NULL REFERENCES exceptions(id),
    at           TEXT NOT NULL,                 -- UTC
    event        TEXT NOT NULL,                 -- opened | retry_scheduled | retry_failed | escalated | occurred_again | resolved
    detail       TEXT
);
CREATE INDEX IF NOT EXISTS idx_exception_events ON exception_events(exception_id, id);

CREATE TABLE IF NOT EXISTS scheduler_status (
    id        INTEGER PRIMARY KEY CHECK (id = 1),
    last_seen TEXT NOT NULL,
    pid       INTEGER
);
"""

# Demo rows inserted ONLY when the database file is created for the first time.
# Set to [] if you want to start with an empty dashboard.
SEED_CLIENTS = [
    # name, site, folder, accepted file types, frequency, run time (UTC), run day
    ("Northwind Traders", "Northwind-Finance", "Shared Documents / Monthly Extracts", "CSV", "Daily", "06:00", None),
    ("Contoso Ltd.", "Contoso-DataExchange", "Shared Documents / Outbound / Sales", "Excel", "Daily", "07:30", None),
    ("Fabrikam Inc.", "Fabrikam-Operations", "Shared Documents / Inventory", "CSV", "Weekly", "05:00", 0),
    ("Adventure Works", "AW-Reporting", "Shared Documents / Customer Data", "Excel", "Monthly", "08:00", 1),
    ("Tailspin Toys", "Tailspin-Analytics", "Shared Documents / Orders", "CSV,PDF", "Daily", "21:15", None),
]


# Folder names Windows refuses to create.
_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def slugify(name: str) -> str:
    """"Northwind Traders" -> "northwind-traders" (lowercase, a-z 0-9 and hyphens only)."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:60].strip("-")
    slug = slug or "client"
    return f"{slug}-client" if slug in _RESERVED_NAMES else slug


def _assign_folder_name(conn: sqlite3.Connection, client_id: int, name: str) -> str:
    """Give a client its folder name: the name's slug, or slug-<id> if the slug is taken."""
    base = slugify(name)
    candidate, attempt = base, 0
    while conn.execute(
        "SELECT 1 FROM clients WHERE folder_name = ? AND id != ?", (candidate, client_id)
    ).fetchone():
        candidate = f"{base}-{client_id}" if attempt == 0 else f"{base}-{client_id}-{attempt}"
        attempt += 1
    conn.execute("UPDATE clients SET folder_name = ? WHERE id = ?", (candidate, client_id))
    return candidate


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring older databases up to date and fill in any missing folder names."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(clients)")}
    if "folder_name" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN folder_name TEXT")
    if "run_day" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN run_day INTEGER")
    if "auto_run" not in columns:
        # Existing clients stay manual-only: upgrading must not suddenly start jobs.
        conn.execute("ALTER TABLE clients ADD COLUMN auto_run INTEGER NOT NULL DEFAULT 0")

    if "file_types" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN file_types TEXT")
    # Clients created with an expected-file name get the file type of its extension
    # (e.g. "...YYYYMMDD.xlsx" -> Excel); if it can't be worked out they accept nothing until set.
    for row in conn.execute("SELECT id, expected_file FROM clients WHERE file_types IS NULL").fetchall():
        conn.execute(
            "UPDATE clients SET file_types = ? WHERE id = ?",
            (checks.type_for_name(row["expected_file"] or "") or "", row["id"]),
        )

    if "sources" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN sources TEXT")
    # Clients created before sources existed read from the shared folder.
    conn.execute("UPDATE clients SET sources = 'Shared folder' WHERE sources IS NULL")

    file_columns = {row["name"] for row in conn.execute("PRAGMA table_info(files)")}
    if "source" not in file_columns:
        conn.execute("ALTER TABLE files ADD COLUMN source TEXT")
    if "source_key" not in file_columns:
        conn.execute("ALTER TABLE files ADD COLUMN source_key TEXT")
    conn.execute("UPDATE files SET source = 'Shared folder' WHERE source IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_source_key ON files(client_id, source, source_key)")

    for column, ddl in (
        ("min_size_mb", "REAL"),
        ("max_size_mb", "REAL"),
        ("expected_arrival", "TEXT"),
        ("arrival_tolerance_min", "INTEGER NOT NULL DEFAULT 15"),
    ):
        if column not in columns:
            conn.execute(f"ALTER TABLE clients ADD COLUMN {column} {ddl}")
    if "checks" not in file_columns:
        conn.execute("ALTER TABLE files ADD COLUMN checks TEXT")
    if "content_hash" not in file_columns:
        conn.execute("ALTER TABLE files ADD COLUMN content_hash TEXT")
    # Fill in the content fingerprint of files received before it existed (from the file on disk if it is
    # still there, otherwise from the byte hash), so duplicates are still recognised after an upgrade.
    for row in conn.execute(
        """SELECT f.id, f.sha256, f.stored_name, f.status, f.extension, c.folder_name
           FROM files f JOIN clients c ON c.id = f.client_id WHERE f.content_hash IS NULL"""
    ).fetchall():
        fingerprint = row["sha256"]
        path = PROJECT_ROOT / "landing" / (row["folder_name"] or "") / row["status"] / row["stored_name"]
        if path.is_file():
            fingerprint = checks.content_fingerprint(path, row["extension"] or path.suffix, row["sha256"])
        conn.execute("UPDATE files SET content_hash = ? WHERE id = ?", (fingerprint, row["id"]))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_content ON files(client_id, content_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_hash ON files(client_id, sha256)")

    run_columns = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
    if "transferred" in run_columns and "processed" not in run_columns:
        conn.execute("ALTER TABLE runs RENAME COLUMN transferred TO processed")

    # Weekly / monthly clients need a day: default to Monday / the 1st.
    conn.execute("UPDATE clients SET run_day = 0 WHERE run_day IS NULL AND frequency LIKE 'Weekly%'")
    conn.execute("UPDATE clients SET run_day = 1 WHERE run_day IS NULL AND frequency LIKE 'Monthly%'")

    # Oldest clients first, so they get the plain slug when two names collide.
    for row in conn.execute(
        "SELECT id, client_name FROM clients WHERE folder_name IS NULL ORDER BY id"
    ).fetchall():
        _assign_folder_name(conn, row["id"], row["client_name"])

    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_clients_folder_name ON clients(folder_name)")


class ClientExistsError(Exception):
    """Raised when a client with the same name (case-insensitive) already exists."""


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)   # wait for the other process instead of failing
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create the database and table, add demo data (first creation only), and migrate."""
    is_new = not DB_PATH.exists()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    # WAL lets the dashboard read while the orchestrator writes (the setting is stored in the file).
    wal = sqlite3.connect(DB_PATH, timeout=15)
    try:
        wal.execute("PRAGMA journal_mode=WAL")
    finally:
        wal.close()

    with _connect() as conn:
        conn.executescript(SCHEMA)
        if is_new and SEED_CLIENTS:
            conn.executemany(
                """INSERT INTO clients
                   (client_name, sharepoint_site, folder_path, file_types, frequency, run_time, run_day, sources)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'Shared folder')""",
                SEED_CLIENTS,
            )
        _migrate(conn)


def get_clients() -> list[dict]:
    """All clients in the order they were onboarded."""
    with _connect() as conn:
        rows = conn.execute(
            """SELECT id,
                      client_name     AS name,
                      sharepoint_site AS site,
                      folder_path     AS folder,
                      file_types,
                      sources,
                      min_size_mb,
                      max_size_mb,
                      expected_arrival,
                      arrival_tolerance_min,
                      frequency,
                      run_time,
                      folder_name,
                      run_day,
                      auto_run,
                      created_at
               FROM clients ORDER BY id"""
        ).fetchall()
    clients = [dict(r) for r in rows]
    for c in clients:
        c["auto_run"] = bool(c["auto_run"])
        c["file_types"] = [t for t in (c["file_types"] or "").split(",") if t]
        c["sources"] = [t for t in (c["sources"] or "").split(",") if t]
    return clients


def add_client(
    name: str,
    site: str,
    folder: str,
    file_types: "list[str]",
    frequency: str,
    run_time: str,
    run_day: "int | None" = None,
    auto_run: bool = True,
    sources: "list[str] | None" = None,
    min_size_mb: "float | None" = None,
    max_size_mb: "float | None" = None,
    expected_arrival: "str | None" = None,
    arrival_tolerance_min: int = 15,
) -> str:
    """Insert a client and return its landing folder name (e.g. "northwind-traders").

    file_types are the types the client may send (labels from checks.FILE_TYPES).
    sources are where its files come from ("Shared folder", "SharePoint"); site and folder
    are only used for SharePoint. The size limits (MB) and expected_arrival ("HH:MM", UTC,
    with arrival_tolerance_min minutes of grace) are optional validation rules.
    run_time is "HH:MM" (UTC). run_day is the weekday (0=Mon) for Weekly or the
    day of month for Monthly. Raises ClientExistsError on a duplicate client name.
    """
    try:
        with _connect() as conn:
            cur = conn.execute(
                """INSERT INTO clients
                   (client_name, sharepoint_site, folder_path, expected_file, file_types, sources,
                    frequency, run_time, run_day, auto_run,
                    min_size_mb, max_size_mb, expected_arrival, arrival_tolerance_min)
                   VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (name, site, folder, ",".join(file_types), ",".join(sources or ["Shared folder"]),
                 frequency, run_time, run_day, int(auto_run),
                 min_size_mb, max_size_mb, expected_arrival, arrival_tolerance_min),
            )
            return _assign_folder_name(conn, cur.lastrowid, name)
    except sqlite3.IntegrityError as exc:
        raise ClientExistsError(name) from exc


def set_auto_run(client_id: int, enabled: bool) -> None:
    with _connect() as conn:
        conn.execute("UPDATE clients SET auto_run = ? WHERE id = ?", (int(enabled), client_id))


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------
STALE_RUN_MINUTES = 30   # a run "in progress" for longer than this is assumed to have crashed


class RunInProgressError(Exception):
    """The client already has a run in progress."""


class SlotAlreadyHandledError(Exception):
    """A scheduled run (or a 'missed' record) already exists for this schedule slot."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_run(row: "sqlite3.Row | None") -> "dict | None":
    if row is None:
        return None
    run = dict(row)
    run["details"] = json.loads(run["details"]) if run["details"] else {"source": "", "files": []}
    return run


def start_run(client_id: int, trigger: str, scheduled_for: "str | None" = None) -> int:
    """Open a run for a client and return its id.

    Raises RunInProgressError if the client is already running, and
    SlotAlreadyHandledError if this scheduled slot was already run or marked missed.
    The check and the insert happen in one write transaction, so a manual click and
    the scheduler can never start the same client at the same moment.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=STALE_RUN_MINUTES)).isoformat(timespec="seconds")
    try:
        with _connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """UPDATE runs SET status = 'error', finished_at = ?,
                          message = 'The run was interrupted before it finished.'
                   WHERE client_id = ? AND status = 'running' AND started_at < ?""",
                (_now(), client_id, cutoff),
            )
            if conn.execute(
                "SELECT 1 FROM runs WHERE client_id = ? AND status = 'running'", (client_id,)
            ).fetchone():
                raise RunInProgressError(client_id)
            cur = conn.execute(
                """INSERT INTO runs (client_id, trigger, scheduled_for, started_at, status)
                   VALUES (?, ?, ?, ?, 'running')""",
                (client_id, trigger, scheduled_for, _now()),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        raise SlotAlreadyHandledError(client_id) from exc


def finish_run(
    run_id: int,
    status: str,
    processed: int = 0,
    failed: int = 0,
    skipped: int = 0,
    message: "str | None" = None,
    details: "dict | None" = None,
) -> None:
    with _connect() as conn:
        conn.execute(
            """UPDATE runs SET status = ?, finished_at = ?, processed = ?, failed = ?, skipped = ?,
                      message = ?, details = ?
               WHERE id = ?""",
            (status, _now(), processed, failed, skipped, message,
             json.dumps(details) if details is not None else None, run_id),
        )


def record_missed(client_id: int, scheduled_for: str) -> bool:
    """Record that a scheduled slot passed without a run. False if the slot was already handled."""
    now = _now()
    try:
        with _connect() as conn:
            conn.execute(
                """INSERT INTO runs (client_id, trigger, scheduled_for, started_at, finished_at, status, message)
                   VALUES (?, 'scheduled', ?, ?, ?, 'missed',
                           'The scheduler was not running at the scheduled time.')""",
                (client_id, scheduled_for, now, now),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def scheduled_run_exists(client_id: int, scheduled_for: str) -> bool:
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM runs WHERE client_id = ? AND scheduled_for = ?", (client_id, scheduled_for)
        ).fetchone()
    return row is not None


def runs_signature() -> tuple:
    """A small fingerprint of the run history. It changes whenever a run starts or finishes,
    so the dashboard can cheaply tell that something new happened."""
    with _connect() as conn:
        row = conn.execute(
            """SELECT COALESCE(MAX(id), 0),
                      COALESCE(SUM(status = 'running'), 0),
                      COALESCE(MAX(finished_at), '')
               FROM runs"""
        ).fetchone()
    return tuple(row)


def get_run(run_id: int) -> "dict | None":
    with _connect() as conn:
        return _row_to_run(conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone())


def latest_run(client_id: int) -> "dict | None":
    """The client's most recent run (manual or scheduled), or None."""
    with _connect() as conn:
        return _row_to_run(
            conn.execute("SELECT * FROM runs WHERE client_id = ? ORDER BY id DESC LIMIT 1", (client_id,)).fetchone()
        )


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------
def add_file(
    client_id: int,
    run_id: "int | None",
    original_name: str,
    stored_name: str,
    file_type: "str | None",
    extension: str,
    size_bytes: int,
    sha256: str,
    status: str,
    stage: "str | None" = None,
    reason: "str | None" = None,
    source: "str | None" = None,
    source_key: "str | None" = None,
    checks: "list | None" = None,
    content_hash: "str | None" = None,
) -> int:
    """Record a file received from a client and return its id."""
    now = _now()
    with _connect() as conn:
        cur = conn.execute(
            """INSERT INTO files
               (client_id, run_id, original_name, stored_name, file_type, extension, size_bytes,
                sha256, content_hash, status, stage, reason, source, source_key, checks, received_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (client_id, run_id, original_name, stored_name, file_type, extension, size_bytes,
             sha256, content_hash or sha256, status, stage, reason, source, source_key,
             json.dumps(checks) if checks is not None else None, now, now),
        )
        return cur.lastrowid


def update_file(
    file_id: int,
    status: str,
    stored_name: "str | None" = None,
    stage: "str | None" = None,
    reason: "str | None" = None,
    checks: "list | None" = None,
) -> None:
    """Move a file's record to a new status (raw -> processed / failed)."""
    with _connect() as conn:
        conn.execute(
            """UPDATE files SET status = ?, stored_name = COALESCE(?, stored_name),
                      stage = ?, reason = ?, checks = COALESCE(?, checks), updated_at = ?
               WHERE id = ?""",
            (status, stored_name, stage, reason,
             json.dumps(checks) if checks is not None else None, _now(), file_id),
        )


def find_earlier_copy(client_id: int, content_hash: str, before_id: int) -> "dict | None":
    """An earlier file of this client with the same content that was kept (raw or processed)."""
    with _connect() as conn:
        row = conn.execute(
            """SELECT * FROM files
               WHERE client_id = ? AND (content_hash = ? OR (content_hash IS NULL AND sha256 = ?))
                     AND id < ? AND status IN ('raw', 'processed')
               ORDER BY id LIMIT 1""",
            (client_id, content_hash, content_hash, before_id),
        ).fetchone()
    return dict(row) if row else None


def find_file(client_id: int, original_name: str, sha256: str) -> "dict | None":
    """The most recent record of this exact file (same name and content) for the client."""
    with _connect() as conn:
        row = conn.execute(
            """SELECT * FROM files WHERE client_id = ? AND original_name = ? AND sha256 = ?
               ORDER BY id DESC LIMIT 1""",
            (client_id, original_name, sha256),
        ).fetchone()
    return dict(row) if row else None


def find_file_by_key(client_id: int, source: str, source_key: str) -> "dict | None":
    """The most recent record of this exact version of a file at a source (no download needed)."""
    with _connect() as conn:
        row = conn.execute(
            """SELECT * FROM files WHERE client_id = ? AND source = ? AND source_key = ?
               ORDER BY id DESC LIMIT 1""",
            (client_id, source, source_key),
        ).fetchone()
    return dict(row) if row else None


def set_file_source_key(file_id: int, source: str, source_key: str) -> None:
    """Remember the source version of a file that was matched by content, so later runs skip it quickly."""
    with _connect() as conn:
        conn.execute("UPDATE files SET source = ?, source_key = ? WHERE id = ?", (source, source_key, file_id))


def list_files(client_id: int, limit: int = 200) -> "list[dict]":
    """The client's files, newest first."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM files WHERE client_id = ? ORDER BY id DESC LIMIT ?", (client_id, limit)
        ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# Scheduler heartbeat
# --------------------------------------------------------------------------
def heartbeat(pid: int) -> None:
    """Called by the orchestrator on every cycle so the dashboard can show whether it is alive."""
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO scheduler_status (id, last_seen, pid) VALUES (1, ?, ?)", (_now(), pid)
        )


def scheduler_last_seen() -> "datetime | None":
    with _connect() as conn:
        row = conn.execute("SELECT last_seen FROM scheduler_status WHERE id = 1").fetchone()
    return datetime.fromisoformat(row["last_seen"]) if row else None


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------
_EXCEPTION_COLUMNS = {
    "reason", "status", "attempts", "next_retry_at", "escalated_at", "file_id", "recommended_action",
}


def create_exception(
    client_id: int,
    type: str,
    reason: str,
    recommended_action: str,
    retryable: bool,
    status: str,
    max_attempts: int = 0,
    next_retry_at: "str | None" = None,
    file_name: "str | None" = None,
    file_id: "int | None" = None,
    source: "str | None" = None,
    run_id: "int | None" = None,
    escalated: bool = False,
) -> int:
    now = _now()
    with _connect() as conn:
        cur = conn.execute(
            """INSERT INTO exceptions
               (client_id, type, file_name, file_id, source, reason, recommended_action, retryable, status,
                attempts, max_attempts, next_retry_at, run_id, created_at, updated_at, escalated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)""",
            (client_id, type, file_name, file_id, source, reason, recommended_action, int(retryable), status,
             max_attempts, next_retry_at, run_id, now, now, now if escalated else None),
        )
        return cur.lastrowid


def update_exception(exception_id: int, **fields) -> None:
    unknown = set(fields) - _EXCEPTION_COLUMNS
    if unknown:
        raise ValueError(f"Unknown exception fields: {sorted(unknown)}")
    assignments = ", ".join(f"{name} = ?" for name in fields)
    with _connect() as conn:
        conn.execute(
            f"UPDATE exceptions SET {assignments}{', ' if assignments else ''}updated_at = ? WHERE id = ?",
            (*fields.values(), _now(), exception_id),
        )


def resolve_exception(exception_id: int, resolution: str) -> None:
    now = _now()
    with _connect() as conn:
        conn.execute(
            """UPDATE exceptions SET status = 'resolved', resolved_at = ?, resolution = ?,
                      next_retry_at = NULL, updated_at = ?
               WHERE id = ?""",
            (now, resolution, now, exception_id),
        )


def add_exception_event(exception_id: int, event: str, detail: "str | None" = None) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO exception_events (exception_id, at, event, detail) VALUES (?, ?, ?, ?)",
            (exception_id, _now(), event, detail),
        )


def open_exceptions(client_id: int) -> "list[dict]":
    """The client's exceptions that are not resolved yet."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM exceptions WHERE client_id = ? AND status != 'resolved' ORDER BY id", (client_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_exception(exception_id: int) -> "dict | None":
    with _connect() as conn:
        row = conn.execute("SELECT * FROM exceptions WHERE id = ?", (exception_id,)).fetchone()
    return dict(row) if row else None


def list_exceptions(view: str = "active", limit: int = 200) -> "list[dict]":
    """Exceptions for the dashboard, newest activity first. view: 'active', 'resolved' or 'all'."""
    where = {"active": "WHERE e.status != 'resolved'", "resolved": "WHERE e.status = 'resolved'"}.get(view, "")
    with _connect() as conn:
        rows = conn.execute(
            f"""SELECT e.*, c.client_name
                FROM exceptions e JOIN clients c ON c.id = e.client_id
                {where} ORDER BY e.updated_at DESC, e.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def exception_events(exception_id: int) -> "list[dict]":
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM exception_events WHERE exception_id = ? ORDER BY id", (exception_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def exception_counts() -> dict:
    """{'escalated': n, 'retrying': n, 'open': n, 'resolved': n}"""
    counts = {"escalated": 0, "retrying": 0, "open": 0, "resolved": 0}
    with _connect() as conn:
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM exceptions GROUP BY status"):
            counts[row["status"]] = row["n"]
    return counts


def due_retries(now_iso: str) -> "list[dict]":
    """Exceptions whose automatic retry is due."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM exceptions WHERE status = 'retrying' AND next_retry_at IS NOT NULL AND next_retry_at <= ?",
            (now_iso,),
        ).fetchall()
    return [dict(r) for r in rows]


def claim_retries(client_id: int, next_retry_at: str) -> None:
    """A retry run has started for the client: push its pending retries out so they aren't started twice."""
    with _connect() as conn:
        conn.execute(
            "UPDATE exceptions SET next_retry_at = ?, updated_at = ? WHERE client_id = ? AND status = 'retrying'",
            (next_retry_at, _now(), client_id),
        )


def exceptions_signature() -> tuple:
    """A small fingerprint that changes whenever any exception changes (used for live refresh)."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(updated_at), '') FROM exceptions"
        ).fetchone()
    return tuple(row)