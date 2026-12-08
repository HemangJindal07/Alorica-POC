# Alorica POC: Data Acquisition Dashboard

A Streamlit dashboard and a rule-based orchestrator for onboarding clients and getting each client's files from the source into the landing zone.

> **Status:** work in progress. Client onboarding, SQLite storage, scheduled and manual acquisition, the format check, renaming, the `raw` → `processed` / `failed` flow and run and file history are done. Files can be read from a shared folder (`source/`), from SharePoint, or from both.

## What it does today

- **Client list.** Each client is a card showing the client, its sources (shared folder and/or SharePoint), accepted file types, extraction schedule (with the next automatic run), an **Auto-run** toggle and a **Start acquisition** button.
- **Two ways to acquire files:**
  - **Automatic.** The orchestrator runs each client with Auto-run on at its scheduled time.
  - **Manual.** The analyst clicks **Start acquisition**.
  Both use the same code (`ingestion.service.run_feed`), are recorded in the same run history, and can never run the same client at the same time.
- **Results.** Under each client's row, a collapsible line shows its latest run (scheduled or manual) and what happened to each file: processed (with its new name), failed (with the reason) or skipped.
- **Client onboarding.** The sidebar form takes the name, the **sources** (shared folder, SharePoint or both, with the SharePoint site and folder when SharePoint is chosen), the file types the client sends (PDF, Excel, CSV, Text, Word, JSON, XML), frequency (Daily, Weekly or Monthly), run day, extraction time and whether to run automatically. Names must be unique (case-insensitive).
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
│   │   ├── sources.py        # where files come from: shared folder, SharePoint
│   │   ├── sharepoint.py     # SharePoint through Microsoft Graph (signed-in user)
│   │   ├── acquisition.py    # step 1: sources -> raw (accepted types) or failed (other types)
│   │   ├── processing.py     # step 2: format check -> rename -> processed, or failed
│   │   ├── checks.py         # file types and the format check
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

- `<source>` in the name is `source` for the shared folder and `sharepoint` for SharePoint (`NAME_TOKEN` in `sources.py`). Files from different sources are numbered separately.
- Files are **copied** or downloaded, so the originals stay at the source.
- A file already received with the same name and content is **skipped**, so running twice (or manual plus scheduled) is harmless. SharePoint files that haven't changed aren't downloaded again. A file that failed earlier and is later corrected at the source is treated as new.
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
3. **Unattended SharePoint access.** Move from the signed-in user to an app identity with `Sites.Selected` or `Lists.SelectedOperations.Selected`, so the sign-in doesn't depend on one person.
4. **Edit client.** Change a client's file types and schedule from the dashboard.
5. **File history view.** Browse the `files` table from the dashboard.