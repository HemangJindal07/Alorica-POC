# Alorica POC: Data Acquisition Dashboard

A Streamlit dashboard and a rule-based orchestrator for onboarding clients and getting each client's files from the source into the landing zone.

> **Status:** work in progress. Onboarding, scheduled and manual acquisition from a shared folder and SharePoint, landing-zone movement, automated validation and exception management are done. Later pipeline stages (transformation, cleansing, quality assurance, reporting readiness) are not built yet.

## What it does today

- **Client list.** Each client is a card showing the client, its sources (shared folder and/or SharePoint), accepted file types, extraction schedule (with the next automatic run), an **Auto-run** toggle and a **Start acquisition** button.
- **Two ways to acquire files:**
  - **Automatic.** The orchestrator runs each client with Auto-run on at its scheduled time.
  - **Manual.** The analyst clicks **Start acquisition**.
  Both use the same code (`ingestion.service.run_feed`), are recorded in the same run history, and can never run the same client at the same time.
- **Results.** Under each client's row, a collapsible line shows its latest run (scheduled or manual) and what happened to each file: processed (with its new name), failed (with the reason) or skipped.
- **Automated validation.** Every file gets five checks (type, duplicate, size, arrival time, format). Each is shown as a PASS or FAIL badge, and a file with any FAIL is kept out of the next stage.
- **Exception management.** Every failure becomes an exception with a recommended action. Failures that may be temporary are retried automatically, the rest are escalated or flagged, and each exception keeps its full history. They are listed in the **Exceptions** tab.
- **Client onboarding.** The sidebar form takes the name, the **sources** (shared folder, SharePoint or both, with the SharePoint site and folder when SharePoint is chosen), the file types the client sends (PDF, Excel, CSV, Text, Word, JSON, XML), frequency (Daily, Weekly or Monthly), run day, extraction time, optional validation rules (size limits and an expected arrival time) and whether to run automatically. Names must be unique (case-insensitive).
- **Client filter.** A dropdown above the list narrows the view to one client.
- **Scheduler status.** The sidebar shows whether the orchestrator is running.
- **Live updates.** The page checks for new runs every 10 seconds and refreshes itself, so runs started by the orchestrator appear without clicking anything.

## Project structure

```
Alorica-POC/
├── src/
│   ├── ingestion/            # shared core, used by the dashboard AND the orchestrator
│   │   ├── database.py       # SQLite: clients, runs, files, exceptions, scheduler heartbeat, migrations
│   │   ├── schedule.py       # schedule rules: latest / next scheduled time
│   │   ├── service.py        # run_feed: the one place a run happens
│   │   ├── sources.py        # where files come from: shared folder, SharePoint
│   │   ├── sharepoint.py     # SharePoint through Microsoft Graph (signed-in user)
│   │   ├── acquisition.py    # step 1: sources -> raw (accepted types) or failed (other types)
│   │   ├── processing.py     # step 2: validate -> rename -> processed, or failed
│   │   ├── validation.py     # the five validation checks and their PASS / FAIL results
│   │   ├── exceptions.py     # exception detection, retry, escalation and auto-resolution
│   │   ├── checks.py         # file types and the content (format) check
│   │   └── landing.py        # creates landing/<client>/{raw,processed,failed}
│   ├── orchestrator/
│   │   ├── main.py           # entry point: python src/orchestrator/main.py
│   │   └── scheduler.py      # one scheduler pass (which clients are due)
│   └── dashboard/
│       └── app.py            # Streamlit UI
├── source/                   # shared-folder source: source/<Client name>/...
├── sharepoint_login.py       # one-time SharePoint sign-in
├── .env.example              # settings template (copy to .env)
├── landing/                  # per-client landing folders (created at runtime, not committed)
├── data/acquisition.db       # SQLite database (created automatically, not committed)
├── .streamlit/config.toml    # light theme with the blue accent
├── requirements.txt
└── README.md
```

## Getting started

Requires Python 3.10 or newer.

```powershell
# from the project root
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# terminal 1: the dashboard
streamlit run src/dashboard/app.py

# terminal 2: the orchestrator (needed for automatic runs)
python src/orchestrator/main.py
```

The dashboard works without the orchestrator; manual runs are unaffected. The sidebar shows **Scheduler: Offline** until the orchestrator is started. Stop either process with `Ctrl+C`. If you change the code while a process is running, restart it.

On first run the app creates `data/acquisition.db` and fills it with five demo clients (Auto-run off). To start empty, set `SEED_CLIENTS = []` in `src/ingestion/database.py` before the first run.

### SharePoint setup (one time)

SharePoint is read through Microsoft Graph, signed in as a user (a browser sign-in, no client secret).

1. Copy `.env.example` to `.env` and fill in `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `SHAREPOINT_HOSTNAME`.
2. Run `python sharepoint_login.py`. A browser opens for you to sign in, and it then prints the libraries it can see on your site, which confirms the connection.
3. The sign-in is saved in `data/sharepoint_token_cache.json` (git-ignored). The dashboard and the orchestrator use it silently. If it expires or is revoked, runs report "SharePoint sign-in is missing or has expired", and you run the login script again.

The files are read as the signed-in user, so that user must have access to the library. The token cache is as sensitive as a password.

### Configuration (optional environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `SHAREPOINT_SITE` / `SHAREPOINT_LIBRARY` | (empty) | Defaults offered in the onboarding form |
| `SCHEDULE_TIMEZONE` | `UTC` | Time zone the schedule times are in, e.g. `Asia/Kolkata` |
| `ORCHESTRATOR_TICK_SECONDS` | `30` | How often the orchestrator checks for due clients |
| `ORCHESTRATOR_GRACE_MINUTES` | `60` | How late after its scheduled time a run may still start |
| `ORCHESTRATOR_MAX_PARALLEL` | `4` | Clients acquired at the same time |
| `RETRY_MAX_ATTEMPTS` | `3` | Automatic retries before an exception is escalated |
| `RETRY_DELAY_MINUTES` | `10` | Wait between automatic retries |

## Scheduling

A client's schedule is its frequency, run time and run day:

- **Daily:** every day at the run time.
- **Weekly:** on the chosen weekday.
- **Monthly:** on the chosen day of the month. In shorter months it runs on the last day.

Times are in UTC unless `SCHEDULE_TIMEZONE` is set, and the dashboard labels the time zone next to every time.

The orchestrator checks the database every few seconds. For each client with Auto-run on it finds the latest schedule slot and then:

1. If that slot already has a run, it does nothing.
2. If the slot is within the grace period, it starts the run.
3. Otherwise the slot was missed (for example the orchestrator was stopped), and a "missed" entry is recorded and shown on the dashboard.

Because all state is in the database, restarting the orchestrator never loses or repeats a run. A slot from before the client was onboarded is ignored. Existing clients from before scheduling was added stay manual-only until you switch their toggle on.

To try it, onboard a client whose time is a couple of minutes ahead of the current UTC time (shown in the dashboard header), leave **Run automatically** ticked and watch the orchestrator terminal.

## How a run works

A client can have one or more **sources**, chosen when it is onboarded:

- **Shared folder:** `source/<Client name>/`, matched to the client by name (ignoring case, spaces and punctuation).
- **SharePoint:** a library folder written as `<Library> / <Folder>`, on the client's SharePoint site. For example, site `Alorica-POC` and folder `Alorica-Data-Ingestion-POC / Centene`. Only the files directly in that folder are read, not subfolders.

If a client has both, each run reads both. One source being unavailable (for example an expired SharePoint sign-in) is reported in the results and doesn't stop the other.

Every file found goes through two steps:

**Step 1: receive (`acquisition.py`).** A file's type comes from its extension (`.xlsx` is Excel, `.pdf` is PDF, and so on).
- A type the client accepts is copied to `landing/<client>/raw/`.
- Any other type is copied to `landing/<client>/failed/` and recorded as failed.

**Step 2: validate and process (`processing.py`, `validation.py`).** Each file waiting in `raw/` goes through five checks. All of them are evaluated and recorded with the expected value, the actual value and a PASS or FAIL, so you can see exactly which passed and which failed:

| Check | PASS when | Configured per client |
|---|---|---|
| Type | The file type is one the client accepts (this is checked first: other types never reach `raw/`) | File types |
| Duplicate | No earlier file of this client has the same content, whatever its name or source. For Excel and Word files the document content is compared and metadata is ignored, because SharePoint can add its own metadata to Office files | Always on |
| Size | Within the minimum and maximum size | Optional size limits (MB) |
| Arrival | Received by the expected time plus the allowed delay (early is fine) | Optional expected time (UTC) and delay |
| Format | The content really is what the extension says (table below) | Always on |

Size and arrival are skipped (not shown) when they aren't configured. "Arrival" is the time the file reached the landing zone, in UTC. A file that has been seen before at the source (same SharePoint version, or the same local file) is skipped, not treated as a duplicate; a duplicate is a new delivery with content that was already received.

The format check looks inside the file:

| Type | Passes when |
|---|---|
| PDF | Has a PDF header and an end-of-file marker (not truncated) |
| Excel | A genuine `.xlsx` / `.xlsm` workbook, or a real `.xls` file |
| CSV | Readable text, and every row has the same number of columns |
| Text | Readable text (UTF-8, UTF-16 or Windows-1252), not binary |
| Word | A genuine `.docx`, or a real `.doc` file |
| JSON / XML | Parses correctly |

Every type must also be non-empty. Then:

- **All checks passed:** the file is renamed to `<client>_<source>_<yyyymmdd>` plus its extension, for example `centrene_source_20261204.xlsx`, and moved to `processed/`. When more than one file comes (several in the same run, or one was already processed earlier that day) the time is added: `centrene_source_20261204_103015.xlsx`. If that name is taken, the time moves on to the next free second.
- **Any check failed:** the file is moved from `raw/` to `failed/` with its original name, and never goes further.
- The `files` table and the dashboard are updated either way, and failures are tracked as exceptions.

Other behaviour:

- `<source>` in the name is `source` for the shared folder and `sharepoint` for SharePoint (`NAME_TOKEN` in `sources.py`). Files from different sources are numbered separately.
- Files are **copied** or downloaded, so the originals stay at the source.
- A file already received with the same name and content is **skipped**, so running twice (or manual plus scheduled) is harmless. SharePoint files that haven't changed aren't downloaded again. A file that failed earlier and is later corrected at the source is treated as new.
- Hidden files and Excel lock files (`~$...`) are ignored.
- A client with no file types set can't accept any file; its runs report an error.

## Exception management

Every failure becomes an **exception** (`exceptions.py`) with a recommended action. What happens depends on the kind of failure:

| Failure | Raised when | What the system does |
|---|---|---|
| Source unavailable | A source can't be read (folder missing, SharePoint unreachable) | **Retries** automatically, then escalates |
| Missing file | A scheduled run (or its retry) finds no new file | **Retries** (re-checks arrival), then escalates |
| Transfer failed | A file can't be copied or downloaded | **Retries**, then escalates |
| Access or sign-in problem | SharePoint sign-in expired or access denied | **Escalates** at once; intervention needed |
| Validation failed | Any check on a file fails | **Escalates**; the file is already in `failed/` |
| Duplicate file | Identical content was already received | **Flags** it; not reprocessed |
| Configuration issue / unexpected error | The client is set up wrongly, or a run crashes | **Escalates** |

- **Retries** are started by the orchestrator: `RETRY_MAX_ATTEMPTS` times (default 3), `RETRY_DELAY_MINUTES` apart (default 10). A retry run is recorded like any other run. If every retry fails, the exception is escalated.
- **Escalated** means someone must act. It is shown in the dashboard and logged as an error; the code has a marked spot to send an email, Teams message or ticket later.
- The same problem is **never recorded twice** while it is open. Another occurrence adds a "Seen again" entry to the same exception.
- **Automatic recovery:** an exception closes itself when the problem goes away. Examples: the source is readable again, a file finally arrives, or a corrected file passes validation.
- **Analysts** can open an exception to see its history, then use **Retry now** (for retryable ones) or **Mark resolved** (for example after confirming a flagged duplicate is harmless).
- Missing-file exceptions are only raised by scheduled runs and retries. A manual click that finds nothing new isn't treated as a problem.

## Run history

Every run, manual or scheduled, is stored in the `runs` table: trigger, time, status (`success`, `partial`, `failed`, `error`, `missed` or `running`), counts of processed, failed and skipped files, and the per-file details. A run still marked `running` after 30 minutes is assumed to have crashed and is closed as `error`.

## Data model

`clients`:

| Column | Description |
|---|---|
| `id` | Auto-incrementing primary key |
| `client_name` | Unique, case-insensitive |
| `sharepoint_site` | SharePoint site name (the part after `/sites/` in its URL) |
| `folder_path` | Library and folder, e.g. `Shared Documents / Monthly Extracts` |
| `file_types` | Accepted file types, comma-separated, e.g. `Excel,PDF` |
| `min_size_mb`, `max_size_mb` | Optional size limits (empty = no limit) |
| `expected_arrival`, `arrival_tolerance_min` | Optional expected arrival time (`HH:MM`, UTC) and the allowed delay in minutes |
| `sources` | `Shared folder`, `SharePoint` or both, comma-separated |
| `sharepoint_site`, `folder_path` | SharePoint site and `<Library> / <Folder>` (used when SharePoint is a source) |
| `frequency` | `Daily`, `Weekly` or `Monthly` |
| `run_time` | Run time in 24-hour `HH:MM` |
| `run_day` | Weekly: 0 (Monday) to 6 (Sunday). Monthly: day of month. Daily: empty |
| `auto_run` | 1 if the orchestrator runs this client automatically |
| `folder_name` | Landing folder name, set once at onboarding (unique) |
| `created_at` | Timestamp (UTC) |

`files` (one row per file received):

| Column | Description |
|---|---|
| `client_id`, `run_id` | The client and the run that received the file |
| `source`, `source_key` | Where it came from, and an id for that exact version at the source |
| `checks` | JSON with every validation check: expected, actual and PASS / FAIL |
| `original_name` | Name as received from the source |
| `stored_name` | Current name on disk (the new name once processed) |
| `file_type`, `extension`, `size_bytes`, `sha256` | What the file is |
| `status` | `raw`, `processed` or `failed` |
| `stage`, `reason` | For failures: `type_check` or `format_check`, and why |
| `received_at`, `updated_at` | Timestamps (UTC) |

`exceptions` (one row per failure) and `exception_events` (its history):

| Column | Description |
|---|---|
| `type`, `status` | The kind of failure, and `open` (flagged), `retrying`, `escalated` or `resolved` |
| `client_id`, `file_name`, `source` | What is affected |
| `reason`, `recommended_action` | What went wrong and what to do about it |
| `attempts`, `max_attempts`, `next_retry_at` | Retry state |
| `created_at`, `escalated_at`, `resolved_at`, `resolution` | Timestamps and how it ended |
| `exception_events` | One row per event: opened, retry scheduled, retry failed, escalated, seen again, resolved |

Databases from earlier versions are upgraded automatically at startup. A client that had an expected file name gets the type of its extension (for example `.xlsx` becomes Excel).

## Landing zone

Each client has a folder under `landing/`, named after the client:

```
landing/
├── northwind-traders/
│   ├── raw/         files received, waiting for the format check
│   ├── processed/   files that passed all checks, renamed
│   └── failed/      files of a type the client doesn't accept, or that failed the format check
└── contoso-ltd/
    └── ...
```

The folder name is a slug of the client name (`Northwind Traders` becomes `northwind-traders`). If it is already taken the client id is appended (`contoso-ltd-2`). The name is stored in the database and never changes, so renaming a client later does not orphan its folder. Folders are created when a client is onboarded, and any that are missing are created at startup.

## Roadmap

1. **Notifications.** Send escalations by email, Teams or a ticket (the hook is in `exceptions.py`).
2. **Per-client retry policy and contact.** Let each client set its own retry count, delay and owner.
3. **File history view.** Browse the `files` table from the dashboard, with the checks of every file.
4. **Later stages.** Record-level and schema validation, transformation, cleansing, quality assurance and reporting readiness.
5. **Unattended SharePoint access.** Move from the signed-in user to an app identity with `Sites.Selected` or `Lists.SelectedOperations.Selected`, so the sign-in doesn't depend on one person.
6. **Edit client.** Change a client's settings from the dashboard.