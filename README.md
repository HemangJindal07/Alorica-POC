# Alorica POC: Data Acquisition Dashboard

A Streamlit dashboard for onboarding clients and managing the client files that are scheduled for extraction from SharePoint.

> **Status:** work in progress. The dashboard, client onboarding, SQLite storage and landing-zone folders are done. The actual SharePoint download (`initiate_acquisition`) is still a placeholder.

## What it does today

- **Client list.** Each scheduled client is shown as a card with:
  - client name
  - source location (SharePoint site and folder)
  - expected file
  - extraction schedule (frequency and time)
  - a **Start acquisition** button (placeholder for now, see [Roadmap](#roadmap))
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

## Project structure

```
Alorica-POC/
├── src/
│   └── dashboard/
│       ├── app.py          # Streamlit UI (client list, sidebar form)
│       ├── database.py     # SQLite storage, schema, migration, folder-name slugs
│       └── landing.py      # Creates landing/<client>/{raw,processed,failed}
├── data/
│   └── acquisition.db      # SQLite database (created automatically, not committed)
├── landing/                # Per-client landing folders (created at runtime, not committed)
│   └── .gitkeep
├── requirements.txt
├── .gitignore
└── README.md
```

## Getting started

Requires Python 3.10 or newer.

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

## Roadmap

Planned next steps:

1. **SharePoint acquisition.** Implement `initiate_acquisition` in `app.py` to download each client's expected file from SharePoint into `landing/<client>/raw/`.
   - Connect through the Microsoft Graph API with a Microsoft Entra ID app registration.
   - Resolve the date placeholders (`YYYYMMDD`, `YYYYMM`, `YYYY`) in the expected file name.
   - Keep credentials in a `.env` file that is never committed.
2. **Processing.** Move files from `raw/` to `processed/` or `failed/` once processing exists.
3. Further dashboard features, added gradually.