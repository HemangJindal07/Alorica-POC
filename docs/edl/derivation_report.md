# EDL derivation report

Derived from the data by `scripts/derive_edl.py` (src/edl/derive.py). Counts, formats and patterns only; no client values.

## ally_activities

Files: 2 of ours (certified) + 2 analysts' references; data rows: 5763 + 5763.

| File rule | Derived | Evidence |
|---|---|---|
| BOM | yes | {True: 4} files |
| Line endings | CRLF | 15765 CRLF, 0 LF-only line breaks |
| Final newline | yes | {True: 4} files |
| Quoting | minimal | re-serialised identical: {True: 2, None: 2} (None = padded file, not compared) |
| Blank rows | none | 0 blank rows inside data |
| Padding | none | trailing empty rows only in: {'Ally Verint Export for Activities_20261123.csv': 2190, 'Ally Verint Export for Activities_20261124.csv': 2045} (reference padding is not part of the EDL, Q18) |
| File name | pattern | 4 file names share one structure |

| Column | Type | Format / pattern | Required | Values | Distinct | Structural (fails) | Observed (warns until confirmed) |
|---|---|---|---|---|---|---|---|
| Date | date | MM/DD/YYYY `^\d{2}/\d{2}/\d{4}$` | yes | 11526 | 2 | all 11526 values parse as MM/DD/YYYY (%m/%d/%Y) | all match ^\d{2}/\d{2}/\d{4}$ |
| Name | text | `^\S(.*\S)?$` | yes | 11526 | 586 | free text | no leading or trailing spaces |
| Agent ID | id | `^[0-9A-Z]{6}$` | yes | 11526 | 586 | column name says ID; text, no format to parse | all 11526 values match ^[0-9A-Z]{6}$ |
| Activity | text | `^\S(.*\S)?$` | yes | 11526 | 19 | free text | no leading or trailing spaces; 19 distinct values -> allowed-values list (local file) |
| Duration | number | `^\d+(\.\d+)?$` | yes | 11526 | 3573 | all 11526 values parse as numbers | plain decimals; none negative; at most 11 characters and 9 decimals |

Uniqueness key candidate ['Agent ID', 'Activity'] (per file): **holds** on all 4 files.
- Excluded row type `records_merge_activity`: detectable in the CSV (Activity = fixed marker); seen 0 times in the data.

Link to spec `verint_activity_rollup`: OK (columns, order and file rules match).

## centene_agent_schedules

Files: 3 of ours (certified) + 3 analysts' references; data rows: 21458 + 21458.

| File rule | Derived | Evidence |
|---|---|---|
| BOM | yes | {True: 6} files |
| Line endings | CRLF | 42922 CRLF, 0 LF-only line breaks |
| Final newline | yes | {True: 6} files |
| Quoting | minimal | re-serialised identical: {True: 6} (None = padded file, not compared) |
| Blank rows | none | 0 blank rows inside data |
| Padding | none | trailing empty rows only in: no file (reference padding is not part of the EDL, Q18) |
| File name | pattern | 6 file names share one structure |

| Column | Type | Format / pattern | Required | Values | Distinct | Structural (fails) | Observed (warns until confirmed) |
|---|---|---|---|---|---|---|---|
| Date | date | MM/DD/YY `^\d{2}/\d{2}/\d{2}$` | yes | 42916 | 3 | all 42916 values parse as MM/DD/YY (%m/%d/%y) | all match ^\d{2}/\d{2}/\d{2}$ |
| Agent ID | id | `^\d{3,6}$` | yes | 42916 | 1148 | column name says ID; text, no format to parse | all 42916 values match ^\d{3,6}$ |
| Agent Name | text | `^ \S(.*\S)?$` | yes | 42916 | 1147 | free text | always exactly one leading space, no trailing spaces |
| Schedule Start | time | h:mm AM/PM `^\d{1,2}:\d{2} (AM&#124;PM)$` | yes | 42916 | 15 | all 42916 values parse as h:mm AM/PM (%I:%M %p) | all match ^\d{1,2}:\d{2} (AM&#124;PM)$ |
| Schedule End | time | h:mm AM/PM `^\d{1,2}:\d{2} (AM&#124;PM)$` | yes | 42916 | 17 | all 42916 values parse as h:mm AM/PM (%I:%M %p) | all match ^\d{1,2}:\d{2} (AM&#124;PM)$ |
| Activity | text | `^\S(.*\S)?$` | yes | 42916 | 28 | free text | no leading or trailing spaces; 28 distinct values -> allowed-values list (local file) |
| Actual Start | time | h:mm AM/PM `^\d{1,2}:\d{2} (AM&#124;PM)$` | yes | 42916 | 546 | all 42916 values parse as h:mm AM/PM (%I:%M %p) | all match ^\d{1,2}:\d{2} (AM&#124;PM)$ |
| Actual End | time | h:mm AM/PM `^\d{1,2}:\d{2} (AM&#124;PM)$` | yes | 42916 | 547 | all 42916 values parse as h:mm AM/PM (%I:%M %p) | all match ^\d{1,2}:\d{2} (AM&#124;PM)$ |

Uniqueness key candidate ['Agent ID', 'Activity', 'Actual Start', 'Actual End'] (per file): **holds** on all 6 files.
- Excluded row type `day_off`: detectable in the CSV (Schedule Start = fixed marker); seen 0 times in the data.
- Excluded row type `orphan_agent_header`: cannot appear in the CSV by construction (no detection rule).

Link to spec `nice_agent_schedules`: OK (columns, order and file rules match).
