# Alorica POC: Data Acquisition Dashboard

A Streamlit dashboard for onboarding clients and managing the client files that are scheduled for extraction from SharePoint.

> **Status:** work in progress. The dashboard, client onboarding, SQLite storage, landing-zone folders and file acquisition are done. Acquisition currently reads from a shared folder (`source/`); SharePoint will replace it later.

## What it does today

- **Client list.** Each scheduled client is shown as a card with:
  - client name
  - source location (SharePoint site and folder)
  - expected file
  - extraction schedule (frequency and time)
  - a **Start acquisition** button (see [Acquisition](#acquisition))
- **Client onboarding.** The sidebar has an **Add client** button that opens a form with these fields:
  - client name
  - SharePoint site
  - folder path
  - expected file
  - frequency (Daily, Weekly or Monthly)
  - extraction time
- **Validation.** All text fields are required, and client names must be unique (case-insensitive).
- **Persistence.** Clients are stored in a local SQLite database, so they survive restarts.
- **Landing-zone folders.** Onboarding a client creates its own folder under `landing/` (see [Landing zone](#landing-zone)).
- **Acquisition.** **Start acquisition** copies the client's files into its landing zone and shows, under that client's row, which files were transferred, which failed and why.
- **Client filter.** A dropdown above the list narrows the view to a single client.

## Project structure

```
Alorica-POC/
├── src/
│   └── dashboard/
│       ├── app.py          # Streamlit UI (client list, sidebar form)
│       ├── acquisition.py  # Copies files from source/ to raw/ or failed/, with validation
│       ├── database.py     # SQLite storage, schema, migration, folder-name slugs
│       └── landing.py      # Creates landing/<client>/{raw,processed,failed}
├── source/                 # Stand-in for SharePoint: source/<Client name>/*.xlsx
├── data/
│   └── acquisition.db      # SQLite database (created automatically, not committed)
├── landing/                # Per-client landing folders (created at runtime, not committed)
│   └── .gitkeep
├── requirements.txt
├── .gitignore
└── README.md
```

## Getting started

Requires Python 3.11 or newer (tested on 3.11 and 3.14). Tests: `pytest -m "not real_data"` runs without client data; see [docs/testing.md](docs/testing.md) and [docs/performance.md](docs/performance.md).

```powershell
# from the project root
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

streamlit run src/dashboard/app.py
```

On first run the app creates `data/acquisition.db` and fills it with five demo clients. To start empty, set `SEED_CLIENTS = []` in `src/dashboard/database.py` before the first run. If the database already exists, delete `data/acquisition.db` first.

If you update the code while the app is running, stop it with `Ctrl+C` and start it again. Streamlit does not always reload helper modules such as `database.py`.

## Data model

SQLite table `clients`:

| Column | Description |
|---|---|
| `id` | Auto-incrementing primary key |
| `client_name` | Unique, case-insensitive |
| `sharepoint_site` | SharePoint site name (the part after `/sites/` in its URL) |
| `folder_path` | Library and folder, e.g. `Shared Documents / Monthly Extracts` |
| `expected_file` | Expected file name, e.g. `NW_Transactions_YYYYMM.xlsx` |
| `frequency` | `Daily`, `Weekly` or `Monthly` |
| `run_time` | Extraction time in 24-hour `HH:MM` |
| `folder_name` | Landing folder name, set once at onboarding (unique) |
| `created_at` | Timestamp |

Databases created by earlier versions are upgraded automatically at startup: the `folder_name` column is added and filled in for existing clients.

## Landing zone

Each client has a folder under `landing/`, named after the client:

```
landing/
├── northwind-traders/
│   ├── raw/         files exactly as acquired from SharePoint
│   ├── processed/   files that were processed successfully
│   └── failed/      files that failed processing
└── contoso-ltd/
    └── ...
```

**Folder naming rules**

- The folder name is a slug of the client name: lowercase, with letters, digits and hyphens only. `Northwind Traders` becomes `northwind-traders`.
- If the slug is already taken, the client id is appended, e.g. `contoso-ltd-2`. The earlier client keeps the plain name.
- The name is stored in the database (`folder_name`) and never changes, so renaming a client later does not orphan its folder or files.
- Names are capped at 60 characters, and names Windows reserves (such as `nul`) get `-client` added.
- Folders are created when a client is onboarded. At every startup the app also creates any that are missing, which covers clients added before this feature existed.

The contents of `landing/` are ignored by git. Only `landing/.gitkeep` is tracked.

## Acquisition

For now the source is a shared folder inside the project, with one subfolder per client:

```
source/
└── Centrene/
    ├── Centrene_Schedules_20261123.xlsx
    ├── Centrene_Schedules_20261124.xlsx
    └── Centrene_Schedules_20261125.xlsx
```

The subfolder is matched to the client by name, ignoring case, spaces and punctuation. A client named `Centrene` uses `source/Centrene/`.

Clicking **Start acquisition** copies each file from `source/<client>/` to `landing/<client>/raw/`. A file that fails a check is copied to `landing/<client>/failed/` instead. The checks run in this order:

1. The file name matches the client's **Expected file** pattern. `YYYYMMDD`, `YYYYMM` and `YYYY` stand for digits, so `Centrene_Schedules_YYYYMMDD.xlsx` matches `Centrene_Schedules_20261123.xlsx`.
2. The file is not empty.
3. An `.xlsx` or `.xlsm` file is a genuine Excel workbook, not corrupted or renamed.

Other behaviour:

- Files are **copied**, not moved, so the originals stay in `source/`.
- A file that is already in `raw/` or `processed/` is **skipped**, so clicking the button twice is harmless. To re-acquire a file, delete it from `raw/` first.
- A file that failed earlier and is fixed in `source/` is moved to `raw/` on the next run, and its stale copy in `failed/` is removed.
- Hidden files and Excel lock files (`~$...`) are ignored.
- The result appears under the client's row as a collapsible summary (for example "3 transferred · 0 failed"). Each file is listed with its status and, for failures, the reason.

## Roadmap

Planned next steps:

1. **SharePoint acquisition.** Replace the `source/` shared folder with SharePoint, so `initiate_acquisition` downloads each client's files into `landing/<client>/raw/`.
   - Connect through the Microsoft Graph API with a Microsoft Entra ID app registration.
   - Reuse the existing file checks and the raw / failed / skipped reporting.
   - Keep credentials in a `.env` file that is never committed.
2. **Processing.** Move files from `raw/` to `processed/` or `failed/` once processing exists.
3. Further dashboard features, added gradually.