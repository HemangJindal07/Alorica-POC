# Issue scan (use case 6, step UC6-2)

The scan is read-only and runs before cleansing. For one source file and its layout, it shows per output column
what needs cleansing, how often, and examples. Each finding is judged against the layout's EDL:

| Status | Meaning |
|---|---|
| **fixed** | a step of the column's conversion chain changes the value and the output meets the EDL (the step is named) |
| **info** | "kept as written per EDL": no step changes it and the value as written already meets the EDL (e.g. the F3 Agent Name leading space, name case) |
| **needs review** | the output would break the EDL (required, format, decimals, case, pattern) or the chain refuses the value, and no step fixes it |

| Issue kind | What is counted | Fixed by |
|---|---|---|
| Extra or irregular spaces | leading/trailing spaces, double spaces, tabs, non-breaking or other odd spaces | the first step after which the value has none (`trim`, `collapse_spaces`, or a map step whose key trims) |
| Inconsistent case | values in another case style than most of the column (UPPER / lower / Title / Mixed) | `upper` / `lower` / `title`, or a map step whose key normalises case |
| Date formats found | the formats seen (text formats, Excel date cells; day/month-ambiguous text flagged) | the `date` step, if it reads every value |
| Currency symbols or thousands separators | `$`, `€`, `£`, `USD`… or `1,250` in amounts | the `number` step |
| Negatives in parentheses | `(300.50)` | the `number` step |
| Blank in a required column | empty value where the layout requires one | needs review. With quarantine it becomes a record-level exception; otherwise the file fails |
| Value not in the mapping table | the map step refuses the value | needs review: add it on the Mappings page |

The "Fixed by" column is what a finding gets when a step fixes it. A finding can also be info or needs review (see
the statuses above).

The **Date formats found** kind is only an issue when formats are mixed, some values are ambiguous, or the chain
cannot read some values. A single plain format is listed as information only.

## How it works

- `src/converter/scan.py` runs the converter itself: a dry run into a throwaway temporary folder, with a read-only
  observer that receives each data row's source values per output column. The scan therefore sees exactly the cells
  a run would convert. Nothing is written to the workspace, and the source file is only read (a test checks both).
- The layout is chosen the way a run chooses it: the file's client plus the fingerprint.
- Each value is run through the column's chain. That finds the step that fixes it, and the output is checked against
  the EDL column (`meets_edl`) for the status.
- For the Cleansing page the report also gives, per chain step, how many values the step changes (with before →
  after examples) and the values the chain refuses (`columns[].corrections`, `columns[].refused`). It also gives up to
  10 sample rows before → after (`samples`). See [cleansing.md](cleansing.md).

Every conversion also stores this scan, shape-only, as `<stem>.scan.json` beside its convert report (see
[cleansing.md](cleansing.md#the-scan-stored-by-every-conversion)).

## Use

```bash
python -m src.cli scan <file>                 # text, value shapes only (A capital, a small letter, 9 digit)
python -m src.cli scan <file> --json          # one JSON document
python -m src.cli scan <file> --show-values   # example values (this machine only)
# options: --client (default: found from the input folders), --spec, --clients, --specs, --source
python -m src.cli cells <file> --cell A28 --cell B5   # values of some cells (read-only; the local dashboard)
```

The dashboard has an **Issue scan** page with a file picker. It shows totals per issue kind, an issues-per-column
table (count, fixed by, needs review, examples with their **values**, note), the date formats found and the chain of
each column. Values are shown on this machine only. Reason files and certificates stay shape-only.

Screenshots: `screenshots/cleansing/issue_scan_client1.png` (spaces, case, dates, amounts, IDs, all fixed by a chain
step) and `screenshots/cleansing/issue_scan_client3.png` (one blank and one unmapped ID: needs review).

On a real F3 file (7,140 data rows, 4 s), the scan reports the following, all as **info** (kept as written per EDL):
- Agent Name has a leading space on every value. The EDL pattern wants that space.
- Some names and activities differ in case.

The Date column has one format and is listed only as a date format found. The three approved F3 files and the F1
files show no "needs review".

## Tests

`tests/test_scan.py` (9):
- kinds, counts and fixing steps on the demo;
- blanks and unmapped values (needs review);
- shapes by default and values only on request;
- read-only;
- the observer does not change the conversion;
- the CLI (client found from the input folders; a file outside them is refused);
- a single-format date column is not an issue, and the F3 leading space is info;
- needs review only when the output would break the EDL;
- the dashboard page (AppTest).
