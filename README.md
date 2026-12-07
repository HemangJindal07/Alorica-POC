# Alorica POC: Data Acquisition Dashboard

A Streamlit dashboard and a rule-based orchestrator for onboarding clients and getting each client's files from the source into the landing zone.

> **Status:** work in progress. Client onboarding, SQLite storage, scheduled and manual acquisition, the format check, renaming, the `raw` → `processed` / `failed` flow and run and file history are done. Acquisition currently reads from a shared folder (`source/`); SharePoint will replace it later.

## What it does today

- **Client list.** Each client is a card showing the client, source location, accepted file types, extraction schedule (with the next automatic run), an **Auto-run** toggle and a **Start acquisition** button.
- **Two ways to acquire files:**
  - **Automatic.** The orchestrator runs each client with Auto-run on at its scheduled time.
  - **Manual.** The analyst clicks **Start acquisition**.
  Both use the same code (`ingestion.service.run_feed`), are recorded in the same run history, and can never run the same client at the same time.
- **Results.** Under each client's row, a collapsible line shows its latest run (scheduled or manual) and what happened to each file: processed (with its new name), failed (with the reason) or skipped.
- **Client onboarding.** The sidebar form takes name, SharePoint site, folder path, the file types the client sends (PDF, Excel, CSV, Text, Word, JSON, XML), frequency (Daily, Weekly or Monthly), run day, extraction time and whether to run automatically. Names must be unique (case-insensitive).
- **Client filter.** A dropdown above the list narrows the view to one client.
- **Scheduler status.** The sidebar shows whether the orchestrator is running.
- **Live updates.** The page checks for new runs every 10 seconds and refreshes itself, so runs started by the orchestrator appear without clicking anything.

## Project structure

```
Alorica-POC/
├── src/
│   ├── ingestion/            # shared core, used by the dashboard AND the orchestrator
│   │   ├── database.py       # SQLite: clients, runs, scheduler heartbeat, migrations
│   │   ├── schedule.py       # schedule rules: latest / next scheduled time
│   │   ├── service.py        # run_feed: the one place a run happens
│   │   ├── acquisition.py    # step 1: source -> raw (accepted types) or failed (other types)
│   │   ├── processing.py     # step 2: format check -> rename -> processed, or failed
│   │   ├── checks.py         # file types and the format check
│   │   └── landing.py        # creates landing/<client>/{raw,processed,failed}
│   ├── orchestrator/
│   │   ├── main.py           # entry point: python src/orchestrator/main.py
│   │   └── scheduler.py      # one scheduler pass (which clients are due)
│   └── dashboard/
│       └── app.py            # Streamlit UI
├── source/                   # stand-in for SharePoint: source/<Client name>/*.xlsx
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

### Configuration (optional environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `SCHEDULE_TIMEZONE` | `UTC` | Time zone the schedule times are in, e.g. `Asia/Kolkata` |
| `ORCHESTRATOR_TICK_SECONDS` | `30` | How often the orchestrator checks for due clients |
| `ORCHESTRATOR_GRACE_MINUTES` | `60` | How late after its scheduled time a run may still start |
| `ORCHESTRATOR_MAX_PARALLEL` | `4` | Clients acquired at the same time |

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

The source is a shared folder with one subfolder per client, matched by client name (ignoring case, spaces and punctuation):

```
source/
└── Centrene/
    ├── Centrene_Schedules_20261123.xlsx
    └── ...
```

Every file found there goes through two steps:

**Step 1: receive (`acquisition.py`).** A file's type comes from its extension (`.xlsx` is Excel, `.pdf` is PDF, and so on).
- A type the client accepts is copied to `landing/<client>/raw/`.
- Any other type is copied to `landing/<client>/failed/` and recorded as failed.

**Step 2: process (`processing.py`).** Each file waiting in `raw/` gets the **format check**, which looks inside the file to confirm the content matches its type:

| Type | Passes when |
|---|---|
| PDF | Has a PDF header and an end-of-file marker (not truncated) |
| Excel | A genuine `.xlsx` / `.xlsm` workbook, or a real `.xls` file |
| CSV | Readable text, and every row has the same number of columns |
| Text | Readable text (UTF-8, UTF-16 or Windows-1252), not binary |
| Word | A genuine `.docx`, or a real `.doc` file |
| JSON / XML | Parses correctly |

Every type must also be non-empty. Then:

- **Passed:** the file is renamed to `<client>_<source>_<yyyymmdd>` plus its extension, for example `centrene_source_20261204.xlsx`, and moved to `processed/`. When more than one file comes (several in the same run, or one was already processed earlier that day) the time is added: `centrene_source_20261204_103015.xlsx`. If that name is taken, the time moves on to the next free second.
- **Failed:** the file is moved from `raw/` to `failed/` with its original name.
- The `files` table and the dashboard are updated either way.

Other behaviour:

- `<source>` in the name is `source` for now. It will become `sharepoint` when SharePoint replaces the folder (`SOURCE_NAME` in `acquisition.py`).
- Files are **copied** from `source/`, so the originals stay there.
- A file already received with the same name and content is **skipped**, so running twice (or manual plus scheduled) is harmless. A file that failed earlier and is later corrected in `source/` is treated as new.
- Hidden files and Excel lock files (`~$...`) are ignored.
- A client with no file types set can't accept any file; its runs report an error.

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
| `original_name` | Name as received from the source |
| `stored_name` | Current name on disk (the new name once processed) |
| `file_type`, `extension`, `size_bytes`, `sha256` | What the file is |
| `status` | `raw`, `processed` or `failed` |
| `stage`, `reason` | For failures: `type_check` or `format_check`, and why |
| `received_at`, `updated_at` | Timestamps (UTC) |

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

1. **Retries.** Retry known failures (source unreachable, file not arrived) with a delay, as in the design document.
2. **More checks.** Timeliness, size range and schema checks as in the design document, added as further steps in `processing.py`.
3. **SharePoint.** Replace the `source/` folder with SharePoint (Microsoft Graph).
4. **Edit client.** Change a client's file types and schedule from the dashboard.
5. **File history view.** Browse the `files` table from the dashboard.