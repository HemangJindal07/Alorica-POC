# Rule book: nice_agent_schedules v3 for client centene

Generated 2026-12-11T15:14:10 from the layout and its EDL. No client values: reference files, examples, allowed-value lists and mapping-table contents are not included.

## Overview

| Item | Value |
|---|---|
| Layout | nice_agent_schedules v3 |
| Status | draft |
| Approved | not approved |
| Client | centene |
| Clients of this layout | centene |
| Report producer | NICE Workforce Management |
| What one CSV row is | One scheduled activity of one agent (one activity line under the agent's shift). Days off are not rows. |
| Layout description | One CSV row per scheduled activity. Each agent block holds the shift (date, start, end) on its first data row. The shift is filled down within the block, including across page-break continuations. |
| EDL (target CSV contract) | centene_agent_schedules v2 (inferred), config/edl/centene_agent_schedules.yaml; readable copy docs/edl/centene_agent_schedules.md |
| EDL version the approval covers | - |
| Layout matches its EDL | yes |
| Conversion chains fingerprint | 6884644c32de |
| Golden references | 3 file(s) (names not shown); the CSV must equal them byte for byte, except the declared format changes: Schedule Start (EDL v2 writes times in 24-hour HH:mm; the analysts' references are 12-hour h:mm AM/PM); Schedule End (EDL v2 writes times in 24-hour HH:mm; the analysts' references are 12-hour h:mm AM/PM); Actual Start (EDL v2 writes times in 24-hour HH:mm; the analysts' references are 12-hour h:mm AM/PM); Actual End (EDL v2 writes times in 24-hour HH:mm; the analysts' references are 12-hour h:mm AM/PM) — each must equal the reference value through the column's own conversion |
| Cleansing approval | automatic |
| Rule | Every non-empty cell of the sheet is written to the CSV, part of the report's structure, or dropped by design with a reason (below). Anything else fails the file: nothing is dropped silently. |

## Recognition

| Rule | Value |
|---|---|
| Sheet | sheet 1; other sheets with data: fail |
| Report title | Agent Schedules |
| Column headings (in order) | Date (C), Start (D), End (E), Scheduled Activity (F), Start (H), End (K) |
| Last column read | L |
| Two values in one heading's span on a data row | fail on data rows |
| A file whose title or headings differ | not converted: needs_layout, reason 'Layout changed' with the header difference (new, renamed, missing or moved column) |
| A heading that differs in a repeated header row | the file fails: 'Layout changed' with the row and the header difference |
| A value in a column with no heading | the file fails: leftover cell, listed with its cell |
| File name (feed schedules) | `^Centene_Schedules_(?P<file_date>\d{8})\.xlsx$` → CSV `{stem}.csv` |

## Column spans

| Heading | Occurrence | Columns | Used for |
|---|---|---|---|
| Date | 1 | C | CSV column Date |
| Start | 1 | D | CSV column Schedule Start |
| End | 1 | E | CSV column Schedule End |
| Scheduled Activity | 1 | F..G | CSV column Activity |
| Start | 2 | H..J | CSV column Actual Start |
| End | 2 | K..L | CSV column Actual End |

## Rows

| # | Rule | Kind | Level | When (first match wins) | Captures | What happens |
|---|---|---|---|---|---|---|
| 1 | blank | noise | - | the row is empty | - | ignored (empty or boilerplate line) |
| 2 | section_title | block_start | section | B = 'Agent Schedules' | section_title from B → dropped (section_metadata) | starts a block. Report title, repeated at the start of each of the report sections. |
| 3 | date_range | report_field | - | B matches `^Date Range: .*$` | range_from from B → dropped (section_metadata); range_to from B → dropped (section_metadata) | report field(s), captured once |
| 4 | generation_date | report_field | - | B matches `^Generation Date: .*$` | generation_date from B → dropped (section_metadata) | report field(s), captured once |
| 5 | section_footer | noise | - | B matches `^(Report Parameters\|Report By: .+\|Activity code description: .+\|Activity code icon: .+\|New page after each agent: .+\|Sort: .+\|NICE Workforce Management)$` | - | ignored (empty or boilerplate line). Section footer lines (report parameters and product name). |
| 6 | repeated_column_header | column_header | - | the row holds exactly the column headings, in their columns | - | report structure: column headings |
| 7 | agent_header | block_start | agent | B matches `^Agent: .*$` | agent_id from B → CSV Agent ID; agent_name from B → CSV Agent Name | starts a block |
| 8 | day_off | exclude | - | C matches `^\d{1,2}/\d{1,2}/\d{2}$` and D = 'Off' and G is empty | - | excluded row (not written); dropped by design (day_off_rows). Day-off row (Start column says "Off"); the reference has no such rows. |
| 9 | activity_row | data | - | G is text and H matches `^\d{1,2}:\d{2} [AP]M$` and K matches `^\d{1,2}:\d{2} [AP]M$` | - | data row: one CSV row |
| - | block: section | block | section | starts at rule section_title | key ['#ordinal'] | continuation: none |
| - | block: agent | block | agent | starts at rule agent_header | key ['agent_id'] | continuation: adjacent same key; orphan headers (orphan_agent_header): exclude and count |

## Columns (Excel → EDL)

| # | CSV column | Excel source | Fill down | Conversion | Layout validation | EDL type / format | EDL observed rules |
|---|---|---|---|---|---|---|---|
| 1 | Date | heading 'Date', column C, on data rows | within the agent block | as written in the source (no change; a number must be a whole number, else the file fails) | required, must read as MM/DD/YY | date MM/DD/YY, required | written as 99/99/99 (9 = digit, [9] = optional digit) |
| 2 | Agent ID | field agent_id captured by row rule agent_header | no | as written in the source (no change; a number must be a whole number, else the file fails) | required, must match `^\d+$` | id, required | 3 to 6 digits |
| 3 | Agent Name | field agent_name captured by row rule agent_header | no | as written in the source (no change; a number must be a whole number, else the file fails) | required | text, required | exactly one leading space, no trailing spaces |
| 4 | Schedule Start | heading 'Start', column D, on data rows | within the agent block | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) | required, must read as HH:mm | time HH:mm (24-hour), required | written as 99:99, 24-hour (00:00 to 23:59) |
| 5 | Schedule End | heading 'End', column E, on data rows | within the agent block | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) | required, must read as HH:mm | time HH:mm (24-hour), required | written as 99:99, 24-hour (00:00 to 23:59) |
| 6 | Activity | heading 'Scheduled Activity', columns F..G, on data rows | no | as written in the source (no change; a number must be a whole number, else the file fails) | required | text, required | no leading or trailing spaces; one of 28 known values (list kept locally, not shown) |
| 7 | Actual Start | heading 'Start' (#2), columns H..J, on data rows | no | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) | required, must read as HH:mm | time HH:mm (24-hour), required | written as 99:99, 24-hour (00:00 to 23:59) |
| 8 | Actual End | heading 'End' (#2), columns K..L, on data rows | no | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) | required, must read as HH:mm | time HH:mm (24-hour), required | written as 99:99, 24-hour (00:00 to 23:59) |

## Conversions

| CSV column | Step |
|---|---|
| Date | as written in the source (no change; a number must be a whole number, else the file fails) |
| Agent ID | as written in the source (no change; a number must be a whole number, else the file fails) |
| Agent Name | as written in the source (no change; a number must be a whole number, else the file fails) |
| Schedule Start | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) |
| Schedule End | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) |
| Activity | as written in the source (no change; a number must be a whole number, else the file fails) |
| Actual Start | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) |
| Actual End | 1. date: read hh:mm AM/PM; write HH:mm (a value two formats read differently is refused) |

## Dropped by design

| Name | Covers | Reason | Declared in |
|---|---|---|---|
| day_off_rows | row rule(s) ['day_off'] | The reference has no rows for days off (Start = "Off"); an agent whose only row is a day off has no CSV rows. | layout nice_agent_schedules |
| orphan_headers | row rule(s) ['orphan_agent_header'] | Repeated Agent headers with no rows under them (page breaks); their values are carried by the agent's real block. | layout nice_agent_schedules |
| section_metadata | field(s) ['section_title', 'range_from', 'range_to', 'generation_date'] | Section title, date range and generation time are report metadata; the reference has no such columns. | layout nice_agent_schedules |
| day_off | rows where Schedule Start = 'Off' | The reference has no rows for days off (Start = "Off"); an agent whose only row is a day off has no CSV rows. | EDL centene_agent_schedules |
| orphan_agent_header | rows | Repeated Agent headers with no rows under them (page breaks); their values are carried by the agent's real block. | EDL centene_agent_schedules |

## Checks

| Check | Kind | Rule | Declared in |
|---|---|---|---|
| activity_time_order | time_order | Start#2 ≤ End#2 on every row (End before Start = overnight, allowed); equal times: warn | layout nice_agent_schedules |
| shift_time_order | time_order | Start#1 ≤ End#1 on every row (End before Start = overnight, allowed); equal times: warn | layout nice_agent_schedules |
| agent_blocks_are_distinct | distinct_keys | every agent block appears once (the same key in two separate blocks fails) | layout nice_agent_schedules |
| required_values_present | required_fields | these values are never empty: Date, Agent ID, Agent Name, Schedule Start, Schedule End, Activity, Actual Start, Actual End | layout nice_agent_schedules |
| report_dates_consistent | report_date_consistency | every section states the same report period (range_from – range_to), every row's Date lies inside it, and the file-name date is inside it | layout nice_agent_schedules |
| activity_times_in_order | time_order | Actual End is after Actual Start, or earlier only when the activity runs overnight (checked on the report; equal times are reported as warnings). | EDL centene_agent_schedules |
| uniqueness_key | edl | Agent ID + Activity + Actual Start + Actual End appears once per file | EDL centene_agent_schedules |
| edl_conformance | edl | every CSV value has the EDL column's type and format; observed rules warn until the client confirms the EDL, then follow its on_violation | EDL centene_agent_schedules |
| excel_to_csv | validator | every non-empty cell is in the CSV, structure, or dropped by design (leftovers fail the file) | validator |
| csv_to_excel | validator | every CSV value traces back to its Excel cell (source map) | validator |

## Output file

| Rule | Value |
|---|---|
| Header | Date, Agent ID, Agent Name, Schedule Start, Schedule End, Activity, Actual Start, Actual End |
| Encoding | UTF-8 with BOM |
| Line endings | CRLF |
| Final newline | yes |
| Quoting | minimal |
| EDL file name | ^Centene_Schedules_(?P<date>\d{8})\.csv$ |
| EDL granularity | one csv per source file |

## Layout notes

| Note |
|---|
| Four report sections per file, each with its own title, Date Range and 8-row footer. |
| Agent Name keeps the leading space left after the Agent ID, as in the reference (Q12). |
| Overnight activities (End < Start) are written as in the source; no end date is inferred. |
| Agent headers, exactly (engine + certificate): |
| ORPHAN (rule orphan_agent_header, excluded and counted per subtype): |
| before_same_key: an Agent header with NO data/excluded rows before the next Agent header, and that next header has the SAME key. |
| repeat_of_previous: an Agent header with NO rows whose key equals the IMMEDIATELY preceding block's key (header repeated at a page break with nothing under it), followed by a different key, a section header or the end of the file. Added in Step 3 after the data showed it; awaiting approval. |
| CONTINUATION: an Agent header whose key equals the IMMEDIATELY preceding block's key (orphans are not blocks) and that HAS rows. Same block; fill-down carries over (source-map origin continuation_fill). |
| NEW BLOCK: any other Agent header. The same key in a non-adjacent block is a new block, so agent_blocks_are_distinct FAILS (as intended). |
| An Agent header for a NEW key with no rows, followed by a different key, a section header or the end of the file, is an error (empty block). |
| Per file: headers total = new blocks + continuations + orphans. |
