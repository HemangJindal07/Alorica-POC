# EDL template: NICE Agent Schedules (daily) (centene)

The target CSV this report is converted into. Please check every row and confirm or correct it.

- **Template:** centene_agent_schedules v2
- **Client:** centene
- **Report:** NICE Agent Schedules (daily)
- **Status:** inferred (please confirm)
- **Source of truth:** inferred from the analysts' final CSVs (Centene_Schedules_20261123.csv, Centene_Schedules_20261124.csv, Centene_Schedules_20261125.csv) and our certified outputs of the same files (21458 + 21458 data rows)
- **Confirmed by:** not yet confirmed

**How to read this.** *Structural* rules (columns, order, file rules, required values, the type of each value, excluded rows, checks) always apply. Rules marked *observed, please confirm* were derived only from sample files: until you confirm them, a file that breaks one is still delivered, with a warning. When you confirm, tell us for each observed rule whether a violation should block the file or only warn.

## Columns (in this order)

| # | Column | Type | Must be (structural) | Required | Observed in the data (please confirm) | Example (synthetic) | Description | Source in the report |
|---|---|---|---|---|---|---|---|---|
| 1 | Date | date | a real date in MM/DD/YY | yes | written as 99/99/99 (9 = digit, [9] = optional digit) — observed, please confirm | 01/15/26 | Date of the shift. | report column 'Date'; written on the first row of each agent block and repeated on its other rows |
| 2 | Agent ID | id | text (an identifier) | yes | 3 to 6 digits — observed, please confirm | 12345 | Agent ID (digits). | the 'Agent:' line of each agent block |
| 3 | Agent Name | text | text | yes | exactly one leading space, no trailing spaces — observed, please confirm |  Doe, Jane | Agent name as written after the ID in the report; keeps its one leading space. | the 'Agent:' line of each agent block |
| 4 | Schedule Start | time | a real time in HH:mm (24-hour) | yes | written as 99:99, 24-hour (00:00 to 23:59) — observed, please confirm | 09:00 | Shift start time. | the first report column 'Start'; written on the first row of each agent block and repeated on its other rows |
| 5 | Schedule End | time | a real time in HH:mm (24-hour) | yes | written as 99:99, 24-hour (00:00 to 23:59) — observed, please confirm | 17:30 | Shift end time (earlier than the start = ends the next day). | the first report column 'End'; written on the first row of each agent block and repeated on its other rows |
| 6 | Activity | text | text | yes | no leading or trailing spaces; one of 28 known values (list kept locally) — observed, please confirm | Example Activity | Scheduled activity. | report column 'Scheduled Activity' |
| 7 | Actual Start | time | a real time in HH:mm (24-hour) | yes | written as 99:99, 24-hour (00:00 to 23:59) — observed, please confirm | 09:00 | Activity start time. | the second report column 'Start' |
| 8 | Actual End | time | a real time in HH:mm (24-hour) | yes | written as 99:99, 24-hour (00:00 to 23:59) — observed, please confirm | 10:15 | Activity end time (earlier than the start = overnight). | the second report column 'End' |

## File rules

| Rule | Value |
|---|---|
| Output | one CSV per source file |
| File name | Centene_Schedules_YYYYMMDD.csv (e.g. Centene_Schedules_20260115.csv) |
| Date in the file name | the date in the source file's name (Centene_Schedules_YYYYMMDD.xlsx), as YYYYMMDD |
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
| One row is | One scheduled activity of one agent (one activity line under the agent's shift). Days off are not rows. |
| Excluded: day_off | The reference has no rows for days off (Start = "Off"); an agent whose only row is a day off has no CSV rows. |
| Excluded: orphan_agent_header | Repeated Agent headers with no rows under them (page breaks); their values are carried by the agent's real block. |

## Checks

| Check | Description |
|---|---|
| activity_times_in_order | Actual End is after Actual Start, or earlier only when the activity runs overnight (checked on the report; equal times are reported as warnings). |
| uniqueness_key | Agent ID + Activity + Actual Start + Actual End appears once per file (a repeated row = error) |

Examples are synthetic (made up); they only show the format.
