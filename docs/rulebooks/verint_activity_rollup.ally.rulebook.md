# Rule book: verint_activity_rollup v1 for client ally

Generated 2026-12-11T15:14:10 from the layout and its EDL. No client values: reference files, examples, allowed-value lists and mapping-table contents are not included.

## Overview

| Item | Value |
|---|---|
| Layout | verint_activity_rollup v1 |
| Status | approved |
| Approved | by Hemang on 2026-12-08 |
| Client | ally |
| Clients of this layout | ally |
| Report producer | Verint (Workforce Management) report export |
| What one CSV row is | One activity of one employee on the report day (one activity line of the report). Rows are in report order: employee by employee, activities in report order. |
| Layout description | One CSV row per activity line per employee for the report day. Duration is Total Time (Hours) in Excel's General display format. Supervisor is read as context but not output (the reference has no supervisor column). |
| EDL (target CSV contract) | ally_activities v1 (inferred), config/edl/ally_activities.yaml; readable copy docs/edl/ally_activities.md |
| EDL version the approval covers | 1 |
| Layout matches its EDL | yes |
| Conversion chains fingerprint | none (no chains) |
| Golden references | 2 file(s) (names not shown); the CSV must equal them byte for byte |
| Cleansing approval | automatic |
| Rule | Every non-empty cell of the sheet is written to the CSV, part of the report's structure, or dropped by design with a reason (below). Anything else fails the file: nothing is dropped silently. |

## Recognition

| Rule | Value |
|---|---|
| Sheet | sheet 1; other sheets with data: fail |
| Report title | EMPLOYEE ACTIVITY ROLL UP |
| Column headings (in order) | Activity (B), Paid Time (Hours) (D), Unpaid Time (Hours) (H), Total Time (Hours) (I) |
| Last column read | J |
| Two values in one heading's span on a data row | fail on data rows |
| A file whose title or headings differ | not converted: needs_layout, reason 'Layout changed' with the header difference (new, renamed, missing or moved column) |
| A heading that differs in a repeated header row | the file fails: 'Layout changed' with the row and the header difference |
| A value in a column with no heading | the file fails: leftover cell, listed with its cell |
| File name (feed activities) | `^Ally Verint Activities (?P<file_mmddyy>\d{6})\.xlsx$` → CSV `Ally Verint Export for Activities_{report_date}.csv` |

## Column spans

| Heading | Occurrence | Columns | Used for |
|---|---|---|---|
| Activity | 1 | B..C | CSV column Activity |
| Paid Time (Hours) | 1 | D..G | dropped by design (paid_time) |
| Unpaid Time (Hours) | 1 | H | dropped by design (unpaid_time) |
| Total Time (Hours) | 1 | I..J | CSV column Duration |

## Rows

| # | Rule | Kind | Level | When (first match wins) | Captures | What happens |
|---|---|---|---|---|---|---|
| 1 | blank | noise | - | the row is empty | - | ignored (empty or boilerplate line) |
| 2 | report_title | report_title | - | B = 'EMPLOYEE ACTIVITY ROLL UP' | - | report structure: title |
| 3 | report_from | report_field | - | C matches `^From:.*$` | report_from_date from C → CSV Date; report_from_time from C → dropped (report_metadata); filter_by from G → dropped (report_metadata) | report field(s), captured once |
| 4 | report_to | report_field | - | C matches `^To:.*$` | report_to_date from C → dropped (report_metadata); report_to_time from C → dropped (report_metadata); time_zone from G → dropped (report_metadata) | report field(s), captured once |
| 5 | column_header | column_header | - | the row holds exactly the column headings, in their columns | - | report structure: column headings |
| 6 | employee_header | block_start | employee | B matches `^Employee:.*$` and H matches `^ID:.*$` | employee_name from B → CSV Name; agent_id from H → CSV Agent ID | starts a block |
| 7 | supervisor_line | block_field | employee | B matches `^Supervisor:.*$` | supervisor_name from B → dropped (supervisor_name) | block field(s) |
| 8 | block_totals | totals | employee | B = 'Totals:' and D is a number and H is a number and I is a number | - | report structure: totals line (used by checks) |
| 9 | records_merge_activity | exclude | - | B = 'Records Merge Activity' and D is a number and H is a number and I is a number | - | excluded row (not written); dropped by design (records_merge_activity_rows); still summed by the totals check |
| 10 | activity_row | data | - | B is text and D is a number and H is a number and I is a number | - | data row: one CSV row |
| - | block: employee | block | employee | starts at rule employee_header | key ['agent_id'] | continuation: none |

## Columns (Excel → EDL)

| # | CSV column | Excel source | Fill down | Conversion | Layout validation | EDL type / format | EDL observed rules |
|---|---|---|---|---|---|---|---|
| 1 | Date | field report_from_date captured by row rule report_from | no | as written in the source (no change; a number must be a whole number, else the file fails) | required, must read as MM/DD/YYYY | date MM/DD/YYYY, required | written as 99/99/9999 (9 = digit, [9] = optional digit) |
| 2 | Name | field employee_name captured by row rule employee_header | no | as written in the source (no change; a number must be a whole number, else the file fails) | required | text, required | no leading or trailing spaces |
| 3 | Agent ID | field agent_id captured by row rule employee_header | no | as written in the source (no change; a number must be a whole number, else the file fails) | required | id, required | 6 characters: digits and capital letters |
| 4 | Activity | heading 'Activity', columns B..C, on data rows | no | as written in the source (no change; a number must be a whole number, else the file fails) | required | text, required | no leading or trailing spaces; one of 19 known values (list kept locally, not shown) |
| 5 | Duration | heading 'Total Time (Hours)', columns I..J, on data rows | no | number as Excel shows it in General format (at most 11 characters); a value outside the verified range fails the file | required | number, required | plain decimal number (digits, optional decimal point; no sign, no exponent); min 0, max_chars 11, max_decimals 9 |

## Conversions

| CSV column | Step |
|---|---|
| Date | as written in the source (no change; a number must be a whole number, else the file fails) |
| Name | as written in the source (no change; a number must be a whole number, else the file fails) |
| Agent ID | as written in the source (no change; a number must be a whole number, else the file fails) |
| Activity | as written in the source (no change; a number must be a whole number, else the file fails) |
| Duration | number as Excel shows it in General format (at most 11 characters); a value outside the verified range fails the file |

## Dropped by design

| Name | Covers | Reason | Declared in |
|---|---|---|---|
| paid_time | heading(s) ['Paid Time (Hours)'] on rule(s) ['activity_row'] | Paid Time (Hours) is not in the reference output; it is used only by paid_plus_unpaid_equals_total and block_totals_match. | layout verint_activity_rollup |
| unpaid_time | heading(s) ['Unpaid Time (Hours)'] on rule(s) ['activity_row'] | Unpaid Time (Hours) is not in the reference output; it is used only by paid_plus_unpaid_equals_total and block_totals_match. | layout verint_activity_rollup |
| supervisor_name | field(s) ['supervisor_name'] | Supervisor is read as context; the reference has no supervisor column. | layout verint_activity_rollup |
| report_metadata | field(s) ['report_from_time', 'report_to_date', 'report_to_time', 'filter_by', 'time_zone'] | Report window end, start time, filter and time zone are report metadata; the reference writes only the From date. | layout verint_activity_rollup |
| records_merge_activity_rows | row rule(s) ['records_merge_activity'] | The reference leaves out every Records Merge Activity row (client to confirm, Q20); the block totals still include them. | layout verint_activity_rollup |
| records_merge_activity | rows where Activity = 'Records Merge Activity' | The reference leaves out every Records Merge Activity row (client to confirm, Q20); the block totals still include them. | EDL ally_activities |

## Checks

| Check | Kind | Rule | Declared in |
|---|---|---|---|
| block_totals_match | block_totals | per employee block, the rows add up to the block's totals line (block_totals) for Paid Time (Hours), Unpaid Time (Hours), Total Time (Hours), including excluded rows ['records_merge_activity'] (tolerance 1e-09). Sum of ALL data-like rows of the block (including excluded ones), on stored values, equals Totals:. | layout verint_activity_rollup |
| paid_plus_unpaid_equals_total | row_sum | on every data row, Paid Time (Hours) + Unpaid Time (Hours) = Total Time (Hours) (tolerance 1e-09) | layout verint_activity_rollup |
| employee_blocks_are_distinct | distinct_keys | every employee block appears once (the same key in two separate blocks fails) | layout verint_activity_rollup |
| required_values_present | required_fields | these values are never empty: Date, Name, Agent ID, Activity, Duration | layout verint_activity_rollup |
| durations_add_up_to_report_totals | block_totals | Per employee, the activity hours (including the excluded Records Merge Activity rows) add up to the report's Totals: line for Paid, Unpaid and Total time. | EDL ally_activities |
| paid_plus_unpaid_equals_total | row_sum | On every activity line of the report, Paid + Unpaid = Total time. | EDL ally_activities |
| uniqueness_key | edl | Agent ID + Activity appears once per file | EDL ally_activities |
| edl_conformance | edl | every CSV value has the EDL column's type and format; observed rules warn until the client confirms the EDL, then follow its on_violation | EDL ally_activities |
| excel_to_csv | validator | every non-empty cell is in the CSV, structure, or dropped by design (leftovers fail the file) | validator |
| csv_to_excel | validator | every CSV value traces back to its Excel cell (source map) | validator |

## Output file

| Rule | Value |
|---|---|
| Header | Date, Name, Agent ID, Activity, Duration |
| Encoding | UTF-8 with BOM |
| Line endings | CRLF |
| Final newline | yes |
| Quoting | minimal |
| EDL file name | ^Ally Verint Export for Activities_(?P<date>\d{8})\.csv$ |
| EDL granularity | one csv per source file |

## Layout notes

| Note |
|---|
| Rows are classified before spans are applied: the block-start 'ID:' cell sits in column H, inside the Unpaid span. |
| Records Merge Activity rows are excluded from output but included in the block-total check (Totals: includes them). |
| excel_general fail-safe: negative, 0 < \|v\| < 0.0001, \|v\| >= 1e10 or scientific -> the file FAILS for review. |
