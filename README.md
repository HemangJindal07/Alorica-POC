# Alorica POC: Data Acquisition Dashboard

A Streamlit dashboard and a rule-based orchestrator for onboarding clients and getting each client's files from the source into the landing zone.

> **Status:** work in progress. Client onboarding, SQLite storage, landing-zone folders, file acquisition (manual and scheduled) and run history are done. Acquisition currently reads from a shared folder (`source/`); SharePoint will replace it later. Moving files from `raw/` to `processed/` is being built separately and will be added as a step in `run_feed`.

## What it does today

- **Client list.** Each client is a card showing the client, source location, expected file, extraction schedule (with the next automatic run), an **Auto-run** toggle and a **Start acquisition** button.
- **Two ways to acquire files:**
  - **Automatic.** The orchestrator runs each client with Auto-run on at its scheduled time.
  - **Manual.** The analyst clicks **Start acquisition**.
  Both use the same code (`ingestion.service.run_feed`), are recorded in the same run history, and can never run the same client at the same time.
- **Results.** Under each client's row, a collapsible line shows its latest run (scheduled or manual) and which files were transferred, failed (with the reason) or skipped.
- **Client onboarding.** The sidebar form takes name, SharePoint site, folder path, expected file, frequency (Daily, Weekly or Monthly), run day, extraction time and whether to run automatically. Names must be unique (case-insensitive).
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
│   │   ├── acquisition.py    # copies files from source/ to raw/ or failed/, with checks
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

## Acquisition

The source is a shared folder with one subfolder per client, matched by client name (ignoring case, spaces and punctuation):

```
source/
└── Centrene/
    ├── Centrene_Schedules_20261123.xlsx
    └── ...
```

Each run copies every file from `source/<client>/` to `landing/<client>/raw/`. A file that fails a check is copied to `landing/<client>/failed/` instead. Checks, in order:

1. The file name matches the client's **Expected file** pattern. `YYYYMMDD`, `YYYYMM` and `YYYY` stand for digits.
2. The file is not empty.
3. An `.xlsx` or `.xlsm` file is a genuine Excel workbook, not corrupted or renamed.

Other behaviour:

- Files are **copied**, so the originals stay in `source/`.
- A file already in `raw/` or `processed/` is **skipped**, so running twice (or manual plus scheduled) is harmless. To re-acquire a file, delete it from `raw/` first.
- A file that failed earlier and is fixed in `source/` moves to `raw/` on the next run.
- Hidden files and Excel lock files (`~$...`) are ignored.

## Run history

Every run, manual or scheduled, is stored in the `runs` table: trigger, time, status (`success`, `partial`, `failed`, `error`, `missed` or `running`), counts per outcome and the per-file details. A run still marked `running` after 30 minutes is assumed to have crashed and is closed as `error`.

## Data model

`clients`:

| Column | Description |
|---|---|
| `id` | Auto-incrementing primary key |
| `client_name` | Unique, case-insensitive |
| `sharepoint_site` | SharePoint site name (the part after `/sites/` in its URL) |
| `folder_path` | Library and folder, e.g. `Shared Documents / Monthly Extracts` |
| `expected_file` | Expected file name, e.g. `NW_Transactions_YYYYMM.xlsx` |
| `frequency` | `Daily`, `Weekly` or `Monthly` |
| `run_time` | Run time in 24-hour `HH:MM` |
| `run_day` | Weekly: 0 (Monday) to 6 (Sunday). Monthly: day of month. Daily: empty |
| `auto_run` | 1 if the orchestrator runs this client automatically |
| `folder_name` | Landing folder name, set once at onboarding (unique) |
| `created_at` | Timestamp (UTC) |

Databases from earlier versions are upgraded automatically at startup.

## Landing zone

Each client has a folder under `landing/`, named after the client:

```
landing/
├── northwind-traders/
│   ├── raw/         files exactly as acquired
│   ├── processed/   files that were processed successfully
│   └── failed/      files that failed a check or processing
└── contoso-ltd/
    └── ...
```

The folder name is a slug of the client name (`Northwind Traders` becomes `northwind-traders`). If it is already taken the client id is appended (`contoso-ltd-2`). The name is stored in the database and never changes, so renaming a client later does not orphan its folder. Folders are created when a client is onboarded, and any that are missing are created at startup.

## Roadmap

1. **Raw to processed.** Add the teammate's step to `run_feed` in `src/ingestion/service.py`, so both the button and the scheduler pick it up.
2. **Retries.** Retry known failures (source unreachable, file not arrived) with a delay, as in the design document.
3. **File log and arrival checks.** Record every file, and validate timeliness, size and schema as in the design document.
4. **SharePoint.** Replace the `source/` folder with SharePoint (Microsoft Graph).
5. **Edit client.** Change a client's schedule and details from the dashboard.