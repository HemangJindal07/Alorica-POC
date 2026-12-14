# Testing

How the test suite is organised, what it covers, and which test proves each failure reason. All examples in
this document come from **synthetic** files (made-up names, IDs and activities); no client value appears here.

## 1. Running the tests

| Command | What runs | Needs client data |
|---|---|---|
| `pytest -m "not real_data"` | the **CI-safe suite**: unit + synthetic tests | no |
| `pytest` | everything; real-data tests skip themselves when `Raw/` is absent | optional |
| `pytest -m real_data` | only the tests on the local client files | yes (`Raw/`, `reference/`) |
| `pytest -m "not slow"` | skip the tests that take more than a few seconds | - |
| `pytest --cov --cov-report=json:cov.json` then `python scripts/coverage_table.py cov.json` | coverage per module and package (statements + branches) | - |
| `python scripts/perf_bench.py <work_dir>` | scale and performance benchmark (synthetic), see [performance.md](performance.md) | no |

Dev tools: `pip install -r requirements-dev.txt` (pytest-cov, coverage, msoffcrypto-tool for the
password-protected-workbook test). Coverage settings are in `.coveragerc` (branch coverage, worker processes included).

### Markers

Every test gets exactly one of `unit` / `synthetic` / `real_data`, assigned in [tests/conftest.py](../tests/conftest.py)
so that none can be left unmarked; `slow` is added on top.

| Marker | Meaning | Count |
|---|---|---|
| `unit` | pure in-memory logic, no files written | 241 |
| `synthetic` | builds its own synthetic workbooks / CSVs / specs in `tmp_path` | 251 |
| `real_data` | reads the local client files; **auto-skipped** when `Raw/` is absent | 57 |
| `slow` | more than ~3 s (measured with `--durations`) | 25 |

### Where the client data is looked for

[tests/data.py](../tests/data.py) is the single place that knows the client-data paths:

- `RAW_DIR` (env, optional): the `Raw/` folder to read; default `<repo>/Raw`.
- `F2_DATA_DIR` (env, optional): folder holding the four F2 workbooks (Verint Schedule by Agent ID); default
  `<RAW>/Ally Verint Files Raw`. Every test that reads one F2 file is marked `needs_f2` and **skips cleanly** when
  the four files are not there; tests that run the whole `Raw/` tree expect F2 outcomes only when F2 is in the tree.

Proven both ways (Step 7):

- CI-safe: the repo copied **without** `Raw/`, `reference/`, `source/`, `output/`, `Processed/` and
  `config/edl/local/` → `pytest -m "not real_data"`: **339 passed, 2 skipped** (git work tree absent; no local allowed-values file), 56 deselected, 25 s.
  After use case 5 Phase A (conversion chains, `tests/test_conversions.py`, synthetic demo): **405 passed, 2 skipped**,
  56 deselected, 22 s, on 3.14 and 3.11; full suite 462 passed, 1 skipped. New modules (CI-safe suite, branch):
  `src/converter/chain.py` 94.0 %, `src/validator/conversions.py` 92.8 %.
  After Phase A fixes + Phase B (sources, ready, transform.db, `_ready.json`; `tests/test_transform_status.py`):
  CI-safe **435 passed, 2 skipped** on 3.14 and 3.11; full suite **492 passed, 1 skipped**.
  After client isolation + Phase C (dashboard AppTests): CI-safe **451 passed, 2 skipped** on 3.14 and 3.11;
  full suite **499 passed, 11 skipped** (the 10 F2 tests skip: the four F2 workbooks are no longer in Raw/).
  After the dashboard became fully operable (workspaces, Approve, Mappings, Demo controls, Audit;
  `tests/test_dashboard_operable.py`): CI-safe **460 passed, 2 skipped** on 3.14 and 3.11; full suite **508 passed, 11 skipped**.
  After Reset, progress on the Run page and use case 6 step UC6-1 (record-level exceptions,
  `tests/test_exceptions.py`): CI-safe **477 passed** on 3.14 and **476 passed, 1 skipped** on 3.11 (code-only copy).
  After the UC6-1 changes (actual values in the exceptions file, approved-samples-only real-data tests, data-safety
  allow-list, grouped reason.md, `report_date_consistency`) and UC6-2 (issue scan, `tests/test_scan.py`):
  full suite **543 passed, 11 skipped** (the 10 F2 tests and one git-only test skip); CI-safe **494 passed, 3 skipped**
  on 3.11 (a code-only copy has no git work tree). Real-data tests now use only the approved samples (name + SHA-256
  from the published manifest, `tests/data.approved_files`), so later files in Raw/ do not change their counts.
  After the UC6-2 change (scan statuses), F3 layout v2 (draft, `report_date_consistency`) and UC6-3 (Cleansing page,
  `tests/test_cleansing.py`): full suite **546 passed, 11 skipped**; CI-safe **497 passed, 3 skipped** on 3.11. The
  lifecycle tests read the layout's current version (golden folder `v<version>-edl<edl>`) instead of assuming v1.
  After the scan stored by every conversion (amendment 54; `tests/test_cleansing.py` 5): full suite **549 passed,
  11 skipped**; CI-safe **500 passed, 3 skipped** on 3.11.
  After UC6-4 (per-file cleansing approval, names default to the OS user, Demo Client 4;
  `tests/test_cleansing_approval.py` 6): full suite **555 passed, 11 skipped**; CI-safe **506 passed, 3 skipped** on
  3.11. Real-data tests also take a draft layout's samples from its approved predecessor in `config/specs/history/`
  (SHA-256 from a published or passing dry-run manifest entry), so a reset of Processed/ does not drop them.
  After the layout-drift cases and the rule book (amendments 58–59; `tests/test_layout_drift.py` 16,
  `tests/test_rulebook.py` 5): full suite **576 passed, 11 skipped**.
  After Centene 24-hour times (amendment 60: EDL v2, F3 v3, declared reference changes; `tests/test_time_24h.py`
  20; 10 tests updated for 24-hour F3 output): full suite **596 passed, 11 skipped**; CI-safe **556 passed, 3 skipped**
  on 3.11.
  After UC7-1 (QA page and summary, `tests/test_qa.py` 9): full suite **605 passed, 11 skipped**; CI-safe
  **555 passed, 3 skipped, 1 failed** on 3.11 (code-only copy): `test_time_24h.py::test_midnight_and_overnight_shift_end_to_end`
  expects `edl_conformance` pass, but without `config/edl/local/` the Centene allowed-values file is missing, so it
  warns; the test passes on 3.11 in the full repo. Fixed in UC7-2.
  After UC7-2 (Re-run QA, `tests/test_qa_rerun.py` 13; `test_time_24h` end-to-end with and without a synthetic
  allowed-values file): full suite **619 passed, 11 skipped**; CI-safe **570 passed, 3 skipped** on 3.11. The CI-safe
  copy is now exactly what git keeps: `git ls-files -co --exclude-standard` (without `source/`), so a test that needs
  a git-ignored file fails there.
  AppTest leaves `sys.modules["__main__"]` at the page script; on 3.11 later spawn workers re-run it, so tests that
  run a page and are followed by process-pool tests restore `__main__` (see `test_results_page_shows_exceptions`).
- F2 absent: `RAW_DIR` pointing at a tree with only the F1 and F3 files → `pytest -m real_data`: 45 passed, 10 skipped
  (the 10 skips are exactly the F2 tests). With `F2_DATA_DIR` set to the F2 folder, the 11 direct F2 tests run and pass.

## 2. Coverage

Measured with pytest-cov (branch coverage, worker processes included), full suite on this machine
(397 tests, all passed). Targets: ≥ 90 % for `src/converter` and `src/validator`, ≥ 80 % overall: **met**.

| Package | Full suite | CI-safe suite only (no client data) | Target |
|---|---:|---:|---:|
| src/converter | **94.3 %** | 90.9 % | ≥ 90 % |
| src/validator | **94.0 %** | 90.2 % | ≥ 90 % |
| src/batch | 93.2 % | 88.6 % | |
| src/edl | 97.1 % | **97.1 %** (was 72.7 %; synthetic derivation tests added) | ≥ 85 % CI-safe |
| src/profiler | 91.7 % | 86.7 % | |
| src/ai | 85.1 % | 84.7 % | |
| src/publish.py | 90.6 % | 90.6 % | |
| src/cli.py | 60.0 % | 56.8 % | |
| **Overall (src/, as measured)** | **90.5 %** | **87.6 %** | ≥ 80 % |
| Overall including `src/dashboard/` (not imported by any test, see below) | 87.0 % | | |

Cover = (covered statements + covered branches) / (statements + branches). Per module (full suite):

| Module | Stmts | Miss | Branches | Br miss | Cover |
|---|---:|---:|---:|---:|---:|
| src/__init__.py | 0 | 0 | 0 | 0 | 100.0% |
| src/ai/__init__.py | 0 | 0 | 0 | 0 | 100.0% |
| src/ai/compile_spec.py | 474 | 55 | 240 | 49 | 85.4% |
| src/ai/draft.py | 411 | 50 | 194 | 29 | 86.6% |
| src/ai/ollama_client.py | 74 | 33 | 12 | 8 | 52.3% |
| src/ai/preview.py | 111 | 4 | 52 | 4 | 95.1% |
| src/batch/__init__.py | 0 | 0 | 0 | 0 | 100.0% |
| src/batch/approve.py | 79 | 10 | 38 | 10 | 82.9% |
| src/batch/discover.py | 63 | 6 | 20 | 2 | 90.4% |
| src/batch/explain.py | 136 | 6 | 78 | 6 | 94.4% |
| src/batch/manifest.py | 63 | 1 | 26 | 1 | 97.8% |
| src/batch/runner.py | 318 | 17 | 98 | 9 | 93.8% |
| src/batch/size.py | 35 | 0 | 10 | 1 | 97.8% |
| src/batch/worker.py | 107 | 2 | 34 | 4 | 95.7% |
| src/cli.py | 435 | 155 | 102 | 60 | 60.0% |
| src/converter/__init__.py | 0 | 0 | 0 | 0 | 100.0% |
| src/converter/classify.py | 7 | 1 | 0 | 0 | 85.7% |
| src/converter/compare.py | 61 | 0 | 24 | 0 | 100.0% |
| src/converter/context.py | 168 | 3 | 46 | 3 | 97.2% |
| src/converter/convert.py | 92 | 2 | 56 | 2 | 97.3% |
| src/converter/engine.py | 489 | 25 | 226 | 22 | 93.4% |
| src/converter/fingerprint.py | 51 | 2 | 18 | 4 | 91.3% |
| src/converter/reader.py | 170 | 5 | 80 | 9 | 94.4% |
| src/converter/spans.py | 30 | 0 | 14 | 2 | 95.5% |
| src/converter/spec.py | 350 | 24 | 212 | 19 | 92.3% |
| src/converter/writer.py | 53 | 0 | 10 | 0 | 100.0% |
| src/edl/__init__.py | 0 | 0 | 0 | 0 | 100.0% |
| src/edl/derive.py | 295 | 5 | 106 | 10 | 96.3% |
| src/edl/export.py | 109 | 1 | 32 | 2 | 97.9% |
| src/edl/template.py | 192 | 5 | 86 | 1 | 97.8% |
| src/profiler/__init__.py | 0 | 0 | 0 | 0 | 100.0% |
| src/profiler/profile.py | 370 | 24 | 162 | 20 | 91.7% |
| src/publish.py | 50 | 2 | 14 | 4 | 90.6% |
| src/validator/__init__.py | 1 | 0 | 0 | 0 | 100.0% |
| src/validator/checks.py | 761 | 44 | 420 | 44 | 92.5% |
| src/validator/csv_strict.py | 89 | 1 | 38 | 1 | 98.4% |
| src/validator/edl_check.py | 200 | 6 | 106 | 9 | 95.1% |
| src/validator/normalise.py | 73 | 1 | 40 | 1 | 98.2% |
| src/validator/spec_data.py | 133 | 8 | 52 | 6 | 92.4% |
| src/validator/xlsx_read.py | 123 | 2 | 58 | 3 | 97.2% |

Tests added in Step 7 for meaningful gaps: [test_units.py](../tests/test_units.py) (both sides of excel_general,
passthrough, time parsing agree; CSV writer; atomic write; compare; the validator's own CSV tokenizer; reader cell
positions), [test_engine_failures.py](../tests/test_engine_failures.py) (converter fail-safes),
[test_validator_tamper.py](../tests/test_validator_tamper.py) (27 source-map / ledger / workbook tamperings),
[test_edl_file_rules.py](../tests/test_edl_file_rules.py), [test_cli.py](../tests/test_cli.py),
[test_failure_matrix.py](../tests/test_failure_matrix.py), [test_robustness.py](../tests/test_robustness.py),
[test_data_safety.py](../tests/test_data_safety.py), and a timeout test in test_batch.
Added in the Step 7 follow-up: [test_large_lane.py](../tests/test_large_lane.py) (large-file lane, `too_large`,
size probe) and [test_edl_synthetic.py](../tests/test_edl_synthetic.py) (EDL derivation + report on synthetic
certified outputs, broken uniqueness and file-rule problems, every template cross-check, values-file errors,
plain-word patterns, export of a confirmed template), so `src/edl` no longer needs client data for coverage.

### Left uncovered, and why

| Where | What | Why not tested |
|---|---|---|
| converter/spec.py (24 lines) | cross-check messages for malformed specs (e.g. a capture on an unknown column, a check naming a missing span) | Each is a second line of defence behind the JSON schema; the schema rejects these documents first. One example per rule type is tested in test_spec. |
| converter/engine.py (25 lines) | totals row with a non-numeric total, text_totals with an uncaptured field, a `report_field` nearer than another, an output-name variable not captured, `sheet_index ≠ 0` | Need spec shapes no current family has (F1/F3 do not use text_totals; F2 is blocked). The F2 text-totals path is covered on real data (test_engine_real). |
| converter/convert.py 91, 96; validator/normalise.py 59 | excel_general: a value that rounds to "0" or overflows 11 characters | Unreachable after the earlier guards (< 0.0001 and ≥ 1e10 are refused first); kept as fail-safes. |
| validator/checks.py (44 lines) | "row also matches an earlier rule", "nearest earlier value is in row N", report-field nearer, hidden empty columns, reference file missing | Need a forged ledger/source map that is consistent everywhere except this one property; the nearest-value and earlier-rule cases are exercised by the real-data mutations only indirectly. Low value: each still fails the file through another check. |
| batch/runner.py, approve.py (27 lines) | lock owned by a live process on this host whose PID check raises; approve when the golden folder already exists; summary branches | OS-level / repeat-approval edge cases; the main paths (stale, live, other-host lock; approval refusals) are tested. |
| cli.py (155 lines) | `doctor`, `check-references`, `draft`, `--draft-new-layouts` | Need Ollama, git or the client references; exercised by hand (Steps 0, 6). The run/convert/validate/compare/approve/edl-export/profile commands are tested. |
| ai/ollama_client.py (33 lines) | HTTP calls to the local Ollama server | Daily runs make zero model calls; the drafting tests use a fake client. |
| src/dashboard/ (293 statements, 0 %) | Streamlit onboarding UI from before the plan | Not part of the conversion pipeline; no package `__init__`, so coverage does not list it. Counted by hand in the "including dashboard" row. |

## 3. Failure-case matrix

Every reason a file is not published → the test that proves it → what the person reads in `reason.md`
(the `##` heading line and the key lines). Run-level cases are produced by **one synthetic batch run**
([tests/test_failure_matrix.py](../tests/test_failure_matrix.py)); EDL cases value by value in
[tests/test_edl.py](../tests/test_edl.py); validator tampering in
[tests/test_validator_tamper.py](../tests/test_validator_tamper.py) and
[tests/test_validator_mutations.py](../tests/test_validator_mutations.py).
Bad cell values are described by their **shape** only (9 = digit, A = letter), never shown.

| # | Failure reason | Status (failure kind) | Test(s) | Example `reason.md` text |
|---|---|---|---|---|
| 1 | Pre-flight trap: hidden row/column with data, formula without value, error cell, extra sheet with data | failed (conversion_error) | test_failure_matrix `pre-flight trap`; test_engine_failures (other sheet, hidden column, formula, error cell); test_engine_synthetic `hidden_row_with_data`; test_validator_mutations (formula, error cell, second sheet, hidden row) | `## 1. Pre-flight trap in the workbook: hidden rows WITH data (fail for review): [10]` … `Suggested action: Ask for a clean export (unhide or remove the hidden data, save with calculated values).` then `## 2. No CSV written` |
| 2 | Unknown layout | needs_layout | test_failure_matrix `unknown layout`; test_edl `runner_writes_plain_english_reasons`; test_batch `fixtures_unknown_layout` | `## 1. Unknown layout: no layout spec matches this report` · `Expected: one of the known report titles: …` · `Suggested action: A new report type: run cli draft …` |
| 3 | Layout changed (same report title, different header) | needs_layout | test_failure_matrix `layout changed`; test_edl `runner_writes_plain_english_reasons` | `## 1. Layout changed: the 'Agent Schedules' report's header row differs from spec nice_agent_schedules` · `Found: missing column 'Scheduled Activity'; new column 'Activity Code'` |
| 4 | Unclassified row | failed (conversion_error) | test_failure_matrix `unclassified row`; test_engine_synthetic `unclassified_row`; test_spec (every real row matches a rule) | `## 1. Unclassified row: no rule matches (non-empty columns ['Z'])` · `Where: Excel row 11` |
| 3b | New / renamed heading, per case (inserted, after the last, renamed; F1 and F3) | needs_layout | test_layout_drift `cases_1_to_3` | `Layout changed: new column 'Break Time (Hours)' in column F, between 'Paid Time (Hours)' and 'Unpaid Time (Hours)'` · `Layout changed: column H renamed: missing column 'Unpaid Time (Hours)', new column 'Unpaid (Hours)'` |
| 3c | Heading changed only in a later repeated header row (F3) | failed (conversion_error) | test_layout_drift `later_header_row` | `## 1. Layout changed: header row differs from the layout's header: new column 'Notes' in column M, after the last known column 'End'` |
| 3d | Value in a column with no heading / unused cell of the table area | failed (conversion_error / validation_failed) | test_layout_drift `cases_4_and_5` | `## 1. Leftover cell: value with no column heading: L: value outside every column span` · `Where: Excel cell L10` · or `## 1. Leftover cell: neither in the CSV nor dropped by design: cell is neither tested nor captured by its rule` · `Where: Excel cell E8` |
| 3e | Column not in the EDL: declared `dropped:` vs not | published (dropped_by_design + reason) / failed (validation_failed) | test_layout_drift `case_6`, `case_7`; test_validator_mutations `removing_a_dropped_entry` | `## 1. Leftover cell: neither in the CSV nor dropped by design: span Paid Time (Hours)#1 on activity_row is neither output nor declared dropped (2 times)` · `Where: Excel cell D10; Excel cell D11` |
| 5 | Two values in one column span | failed (conversion_error) | test_failure_matrix `two values in one span`; test_engine_synthetic `two_values_in_one_span`; test_engine_failures (text in a number column) | `## 1. Two values in one column span: E: second value in span 'Paid Time (Hours)#1' (first in D)` · `Where: Excel row 10` |
| 6 | Bad value (not in the format the spec expects) | failed (conversion_error) | test_failure_matrix `bad value`; test_engine_synthetic `bad_time_text`; test_engine_failures (capture pattern); test_units (convert/validate rules) | `## 1. Bad value: column 'Actual End' (cell K10): value shaped '99:99 AA' does not match format '%I:%M %p'` · `Where: Excel cell K10, Excel row 10` |
| 7 | Value not in the EDL format | failed (validation_failed) | test_edl `mutation… wrong date format`, `Duration not a number` | `## 1. Value not in the EDL format: Date not in the EDL format` · `Where: CSV line 3, data row 2, column Date (A)` · `Expected: a date in MM/DD/YYYY` · `Found: a value shaped '9999-99-99' (10 characters)` |
| 8 | Value breaks an observed rule / new value not in the known list (warns while the EDL is inferred, fails once confirmed with on_violation: fail) | published with warning / failed | test_edl `observed_rule_warns_while_inferred_and_fails_once_confirmed`, `runner_writes_plain_english_reasons`, `many_observed_violations…`, `missing_local_values_file…` | `## 1. Value breaks an observed rule: …` · `Where: CSV line 2, column Agent ID (B)` · `Expected: 7 digits (pattern ^\d{7}$; confirmed)` |
| 9 | Required value empty | failed | test_edl `mutation… empty required value`; test_failure_matrix (excel_general case, consequence) | `## 1. Required value empty: required value empty` · `Where: CSV line 4, data row 3, column Agent ID (C)` · `Expected: an id value` · `Found: empty` |
| 10 | Uniqueness broken | failed (validation_failed) | test_edl `mutation… duplicate uniqueness key`, `truly_duplicated_f3_row_still_fails` | `## 1. Uniqueness broken: uniqueness key repeated` · `Where: CSV line 5, data row 4, column Agent ID + Activity (C + D)` · `Found: rows 1 and 4 (lines 2 and 5) have the same key` |
| 11 | Totals mismatch (block totals, text totals, row sums) | failed (conversion_error) | test_failure_matrix `totals mismatch`; test_engine_synthetic `f1_totals_mismatch`; test_engine_real (F2 daily totals at E7013/I7013) | `## 1. Totals mismatch: block_totals_match: Total Time (Hours) does not add up` · `Where: Excel cell I12` · `Found: the rows of this block sum to a different value (difference -0.25)` |
| 12 | File rule mismatch (name, BOM, line endings, padding) / columns differ from the EDL | failed (validation_failed) | test_edl `mutation…` (BOM removed, wrong file name, LF line endings, padding rows, rename a column, reorder columns) | `## 1. File rule mismatch: BOM` · `Expected: UTF-8 BOM (EF BB BF) at the start` · `Found: no BOM`; `## 1. Output columns differ from the EDL: column renamed` · `Where: CSV line 1, column Duration (E)` · `Found: Hours` |
| 13 | EDL column cannot be filled / spec does not match its EDL | failed (edl_mismatch, retried every run) | test_edl `runner_explains_edl_column_cannot_be_filled`, `spec_output_must_equal_edl_columns_and_file_rules` | `## 1. EDL column cannot be filled: EDL column 'Site' cannot be filled: the spec has no output column for it` |
| 14 | Leftover source cells (neither in the CSV nor dropped on purpose) | failed (validation_failed) | test_failure_matrix `leftover cell`; test_validator_mutations (stray footer value); test_validator_tamper (value outside spans, next to a header) | `## 1. Leftover cell: neither in the CSV nor dropped by design: value next to the noise row's tested cells (rule section_footer)` · `Suggested action: Nothing is dropped silently. Look at the cell in Excel: …` |
| 15 | Ledger claims wrong (row ledger vs workbook) | failed (validation_failed) | test_validator_tamper `led_*` (9 cases: duplicate, empty row, unknown rule, kind, condition false, cells consumed, subtype, level, block key); test_validator_mutations (relabel, drop) | `## 1. Check ledger_claims failed: non-empty row missing from the ledger` · `Where: data row 10` · `Suggested action: The row ledger is inconsistent with the workbook; reconvert and report to the developer.` |
| 16 | CSV value does not trace to its cell (source map) | failed (validation_failed) | test_validator_tamper `sm_*` (14 cases); test_validator_mutations (value change, row add/delete, swap, map entry) | `## 1. Check csv_to_excel failed: CSV value differs from the converted source value` · `Where: data row 1, column Activity` |
| 17 | excel_general fail-safe (number Excel would show in scientific notation, negative, < 0.0001, ≥ 1e10) | failed (conversion_error) | test_failure_matrix `excel_general fail-safe`; test_excel_general; test_units (both sides agree and refuse the same values) | `## 1. Number cannot be written safely (excel_general fail-safe): cell I10: column 'Duration': excel_general unverified branch: 0 < \|value\| < 0.0001 (Excel may use scientific notation): value not shown` |
| 18 | Unreadable file (corrupt) | failed (unreadable) | test_failure_matrix `unreadable file (corrupt .xlsx)`; test_batch `fixtures_unknown_layout_and_junk_files` | `## 1. Workbook cannot be read: BadZipFile: File is not a zip file` · `Suggested action: Ask for the file to be exported again (without a password); check it opens in Excel.` |
| 19 | Unreadable file (password-protected / encrypted) | failed (unreadable) | test_failure_matrix `password-protected`; test_robustness `encrypted_workbook_is_unreadable_not_a_crash` | `## 1. Workbook cannot be read: password-protected or encrypted workbook (Office encryption container); an unprotected copy is needed` |
| 20 | Unsupported file type (.xls, …) | failed (unsupported_format) | test_failure_matrix `unsupported file`; test_batch junk files | `## 1. File type not supported: .xls (convert to .xlsx)` · `Suggested action: Export the report as .xlsx.` |
| 21 | Folder belongs to no client | failed (no_client_mapping) | test_failure_matrix `no client mapping`; test_batch junk files | `## 1. Folder belongs to no client: folder matches no entry in clients.yaml` |
| 22 | Output name already used by another source | failed (output_name_collision) | test_failure_matrix `output name collision`; test_batch | `## 1. Output name already used by another source: ally/activities/Ally Verint Export for Activities_20260105.csv already published from …` |
| 23 | Crash isolation (an exception in one file) | failed (exception, retried next run); the other files publish | test_failure_matrix `crash isolation` + `good_files_publish_alongside_failures`; test_batch (injected failure) | `## 1. Unexpected program error: RuntimeError: injected test failure` · `Suggested action: Send reason.json (it holds the traceback) to the developer.` |
| 24 | Timeout | failed (timeout, retried) | test_batch (timeout fixture) | `## 1. Conversion took too long: timeout after N s` |
| 25 | Lock held by another run | run refused, exit 2 (no file touched) | test_batch (live lock, other-host lock, stale lock taken over); test_robustness (dead run's lock taken over) | CLI: `REFUSED: another run (r1, pid 12345) holds output/.run.lock` |
| 26 | Run killed half-way | next run recovers | test_robustness `interrupted_run_recovers` (after publish, mid-move, kill -9) | (no reason.md: the next run finishes; nothing partial is ever published) |
| 27 | Blocked spec (open client questions) | blocked (dry run only) | test_batch real lifecycle; test_engine_real F2 | summary: `blocked` with the spec's open items |
| 28 | Draft spec (awaiting approval) | awaiting_approval (dry run only) | test_batch, test_cli `run_prompt_refusal_and_no` | summary + terminal prompt `Approve <spec> and publish its files? [y/N]` |
| 29 | File too large (above `batch.hard_limit_rows`, default 500,000 rows) | failed (too_large; not converted; sized again every run) | test_large_lane `above_the_hard_limit_fails_too_large_with_reason` | `## 1. File too large: the workbook has about 313 rows (0.0 MB); the limit is 200 rows (batch.hard_limit_rows)` · `Expected: at most batch.hard_limit_rows rows (config/settings.yaml)` · `Suggested action: Ask the client to split the export (for example by date range or site). If this machine has the memory, raise batch.hard_limit_rows in config/settings.yaml: a file needs about 7 MB of memory per 1,000 rows.` |
| 30 | Value has no mapping (map step, `on_unmapped: fail`) | failed (dry run of a draft spec: awaiting attention, exit 3) | test_conversions `mapping_change_reprocesses_and_unmapped_code_fails_with_reason` | `cell E6: column 'CUSTOMER_ID': no mapping for value shaped 'A-999' in table demo_customer_ids v1` · `Suggested action: add the code to the table and raise its version, or correct the source` |
| 31 | Converted value wrong (case, date format, rounding, mapped ID) or mapping table changed after conversion | certificate FAILED at the exact CSV row/column/Excel cell (`csv_to_excel`) or `conversions` (table SHA-256 / counts) | test_conversions `demo_mutation_fails_at_the_cell` (4 cases), `changed_mapping_table_fails`, `tampered_conversion_counts_fail` | `csv_to_excel` failure: csv_row 1, column CUSTOMER_NAME, cell B6, `CSV value differs from the converted source value` |

## 4. Robustness (synthetic)

[tests/test_robustness.py](../tests/test_robustness.py):

- **Unicode** names and activities (accents, apostrophes, Chinese, Cyrillic, Greek, Arabic, emoji, a *decomposed*
  accent) round-trip **byte-exactly** (no NFC/NFD normalisation) and the certificate PASSES.
- **Password-protected / encrypted .xlsx** (encrypted with msoffcrypto-tool) → `failed (unreadable)` with
  "password-protected or encrypted workbook"; no crash, no CSV.
- **Very wide sheet** (values out to column 200, GR) → clean `error` in under 10 s, no CSV.
- **Very long text cells** (32,767 characters, Excel's limit, with quotes and commas; a 5,000-character name) →
  exact round trip, PASSED.
- **Interrupted runs**: the runner is killed (a) right after publishing a file but before its manifest record,
  (b) half-way through moving one file's artifacts, (c) with `kill -9` of the runner and its workers while
  converting. Each time: every visible published CSV is byte-identical to a clean run (never partial); the next
  run takes over the dead run's lock, finishes, and the manifest, certificates and published CSVs agree; a third
  run has nothing to do.

Two crash-safety gaps found and fixed by these tests:

1. The manifest was written once at the end of a run: a run killed after publishing left CSVs without manifest
   records, which the next run then refused as `output_name_collision`. Now each record is appended and fsync'ed
   right after its file is published; a crash-truncated last line is dropped on load; a published CSV without a
   record whose certificate names the same source file and SHA-256 is recognised as an orphan of an interrupted
   run and superseded (recorded as `recovered`).
2. A killed run's `.staging/` folder was never removed. The runner now clears `.staging/` (under the lock) at the
   start and end of every run.

## 5. Python versions

| Python | CI-safe suite (`-m "not real_data"`, repo copy without client data) | Full suite |
|---|---|---|
| 3.14.2 (`.venv`) | 451 passed, 2 skipped | 499 passed, 11 skipped (F2 workbooks absent from Raw/) |
| 3.11.15 (fresh venv, same pinned requirements + dev tools) | 451 passed, 2 skipped | not run (client data stays with the 3.14 venv) |

One incompatibility found and fixed: an f-string in `tests/test_edl.py` used a backslash inside a replacement
field (allowed only from Python 3.12, PEP 701). Every tracked or new `.py` file now compiles on 3.11. The README
minimum is updated from "3.10" (never tested) to **3.11**.

## 6. Data safety

- [tests/test_data_safety.py](../tests/test_data_safety.py) (real_data): the names, IDs and organisations read from
  `Raw/` must not appear in any text file under `docs/`, `tests/`, `scripts/`, `config/` (except the git-ignored
  `config/edl/local/`), `src/` or the README, nor in the exported EDL workbooks. Only counts and file names are
  reported. Not checkable, so skipped (documented in the test): name parts that are ordinary dictionary words,
  numbers under 5 digits and round numbers ending in 00.
- Same file (always): no spreadsheet/CSV would be committed (nothing untracked-and-unignored or staged outside
  `tests/fixtures/`). Files tracked by earlier commits are reported, not failed (history clean-up is handled
  separately).
- [tests/test_edl.py](../tests/test_edl.py) `no_client_activity_names_in_tracked_files` (grep test) and
  [tests/test_profiler_real_data.py](../tests/test_profiler_real_data.py) (redacted profile, findings doc) still pass.
- Fixtures are generated in code from made-up values (`tests/test_engine_synthetic.py`, `tests/test_batch.py`,
  `scripts/perf_bench.py`); there is no client file under `tests/`.
- `reason.md` describes bad values by shape; [tests/test_failure_matrix.py](../tests/test_failure_matrix.py)
  `reasons_describe_values_by_shape_only` checks the synthetic bad values never appear in any reason file.
