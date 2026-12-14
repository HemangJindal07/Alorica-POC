# Dashboard: Transformation section (use case 5, Phase C)

`src/dashboard/app.py` holds the navigation only. The pages are in `src/dashboard/views/` (not `pages/`, so Streamlit lists only the navigation entries); the ingestion page is
`src/dashboard/acquisition_page.py`. **Files** is the home page.

| Menu | Pages (page name below) |
|---|---|
| Work | Files, Data acquisition (ingestion) |
| Review | Quality checks (QA), Problems (Failures), Published output (Results), Cleansing, Source scan (Issue scan) |
| Rules | Report types (Layouts & EDL), Value mappings (Mappings), Approvals (Approve) |
| Records | Activity (Audit), Demo data (Demo workspace only) |
| Not listed | Ready, Run and Completed (Files covers them), Reset (opened from Settings in the sidebar) |

- **Look:** colours, fonts and radii are in `.streamlit/config.toml`; restart the dashboard after changing it. The
  fonts (IBM Plex, SIL Open Font License) are in `src/dashboard/static/`: nothing is loaded from the internet.
- **No emoji** anywhere in the interface (`tests/test_dashboard_files.py` checks it).
- **Display names** of clients and report types: `config/labels.yaml`. Display only; it changes no processing.
- **Imports:** the new modules use the same flat imports (`import transform_data`).
- **Bound to localhost:** `.streamlit/config.toml` sets `server.address = 127.0.0.1` and turns usage statistics off.

## Start

Double-click `scripts/start_dashboard.command` (macOS) or `scripts/start_dashboard.bat` (Windows). It starts the
dashboard on 127.0.0.1:8501 and opens the **Files** page. If a dashboard is already running on that
port it is reused (no second server). From a terminal: `streamlit run src/dashboard/app.py`.

- **Workspace** (sidebar, under Settings; the Demo workspace is marked "Synthetic demo data" on every page): defined in `config/workspaces.yaml`.
  - **Real**: `config/clients.yaml`, `config/specs`, output `Processed/`, source `raw_folder`.
  - **Demo (synthetic)**: `demo/config/...`, output `demo/output`, source `landing_raw`, settle 0.
  No environment variable is needed. `TRANSFORM_WORKSPACES`, `TRANSFORM_CLIENTS`, `TRANSFORM_SPECS`, `TRANSFORM_OUT`,
  `TRANSFORM_SETTLE` and `TRANSFORM_SOURCE` still override (tests).
- **Your name** (sidebar, under Settings): recorded with every action in the Audit page.
- **Data acquisition** in the sidebar is the ingestion page. Opening it creates `data/acquisition.db` and
  `landing/<client>` for its clients, as it always has. The Transformation pages do not.

## Boundaries

- **Reads:** the UI never imports converter, validator or batch code; `tests/test_import_boundaries.py` checks
  this. It reads `transform.db` (opened read-only), `manifest.jsonl`, certificates, convert reports, `reason.md`,
  `_ready.json`, the layout/EDL/chain YAML files and mapping tables.
- **Actions** run as separate processes, never in the UI process:

| Action | Command |
|---|---|
| QA, Re-run QA | `python -m src.cli qa --json` (read-only), `python -m src.cli qa-rerun <file> --check --json` and `qa-rerun <file> --by <name>` (audited by the CLI) |
| Run, Retry | `python -m src.cli run … --no-prompt` (log in `<output>/.ui/<run id>.log`; the run lock still allows one run) |
| Approve | `python -m src.cli approve <layout> --by <name> --via dashboard` (repeats every check) |
| Add mapping rows | `python -m src.cli mapping-add <table> --key … --value … --by <name>` |
| Demo controls | `python demo/make_demo.py --reset` / `--unmapped` / `--new-file` (Demo workspace only) |
| Reset | `python -m src.cli reset --clients … --out <output> [--client C] --by <name> --yes` (`--dry-run` lists what would go) |
| Audit row | `python -m src.cli audit-record --out <output> --who … --action …` after each action above |

## Pages

| Page | What it shows / does |
|---|---|
| Files | Home. Every file of every client in one list, files that need a person first: status, the reason in plain words (from the same run's `reason.json`), report type, time received. Filters by client, name and status. **Process** runs every ready file (of the chosen client); select files to process only those, again if already processed. **Trial run** (ready files only) publishes nothing. Live progress every second, then one line with the outcome. One selected file shows its steps (Received, Recognised, Converted, Checked, Published) with the one where it stopped, each problem with its place and suggested action, the CSV download, and links to its quality checks, output and full explanation. |
| Ready | Files in the configured source, per client: state, report type recognised, layout status, size and received time. Layout status is one of: approved, awaiting approval, blocked, unknown layout, another client's layout. |
| Run | Choose a client or files, with an optional dry run, then **Run transformation**. Live progress streams on the same page every 2 s: progress bar, counts per stage, each file's stage, outcome and certificate, the exit code in plain words (0 all done, 1 a file failed, 3 attention needed) and the last lines of the run output (`run_page_live.png`, `run_page_finished.png`). A run started from Failures or Mappings, or one already active, is shown here too. |
| QA | Use case 7 (UC7-1): one row per processed file (published, with exceptions, failed, awaiting release) with PASS/FAIL, failed checks, warnings, exceptions and release status; filters by client and result. Detail for any file, failed ones too: QA summary in the use case's shape (expected / actual record count, required fields, uniqueness key, numeric fields, each business rule by name, overall), the reason for a failed file, the certificate's check table, failing cells (positions, shapes) and the exceptions (values, this machine only). Downloads: QA summary .md / .xlsx, shape-only. **Re-run QA** (UC7-2): `cli qa-rerun` validates the file again on its existing outputs (no conversion), writes certificate version v<N> and an audit row `qa_rerun`; disabled, with the reason, when an output is missing, the source changed, the layout/EDL/mapping changed or a run is active. |
| Results | Published CSVs per client/report, with a 50-row preview. Certificate: every check, the EDL check, and conversions with counts and column-level before → after examples. Download buttons for the CSV and the certificate. |
| Failures | Failed, held and needs-layout files, with the rendered `reason.md` (suggested action included). **Retry** runs only that file; it is allowed when something changed, or with **Force** when nothing did. |
| Completed | Every `_ready.json`: the files handed to the next stage, with certificate result and layout/EDL versions. |
| Layouts & EDL | Read-only. Per client: layouts with version, status, approver and date, plus the inherited layout if any. Columns with their conversion chains, and the EDL format columns (decimals, rounding, case). Per layout and client, its **rule book** (recognition, row rules, Excel → EDL columns, conversions, dropped columns and rows with reasons, checks), with .md / .xlsx downloads (`cli rulebook`; no client values). |
| Approve | Layouts awaiting approval (draft, or approval stale); blocked layouts are never listed. Review pack from the latest dry run of each file: reference comparison, certificate checks, conversions before → after, every dropped or excluded item with its reason, sample CSV (first 20 rows), EDL and versions. **Approve** is enabled only when every golden reference has a PASSED dry-run certificate with an IDENTICAL reference comparison, a name is typed and "I have reviewed the sample output" is ticked. One layout at a time. |
| Mappings | Values with no mapping in failed or held files, per table and client (from their convert reports). Add rows (value → mapped value) with your name: saved as a **new version** of the table; the old one is kept in `mappings/history/<table>.v<N>.csv`, with a log. The files using the table become ready again: **Retry affected files**. |
| Audit | Every action in this workspace (dashboard actions, CLI and scheduled runs, approvals): when, who, action, target, result, details. Every action has a name; the default is the OS user name. |
| Demo controls | Demo workspace only (hidden from the sidebar in Real): **Generate / reset demo data**, **Add a file with an unknown Customer ID**, **Add a new valid file**. |
| Reset | Deletes what the transformation produced in this workspace, for all clients or one: published CSVs (`<client>/`), `failed/`, `needs_layout/`, `dryrun/`, run history (`runs/`, `.ui/`), `manifest.jsonl` (or that client's lines) and the run rows of `transform.db`. Every file of that scope is then ready again. **Kept:** inputs (Raw/, landing/), layouts, EDLs, mapping tables, `golden/` (approval evidence) and the audit history; approved layouts stay approved. Shows the list first; needs your name and the word RESET. Refused while a run is active and for an output root that is an input/configuration folder. |
| Issue scan | Read-only, before cleansing (UC6-2): pick a file; per output column, the issues found (spaces, case, date formats, currency and thousands separators, negatives in parentheses, blanks in required columns, values not in the mapping table), counts, examples **with values** (this machine only) and the conversion step that fixes each, with a status per finding: fixed, info (kept as written per EDL) or needs review. Runs `cli scan --json --show-values`; nothing is written. See `docs/issue_scan.md`. |
| Cleansing | Use case 6 in one page (UC6-3): files with issues; issue scan (fixed / info / needs review); proposed corrections per chain step (values it will change, before → after); Apply (runs only this file); before → after per column, checked against the published CSV; the exceptions with values, Mappings link and Retry; **Confirm cleansing complete** (name + tick, audited as `cleansing_confirmed`) with downloads of the cleaned CSV and the exceptions file. With per-file cleansing approval (UC6-4) the file is held after Apply and **Approve cleansing** (name + tick, audited as `approve_cleansing`) publishes exactly the held outputs. See `docs/cleansing.md`. |

## Screenshots

These show the pages before the redesign (navigation, Files page, theme); they are to be retaken with
`scripts/demo_walkthrough.py` once its menu names are updated.

These come from the synthetic demo, with its layouts approved in a scratch copy. They are in `docs/screenshots/transformation/`:

- `ready.png`, `run_started.png`, `run_lock_held.png`;
- `run_page_live.png`, `run_page_finished.png` (progress on the Run page);
- `results.png`, `failures.png`, `completed.png`, `layouts_and_edl.png`.

`walkthrough/01…20_*.png`: the whole demo done in the browser only (`scripts/demo_walkthrough.py`, Playwright):
Real workspace without demo controls → Demo workspace → generate → ready → run (held) → review and approve both
layouts → run (published) → results, completed → unknown customer ID → failure → mapping v2 → retry (published) →
new valid file → ready → run → audit.
