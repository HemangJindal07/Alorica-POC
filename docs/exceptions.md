# Record-level exceptions (use case 6, step UC6-1)

The client decides, per target format (EDL), what a bad **row** does:

```yaml
records:
  on_invalid_record: quarantine      # or fail_file (default; also when there is no records: section)
  max_exception_share: 0.05          # required with quarantine
```

F1 and F3 have no `records:` section, so they keep `fail_file`. Their outputs are unchanged.

## What can be quarantined

Only problems that concern a single row:

| Issue kind | Meaning |
|---|---|
| `required_empty` | a required output value is empty |
| `unmapped_value` | a mapping table has no entry for the value |
| `unparseable_value` | a conversion chain cannot read the value (date, number, …) |

Everything else **fails the whole file**, as before:

- layout or fingerprint;
- unclassified rows and structure;
- totals, report-date consistency, empty blocks and the other checks;
- Excel traps.

The file also fails when the share of quarantined data rows is above `max_exception_share`.

## Outputs

- **The CSV** holds only the good rows.
- **`<csv stem>.exceptions.csv`** has one line per issue and is meant to be acted on. Its columns are
  `excel_row, column, cell, issue_kind, source_value, key_<COLUMN>…, reason, suggested_action`:
  - `source_value` is the **actual** value of the problem cell;
  - the `key_…` columns hold the row's key fields, which each layout declares as
    `output.record_keys` (for example agent or customer ID and date), using their source values.

  It is **client data like the CSV**: it sits in the same folder, follows the same git-ignore rules (a test checks
  this), is moved to `superseded/` with the CSV, and is shown only in the local dashboard.
- **The convert report, the certificate and reason.md stay shape-only.** They hold counts, rows and kinds, never
  values; a test checks this.
- **The run** gives status `published_with_exceptions`, and the summary has a "Published with exceptions" list.
- **Exit code** 4 means "published with exceptions". Codes 1 (failure) and 3 (attention) take precedence.
- **`_ready.json`** gives `exceptions` (count) and `exceptions_file` for each CSV.
- **The dashboard Results page** shows the count, the exceptions table with its values (on this machine) and a
  download (`screenshots/cleansing/results_with_exceptions.png`).

Layout option (it is part of the layout version, like any other layout change):

```yaml
output:
  record_keys: [CUSTOMER_NAME, ORDER_DATE]    # output columns; each must exist (checked when the layout loads)
  columns: ...
```

## The validator (`exceptions` check, its own code)

- **Every non-empty cell** is exactly one of `mapped | structure | dropped_by_design | quarantined`.
- **Every quarantined row** is a data row, and the ledger (`subtype: quarantined`) agrees with the exceptions file.
- **Each claimed issue is re-derived:** the validator finds the cell itself and re-runs its own conversion of the
  value. The issue must really be the one claimed.
- **The values are re-derived too:** `source_value` must be that cell's value, and each `key_<COLUMN>` must be the
  row's source value for that column. The file's columns must be exactly the expected ones for the layout's
  `record_keys`. The certificate names only rows, columns and keys, never values.
- **The CSV** has no cell taken from a quarantined row, and its rows = data rows − quarantined rows = report rows.
- **The counts** (rows, issues, by kind, data rows, maximum) match the convert report, and the share is within the
  EDL's maximum.
- **With `fail_file`**, any quarantined row is a failure.

## After a fix

When a value is added to a mapping table, the conversion fingerprint changes, so the file is processed again on
the next run. Its exceptions shrink, and the previous CSV and exceptions file move to `superseded/<run>/`.

## Demo

`python demo/make_demo.py --exceptions-demo` (or Demo controls → **Add Client 3**) adds Demo Client 3:

- its EDL `demo_orders_q` has quarantine with a maximum of 0.05;
- its layout `demo_order_export_q` treats a missing customer ID as a record problem;
- it has a golden file, plus a 40-row file with one blank and one unmapped ID.

Once the layout is approved, that file is published with 2 exceptions (2 / 40 = 0.05).

Tests are in `tests/test_exceptions.py` (17):

- end to end, and the fix that shrinks the exceptions;
- the threshold, `fail_file` unchanged, and file-level problems still failing;
- an unparseable value;
- validator mutations: a quarantined row claimed while in the CSV, a CSV cell taken from a quarantined row, a
  missing exception, wrong counts, a wrong kind, the threshold and the policy, a changed source value, a key
  naming another row, and an exceptions file without its key columns;
- `record_keys` naming an unknown column, and the exceptions file being git-ignored wherever the CSV is;
- exit codes and the Results page.
