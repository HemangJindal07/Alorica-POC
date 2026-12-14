# Cleansing page (use case 6, step UC6-3)

One dashboard page, **Cleansing**, takes a file from its issues to a reviewed, cleaned CSV. It reuses existing pieces:
the issue scan, `cli run --only`, the manifest, the exceptions file, the source map and the audit table. Values are
shown on this machine only. Reason files and certificates stay shape-only.

| Step | What the page shows | Built from |
|---|---|---|
| 1. Files with issues | Per client: state, last run outcome, exceptions, values to fix and needing review (from the scan), reviewed by / when. The scan columns come from the scan stored by the last run; "Scan all files" scans the
files that have none. The list shows files with issues, or not scanned yet, unless the box is unticked | `cli status`, manifest, scan, audit |
| 2. Issue scan | Fixed / info / needs review totals and the issues per column (see [issue_scan.md](issue_scan.md)) | the scan stored by the last run, values read back locally; else (or **Scan again now**) `cli scan --json --show-values` |
| 3. Proposed corrections | Every step of every column's chain: how many values it will change in this file, of how many non-empty, with before → after examples. Values the chain refuses are listed as "refused (needs review)" | the scan (`corrections`, `refused`) |
| 4. Apply | **Apply: run this file** (`cli run --only <file>`), with live progress; "Run again" when nothing changed. A draft layout gets a dry run only. With per-file cleansing approval the file is held and **Approve cleansing** (name + tick) publishes it (see below) | `start_run`, the run lock |
| 5. Before → after | One tab per column: up to 10 sample rows (rows that become exceptions first). Each row has the Excel cell, the value before, the value after, and, once published, the value **in the CSV** (found through the source map). Exception rows show "not in the CSV" | the scan (`samples`), CSV + source map |
| 6. Exceptions | The exceptions file: Excel row, column, cell, issue kind, actual source value, key fields, reason and suggested action. Links to the Mappings page (for unmapped values) and a **Retry this file** button | `<csv>.exceptions.csv` |
| 7. Confirm cleansing complete | Name + tick, then **Confirm cleansing complete**. This writes an audit row (`cleansing_confirmed`: who, file, SHA-256, run, CSV, row and exception counts, scan statuses). The file shows as reviewed while its SHA-256 is unchanged. Downloads: the cleaned CSV and the exceptions file | audit table |

## Per-file cleansing approval (UC6-4)

A client's EDL (or a layout, which overrides it) may say:

```yaml
cleansing:
  approval: per_file      # default: automatic
```

- **What a run does:** with `per_file`, a file that converts and passes its certificate is **held**, not published.
  Its outputs wait in `awaiting_cleansing/<client>/<feed>/<stem>/` with the status `awaiting_cleansing_approval`:
  - the CSV, certificate, source map, row ledger and stored scan;
  - the exceptions file, if there is one.

  The run summary lists the file, and the exit code is 3 (attention). Later runs skip the unchanged file but still
  report it.
- **Review:** step 4 of the Cleansing page shows **Approve cleansing** (name + tick). The other steps show what would
  be published:
  - step 3: the proposed corrections;
  - step 5: before → after, against the held CSV;
  - step 6: the held exceptions.
- **Approval:** the page, or `python -m src.cli approve-cleansing <file> [--by NAME]` (`--list` shows the waiting
  files), publishes **exactly the held files**, with no new conversion. It is refused:
  - if the held CSV no longer has its recorded SHA-256;
  - if the layout (version, status, EDL version, chains) changed since the file was held; run the file again;
  - while a run holds the lock;
  - without a name.
- **What is recorded:**
  - a manifest record with `cleansing_approval` (by, at, held run);
  - a status-DB run (the file shows as published, so later runs skip it);
  - the `_ready.json` hand-off index;
  - an audit row `approve_cleansing`.

  Step 7 (**Confirm cleansing complete**) then works as before.
- **Reset** of a client also clears its `awaiting_cleansing/` folder.

**Names:** every action carries a name. The default is the OS user name: in the sidebar, and for every CLI command
(`--by` / `--who`). Every `cli run` writes its own audit row, so runs from the CLI, the scheduler and the dashboard
are audited the same way. Refused actions are audited too.

**Demo:** `python demo/make_demo.py --formats-demo` (or **Add Client 4** on the Demo controls page) adds Demo
Client 4:
- its EDL wants whole amounts and MM/DD/YYYY dates: `$1,250.00` → `1250`, `(300.50)` → `-301` (half up), and
  `11/25/2026` stays `11/25/2026`;
- its EDL asks for per-file cleansing approval;
- Clients 1–3 keep 2 decimals and YYYY-MM-DD: the format follows each client's EDL.

Screenshots `screenshots/cleansing/approval_01` … `approval_09`:
- files list and sidebar name;
- per-file mode;
- corrections;
- the held file with the Approve box;
- before → after against the held CSV (AMOUNT: `$1,250.00` → `1250`);
- approved and published;
- step 7;
- the audit table with names;
- the Demo controls button.

## The scan stored by every conversion

Every conversion (scheduled run, `cli run`, dry run, a failed file) builds the issue scan from the rows it already
reads and stores it as `<stem>.scan.json` beside its convert report, shape-only:
- it uses the same EDL-relative classification (fixed / info / needs review);
- its result is identical to a separate `cli scan` of the file (a test checks this);
- it travels with that run's artifacts (published folder, `failed/`, `dryrun/<run>/`, or `superseded/<run>/` when a
  later run replaces the CSV), so there is one per file and run;
- the convert report has `issue_scan` (file, SHA-256, status counts, seconds), and the manifest record has
  `outputs.scan` and `scan.by_status`.

The Cleansing and Results pages show the stored scan of each processed file without scanning again, while the
source file is unchanged (same SHA-256). The values are put back on this machine only:
- source values come from `cli cells <file> --cell A28 …` (read-only);
- "after" values come from the published CSV through its source map;
- where neither is available, the shape stays.

**Scan again now** on the Cleansing page runs a fresh scan. On the real F3 files the stored scan adds about 0.2 s to a
0.9 s conversion: date detection is cached per distinct text, with a cheap shape test before any `strptime`.

The scan gives the page two extra parts, both read-only and shape-only unless values are asked for:
- `columns[].corrections`: per chain step, the number of values it changes, plus up to 3 before → after examples;
- `samples`: rows before → after, with the source cell.

## Screenshots (synthetic demo, Demo Client 3, layout approved on a scratch copy)

`screenshots/cleansing/`:
- `cleansing_01_files_with_issues.png`
- `cleansing_02_issue_scan.png`
- `cleansing_03_proposed_corrections.png`
- `cleansing_04a_apply_before_run.png`, `cleansing_04b_apply_after_run.png`
- `cleansing_05_before_after.png`
- `cleansing_06_exceptions.png`
- `cleansing_07_confirm_cleansing_complete.png`
- `cleansing_08_files_reviewed.png`
- `cleansing_09_stored_scan_after_run.png` (step 2 from the scan stored by the run)
- `cleansing_10_results_stored_scan.png` (Results page, the stored scan of a published CSV)

## Tests

`tests/test_cleansing.py` (5):
- a CLI run stores each file's scan:
  - shape-only;
  - identical to `scan_file`;
  - in the manifest;
  - moved to `superseded/<run>/` by a later run;
- a dry run and a failed file store it too;
- the Cleansing and Results pages show the stored scan with local values; the page's scan function is replaced by
  one that fails, so a re-scan would show up;
- the scan's per-step change counts, refusals and sample rows (values only when asked);
- the page end to end (AppTest) on Demo Client 3:
  - the files list;
  - statuses;
  - corrections with counts and examples;
  - Apply runs the real CLI;
  - before → after matches the published CSV through the source map, and exception rows are not in it;
  - two exceptions with values and keys;
  - Confirm is disabled until name and tick are given, then writes the audit row;
  - two downloads;
  - the files list shows the file as reviewed.
