# EDL template: Verint Employee Activity Roll Up (daily activities) (ally)

The target CSV this report is converted into. Please check every row and confirm or correct it.

- **Template:** ally_activities v1
- **Client:** ally
- **Report:** Verint Employee Activity Roll Up (daily activities)
- **Status:** inferred (please confirm)
- **Source of truth:** inferred from the analysts' final CSVs (Ally Verint Export for Activities_20261123.csv, Ally Verint Export for Activities_20261124.csv) and our certified outputs of the same files (5763 + 5763 data rows)
- **Confirmed by:** not yet confirmed

**How to read this.** *Structural* rules (columns, order, file rules, required values, the type of each value, excluded rows, checks) always apply. Rules marked *observed, please confirm* were derived only from sample files: until you confirm them, a file that breaks one is still delivered, with a warning. When you confirm, tell us for each observed rule whether a violation should block the file or only warn.

## Columns (in this order)

| # | Column | Type | Must be (structural) | Required | Observed in the data (please confirm) | Example (synthetic) | Description | Source in the report |
|---|---|---|---|---|---|---|---|---|
| 1 | Date | date | a real date in MM/DD/YYYY | yes | written as 99/99/9999 (9 = digit, [9] = optional digit) — observed, please confirm | 01/15/2026 | Report day. | the 'From:' line (report header) |
| 2 | Name | text | text | yes | no leading or trailing spaces — observed, please confirm | Doe, Jane | Employee name as written in the report (Last, First). | the 'Employee:' line of each employee block |
| 3 | Agent ID | id | text (an identifier) | yes | 6 characters: digits and capital letters — observed, please confirm | JDOE01 | Employee login ID. | the 'ID:' line of each employee block |
| 4 | Activity | text | text | yes | no leading or trailing spaces; one of 19 known values (list kept locally) — observed, please confirm | Example Activity | Activity name as written in the report. | report column 'Activity' |
| 5 | Duration | number | a number | yes | plain decimal number (digits, optional decimal point; no sign, no exponent); min 0, at most 11 characters, at most 9 decimals — observed, please confirm | 1.25 | Total time on the activity in hours, as Excel displays it (General format, up to 11 characters). | report column 'Total Time (Hours)' |

## File rules

| Rule | Value |
|---|---|
| Output | one CSV per source file |
| File name | Ally Verint Export for Activities_YYYYMMDD.csv (e.g. Ally Verint Export for Activities_20260115.csv) |
| Date in the file name | the report day (the report's From: date), as YYYYMMDD |
| Encoding | UTF-8 with BOM |
| Delimiter | comma |
| Line endings | CRLF (Windows, \r\n) |
| Final newline | yes |
| Quoting | minimal (only values containing a comma, quote or line break are quoted) |
| Header row | yes, exactly the column names above, in this order |
| Blank rows | none |
| Padding | none (no empty rows after the data) |

## Row rules

| Rule | Value |
|---|---|
| One row is | One activity of one employee on the report day (one activity line of the report). Rows are in report order: employee by employee, activities in report order. |
| Excluded: records_merge_activity | The reference leaves out every Records Merge Activity row (client to confirm, Q20); the block totals still include them. |

## Checks

| Check | Description |
|---|---|
| durations_add_up_to_report_totals | Per employee, the activity hours (including the excluded Records Merge Activity rows) add up to the report's Totals: line for Paid, Unpaid and Total time. |
| paid_plus_unpaid_equals_total | On every activity line of the report, Paid + Unpaid = Total time. |
| uniqueness_key | Agent ID + Activity appears once per file (a repeated row = error) |

Examples are synthetic (made up); they only show the format.
