"""
Run status store: output_root/transform.db (SQLite, WAL). Live progress for `cli status --watch` and the UI.

The manifest (manifest.jsonl) stays the source of truth for "already processed"; this database is a view
that can be deleted at any time (the next run recreates it, and `ready` falls back to the manifest).

Tables
- runs: one row per run (who, where, when, state, totals, the layouts fingerprint at the start).
- audit: one row per action taken from the dashboard (who, when, what, result).
- file_status: one row per file per run; `stage` moves
      queued -> recognising -> converting -> validating -> published | failed | held
  (held = needs a person: awaiting approval, blocked layout, needs layout). Files decided without a worker
  (unsupported type, too large, no client) go straight to failed.

Concurrency (parallel workers)
- WAL journal: readers (status, UI) never block the writers and always see the last committed stage.
- Every process opens its OWN connection (connections are never shared across processes) with a busy
  timeout, and each stage change is ONE short autocommit statement keyed by (run_id, source_rel). SQLite
  serialises writers; a write waits at most a few milliseconds behind another. If a write still fails
  (e.g. disk full) it is dropped with a warning: status is best-effort and never fails a file or a run.
- The parent writes queued and the final stage (after publishing); workers write the middle stages. The run
  lock (output_root/.run.lock) still guarantees one run at a time.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import sqlite3
import sys
from pathlib import Path

STAGES = ("queued", "recognising", "converting", "validating", "published", "failed", "held")
FINAL = ("published", "failed", "held")
DB_NAME = "transform.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id         TEXT PRIMARY KEY,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    state          TEXT NOT NULL CHECK (state IN ('running', 'finished')),
    host           TEXT,
    pid            INTEGER,
    source         TEXT,              -- input source(s) of the run, e.g. landing_raw
    workers        INTEGER,
    files          INTEGER,           -- files sent to workers
    exit_code      INTEGER,
    totals         TEXT,              -- JSON {status: count}
    layouts_sha    TEXT,              -- fingerprint of every layout's name/version/status/EDL version at the start
    heartbeat_at   TEXT
);
CREATE TABLE IF NOT EXISTS file_status (
    run_id          TEXT NOT NULL REFERENCES runs(run_id),
    source_rel      TEXT NOT NULL,    -- path relative to the source root (the manifest key)
    client          TEXT,
    file_name       TEXT,
    sha256          TEXT,
    size            INTEGER,
    lane            TEXT,             -- normal | large
    stage           TEXT NOT NULL CHECK (stage IN ('queued', 'recognising', 'converting', 'validating',
                                                   'published', 'failed', 'held')),
    outcome         TEXT,             -- the runner's status: published, failed, awaiting_approval, blocked, ...
    failure_kind    TEXT,
    reason          TEXT,
    spec            TEXT,
    spec_version    INTEGER,
    spec_status     TEXT,
    edl             TEXT,
    edl_version     INTEGER,
    conversions_sha TEXT,
    certificate     TEXT,             -- PASSED | FAILED
    csv             TEXT,             -- published CSV, relative to the output root
    rows            INTEGER,
    worker_pid      INTEGER,
    queued_at       TEXT,
    updated_at      TEXT,
    finished_at     TEXT,
    PRIMARY KEY (run_id, source_rel)
);
CREATE INDEX IF NOT EXISTS file_status_by_sha ON file_status (sha256, finished_at);
CREATE INDEX IF NOT EXISTS file_status_by_stage ON file_status (run_id, stage);
CREATE TABLE IF NOT EXISTS audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    who        TEXT NOT NULL,
    action     TEXT NOT NULL,     -- run, retry, approve, mapping_add, demo_generate, demo_unmapped, demo_new_file
    workspace  TEXT,
    target     TEXT,              -- client / file / layout / mapping table
    details    TEXT,              -- JSON
    result     TEXT               -- started, approved, refused, saved, done, failed ...
);
CREATE TABLE IF NOT EXISTS builder_family (       -- Layout Builder (LB-5): one row per report family
    family         TEXT PRIMARY KEY,              -- <client>:<fingerprint id>
    client         TEXT NOT NULL,
    fingerprint    TEXT NOT NULL,
    title          TEXT,
    state          TEXT NOT NULL CHECK (state IN ('queued', 'building', 'proposed', 'needs_engineer', 'no_edl',
                                                  'approved')),
    build_key      TEXT,                          -- key of the last build (or of the queued one)
    samples        TEXT,                          -- JSON [{file, sha256}] of the last build (no paths, no values)
    edl            TEXT,
    edl_version    INTEGER,
    layout         TEXT,                          -- the draft written (proposed) / approved
    layout_version INTEGER,
    layout_change  TEXT,
    reasons        TEXT,                          -- JSON list of reasons (needs_engineer, no_edl)
    result         TEXT,                          -- builder result.json, relative to the output root
    first_seen     TEXT,
    queued_at      TEXT,
    started_at     TEXT,
    finished_at    TEXT,
    updated_at     TEXT,
    builds         INTEGER NOT NULL DEFAULT 0,
    revision       INTEGER,                       -- the draft's revision (1 = first written)
    revision_reason TEXT
);
CREATE TABLE IF NOT EXISTS builder_history (      -- every build, held-file trial and revision of a family
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    family         TEXT NOT NULL,
    at             TEXT NOT NULL,
    event          TEXT NOT NULL,                 -- build | rebuild | forced_rebuild | held_trial | revision
    state          TEXT,
    layout         TEXT,
    layout_version INTEGER,
    revision       INTEGER,
    reasons        TEXT,                          -- JSON
    samples        TEXT,                          -- JSON [{file, sha256}]
    who            TEXT
);
CREATE TABLE IF NOT EXISTS builder_held (         -- files held for a builder draft, trial-run against it
    family         TEXT NOT NULL,
    layout         TEXT NOT NULL,
    layout_version INTEGER NOT NULL,
    draft_sha      TEXT NOT NULL,                 -- the draft file's hash: a revision is trial-run again
    sha256         TEXT NOT NULL,
    file           TEXT NOT NULL,
    pointer        TEXT,                          -- local path of the file (never leaves the machine)
    outcome        TEXT NOT NULL,                 -- pass | data problem | file problem | layout problem
    problems       TEXT,                          -- JSON (classes, cells, counts; no values)
    triggered      INTEGER NOT NULL DEFAULT 0,    -- 1: it made the builder revise the draft
    run_id         TEXT,                          -- the dry run with its certificate
    at             TEXT NOT NULL,
    PRIMARY KEY (family, draft_sha, sha256)
);
CREATE TABLE IF NOT EXISTS builder_build (        -- every key ever built: the same key is never built twice
    build_key  TEXT PRIMARY KEY,
    family     TEXT NOT NULL,
    at         TEXT NOT NULL,
    state      TEXT NOT NULL
);
"""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="milliseconds")


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=10, isolation_level=None)   # autocommit: one statement = one write
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.executescript(SCHEMA)
    con.execute("PRAGMA busy_timeout=10000")
    con.row_factory = sqlite3.Row
    return con


def _safe(fn):
    def wrap(*a, **kw):
        try:
            return fn(*a, **kw)
        except sqlite3.Error as exc:                     # status is best-effort: never fail a file or a run
            print(f"warning: run status not recorded ({type(exc).__name__}: {exc})", file=sys.stderr)
            return None
    return wrap


class StatusDB:
    """Writer used by the runner (parent) and by each worker (its own instance and connection)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.con = connect(self.path)

    def close(self) -> None:
        self.con.close()

    @_safe
    def start_run(self, run_id: str, source: str, workers: int, layouts_sha: str) -> None:
        self.con.execute("INSERT OR REPLACE INTO runs (run_id, started_at, state, host, pid, source, workers, "
                         "layouts_sha, heartbeat_at) VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?)",
                         (run_id, _now(), socket.gethostname(), os.getpid(), source, workers, layouts_sha, _now()))

    @_safe
    def queue(self, run_id: str, files: list[dict]) -> None:
        """All files of the run at once (one transaction)."""
        now = _now()
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            self.con.executemany(
                "INSERT OR REPLACE INTO file_status (run_id, source_rel, client, file_name, sha256, size, lane, stage, "
                "queued_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
                [(run_id, f["rel"], f["client"], f["name"], f["sha256"], f["size"], f.get("lane"), now, now)
                 for f in files])

    @_safe
    def stage(self, run_id: str, rel: str, stage: str, **kw) -> None:
        assert stage in STAGES and not set(kw) - {"spec", "spec_version", "spec_status", "edl", "edl_version",
                                                  "conversions_sha", "worker_pid"}
        sets = ", ".join(["stage = ?", "updated_at = ?"] + [f"{k} = ?" for k in kw])
        self.con.execute(f"UPDATE file_status SET {sets} WHERE run_id = ? AND source_rel = ?",
                         (stage, _now(), *kw.values(), run_id, rel))

    @_safe
    def finish(self, run_id: str, rec: dict, stage: str) -> None:
        """The final stage, from the manifest record the runner just wrote (inserted if never queued)."""
        now = _now()
        outputs = rec.get("outputs") or {}
        self.con.execute(
            "INSERT INTO file_status (run_id, source_rel, client, file_name, sha256, size, lane, stage, outcome, "
            "failure_kind, reason, spec, spec_version, spec_status, edl, edl_version, conversions_sha, certificate, "
            "csv, rows, worker_pid, queued_at, updated_at, finished_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (run_id, source_rel) DO UPDATE SET stage = excluded.stage, outcome = excluded.outcome, "
            "failure_kind = excluded.failure_kind, reason = excluded.reason, spec = excluded.spec, "
            "spec_version = excluded.spec_version, spec_status = excluded.spec_status, edl = excluded.edl, "
            "edl_version = excluded.edl_version, conversions_sha = excluded.conversions_sha, "
            "certificate = excluded.certificate, csv = excluded.csv, rows = excluded.rows, "
            "worker_pid = COALESCE(excluded.worker_pid, file_status.worker_pid), "
            "updated_at = excluded.updated_at, finished_at = excluded.finished_at",
            (run_id, rec["source_rel"], rec.get("client"), rec.get("source_name"), rec.get("sha256"), rec.get("size"),
             rec.get("lane"), stage, rec.get("status"), rec.get("failure_kind"), (rec.get("reason") or "")[:500],
             rec.get("spec"), rec.get("spec_version"), rec.get("spec_status"), rec.get("edl"), rec.get("edl_version"),
             rec.get("conversions_sha"), rec.get("certificate"), outputs.get("csv"), rec.get("rows"),
             rec.get("worker_pid"), now, now, now))

    @_safe
    def heartbeat(self, run_id: str) -> None:
        self.con.execute("UPDATE runs SET heartbeat_at = ? WHERE run_id = ?", (_now(), run_id))

    @_safe
    def end_run(self, run_id: str, files: int, exit_code: int, totals: dict) -> None:
        self.con.execute("UPDATE runs SET state = 'finished', finished_at = ?, files = ?, exit_code = ?, totals = ?, "
                         "heartbeat_at = ? WHERE run_id = ?",
                         (_now(), files, exit_code, json.dumps(totals, sort_keys=True), _now(), run_id))


def final_stage(status: str) -> str:
    """The runner's per-file status -> the final stage."""
    if status in ("published", "published_with_exceptions"):
        return "published"
    if status == "failed":
        return "failed"
    return "held"          # awaiting_approval, blocked, needs_layout, dry_run_passed


def os_user() -> str:
    """The operating-system user name: the default name of every audited action (CLI, scheduler, dashboard)."""
    import getpass
    try:
        name = getpass.getuser()
    except Exception:                      # noqa: BLE001 - no user database entry (containers)
        name = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    return name.strip() or "unknown-user"


def record_audit(out_root: Path, who: str, action: str, workspace: str | None = None, target: str | None = None,
                 details: dict | None = None, result: str | None = None) -> int:
    """One audit row (UI and CLI actions). Unlike run status this is not best-effort: an error is raised.
    Every action has a name: an empty one becomes the OS user name."""
    who = (who or "").strip() or os_user()
    Path(out_root).mkdir(parents=True, exist_ok=True)
    con = connect(Path(out_root) / DB_NAME)
    try:
        cur = con.execute("INSERT INTO audit (at, who, action, workspace, target, details, result) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (_now(), who, action, workspace, target, json.dumps(details or {}, sort_keys=True), result))
        return int(cur.lastrowid)
    finally:
        con.close()


# --------------------------------------------------------------------------- readers (status, UI)

def open_readonly(out_root: Path) -> sqlite3.Connection | None:
    p = out_root / DB_NAME
    if not p.exists():
        return None
    try:
        return connect(p, readonly=True)
    except sqlite3.Error:
        return None


def latest_outcomes(con: sqlite3.Connection | None) -> dict[str, dict]:
    """sha256 -> the latest FINISHED file_status row (any run, any path) with that content."""
    if con is None:
        return {}
    out: dict[str, dict] = {}
    # a passing dry run of an approved layout publishes nothing: it does not replace the file's real outcome
    for r in con.execute("SELECT * FROM file_status WHERE finished_at IS NOT NULL "
                         "AND COALESCE(outcome, '') != 'dry_run_passed' ORDER BY finished_at"):
        out[r["sha256"]] = dict(r)
    return out


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def latest_run(con: sqlite3.Connection | None) -> dict | None:
    if con is None:
        return None
    r = con.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    if r is None:
        return None
    run = dict(r)
    if run["state"] == "running" and run["host"] == socket.gethostname() and not _pid_alive(run["pid"]):
        run["state"] = "interrupted"      # the process is gone; the next run recovers (manifest + staging)
    return run


def run_files(con: sqlite3.Connection | None, run_id: str, client: str | None = None) -> list[dict]:
    if con is None:
        return []
    q = "SELECT * FROM file_status WHERE run_id = ?" + (" AND client = ?" if client else "") + " ORDER BY source_rel"
    return [dict(r) for r in con.execute(q, (run_id, client) if client else (run_id,))]
