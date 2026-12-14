# Reference CSV comparison: findings

Date: 2026-12-02. Scope: the analyst-produced reference CSVs compared with the raw Excel report exports they were made from. All figures are counts or CSV line numbers. No personal data is included.

## Summary

| Report (reference CSV) | Files | Result |
|---|---|---|
| Agent Schedules (NICE WFM) → schedule CSV | 3 | **Reproduced exactly.** Our rebuild from the raw exports is byte-identical to all 3 reference files. |
| Employee Activity Roll Up (Verint) → activities CSV | 2 | **Reproduced exactly, except for padding.** Byte-identical up to the last data row. The references then add 2,190 and 2,045 empty rows (`,,,,`), so each file is exactly 5,000 lines. |
| Employee Schedule by Agent ID (Verint) → attendance CSV | 2 | **Not reproducible as delivered.** All rows trace to the raw exports, but in about 85% of rows the activity name does not belong to that row (see below). |

All 7 reference files share the same byte format: UTF-8 with BOM, CRLF line endings, and quotes only around fields that contain a comma.

## 1. Agent Schedules (3 files)

- Rows: 7,140, 7,377 and 6,941, all identical to our rebuild, in the same order.
- Rows the reference leaves out of the raw report, applied consistently:
  - "Off" day rows (118, 108 and 129 per file)
  - repeated agent headers at page breaks
  - report footers and blank rows
- Two observations to confirm, neither of which affects the match:
  - The agent name column starts with a space.
  - Overnight activities (end time earlier than start time; 8–19 per file) are written without an end date.

## 2. Employee Activity Roll Up (2 files)

- Rows: 2,809 and 2,954, identical to our rebuild.
- Duration is the report's *Total Time (Hours)* in Excel's General display format (up to 11 characters, for example `0.167777778`).
- **Filter:** every *Records Merge Activity* row is left out (136 and 157 rows). The report's own per-employee `Totals:` include these rows. Please confirm the filter is intended.
- **Padding:** each file ends with empty rows up to 5,000 lines. Our output has no blank rows, which follows the EDL template rule. Please confirm the padding is not needed.

## 3. Employee Schedule by Agent ID (attendance, 2 files)

**What matches**

- Each reference combines **two** raw exports: one 12-day "Attendance" export and the following 7-day "Schedules" export. That is 19 days (11/12–11/30 and 11/13–12/01). No row appears in both exports.
- **Every reference row (49,002 and 49,179) matches a raw row on agent, start, end, Is Paid, Is Absent and Is Work.** Times are written to the minute; the raw data also holds seconds.

**Finding 1: the activity name comes from the row above.** In **100%** of reference rows (49,002/49,002 and 49,179/49,179), the activity is the one on the **previous row** of the raw export, not the row's own activity.

We checked which pairing makes sense on its own terms, without looking at row positions. Each pairing was scored against the report's own flags and durations:

| Check | Activity from the row itself (our reading) | Activity as in the reference |
|---|---|---|
| Lunch-type activity is unpaid (Is Paid = No) | 5,894 / 5,894 (100%) | 20 / 6,475 (0.3%) |
| Break-type activity is paid and not work | 11,618 / 11,631 (99.9%) | 13 / 12,588 (0.1%) |
| Break lasts 15 minutes | 11,576 / 11,631 (99.5%) | 312 / 12,588 (2.5%) |
| Lunch lasts 30 or 60 minutes | 5,856 / 5,894 (99.4%) | 441 / 6,475 (6.8%) |
| Each activity always has the same Paid/Absent/Work flags | 93.0% of rows | 74.1% of rows |

The figures are for the first reference; the second gives the same result within 0.1 points. A check on PTO and absence-type activities against Is Absent gives about 50% under both readings, so it does not tell them apart.

We also confirmed that the raw export has no vertically merged cells in its data rows, so reading each row as one record is correct.

**Conclusion:** the activity column in the reference is shifted down by one row. This looks like a processing error, not a different business rule.

**Finding 2: the missing rows are fully explained by two rules.** The two source exports contain 59,184 activity rows for the first reference and 59,358 for the second. 10,182 and 10,179 of them (about 17%) are not in the reference. Every one of them is covered by one of two rules, both of which are consequences of the shift:

| Rule | First reference | Second reference |
|---|---|---|
| (a) The **first activity of each day** is missing. Its "row above" is the `Date:` line, not an activity, so it was dropped. | 7,821 (76.8%) | 7,837 (77.0%) |
| (b) Rows whose **row above** has one of 15 activity codes are missing. This looks like an intended filter on those codes, applied to the shifted column. | 2,361 (23.2%) | 2,342 (23.0%) |
| Unexplained | 0 | 0 |

The 15 codes are the same in both references:

`*Alorica ABS`, `*Extra Time`, `*G-Coaching-Deposits`, `*G-Meeting-Deposits`, `*G-Special Projects-Deposits`, `*G-Training-Deposits`, `*Phone Esc Availability`, `*Team Meeting`, `*U-Coaching`, `*U-Critical Coaching`, `*U-Huddle.`, `*U-Meeting`, `*U-Meeting - Deposits`, `*U-Special Projects`, `*U-Training`

None of them appears anywhere in the reference's activity column. Applied to each row's **own** activity, this filter would remove 3,136 and 3,121 rows, a **different** set from the 2,361 and 2,342 actually removed.

No other feature explains the missing rows: we checked organisation, date, flags, overnight shifts, seconds in times, the `*` prefix and duplicates across the two exports.

**Conclusion:** there appears to be an intended filter (exclude 15 activity codes). Because of the shift, it removed the wrong rows, and it also dropped the first activity of every day.

**Other differences**

- **Row order** differs from the raw exports.
- **Padding:** empty rows fill the file to 140,600 and 140,980 lines.

**Questions for you**

1. Should the attendance output be **one CSV per raw export**, or **one CSV per period merged from several exports** (here, one Attendance plus the following Schedules export)? If merged, which fields identify a duplicate row, and which export wins? (These two exports do not overlap, but consecutive daily files do.)
2. Please confirm that these references were built from the export pairs above, and by which process.
3. Please confirm that the one-row activity shift is a processing error, so the correct output keeps each row's own activity.
4. Please confirm the intended filter: should rows whose **own** activity is one of the 15 codes above be excluded? Should the first activity of each day be kept? Both look like side effects of the shift.

Until these are answered, the attendance references are used for diagnostics only, not as the target output.
