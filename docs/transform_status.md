# Ready files, run status and hand-off (use case 5, Phase B)

## Input sources (`src/batch/sources.py`)

All sources are **read-only**. Ingestion (`src/dashboard`) is neither imported nor changed.

| Source | Files read | Status |
|---|---|---|
| `landing_raw` | `landing/<slug>/raw/` (files that passed ingestion's checks: name pattern, not empty, valid xlsx) | **default** |
| `raw_folder` | `Raw/<folder matching folder_regex>/` (the original layout) | `cli run Raw` keeps working as before |
| `ingestion_processed` | a future ingestion "processed" marker: the folder `landing/<client>/processed/`, or rows of a SQLite table | placeholder; refused unless `enabled: true` |

Ingestion's own `failed/` and `processed/` folders are never read by `landing_raw`.

Configuration lives in `clients.yaml` (paths relative to the project root):

```yaml
input:
  source: landing_raw                 # global default
  raw_folder: {root: Raw}
  landing_raw: {root: landing}
  ingestion_processed: {enabled: false, root: landing, marker: folder}
  # sqlite marker: {enabled: true, marker: sqlite, db: data/acquisition.db, table: ..., path_column: ...,
  #                 status_column: ..., client_column: ..., processed_value: processed}
clients:
  - name: demo_client_1
    folder_regex: '^Demo Client 1$'   # raw_folder
    display_name: Demo Client 1       # onboarding name -> landing/demo-client-1 (the dashboard's slug rule)
    # landing_folder: ...             # only to override the derived slug
    source: raw_folder                # optional per-client override
```

The CLI chooses the source like this:

- `cli run` with no folder uses the configured source.
- `cli run <folder>` reads that folder as `raw_folder`, which is the original behaviour; existing manifests and commands are unchanged.
- `--source` overrides the source for every client.

## Ready

A file is **ready** when all three hold:

- it is present in the active source;
- it is **stable**, meaning not modified in the last `batch.settle_seconds`. Ingestion copies with `copy2`: a file
  still being copied has a fresh modification time, and a finished copy gets the original time back.
- it has **no outcome** in `transform.db` for the same content SHA-256 + layout version + layout status + EDL version +
  conversion chains. When `transform.db` has no outcome for that content, the manifest decides.

Layout status is included so that approving a layout makes its held files ready again.

A file that is not ready is in one of these states:

| State | Meaning |
|---|---|
| done | published |
| failed | failed with nothing changed since |
| held | needs a person: awaiting approval, blocked, or needs a layout |
| copying | not stable yet |
| running | in the active run |

Some failures and holds become ready again on their own:

- failures the runner retries anyway (exception, timeout, EDL mismatch);
- "needs layout" files, after the set of layouts changes.

The **manifest** (`manifest.jsonl`) stays the source of truth for what a run skips. `transform.db` can be deleted at any time.

## Run status: `output_root/transform.db`

```sql
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
    state TEXT NOT NULL CHECK (state IN ('running', 'finished')),      -- shown as 'interrupted' if its pid is gone
    host TEXT, pid INTEGER, source TEXT, workers INTEGER, files INTEGER, exit_code INTEGER,
    totals TEXT /* JSON */, layouts_sha TEXT, heartbeat_at TEXT);
CREATE TABLE file_status (
    run_id TEXT NOT NULL REFERENCES runs(run_id), source_rel TEXT NOT NULL, client TEXT, file_name TEXT,
    sha256 TEXT, size INTEGER, lane TEXT,
    stage TEXT NOT NULL CHECK (stage IN ('queued','recognising','converting','validating','published','failed','held')),
    outcome TEXT, failure_kind TEXT, reason TEXT, spec TEXT, spec_version INTEGER, spec_status TEXT,
    edl TEXT, edl_version INTEGER, conversions_sha TEXT, certificate TEXT, csv TEXT, rows INTEGER,
    worker_pid INTEGER, queued_at TEXT, updated_at TEXT, finished_at TEXT,
    PRIMARY KEY (run_id, source_rel));
CREATE INDEX file_status_by_sha ON file_status (sha256, finished_at);
CREATE INDEX file_status_by_stage ON file_status (run_id, stage);
```

Stages move `queued → recognising → converting → validating → published | failed | held`. Files that never reach a
worker go straight to `failed`: unsupported type, too large, or no client mapping. The parent process updates
`heartbeat_at` about every 2 s while files are running.

**Safe with parallel workers:**

- **WAL journal.** Readers (`cli status`, the UI) never block writers and always see the last committed stage.
- **One connection per process.** Each worker process opens its own connection with a 10 s busy timeout; connections are never shared between processes.
- **Short writes.** Each stage change is one short autocommit `UPDATE` keyed by `(run_id, source_rel)`. SQLite serialises
  writers, so a write waits only milliseconds behind another.
- **Who writes what.** The parent writes `queued` (one transaction) and the final stage, after the file is published and its manifest record
  is on disk. Workers write the middle stages.
- **Best-effort.** If a write still fails (e.g. disk full) it is dropped with a warning; status never fails a file or a run.
- **One run at a time.** The run lock (`output_root/.run.lock`) still prevents two runs.

## `cli status [--client X] [--watch]`

`cli status` is read-only. It shows:

- the ready, done, failed, held and copying files per client in the active source;
- the latest run with each file's live stage.

`--watch` refreshes every 2 s (`--interval`) until Ctrl-C.

```bash
python -m src.cli status --clients demo/config/clients.yaml --specs demo/config/specs --watch
```

## Hand-off index: `<output_root>/<client>/<report>/_ready.json`

`_ready.json` is written after each run for every report folder that got a new publication. It lists every CSV
published in that folder now, using the latest publication of each CSV that is still present. Each entry gives:

- the CSV and its SHA-256;
- the row count;
- the certificate result and its file;
- the source file, its path and its SHA-256;
- the layout and its version, and the EDL and its version;
- when it was published and by which run.

It is written atomically (temporary file + rename). A run that publishes nothing leaves it untouched.

## Demo

`python demo/make_demo.py` also writes `demo/landing/demo-client-{1,2}/{raw,processed,failed}/`, the way ingestion
leaves them. This means the demo runs with the default source:

```bash
python -m src.cli run --clients demo/config/clients.yaml --specs demo/config/specs --out demo/output --settle 0 --no-prompt
```

`ALORICA_STAGE_DELAY_S=1` makes each stage pause for 1 s, so `status --watch` can be followed live. Use it for demos only.
