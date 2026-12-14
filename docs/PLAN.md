# Report-to-EDL Converter: Implementation Plan

Status: **approved with amendments. Step 0 approved; Step 1 done; awaiting approval before Step 2.**
Inspection date: 2026-12-02. All inspection was read-only. Nothing in `Raw/`, `Processed/`, `reference/` or `source/` was changed.

**Amendment log (2026-12-02)**

1. Client reference CSVs are inspected byte-level (section 2.7). Where a reference exists, it is the golden target, and the first golden test compares against it.
2. Output formats come from the approved reference or a client decision. There are no ISO defaults.
3. F3 continuation applies only when the key equals the *immediately preceding* block's key. Orphan headers are excluded by a named rule and counted.
4. F3 overnight times: no inferred end date. End < Start is treated as overnight and is valid.
5. Hidden rows or columns: if they are empty, ignore them and list them. If they hold data, **fail the file**.
6. Source totals mismatch: fail the whole file, unless a recorded waiver is written into the certificate. A file is never published partially.
7. The "more than one value in a span = error" rule applies to data rows only.
8. `reference/` (and the `source/` copy folder found later) are git-ignored.
9. Section 6 now marks which questions have defaults and which are still open.

**Amendment log (2026-12-02, second round; Step 0 approved)**

10. Git history, the remote and the repo visibility are handled by the owner. Tools must never run `git rm`, `filter-repo` or `push`. `cli doctor` reports tracked client-data files as a **WARN** (listed by path), not a FAIL.
11. Q17 is decided: `source/` stays local-only (ignored). Anything committed for demos or tests is synthetic (`tests/fixtures/`).
12. **F1 Duration** uses a named conversion `excel_general`, which reproduces Excel's General display format:
    - at most 11 characters
    - integers written without decimals
    - scientific notation for very small or very large values

    The validator has its own, separate implementation and checks two things: the CSV value equals the stored value formatted by that rule, and |csv − stored| ≤ half a unit of the last written digit. Unit tests cover every Duration in the F1 references plus edge cases. See Steps 3, 4 and 7.
13. **F1 `Records Merge Activity` rows** are a named exclusion rule, counted in the certificate. The block-totals check sums **all** data rows of a block, including excluded ones, before the exclusion. Verified on both files (2.3). The client is to confirm the filter is intentional (Q20).
14. **Q18 padding:** the default is no padding. There is a spec option `csv.pad_to_lines` (default `null`). `cli compare` reports "reference has N trailing empty rows" separately and otherwise compares byte for byte.
15. **The F2 reference is NOT golden.** The activity shift is not reproduced. There are new client questions Q19a–c. A risk is added for an n→1 merge.
16. `docs/findings_reference_comparison.md` added: a redacted comparison summary for the client.
17. Section 6 updated for Q10, Q17, Q18, Q19 and Q20.
18. **Correction to 2.7 (R-F2):** the earlier "1,330 rows trace to no raw file" was a defect in the throwaway inspection script. It did not treat an end time of exactly midnight, which calamine returns as a `date`, as a datetime. Re-checked: **every** reference row traces to the raw files.
19. **Step 1 done.**
    - The profiler reproduces section 2: 3 families of 2/4/3 files, with the trap counts asserted in `tests/test_profiler_real_data.py`.
    - Two counts in 2.3 were refined to the profiler's exact definitions: values with more precision than displayed, and hidden seconds.
    - The profiler names families `FAM1`–`FAM3` in alphabetical order of title. Mapping to this plan: FAM1 = F3 *Agent Schedules*, FAM2 = F1 *Activity Roll Up*, FAM3 = F2 *Schedule by Agent ID*. Spec names replace these labels from Step 2.

**Amendment log (2026-12-02, third round; Step 1 approved)**

20. **F2 reference verified** (task A):
    - The activity comes from the previous Excel row in 100% of rows. Our same-row pairing is semantically consistent (Lunch → unpaid 100% vs 0.3%; Break → 15 min 99.5% vs 2.5%).
    - 100% of the missing ~17% rows are explained by two shift side effects: the first activity of each day, and a 15-code filter applied to the shifted column.
    - 2.7, Q19 and the findings doc are updated.
21. **`excel_general` fail-safe:** values in unverified branches fail the file for review with the cell address. This applies to negatives, 0 < |v| < 0.0001, |v| ≥ 1e10 and anything that would render in scientific notation. Both the converter and the validator enforce it (Steps 3, 4 and 7).
22. **Step 2:**
    - Spec status values are `draft | blocked | approved`. The engine refuses to publish with `draft` or `blocked`, but a dry-run may use either.
    - F2 is `blocked` on Q10/Q19.
    - The default conversion is `passthrough`. Every rule has a unique name.
23. **Validator placeholder test:** a start or end time at midnight returned as a `date` by calamine. This applies to **Start** as well. My task-A scripts first missed the Start case and under-counted the F2 source rows. The conclusions are unchanged, and the corrected counts (missing ~17%; rule (a) 7,821 / 7,837) are in 2.7 and the findings doc.

**Amendment log (2026-12-02, fourth round; Step 2 approved)**

24. **time_order:** `fail_on_equal` is replaced by `on_equal: warn|fail` (default `warn`). End == Start becomes a warning in the convert report and certificate, with the cells and values. Unparseable times still fail. The F2 and F3 specs use `warn`.
25. **F3 headers, exact definition** (in the spec notes and in `src/converter/context.py`):
    - **orphan** = a header with no data or excluded rows that is followed by a header with the same key;
    - **continuation** = a header whose key equals the immediately preceding block's key, and that has rows;
    - **new block** = anything else. The same key in a non-adjacent block is a new block, and `distinct_keys` fails.

    **Added in Step 3, awaiting your approval:** a second orphan subtype, `repeat_of_previous`. This is a header with no rows whose key equals the immediately preceding block's key, followed by a *different* key. It is a header repeated at a page break with nothing under it. The real files contain 18–22 per file. The reference has no rows for them. Without this subtype, all 3 F3 files would fail as "empty block". Both subtypes come under the rule `orphan_agent_header` and are counted separately. An empty header for a **new** key is still an error.
26. **F3 section level key** = section ordinal (`#ordinal`, 1..n). The title stays a field (`section_title`).
27. **Q3 (F2):** dropping the source's seconds, as the reference does, needs a named **lossy** conversion (for example `truncate_seconds`). It must be declared per column and counted in the certificate. It is not added until the client confirms the format.
28. **Step 3 done.**
    - Engine modules: `classify`, `spans`, `context`, `convert`, `writer`, `engine`, plus `compare`. CLI commands: `convert`, `compare`, `check-references`.
    - Draft and blocked specs can only run as a dry run, into `output/dryrun/<run>/<client>/<feed>/`.
    - Any error means no CSV is written: the report goes to `…/failed/…`, and a layout that matches no spec goes to `…/needs_layout/…`.
    - Results:
      - F3 is byte-identical to all 3 references.
      - F1 is identical after the reference padding.
      - F2 parses fully; it fails only at E7013 and I7013.
      - Source maps are complete. Runs are deterministic.
      - Timings: F1 0.35 s, F3 0.85 s, largest F2 3.3 s.
29. **Trap found in Step 3:** an outer header (for example `Organization:`) is still *pending* (it has no rows yet) when the first inner header computes its key. Key lookup must include pending outer headers. This is fixed and covered by the F2 tests.

**Amendment log (2026-12-02, fifth round; Step 3 approved)**

30. **`repeat_of_previous` orphan accepted and tightened.** It counts only when all three hold:
    - the key equals the immediately preceding block's key;
    - that block had at least 1 row;
    - the next event is another header at the same level, with no rows in between.

    Any other empty header is an error, including one followed by a section header or the end of the file.
    - The real data is unchanged: 20/22/18 per F3 file.
    - Boundary tests cover the section-header, end-of-file and "preceding real block is another agent" cases.
    - **Page-break diagnostic:** none of the 9 files has `<rowBreaks>`, so the diagnostic reports "not verifiable". It is a diagnostic only, not a gate.
31. **Row ledger** (`<stem>.rowledger.csv`) for every conversion, including failed ones and blocked-spec dry runs. Columns: `excel_row, rule_name, rule_kind, level, block_key, subtype, cells_consumed`. Every non-empty sheet row appears exactly once.
32. **Step 4 done: independent validator** (`src/validator/`, version 0.4.0).
    - **Independence:** neither package imports the other; this is tested in both directions. Only `src/publish.py` and `src/cli.py` use both.
    - **Readers:** calamine for values; its own zipfile + XML scan for structure; its own strict CSV tokenizer, cross-checked against `csv.reader`.
    - **Spec as data:** it interprets the spec itself, with its own conditions, spans and captures.
    - **Own normalisers:** `excel_general` with the fail-safe, passthrough, and midnight-as-date for Start and End.
    - **Own re-derivation of block structure:** orphan, continuation and new block are worked out independently from the ledger order and its own captures, then compared with the ledger.
    - **Checks** (each named in the certificate): `artifacts` (SHA-256 and spec identity), `csv_format`, `ledger_claims`, `csv_to_excel`, `excel_to_csv`, `control_totals`, `excel_traps`, `reference_match`.
    - **Tightening found by a mutation test:** on DATA rows, a cell inside an output column's span must be in the source map. Being tested by the rule's condition does not excuse it.
    - **Sum tolerance:** n × half-unit, counting only values that were actually rounded. Integers written by `excel_general` are exact.
    - **Certificate:** `<stem>.certificate.json`, with values redacted by default. It is tested against the names/IDs token list.
    - **Commands:** `cli validate <xlsx> <csv>` (or `--report` for runs without a CSV), and `cli convert --validate`.
    - **Publish:** convert into `output/.staging/<run>/`, validate, and move to `output/<client>/<feed>/` only if PASSED; otherwise to `output/failed/…`.
    - **Results:**
      - 5 F1/F3 files PASSED.
      - F2: 3 PASSED; Schedules 112526-120126 FAILED only on `control_totals/daily_totals_match` at E7013/I7013.
      - 16 mutations on synthetic data plus 10 on a real copy all FAIL, naming the cell or row.
      - Validation takes 0.2–1.7 s, always faster than conversion.
    - **Not built (lowest priority):** the highlighted `.xlsx` copy.

**Amendment log (2026-12-02, sixth round; Step 4 approved)**

33. **Explicit "dropped by design".** Each spec has a `dropped:` list. Each entry has a name and a reason, and covers one of: spans on given rules, captured fields, or whole rows (exclude or orphan rules).
    - The loader rejects an entry that tries to drop an output column, or that points at an unknown span, rule or field.
    - **F1** drops `paid_time`, `unpaid_time`, `supervisor_name`, `report_metadata` and `records_merge_activity_rows`.
    - **F3** drops `day_off_rows`, `orphan_headers` and `section_metadata`.
    - **F2** has `dropped: []`. While its output is blocked, the validator uses the implicit entry `output_blocked`, with the open items as its reason.
    - **The validator** puts every non-empty cell in exactly one category: `mapped`, `structure` or `dropped_by_design`. Anything else is a leftover, and the file FAILS. Structure covers only the cells a structure rule actually tests or captures, so a stray value beside a footer is a leftover. An agent block with only day-off rows is attributed to `day_off_rows`.
    - **The certificate** lists the counts per category and each dropped entry with its cell count and reason.
    - **Mutation test:** removing `paid_time` from a spec copy gives leftovers in column D only.
34. **Step 5 done: batch runner** (`src/batch/`): `cli run <root> [--dry-run] [--workers N] [--client X] [--force]`.
    - `config/clients.yaml` maps folders to clients. The output root is configurable.
    - **Discovery:** `.xlsx` and `.xlsm` files are candidates. Lock files (`~$`), hidden files and zero-byte files are ignored. Files modified within `settle_seconds` are deferred. `.xls` files fail with `unsupported_format`; corrupt files fail with `unreadable`; folders with no client mapping fail with `no_client_mapping`. None of these crash the run.
    - **Manifest:** `output/manifest.jsonl`. The decision key is SHA-256 + spec@version + spec status, so approving a spec makes its files run again. The manifest handles:
      - **skipped:** the file is unchanged;
      - **skipped_duplicate:** the same content under another name, pointing to the original;
      - **corrected resend:** published, with the previous files moved to `<client>/<feed>/superseded/<run>/`;
      - **output_name_collision:** a different source producing the same output file name fails, and the existing file is never overwritten;
      - **retries:** exceptions and timeouts are retried on the next run.
    - **Gate by spec status:**
      - approved: convert in staging, validate, then publish by rename only if PASSED (the CSV is moved last);
      - draft: dry run, status `awaiting_approval`;
      - blocked: dry run, status `blocked`, with the open items listed;
      - no matching spec: `needs_layout/<client>/<stem>.json`, holding a pointer, the fingerprint and a redacted preview.
    - **Parallel processing:** default workers = min(cpu-1, 4). There is a per-file timeout (SIGALRM in the worker). An exception fails only that file, with its traceback in `reason.json`.
    - **Run lock:** `output/.run.lock`. A live lock refuses the run; a stale one is taken over.
    - **Summary:** `output/runs/<run>/summary.md` and `summary.json`. Exit codes: 0 = all passed or skipped; 1 = any failure, including a FAILED dry-run certificate; 2 = config error or lock held.
    - **`cli approve <spec> --by "<name>"`:** allowed only if the latest dry-run certificate for every golden reference is PASSED with reference_match IDENTICAL, for this spec version while it was a draft. It edits only the `status:` and `approval:` lines and freezes the golden sample in `output/golden/<spec>/v<version>/`. The owner runs it.
    - **Results:**
      - The real run gives 5 `awaiting_approval` and 4 `blocked` in 7.8 s on 4 workers, with exit code 1 because of the F2 daily-totals dry run.
      - With simulated approvals on spec copies: 5 published and the 4 F2 files skipped. A re-run skips all 9 in 0.05 s. Bumping the F3 version reprocesses only the 3 F3 files, and their previous outputs are superseded.
      - Parallel and serial runs produce byte-identical outputs.

**Amendment log (2026-12-02, seventh round; Step 5 approved)**

35. **Exit codes:**
    - 0 = every approved-spec file PASSED or was skipped;
    - 1 = a hard failure: an approved-spec file failed, or a file could not be processed at all (unreadable, unsupported, no client mapping, exception, timeout, output-name collision);
    - 3 = attention needed only (blocked, awaiting approval, needs layout, a failed dry run of a draft or blocked spec);
    - 2 = configuration error or lock held.

    `summary.md` has **Failed** and **Attention** sections. The real run before approval now exits with **3**.
36. **Stale lock:** the lock records host, PID and start time. It is taken over only if:
    - it is from the same host and the PID is not running, or
    - it is from another host and older than `batch.lock_max_age_s` (default 6 h).

    Otherwise the run is refused. Both cases are tested.
37. **Step 6: AI layout drafting** (`src/ai/`). The model (local `qwen3:14b`) fills a SIMPLE draft form (`src/ai/draft_form.schema.json`); it never writes a regex. The form records:
    - the title and the header;
    - report lines and levels, made of cells with a label prefix plus fields typed from the fixed vocabulary `id_token | rest_of_text | date | time | number | text_until_label`;
    - noise prefixes, totals, exclusions with reasons, the data-row conditions;
    - output columns, dropped items with reasons, and checks chosen from a fixed list.

    How a draft is produced and checked:
    - **Compiler** (`compile_spec.py`, deterministic): generates every regex. The CSV block, the file-name pattern, the output-name template and the reference entry come from the files, not the model. The status is always `draft`, with `drafted_by` = model, model digest, prompt SHA-256, time, mode and attempts. Hand-filled forms for F1 and F3 compile to specs that reproduce the approved outputs byte for byte (synthetic tests) and the real references (real-data tests).
    - **Preview** (`preview.py`): the first 40 rows, plus one example of every other row shape in the WHOLE file (up to 40), plus counts of each row shape. Rows carry their Excel row numbers; values are truncated. With `--mask`, text containing a comma or digits after a label is masked, and only comma-free repeated text or short standalone lines (footers) stay readable. Masking was tightened after a test showed that names repeated 3 times passed a frequency-only rule. The cell text goes into the prompt as fenced data, and the prompt says so.
    - **Code-detected facts in the prompt** (title cell, header row and labels, label prefixes found) for the model to verify.
    - **Loop:**
      1. the model replies;
      2. the form is checked against the schema;
      3. a few **recorded normalisations** fix unambiguous slips (`Start#2` in header labels, a line described twice, `label_before` repeating the label);
      4. a **lint** catches form-level mistakes and explains each one in form terms, with the fix;
      5. the form is compiled and the spec checked;
      6. the engine dry-runs the sample;
      7. the validator checks it, and in reference mode the output is compared with the reference.

      If any stage fails, a concise error list goes back to the model, with examples (row numbers and shapes, leftover cells, check failures, reference diff lines). There are at most 3 retries, and every attempt is logged.
    - **Modes:** `--reference` (goal: reference_match IDENTICAL) or proposal mode (every field and span is output, with a new declared `strftime` conversion for real date/times; flagged "columns need a business decision").
    - **Review package** `output/drafts/<family>/<ts>/` holds `review.md` (redacted), `spec.yaml`, `attempts.jsonl` and `sample_output/`. `review.md` contains the preview, the compiled spec, a diff against the most similar spec, the first 20 CSV rows (redacted), the certificate, a checklist that must be ticked (every exclusion, dropped item, level and check), and the attempt log with the normalisations listed.
    - **Commands:** `cli draft <file> [--reference <csv>] [--mask]`, and `cli run --draft-new-layouts`, which drafts ONE spec per needs_layout family.
    - **Guards:**
      - a drafted spec is only ever written to `output/drafts/`, never to `config/specs`, and is never auto-approved;
      - daily runs make zero model calls (tested with a model mock that fails if called);
      - `src/batch`, `src/converter` and `src/validator` never import `src/ai` (AST test);
      - the Ollama host must be loopback.
    - **Evaluation:** see `docs/ai_drafting_eval.md`.
38. **Step 6b: EDL templates** (`config/edl/<name>.yaml`, schema `config/edl.schema.json`, `src/edl/`). The client's target CSV contract, separate from the layout spec:
    - **Sections:** identity (version; status `inferred | confirmed`; source of truth; confirmed_by/on), output granularity, file rules (name pattern + date, UTF-8, BOM, comma, line endings, final newline, minimal quoting, header, no blank rows, no padding), ordered columns (type `text | date | time | number | id`, format/pattern, required, optional allowed values with `on_new_value: warn | fail`, synthetic example, description, source in the report), row rules (what a row is; excluded row types with reason and CSV detection), checks (business checks = spec check kinds the spec must run; uniqueness key).
    - **Derived from the data** (`scripts/derive_edl.py`, `src/edl/derive.py`) on our certified CSVs + the analysts' references: `ally_activities` (F1) and `centene_agent_schedules` (F3), v1, status inferred. Report: `docs/edl/derivation_report.md` (counts and patterns only). Uniqueness keys hold on all files (F1 Agent ID + Activity; F3 Agent ID + Actual Start). Risk: a zero-length F3 activity followed by one at the same minute would repeat the F3 key; none in the data.
    - **Link:** a spec names its EDL (`edl:`). On load its output columns (names, order), csv block and required check kinds must match the EDL, else the spec is invalid (batch runs fail that family's files with `edl_mismatch` and an explanation).
    - **Approval covers spec + EDL version:** `approval.edl_version`. A different EDL version (or an approval that predates the link) makes the spec's EFFECTIVE status `draft`: it needs re-approval, the manifest sees the change and the runner reprocesses that family. `approve` requires an EDL link; golden samples go to `golden/<spec>/v<version>-edl<edl version>/`. The F1/F3 approvals of 2026-12-03 predate the link, so both need re-approval once.
    - **Validator `edl_conformance`** (validator code, `src/validator/edl_check.py`): file rules, header (renamed / missing / extra / reordered told apart), every value against type/format/pattern, required, allowed values (new value = warning), excluded rows absent, uniqueness key. Each failure carries kind, location (CSV line, data row, column + letter), expected, found (shape only unless show_values) and an action.
    - **Plain-English reasons** (`src/batch/explain.py`, no AI): `reason.md` + `reason.json` for every failed file (`needs_layout/<client>/<stem>.reason.md` for unknown or changed layouts).
    - **Export:** `cli edl-export <name>` → `docs/edl/<name>.md` + `.xlsx` (one sheet; synthetic examples; allowed-value lists summarised by count) to send to the client for confirmation.
    - **Adjustments (approval of 6b):**
      - Every rule is **structural** (columns, order, file rules, required, the type parses, excluded rows, business checks, uniqueness: always fail) or **observed** (sample-derived exact pattern, number range, allowed values; under `observed:` with `on_violation`). While the EDL is `inferred`, an observed violation is ONE warning per column and rule (count + first location + example). Once `confirmed`, every observed rule must say `on_violation: warn | fail` (from the client's confirmation). The export marks observed rules "observed, please confirm".
      - F3 uniqueness key: Agent ID + Activity + Actual Start + Actual End (a zero-length activity followed by one at the same minute is valid; a truly repeated row fails).
      - Allowed-value lists (client vocabulary) live in `config/edl/local/<template>.values.yaml` (git-ignored); the template keeps only the file name and the count. A missing file skips that check with a warning. A test greps every file git would track for the distinctive names.
39. **Step 7: tests and performance** (details: `docs/testing.md`, `docs/performance.md`).
    - **Markers** `unit | synthetic | real_data | slow`, assigned in `tests/conftest.py` (none left unmarked); `real_data` auto-skips without `Raw/`. CI-safe suite: `pytest -m "not real_data"`, proven in a copy of the repo without any client folder. Client-data paths only in `tests/data.py` (`RAW_DIR`, `F2_DATA_DIR`); every F2 test skips cleanly when the F2 files are absent.
    - **Coverage** (pytest-cov, branch): converter and validator ≥ 90 %, overall ≥ 80 % (`scripts/coverage_table.py`); new synthetic tests for engine fail-safes, validator tampering (source map, ledger, workbook), shared helpers, CLI.
    - **Failure matrix:** every reason → test → reason.md example. Converter errors now appear in reason.md in plain words (case, Excel cell/row, action); cell values are described by shape only.
    - **Robustness:** Unicode byte-exact, encrypted workbooks → `unreadable` (detected by the OLE container header), 200-column sheet, 32,767-character cells, runs killed half-way. Fixes: the manifest is appended and fsync'ed per record (crash-truncated last line dropped); an orphan published CSV of the same source (certificate SHA-256) is superseded, not a collision; stale `.staging/` removed at run start and end. Timeout test hook `ALORICA_TEST_SLOW_ON`.
    - **Performance:** `scripts/perf_bench.py` (synthetic: 20 clients × 10 files, 3k–50k rows, one 200k-row file; 1/2/4/8 workers; peak RSS per worker recorded by the worker). Result: 201 files / 2.2M data rows in 376 s (1 worker) → 74 s (8 workers); validate ≈ convert time. **Memory is not bounded**: ~7 MB per 1,000 Excel rows (200k rows ≈ 1.5 GB), mainly the validator's whole-sheet design; reduced 20 % (row-by-row read, compact source-map entries). Options for bounded memory in `docs/performance.md`; decision in amendment 40.
    - **Python:** CI-safe suite on 3.11 and 3.14; README minimum updated.
40. **Step 7 follow-up: large-file lane (memory decision).** Cheap fix now, on-disk validator later (Part 2).
    - Settings `batch.large_file_rows` (100,000), `batch.large_file_bytes` (20 MB), `batch.hard_limit_rows` (500,000). Each file is sized before conversion from the sheet's `<dimension>` element, or by streaming the sheet XML for the last row number (`src/batch/size.py`).
    - Large files run after the normal ones, one at a time, each in a fresh process, never alongside each other or the pool. Above the hard limit: `failed`, reason `too_large`, plain-English reason.md (rows, size, limit, what to do); sized again every run, so raising the limit needs no `--force`.
    - Run summary: large-lane files with rows, status, peak memory, seconds; the limits used.
    - Known limitation / Part 2 hardening: on-disk validator (cell index in SQLite/DuckDB) for production; converter streaming; memory-aware worker count (`docs/performance.md`).
    - Synthetic EDL tests (`tests/test_edl_synthetic.py`): derivation, report, template cross-checks and export on synthetic outputs; `src/edl` coverage on the CI-safe suite 72.7 % → 97.1 %.
41. **Use case 5, Phase A: reusable conversion chains.** Details in `docs/conversions.md`.
    - `convert` may be an ordered chain (inline list, or `{use: <name>}` from `<config>/conversions/<name>.yaml`). Steps: `trim`, `collapse_spaces`, `upper`, `lower`, `title` (name risk documented), `date` (strict input formats, ambiguity refused, optional Excel date cell, declared output), `number` (currency, thousands groups, parentheses = negative, declared decimals and rounding, plain decimal, never `-0`), `map` (`<config>/mappings/<table>.csv`, key normalisation, `on_unmapped: fail|warn|keep`, version). Existing single conversions unchanged; Ally/Centene layouts use none of this.
    - Converter (`src/converter/chain.py`) reports per column/step changed/unchanged/unmapped counts, 3 before→after examples (shapes when redacted) and each mapping table's version, SHA-256 and rows.
    - Validator: own implementation (`src/validator/conversions.py`, no converter import). `csv_to_excel` compares every converted cell with its own conversion of the source; new 10th check `conversions` recounts steps, compares table/chain hashes and versions (not applicable without chains); `edl_conformance` gains `decimals` and `case`. A spec whose chain disagrees with its EDL (date format, decimals, case) is refused on load.
    - Batch: chain/table fingerprint stored in the manifest (`conversions_sha`): a changed chain or table reprocesses affected files. New plain-English reasons (no mapping, unreadable date/amount, unexpected kind), values by shape.
    - Synthetic demo `demo/make_demo.py`: two clients, two layouts (report with title, blocks and totals; plain table), one EDL, four shared named chains; both PASS and match the expected CSVs. `--unmapped` / `--add-mapping` show the unmapped-ID failure and the reprocess after the table changes. Generated inputs, expected CSVs and the mapping CSV are git-ignored (regenerated); real mapping tables go in git-ignored `config/mappings/`.
    - Tests `tests/test_conversions.py` (66): both implementations on the same edge cases, mapping problems, mutation tests failing at the exact cell, changed table, tampered counts, batch reprocess. F1/F3 re-converted from `Raw/` to a scratch folder: all 5 still PASSED and IDENTICAL to the references.
    - Review fixes:
      - Examples are per column: the Excel cell → the CSV value. They are shapes that keep letter case, and the misleading per-step examples are gone.
      - The rounding mode is declared in the EDL column (`half_up` | `half_even` | `half_ceiling`, no default). A layout whose number conversion has no declared mode is refused.
      - Rounding is done on the decimal as written, never on the binary float. The mode is stated per number step in the report and the certificate.
      - The validator rounds with its own arithmetic. Tests cover 10.005, 2.675, 1.005 and -12.345 in every mode (80 tests).
42. **Use case 5, Phase B: ready files, run status, hand-off.** Details in `docs/transform_status.md`.
    - Input-source layer (`src/batch/sources.py`, read-only):
      - `landing_raw` (default): `landing/<client>/raw`.
      - `raw_folder`: `Raw/`; `cli run Raw` is unchanged.
      - `ingestion_processed`: a placeholder for a future ingestion marker (folder or SQLite), refused unless enabled; tested with fake markers.
      - The source is set globally or per client in `clients.yaml`. Ingestion code is unchanged.
    - Ready (`src/batch/ready.py`) means present, stable (settle time) and no outcome for the same SHA-256 + layout version/status + EDL version + conversion chains. Outcomes come from `transform.db`, with the manifest as fallback. The manifest stays the source of truth for skipping.
    - `output_root/transform.db` (`src/batch/status_db.py`, WAL) has two tables, `runs` and `file_status`:
      - Stages queued → recognising → converting → validating → published | failed | held.
      - The parent writes queued and final stages; workers write the middle ones over their own connections, one autocommit statement each.
      - Writes are best-effort, and the parent writes a heartbeat about every 2 s.
    - `cli status [--client] [--watch]` shows ready/done/failed/held/copying files per client and the live stages of the latest run. `cli run` without a folder uses the configured source; `--source` overrides it.
    - `<out>/<client>/<report>/_ready.json` is written after each run that publishes to that folder (atomic): CSVs, hashes, certificate, layout/EDL versions, times.
    - `make_demo.py` writes `demo/landing/<client>/{raw,processed,failed}` (git-ignored), so the demo uses the default source.
    - Tests `tests/test_transform_status.py` (16): every source, the ready/done/failed/held transitions, an EDL version change making a done file ready, live stages of a 2-worker run (never backwards, both workers at once), the run lock, `_ready.json` and the CLI.
43. **Client isolation, before Phase C.**
    - **Layouts and EDLs belong to clients.** Layouts list their `clients:`; EDLs list `identity.clients` (default `[client]`). A layout may only write an EDL of its own clients.
    - **Recognition matches client + fingerprint.** A registered client whose file looks like another client's report gets `needs_layout`, with the reason "no approved layout for client X; the report matches layout L of client(s) Y". It is never converted with the other client's layout or EDL.
    - **Duplicates are per client.** The same content sent by two clients is two files.
    - **Reusing reading rules:** `inherits: {layout, version}` takes the parent's reading rules under the new layout's own identity, clients, EDL, references and approval. The parent version is pinned, so a changed parent forces a new child version. The converter and the validator each resolve it with their own code.
    - **Real clients and landing:** Ally and Centene read `raw_folder` for now. A landing folder is derived with the dashboard's slug rule, re-implemented and tested against `database.slugify`.
    - **Rounding:** the validator's rounding is tested on float cells read from a workbook.
    - Tests are in `tests/test_client_isolation.py`.
44. **Use case 5, Phase C: dashboard Transformation section.** Details in `docs/dashboard_transformation.md`.
    - Seven pages in `src/dashboard/pages/`; the ingestion page is unchanged.
    - Data comes from read-only files and SQLite plus `cli status --json`. Actions are only `cli run` subprocesses (`--only` for one file, `--force` for a forced retry).
    - Localhost only, with no usage statistics.
    - A dry run no longer replaces a file's real outcome in "ready".
    - Tests: 7 AppTests on the demo (`tests/test_dashboard_transform.py`) and an import-boundary test.
45. **Dashboard fully operable (before Phase D).** Details in `docs/dashboard_transformation.md`.
    - Workspaces (`config/workspaces.yaml`): Real (output `Processed/`, source `raw_folder`) and Demo; sidebar switch, shown on every page; `TRANSFORM_*` variables still override (tests).
    - Approve page: review pack from the latest dry run (sample CSV, checks, conversions, dropped/excluded with reasons, EDL, reference comparison). Enabled only when `cli approve` would accept, plus typed name and tick. Calls `cli approve --via dashboard` (new `via` in the approval line, schema and `approval.json`). One layout at a time; blocked layouts never listed.
    - Mappings page: unmapped values from failed files; `cli mapping-add` (new, `src/batch/mappings.py`) validates (empty, duplicates, key normalisation), keeps the old table in `mappings/history/`, bumps the version in every map step; "Retry affected files".
    - Demo controls (Demo workspace only): `make_demo.py --reset`, `--unmapped` (now add-only on an existing demo: approvals kept), `--new-file`.
    - Audit: new `audit` table in `transform.db`, written by `cli audit-record`; every UI action (run, retry, approve, mapping, demo).
    - Launchers `scripts/start_dashboard.command` / `.bat`: 127.0.0.1, reuse a running dashboard, open the Transformation Ready page.
    - Tests: `tests/test_dashboard_operable.py` (9). Browser walkthrough screenshots: `docs/screenshots/transformation/walkthrough/`.
46. **Reset outputs.** `cli reset` (`src/batch/reset.py`) and the dashboard Reset page delete a workspace's transformation outputs (all clients or one) so every file is processed again. Only names the runner creates are deleted; inputs, layouts, EDLs, mapping tables, `golden/` and the audit table are kept. Preview first, name + typed RESET, refused while a run is active or on an input/configuration folder, audited. Tests: 3 in `tests/test_dashboard_operable.py`.
47. **Progress on the Run page.** The separate Progress page is removed; the Run page streams the live progress (every 2 s) of the run started there, from Failures/Mappings, or already active, with the run output.
48. **Actionable exceptions file (UC6-1 change 1).** `<csv>.exceptions.csv` holds the actual source value of the problem cell and the row's key fields (layout option `output.record_keys`), so it is client data like the CSV (same folder, same git-ignore rules). Convert reports, certificates and reason.md stay shape-only. The validator re-derives the values and keys. Details in `docs/exceptions.md`.
49. **Real-data tests check the approved samples only.** `tests/data.approved_files()` takes each approved layout's `references.files[].source`, finds it in Raw/ by name and checks its SHA-256 against the published manifest entry; whole-tree tests run on a temp tree with only those files, so later files in Raw/ are ignored and the counts stay as they were. The data-safety scan gets a reviewed allow-list (`tests/data_safety_allowlist.yaml`: token, where in the code, reason); a listed token is allowed only in the listed files.
50. **Grouped reason.md with plain templates.** Problems of the same kind are explained once, with a count, the first 10 locations and a plain template (what it means, why it matters, what to do); a summary table lists the kinds. Values stay shape-only.
51. **`report_date_consistency` check (new check kind; file-level).** Every section states the same report Date Range, every data row's date lies in its section's range, and (optional) the date in the file name lies in the range. Engine and validator each implement it; failures name rows and counts only. Sections that disagree and rows outside their range fail the file; a file-name date outside the range (or missing) is a **warning** unless the EDL sets `file.file_name_rule: strict`. **Added to F3 as layout v2 (draft, awaiting the owner's re-approval; v1 kept in `config/specs/history/`).** Dry run of v2 on Raw/ into a scratch folder: the three approved samples pass with CSV, source map and row ledger byte-identical to Processed/; the five later Centene files fail with one grouped reason (empty agent blocks ×65, report dates inconsistent ×6). F1 not changed: its Date column comes from the report's own From date, so the check would only test the range and the file name (asked first).
52. **Issue-scan statuses against the EDL (UC6-2 change).** Each finding is **fixed** (a chain step changes it and the output meets the EDL; the step is named), **info** ("kept as written per EDL": no step changes it and the value already meets the EDL, e.g. the F3 Agent Name leading space, name case) or **needs review** (the output would break the EDL, or the chain refuses the value). CLI text, JSON (`by_status`), the dashboard page and tests use them. The F3 approved files show no "needs review".
53. **Cleansing page (UC6-3).** One dashboard page for the use-case journey, built from existing pieces: the scan (now also per chain step: values it will change with before → after examples, values it refuses, and sample rows before → after), `cli run --only` for Apply/Retry, the manifest, the exceptions file, the source map (to show the value actually in the published CSV), and the audit table: **Confirm cleansing complete** writes an audit row `cleansing_confirmed` (who, file, its SHA-256, run, CSV, exceptions); a file counts as reviewed while its SHA-256 is unchanged. No new storage.
54. **The issue scan is stored by every conversion.** The engine builds it from the rows it already reads (same EDL-relative classification) and writes `<stem>.scan.json` beside the convert report, shape-only; the manifest record points to it (`outputs.scan`, `scan.by_status`). It moves with the run's artifacts (published, failed, dry run, superseded), so there is one per file and run. The Cleansing and Results pages show it without scanning again; values are read back locally (`cli cells`, and the published CSV through its source map). Cost on F3: about +0.2 s on 0.9 s.
55. **Per-file cleansing approval (UC6-4).** `cleansing: {approval: automatic | per_file}` in the EDL (a layout may override it; default `automatic`). With `per_file`, a file whose conversion and certificate pass is not published: its outputs (CSV, certificate, exceptions, stored scan, …) wait in `awaiting_cleansing/<client>/<feed>/<stem>/` with the status `awaiting_cleansing_approval` (attention, exit 3, also on later runs while it waits). An analyst approves on the Cleansing page (name + tick) or with `cli approve-cleansing <file>`. That publishes exactly the held files, with no new conversion. It is refused if the held CSV changed or the layout changed since (run the file again), and while a run holds the lock. The approval is recorded like a run: a manifest record with `cleansing_approval` (by, at, held run), a status-DB run, `_ready.json` and an audit row `approve_cleansing`. A reset clears `awaiting_cleansing/` too.
56. **Every action has a name; default: the OS user name.** The CLI's `--by` / `--who` options (run, approve, approve-cleansing, mapping-add, reset, audit-record) default to the OS user name instead of being required or empty. Every `cli run` now writes its own audit row (who, run id, files), so runs from the CLI, the scheduler and the dashboard are all audited the same way; the dashboard passes the name typed in the sidebar, which defaults to the OS user name (an emptied field also falls back to it). Refused actions are audited too.
57. **Demo Client 4 (`make_demo.py --formats-demo`, Demo controls button).** Its EDL wants whole amounts (`$1,250.00` → `1250`) and MM/DD/YYYY dates (`11/25/2026` stays `11/25/2026`) and per-file cleansing approval; Clients 1–3 keep 2 decimals and YYYY-MM-DD. This shows that the output format follows each client's EDL. Synthetic names; golden reference CSV included.
58. **Columns outside the layout: verified per case; nothing is dropped silently** (`tests/test_layout_drift.py`, synthetic F1/F3 workbooks). A new heading (inserted or after the last), or a renamed heading, in the header row → **needs_layout**, reason `Layout changed: …` with the header difference and columns (e.g. `new column 'X' in column F, between 'A' and 'B'`, `column H renamed: missing column 'A', new column 'B'`). A heading that changes only in a later repeated header row (F3) → **failed**, `Layout changed: header row differs from the layout's header: …` (was "Unclassified row"). A value in a column with no heading, or in an unused cell of the table area → **failed**, the cell listed: `Leftover cell: value with no column heading` (data rows, converter; was titled "Two values in one column span") or `Leftover cell: neither in the CSV nor dropped by design` (other rows, validator `excel_to_csv`). A column declared under `dropped:` → published and counted under `dropped_by_design` with its reason; the same column not declared → failed with its leftover cells.
59. **Rule book per layout and client** (`cli rulebook <layout> [--client C] [--json]`, Layouts & EDL page). Overview (versions, approval, EDL link, cleansing mode), recognition (title, headings with columns, spans, file names, what happens on a different layout), row rules in order, columns Excel → EDL, conversion steps in words, dropped columns and rows with reasons (layout and EDL), checks (layout, EDL, validator), output file, layout notes. Exported as .md and .xlsx (one sheet per section) in `docs/rulebooks/`; no client values (reference files, EDL examples and source-of-truth notes, allowed-value lists and mapping contents are left out; lists by count).
60. **Centene times in 24-hour HH:mm (EDL v2, F3 layout v3, draft).** The four time columns (Schedule Start/End, Actual Start/End) are written `HH:mm` (12:00 AM → 00:00, 12:15 AM → 00:15, 12:30 PM → 12:30, 10:00 PM → 22:00); overnight times are written as converted, no date is inferred. The layout converts them with a date step (`%I:%M %p` → `%H:%M`); the other columns stay passthrough. Which columns: all four, as decided; the alternative (only Schedule Start/End) waits for the client's confirmation. EDL v1 is kept in `config/edl/history/`, the approved layout v2 in `config/specs/history/`. **Golden references with declared format changes:** the analysts' 12-hour CSVs stay golden; the layout lists `references.declared_changes` (column + reason), and `reference_match` passes only if every other column is identical and each declared column equals the reference value converted by that column's own declared conversion, computed by the validator's own chain code (summary `IDENTICAL except the declared format changes (…)`). `cli check-references` uses the same comparison. On the three approved Centene samples (dry run into a scratch folder): certificate PASSED, every other column identical, 7,140 / 7,377 / 6,941 values converted per time column. F3 v3 awaits the owner's re-approval; after it, the next run reprocesses every Centene file (EDL and layout version changed).

---

## 1. Goal and scope

**Goal.** Turn report-style Excel exports (one folder per client/feed, n files each) into flat UTF-8 CSVs that meet the EDL template:

- UTF-8, one header row
- no hidden rows or columns, no subtotals or totals, no formulas
- no titles or blank rows

Every published CSV must come with machine-checkable proof that it is correct.

**In scope**

- A generic, rule-based conversion engine.
- One small layout spec per layout family.
- An independent validator that issues a certificate for every file.
- A batch runner.
- AI-assisted drafting of specs for new layouts, using local `qwen3:14b` through Ollama, with human approval.

**Out of scope for this plan**

- SharePoint acquisition (already on the dashboard roadmap).
- Pushing files to the EDL.
- Any business transformation beyond what an approved spec declares, such as derived columns or cross-file de-duplication.

**What "100% accurate" means here.** It is two separate claims, proven in two different ways:

1. **Mechanical fidelity, proven per file, automatically.**
   - *No loss:* every non-empty source cell is either in the CSV or excluded by a named, approved rule (leftover cells = 0).
   - *No change:* every CSV value equals its source cell after the declared normalisation (time, date, number or whitespace).
   - *No invention:* every CSV value has a source-map entry pointing at a real cell.
   - *Internal consistency:* the report's own totals reconcile with its rows.

   The independent validator proves all four on every file and records the proof in a certificate.
2. **Business meaning, approved once per layout family.** A person approves:
   - which cells are data and which are noise
   - the output column names and their order
   - the conversions to apply

   That approval is recorded in the spec (approver, date, version).

   **Golden target:**
   - Where the client has supplied an analyst reference CSV (F1, F3), our output must reproduce it byte for byte, or every difference must be listed and approved.
   - Where there is no usable reference (F2 today), the approved sample CSV becomes the golden reference.

A file that fails any check is not published.

---

## 2. Findings from the inspection

### 2.1 File inventory

| Folder | File | Size | Sheet rows (used range) | Family |
|---|---|---|---|---|
| `Raw/Ally Verint Files Raw/` | `Ally Verint Activities 112326.xlsx` | 0.3 MB | 4,449 | F1 |
| | `Ally Verint Activities 112426.xlsx` | 0.3 MB | 4,633 | F1 |
| | `Ally Verint Attendance 111226-112326.xlsx` | 3.3 MB | 47,508 | F2 |
| | `Ally Verint Attendance 111326-112426.xlsx` | 3.4 MB | 48,090 | F2 |
| | `Ally Verint Schedules 112426-113026.xlsx` | 2.0 MB | 28,544 | F2 |
| | `Ally Verint Schedules 112526-120126.xlsx` | 1.9 MB | 28,168 | F2 |
| `Raw/Centene_Schedules_Raw_20261124/` | `Centene_Schedules_20261123.xlsx` | 0.7 MB | 12,618 | F3 |
| | `Centene_Schedules_20261124.xlsx` | 0.7 MB | 12,969 | F3 |
| | `Centene_Schedules_20261125.xlsx` | 0.7 MB | 12,438 | F3 |

- **`Processed/` is empty.** It holds no analyst CSVs and no earlier outputs.
- **`reference/`** (added by the client after the first inspection) holds 7 analyst CSVs: Ally Activities ×2, Ally Attendance ×2 and Centene ×3. See section 2.7.
- **`source/Centene/`** also appeared. It holds 3 `.xlsx` files that are **byte-identical** (same SHA-256) to the Centene files in `Raw/`. They are client data, git-ignored in Step 0, and stay local-only (Q17 decided). They are the dashboard acquisition feature's stand-in for SharePoint. Note: they were committed in `eb3a96a` before the ignore rule existed, and the owner is handling that.
- **Not every file is about 3,000 rows.** F1 has about 2,950–3,100 data rows per file. F2 has about 22,000–38,000 activity rows, and F3 about 7,000. The performance target is restated in Step 7.

### 2.2 Common properties (all 9 files)

| Property | Finding |
|---|---|
| Producer | Microsoft Excel 16 (re-saved exports) |
| Sheets | Exactly 1 visible sheet per workbook, no hidden or very-hidden sheets |
| Date system | 1900 (no `date1904` flag) |
| Formulas | None. No error cells. |
| Hidden rows/cols | No hidden columns. Two F2 files have one hidden row *beyond* the used range (row 47509 / 28545). It is empty and harmless, but the validator must handle it. |
| Merged cells | Very many (F2: about 80,000–140,000 ranges; F1: about 12,000; F3: about 14,000). Values always sit in the top-left cell of a merge. |
| Defined names | F1/F2: `_xlnm.Print_Titles` (rows 1–6 or 1–7). F3: `JR_PAGE_ANCHOR_0_1` = `#REF!`. This is a broken defined name left over from a JasperReports-style export; it is not an error cell. |
| Freeze panes | F1: A7. F2: A8. F3: none. |
| Sheet name | F1/F2: `Unmanaged report <timestamp>`, which changes per file. **It must not be used in the fingerprint.** F3: `Sheet1`. |

### 2.3 Layout families

The fingerprint is the title text plus the column-header labels. Three families were found.

#### F1: "EMPLOYEE ACTIVITY ROLL UP" (Verint)
Files: Ally *Activities* (2 files). One report day per file. Values are hours per activity per employee.

```
     B                        C   D                   …  H                     I
  1  EMPLOYEE ACTIVITY ROLL UP
  3                           From:  <date> 12:00 AM    G: Filter By: <text>
  4                           To:    <date> 11:59 PM    G: Time Zone: (GMT-06:00) Central …
  7  Activity                     Paid Time (Hours)      Unpaid Time (Hours)   Total Time (Hours)
  8  Employee: <Last, First>                             ID: <6-char alnum>        ← block start (2 fields)
  9  Supervisor: <Last, First>                                                     ← block context
 10  <activity code>              <num>                  <num>                 <num>   ← data
 …
 16  Totals:                      <sum>                  <sum>                 <sum>   ← block total
```

- **Header spans:** B..C = Activity, D..G = Paid, H = Unpaid, I..J = Total.
- **Trap: the block-start cell `ID:` sits in column H, inside the Unpaid span.** Rows must be classified *before* spans are applied.
- **Row census (file 112326):**

  | Row type | Count |
  |---|---|
  | Data rows | 2,945 |
  | Employee blocks | 499 |
  | Supervisor lines | 499 |
  | `Totals:` rows | 499 |
  | Blank rows | 3 |
  | Report header rows | 4 |

  There are no repeated page headers, and IDs are distinct per file.
- **Numbers:** stored as full doubles (for example `0.167777777777778`), displayed with format `#,##0.00`. 6,985 / 7,321 cells (112326 / 112426) hold a stored value that differs from its 2-dp display. This is the Step 1 profiler's exact count; the first inspection's rough figure of 6,082 used a cruder test.
- **Excluded rows and totals:** `Records Merge Activity` rows are excluded from the output (R-F1). `Totals:` reconciles **only when all rows are summed, including the excluded ones**:

  | File | Blocks reconciling with all rows | Blocks reconciling with excluded rows removed |
  |---|---|---|
  | 112326 | 499/499 | 363/499 |
  | 112426 | 505/505 | 348/505 |

  The check therefore sums before the exclusion.
- **Totals:** block sums equal `Totals:` within 1e-13 in both files. Paid + Unpaid = Total on every row. If the *rounded display* values were summed instead, 13 and 18 blocks would not reconcile, so **the stored values must be used.**
- **Strings:** names carry trailing double spaces (about 940 cells per file). Cell F3 (next to the filter text) holds an empty string `''` rather than being empty.

#### F2: "EMPLOYEE SCHEDULE BY AGENT ID" (Verint)
Files: Ally *Attendance* (2 files, 12-day windows) **and** Ally *Schedules* (2 files, 7-day windows). The file names say different things, but **the title, header labels and structure are identical.** Both say `Source: Unpublished Schedules` in G4. They are one family, and the "feed" is told apart only by the file name.

```
     B                                   E                                   H            I            J          K
  1  EMPLOYEE SCHEDULE BY AGENT ID
  3                 C: From: <date>                                         G: Filter By: <text>
  4                 C: To:   <date>                                         G: Source: Unpublished Schedules
  5                                                                         G: Using Organization Day Boundaries
  8  Activity                            Start                               End          Is Paid      Is Absent  Is Work
  9  Organization: <org name>                                                                                       ← outer context
 10  Employee: <ID> (<Last, First>  )    Shift: (<n>) <h> hrs (<range>) <x>             Manager: <name>        ← block start
 11  Date: <m/d/yyyy>                    From: <m/d/yyyy h:mm AM>  To: <…>                                     ← sub-block (day)
 12  *<activity> | <activity>            <datetime>                          <datetime>   Yes/No       Yes/No     Yes/No   ← data
 …
 19  Daily Totals                        Paid Hours: 8.00                    Absent Hours: 0.00  Total Hours: 9.00     ← day total (text)
```

- **Header spans:** B..D, E..G, H, I, J, K..L.
- **Trap: block-start cells also sit inside data spans** (`Shift:` in E, `Manager:` in I).
- **Three nested context levels:** Organization → Employee → Date. Fill-down must reset at each level.
- **Times are real Excel datetimes** with format `m/d/yyyy h:mm AM/PM`. **Trap:** 642 / 780 / 108 / 42 datetime cells (Attendance 111226, 111326; Schedules 112426, 112526) have non-zero seconds (for example `18:05:41`) that the display format hides. These are Step 1 profiler cell counts; the first inspection counted rows.
- **Activity names:** most start with `*`. A few do not (`1. PTO - Scheduled`, `Termination`, `Shift/Overtime Gap`). The meaning of `*` is unknown.
- **Overnight shifts exist** (From PM, To AM), but because the cells are real datetimes there is no date ambiguity.
- **Daily Totals are text** (`Paid Hours: 8.00`) and round to 2 decimal places. They reconcile as:
  - Paid = Σ duration where Is Paid = Yes
  - Absent = Σ duration where Is Absent = Yes
  - Total = Σ all durations

  This holds for **every day block in 3 of 4 files.**
- **One real source anomaly:** in `Schedules 112526-120126` (row 7013), the day's `From/To` is 10:00–19:00, but the activity rows stop at 18:00. Daily Totals says 8.00/9.00, while the rows sum to 7.00/8.00. **The validator will fail this file unless a policy says otherwise** (see Open questions).
- **The same employee ID appears under two Organizations** in the Attendance files (34 IDs, which looks like transfers within the window). The block key must be (Organization, Employee), not the ID alone.
- **Consecutive files overlap heavily in dates.** Attendance windows are 11/12–11/23 and 11/13–11/24, and Schedules windows overlap the same way.

#### F3: "Agent Schedules" (NICE Workforce Management)
Files: Centene (3 files, one day each). **The footer says `NICE Workforce Management`, not Verint.** All cells are **text**, including dates (`11/23/26`, 2-digit year) and times (`9:00 AM`).

```
     B                        C          D          E          F                     G                H (merged H:J)  K
  2  Agent Schedules
  5  Date Range: <m/d/yy> - <m/d/yy>
  6  Agent: <numeric ID> <name text>                                                                               ← block start
  8                           Date       Start      End        Scheduled Activity                     Start          End   ← column header, repeated per block
 10                           <m/d/yy>   <h:mm AM>  <h:mm PM>                        <activity>       <h:mm AM>      <h:mm PM>  ← first data row carries the shift
 11                                                                                  <activity>       <h:mm>         <h:mm>     ← later rows: activity only
 …
     Report Parameters / Report By / Activity code description / … / Generation Date / NICE Workforce Management   ← footer, 8 rows
```

- **Header spans:** C, D, E, F..G, H..J, K..L. **Offset trap:** the label `Scheduled Activity` is in F, but the values are in G. **Duplicate labels:** Start/End appear twice (shift versus activity) and must be matched in order.
- **Shift Date/Start/End appear only on the first row of each block.** They must be filled down *within the block*.
- **Four report sections per file.** Each section has its own title, `Date Range`, and 8-row footer (`Report Parameters` … `Generation Date`). Two different generation times appear in one file. The sections hold disjoint agent sets, but what tells them apart is not visible in the file.
- **Page-break continuations.** About 125 `Agent:` headers per file are repeats:
  - 94 are followed by activity rows with no Date row. The block continues after a page break, so the shift context must carry over.
  - 31 are "orphan" headers with no rows, immediately followed by the same agent's real block.

  A naive engine would either lose the shift context or double-count agents.

  **Rule (amended):** a repeated `Agent:` header continues the current block **only if its key equals the immediately preceding block's key**. Any other repeat starts a new block. A header with no rows before the next header is an *orphan*. It is excluded by the named rule `orphan_agent_header` and counted in the certificate. (A throwaway rebuild using this rule reproduced the reference byte for byte; see 2.7.)
- **`Off` days:** 108–146 per file. The row has `C = date`, `D = "Off"`, and no end time or activity. **The client reference excludes them**, so they are excluded by the named rule `day_off` and counted in the certificate.
- **Overnight:** 8–19 rows per file have End < Start (for example 10 PM → 6 AM). Because times are text without dates, **no end date is inferred** (amendment 4). The reference keeps the times exactly as written. The time-order check treats End < Start as overnight and valid. It fails only on End == Start for a non-zero activity, or on values that cannot be parsed.
- **IDs:** numeric text, 3–6 digits, no leading zeros seen. They must still be kept as text. The rest of the `Agent:` line mixes name formats, so it cannot be split into first and last name reliably.
- **Many blank rows** (about 2,700 per file). There are no hidden rows.

### 2.4 Data traps checklist

| Trap | Where | Handling |
|---|---|---|
| Stored precision ≠ displayed precision | F1 numbers | Format the stored value with the reference rule: Excel "General", 11-character width (section 2.7). The validator compares against the stored value. |
| Datetime seconds hidden by format | F2 | Format still open (Q3 for F2) |
| Text dates with 2-digit year, text 12h times | F3 | Output as written in the source (the reference does this); still parse strictly to validate |
| Overnight times without dates | F3 | No inferred date; End < Start is valid; End == Start fails for non-zero activities |
| Start **or** End time exactly at midnight is read as a `date`, not a `datetime` (calamine) | F2: Start 423–713 and End 513–875 cells per file | Both readers' normalisers accept date-at-midnight as a datetime at 00:00. The data-row rule uses `type: datetime_or_date` for both. |
| Reference CSVs padded with empty `,,,,` rows | F1 and F2 references | Not reproduced by default (`csv.pad_to_lines: null`; EDL rule: no blank rows). `cli compare` reports the trailing empty rows separately. |
| Label offset from values; duplicate labels | F3 | Column spans + ordered duplicate matching |
| Block-start fields inside data spans | F1, F2 | Classify the row first, then apply spans |
| Nested context (3 levels) | F2 | Context levels with their own reset rules |
| Page-break continuations, orphan headers | F3 | Continuation rule keyed on the block ID |
| Multiple report sections per sheet | F3 | Section start/footer rules; per-section control totals |
| Report's own totals as text | F2 | Parse with regex; compare at 2 dp |
| A real totals mismatch in source | F2 (1 file) | Fail the whole file; publish only with a recorded waiver (who, when, why, which block) in the certificate; never drop a block |
| Empty-string cells (`''`) | F1, F2 | Count as empty in leftover checks (both readers) |
| Hidden empty row beyond used range | F2 (2 files) | Hidden **and empty** rows/cols are ignored and listed in the certificate. Hidden **with data** fails the file for review (Q14). |
| Broken defined name `#REF!` | F3 | Not an error cell; record and ignore |
| Many merges | all | Read the top-left value only; use the merge ranges only in the highlighted copy |
| Timestamp in sheet name | F1, F2 | Exclude from the fingerprint |
| Overlapping date windows across files | F2 | Out of scope for conversion; flagged as Q10 |
| Same ID under two orgs | F2 | Block key = (org, employee) |

### 2.5 Performance observations

On the largest file (48k rows, 3.4 MB):

| Reader | Time |
|---|---|
| openpyxl full mode (merged-cell objects) | 16.3 s |
| openpyxl `read_only` | 2.1 s |
| `python-calamine` | 0.2 s |

The engine must therefore stream (openpyxl `read_only`, plus a small raw-XML pass for row/column attributes). The validator uses calamine. `python-calamine` installs and works on the local Python 3.14.

### 2.6 Git and data-safety status

- `Raw/` is **untracked and NOT ignored.** `git status` shows `?? Raw/`. No client data is tracked or staged today, but **a single `git add .` would commit client personal data.**
- `Processed/` is empty, so git does not show it. It is also not ignored.
- `.gitignore` covers only `.venv`, `__pycache__`, `data/*.db` and `landing/*`.
- Tracked files: `.gitignore`, `README.md`, `requirements.txt` (only `streamlit`), and `src/dashboard/*.py` (the Streamlit onboarding app, which creates `landing/<client>/{raw,processed,failed}`).
- Ollama is running locally. `qwen3:14b` (and `qwen2.5:7b`) are pulled.
- **After Step 0:** `Raw/`, `Processed/`, `reference/`, `source/`, `output/`, `scratch/` and every `*.xlsx`/`*.xls`/`*.xlsm`/`*.csv` outside `tests/fixtures/` are ignored, and a pre-commit guard refuses staged data files (see Step 0).

### 2.7 Reference outputs (client analyst CSVs)

Location: `reference/<client folder>/`. These are client data and are git-ignored. All files were inspected as **bytes**, not through Excel.

**Common byte format (all 7 files)**

| Property | Finding |
|---|---|
| Encoding | UTF-8, valid. The only non-ASCII bytes are the BOM. |
| BOM | **Present** (`EF BB BF`) in every file |
| Line endings | **CRLF** on every line, including the last (the file ends with `\r\n`). No bare LF or CR. |
| Quoting | Minimal: a field is quoted only when it contains a comma (every quoted field seen is a name `"Last, First"`). No doubled quotes seen. Equivalent to Python `csv` `QUOTE_MINIMAL` with `lineterminator="\r\n"`. |
| Header | One row, exact text as listed below (case and spacing matter) |
| Column count | Constant on every row |

**R-F1: Ally Activities** (`Ally Verint Export for Activities_<yyyymmdd>.csv`, 2 files; the date is the report day)

- **Header:** `Date,Name,Agent ID,Activity,Duration`
- **Date:** the report's `From:` date, in the source's form `MM/DD/YYYY` (e.g. `11/23/2026`), repeated on every row.
- **Name:** the text after `Employee:`, trimmed (trailing double spaces removed; inner spaces unchanged).
- **Agent ID:** the text after `ID:`, as text.
- **Activity:** the data row's column B, unchanged.
- **Duration:** column I (*Total Time*), formatted by the named conversion **`excel_general`** (Excel's General display, at most 11 characters). The stored double is rounded half-up to as many decimals as fit in 11 characters, and trailing zeros are dropped. Examples: `0.167777778`, `10.12345678`, `1`. This holds for 100% of rows in both files.
  - All reference values lie in [0, 25), so they exercise only the plain-decimal branch.
  - The scientific-notation branch (very small or very large values) and negative numbers follow a documented model of Excel's General format. **They cannot be checked against real Excel on this machine** (Excel is not installed). They are marked "model, unverified" in the tests until someone checks them in Excel.
- **Rows dropped:** every row whose activity is `Records Merge Activity` (136 and 157 rows; all have Paid = 0). This is the named exclusion `records_merge_activity`, counted in the certificate; the client is to confirm it (Q20). No other rows are dropped. Supervisor and `Totals:` lines are not output.
- **Order:** source order.
- **Padding:** after the data, each file has **empty `,,,,` rows padding it to exactly 5,000 lines** (2,190 and 2,045 rows). This contradicts the EDL template ("no blank rows").
- **Reproduction test:** a throwaway rebuild from the raw files using the rules above is **byte-identical to the reference up to the last data row**, for both files. The only difference is the padding (Q18).

**R-F3: Centene Schedules** (`Centene_Schedules_<yyyymmdd>.csv`, the same stem as the raw `.xlsx`; 3 files)

- **Header:** `Date,Agent ID,Agent Name,Schedule Start,Schedule End,Activity,Actual Start,Actual End`
- **Date, Schedule Start, Schedule End:** the block's first-row values (C, D, E), **as written in the source** (`MM/DD/YY`, `h:mm AM`), filled down within the block, including across a page-break continuation.
- **Agent ID:** the first token after `Agent:`.
- **Agent Name:** the rest of the `Agent:` line **including its leading space** (for example `" Last, First"`). This is a quirk of the reference; it is reproduced and flagged (Q12).
- **Activity, Actual Start, Actual End:** G, H, K, as written.
- **Rows:** one per activity row. **`Off` rows are excluded.** Orphan headers produce no rows.
- **Order:** source order.
- **Padding:** none.
- **Reproduction test:** a throwaway rebuild is **byte-identical to all 3 reference files** (7,140 / 7,377 / 6,941 rows).

**R-F2: Ally Attendance** (`Ally Verint Export for Attendance_<yyyymmdd>.csv`, 2 files). **NOT golden (decision 2026-12-02).**

- **Header:** `organization,name,Agent ID,attendance activity,start,stop,is paid,is absent,is work` (lower case except `Agent ID`).
- **Values:**
  - `organization` and `Agent ID` keep a **leading space**.
  - `name` keeps its **trailing double space**.
  - Times look like `M/D/YY h:mm AM` (no zero padding; for example `12/1/26 12:00 AM`; no seconds).
  - The file is padded with `,,,,,,,,` rows to 140,600 / 140,980 lines.
- **Coverage: a merge of two raw files.**
  - Reference `…_20261123` (19 days, 11/12–11/30) = rows from **Attendance 111226-112326** (30,600 of its 37,187 activity rows) plus **Schedules 112426-113026** (18,402 of 21,997).
  - Reference `…_20261124` uses the next pair of files in the same way.
  - There are no duplicate rows.
  - 10,182 / 10,179 source rows (17.2% / 17.1%) are **not** in the reference. **Two rules explain 100% of them** (verified 2026-12-02, Step 2 task A):
    - (a) the first activity of each day: 7,821 / 7,837 rows
    - (b) rows whose *previous* row has one of 15 activity codes: 2,361 / 2,342 rows

    Both are side effects of the shift below. Rule (b) looks like an intended 15-code filter applied to the shifted column. Details are in `docs/findings_reference_comparison.md`.
- **Traceability (corrected):** every reference row (49,002/49,002 and 49,179/49,179) matches a raw row on (ID, start, end, Is Paid, Is Absent, Is Work), at minute precision. The source has seconds; the reference drops them.
- **The activity column is shifted by one row.**
  - **100%** of reference rows carry the activity of the **previous Excel row** of the raw export. (The earlier "91%" measured the previous *reference* row, which is the wrong comparison.)
  - A semantic check, independent of row position, confirms that our reading is the consistent one:

    | Check | Ours | Reference |
    |---|---|---|
    | Lunch → unpaid | 100% | 0.3% |
    | Break → 15 min | 99.5% | 2.5% |
    | Activity → fixed flags | 93.0% | 74.1% |

  - The raw F2 files have no multi-row merges in data rows (the only one is F3:F5 in the report header), so our row reading stands.
- **Decision:**
  - The F2 reference is **not golden**, and the shift is **not reproduced**.
  - It is used only for a diagnostic comparison (time keys and flags).
  - F2 output formats stay open (Q2/Q3 for F2) until Q19 is answered.
  - Candidate F2 rules for the client to confirm (Q19c/d):
    - keep each row's own activity
    - keep the first activity of each day
    - exclude rows whose **own** activity is one of the 15 codes (3,136 / 3,121 rows), if the filter is intended

**What the references answer**

- F1 and F3 now have defaults for Q2 (columns), Q3 (date/time format), Q4 (numbers), Q5 (`Off` rows) and Q8 (CSV bytes: BOM, CRLF, minimal quoting, naming).
- The specs must reproduce these files exactly, except for the padding. Q18 decided that there is no padding by default (`csv.pad_to_lines: null`).

---

## 3. Proposed structure

```
Alorica-POC/
├── config/
│   ├── settings.yaml              # paths, Ollama URL/model/options, tolerances, worker count
│   ├── spec.schema.json           # JSON Schema for layout specs
│   └── specs/
│       ├── verint_activity_rollup.v1.yaml      # F1
│       ├── verint_schedule_by_agent.v1.yaml    # F2
│       └── nice_agent_schedules.v1.yaml        # F3
├── src/
│   ├── dashboard/                 # existing, unchanged
│   ├── converter/                 # the engine (the ONLY code that writes CSVs)
│   │   ├── reader.py              # openpyxl read_only stream + raw-XML attrs (hidden rows/cols, merges)
│   │   ├── fingerprint.py         # title + header labels → spec lookup
│   │   ├── spec.py                # load + schema-validate + status check (approved only)
│   │   ├── classify.py            # row classifier (report header / section / block start / col header / data / noise)
│   │   ├── spans.py               # header → column spans, ordered duplicate matching
│   │   ├── context.py             # context levels, fill-down, continuation rule
│   │   ├── convert.py             # time/date/number/text/ID converters
│   │   ├── writer.py              # CSV bytes per spec `csv:` block (BOM, line ending, quoting) + source map
│   │   └── engine.py              # one pass, O(rows × cols)
│   ├── validator/                 # independent: MUST NOT import converter/*
│   │   ├── xlsx_raw.py            # calamine values + own zip/XML scan for formulas, errors, hidden, merges, date1904
│   │   ├── csv_strict.py          # strict UTF-8 decode + csv parse, column-count check
│   │   ├── normalise.py           # its own normalisers (time/date/number/space)
│   │   ├── checks.py              # CSV→Excel, Excel→CSV leftovers, control totals, traps
│   │   ├── certificate.py         # JSON certificate (SHA-256s, spec, counts, checks)
│   │   └── highlight.py           # optional coloured copy of the workbook
│   ├── batch/
│   │   ├── discover.py            # scan, hash, fingerprint, group into families
│   │   ├── manifest.py            # SHA-256 keyed manifest (JSON lines or SQLite)
│   │   ├── runner.py              # parallel convert → validate → publish/fail
│   │   └── report.py              # run summary (Markdown + JSON)
│   ├── ai/
│   │   ├── ollama_client.py       # health check, /api/chat with format=schema
│   │   ├── preview.py             # compact grid preview (first ~60 rows)
│   │   └── draft_spec.py          # draft → schema check → dry-run → retry loop
│   ├── profiler/
│   │   └── profile.py             # inventory + traps report (Step 1)
│   └── cli.py                     # `python -m src.cli profile|run|validate|draft|approve`
├── tests/
│   ├── fixtures/                  # SYNTHETIC workbooks only (generated by a script; no client data)
│   ├── make_fixtures.py
│   ├── unit/ …                    # per-module tests
│   └── golden/                    # test code; golden CSVs live OUTSIDE git (see below)
├── docs/PLAN.md, docs/RUNBOOK.md
└── output/                        # git-ignored (default; configurable)
    ├── <client>/<feed>/
    │   ├── <stem>.csv
    │   ├── <stem>.sourcemap.csv   # row,col,header,excel_cell[,context_kind]
    │   └── <stem>.certificate.json
    ├── failed/<client>/<feed>/<stem>/       # reason.json (check, row/cell) + partial artifacts, never the CSV as "good"
    ├── needs_layout/<client>/<feed>/<file>  # pointer + preview + fingerprint (a pointer, not a copy, by default)
    ├── golden/<spec>/<version>/             # approved sample CSV + certificate, for families without a reference (client data → ignored)
    ├── reference_diff/<spec>/<stem>.md      # byte/row/cell differences vs the client reference CSV
    ├── manifest.jsonl
    └── runs/<timestamp>/summary.md|json
```

**Output location recommendation.**

- Use a new git-ignored `output/` root, configurable in `settings.yaml`.
- **Do not write into `Processed/`.** It is empty, nothing in the code references it, and its purpose is unknown.
- The existing dashboard already defines `landing/<client>/{raw,processed,failed}`. Later, the runner can be pointed at `landing/` (input = `raw/`, output = `processed/` and `failed/`) by changing config only.
- Never write into `Raw/` (enforced: the runner refuses an output root inside the input root).

**`feed` naming.** By default, the feed is the layout family's spec name plus a feed label taken from the file-name pattern in the spec (for example `activities`, `attendance`, `schedules`). F2 serves two feeds from one spec.

**Spec sketch (F3, illustrative only; final schema in Step 2). Columns and formats follow reference R-F3.**

```yaml
name: nice_agent_schedules
version: 1
status: draft            # draft | approved
approved_by: null
approved_on: null
reference: {dir: "reference/Centene_Schedules_Final_*", match_stem: true}   # golden target
fingerprint:
  title: {row_max: 5, equals: "Agent Schedules"}
  header_labels: ["Date", "Start", "End", "Scheduled Activity", "Start", "End"]
feeds: [{label: schedules, filename_regex: "_Schedules_\\d{8}\\.xlsx$", output_name: "{stem}.csv"}]
csv: {encoding: utf-8, bom: true, line_ending: "\r\n", quoting: minimal, trailing_newline: true}
rows:
  report_fields:
    - {name: date_range, match: "^Date Range:\\s*(?P<from>\\S+)\\s*-\\s*(?P<to>\\S+)$"}
  section_start: {match: "^Agent Schedules$"}
  noise:
    - {name: footer, match: "^(Report Parameters|Report By:|Activity code |New page after|Sort:|Generation Date:|NICE Workforce Management)"}
    - {name: blank}
  column_header: {name: repeated_column_header, labels_equal: header_labels}
  block_start:
    match: {col: B, regex: "^Agent: (?P<agent_id>\\S+)(?P<agent_name>.*)$"}   # name keeps its leading space (R-F3)
    key: agent_id
    continuation: key_equals_immediately_preceding_block      # amendment 3
    orphan: {name: orphan_agent_header, action: exclude_and_count}
  data_row: {required_any: [activity]}
columns:                 # output order = this order; formats = as in reference (verbatim text)
  - {out: "Date",           from: span.Date,    type: text_date, validate: "%m/%d/%y", fill: within_block}
  - {out: "Agent ID",       from: context.agent_id,   type: id_text}
  - {out: "Agent Name",     from: context.agent_name, type: text_verbatim}
  - {out: "Schedule Start", from: span.Start#1, type: text_time, validate: "%I:%M %p", fill: within_block}
  - {out: "Schedule End",   from: span.End#1,   type: text_time, validate: "%I:%M %p", fill: within_block}
  - {out: "Activity",       from: span."Scheduled Activity", type: text_verbatim}
  - {out: "Actual Start",   from: span.Start#2, type: text_time, validate: "%I:%M %p"}
  - {out: "Actual End",     from: span.End#2,   type: text_time, validate: "%I:%M %p"}
special_rows:
  - {name: day_off, match: {col: D, equals: "Off"}, action: exclude_and_count}   # matches reference
checks:
  - {kind: distinct_count_equals, field: "Agent ID", of: block_keys}
  - {kind: time_order, start: "Actual Start", end: "Actual End", overnight_ok: true, fail_on_equal_nonzero: true}
```

---

## 4. Implementation steps

Each step is a separate, reviewable change. Nothing moves on until you sign off on the step before it.

### Step 0: Repo hygiene and setup
- **Purpose:** make it impossible to commit client data; pin dependencies; add config; add an Ollama health check.
- **Files:**
  - `.gitignore`: add
    - folders: `Raw/`, `Processed/`, `output/`, `reference/`, `source/`, `scratch/`, `golden/`
    - file types: `*.xlsx`, `*.xls`, `*.xlsm`, `*.csv`
    - re-include only `tests/fixtures/**`

    `landing/*` already exists.
  - `requirements.txt`: exact pins for `streamlit`, `openpyxl`, `python-calamine`, `pyyaml`, `jsonschema`, `pytest`. (`httpx` dropped: stdlib `urllib` is enough for the local Ollama API.)
  - `config/settings.yaml`
  - `src/__init__.py`, `src/ai/__init__.py`
  - `src/ai/ollama_client.py`: health check only.
    - It calls `GET /api/tags` and confirms the model is present.
    - It prints clear messages for "Ollama not running at …" and "model … not pulled: run `ollama pull …`".
    - It refuses a non-loopback host.
  - `src/cli.py` with a `doctor` command.
  - `scripts/pre-commit` (the guard) and `scripts/install-hooks.sh` (sets `core.hooksPath` or copies the hook).
- **Input/output:** none to data. `cli doctor` prints:
  - Python and library versions
  - Ollama status
  - git-ignore status of each data path
  - whether `reference/` exists, and its file names

  The exit code is non-zero on any failure.
- **Acceptance:**
  - `git status` does not list `Raw/` or `reference/`.
  - `git check-ignore` matches `Raw/x.xlsx`, `Processed/x.csv`, `output/x.csv` and `reference/x.csv`.
  - `cli doctor` passes with Ollama running. Tracked client-data files are a WARN listing their paths, not a FAIL. It shows the exact fix message when pointed at a wrong port (`--ollama-url`), without stopping the user's Ollama.
  - The pre-commit guard refuses a staged `.xlsx`/`.xls`/`.xlsm`/`.csv` outside `tests/fixtures/`.
  - There are no changes to `src/dashboard/`, and nothing is written under `Raw/`.
- **You decide:**
  - Whether `Processed/` stays (and its purpose).
  - The output root (`output/` versus `landing/`).

### Step 1: Profiler and discovery report
- **Purpose:** turn the throwaway inspection into a repeatable tool. It is also what the batch runner's discover stage uses.
- **Files:** `src/profiler/profile.py`, `src/converter/reader.py` (streaming reader), `src/converter/fingerprint.py`, `cli profile <root>`.
- **Input:** an input root.
- **Output:** `output/runs/<ts>/profile.json` + `profile.md`, containing:
  - per file: sheets and dimensions, title, header row/labels/columns, date system, hidden rows/cols, merges count, formulas (with cached-value presence), error cells, defined names, cell type/format census, precision-vs-display count, row-shape census
  - fingerprint and family grouping

  Text values are **redacted by default** (shape only: `<text>`, `<num>`, `'Employee:'`), with a `--show-values` flag for local use.
- **Acceptance:**
  - On `Raw/` it reproduces section 2: 3 families with 2 / 4 / 3 files, and the same trap counts.
  - It runs in < 10 s for all 9 files.
  - The redacted output contains no names or IDs (test with a regex for the known ID shapes).
- **You decide:** confirm the family grouping, especially that Attendance and Schedules are one family (Q1).

### Step 2: Spec format, schema, and hand-written specs for F1–F3
- **Purpose:** define what an "approved layout" is, and write the three specs we understand. They stay at `status: draft` until you approve them.
- **Files:** `config/spec.schema.json`, `src/converter/spec.py`, `config/specs/*.yaml` (3).
- **Schema covers:**
  - fingerprint
  - feeds (file-name patterns)
  - report fields
  - section start/end
  - block start (regex, key, continuation)
  - context levels and reset rules
  - column-header rule
  - noise rules (each named; these names appear in certificates)
  - special rows
  - output columns (name, source = span#n or context or report field, type, format, fill rule)
  - row filters (each named and counted, e.g. F1 `Records Merge Activity`)
  - `csv:` block (BOM, line ending, quoting, file naming)
  - `reference:` link to the client reference folder, if any
  - control-total checks
  - waivers (who, when, why, which block/check)
  - version, status, approver, date

  Formats are **"as in the approved reference or by client decision"**. The schema has no ISO default; a column without a declared format is a schema error.

  Number formatting `excel_general` reproduces Excel's General display format (R-F1, amendment 12). The `csv:` block includes `pad_to_lines` (default `null` = no padding).
- **Acceptance:**
  - All three specs validate against the schema.
  - A spec with `status: draft` is refused by the engine in normal runs and allowed only in `--dry-run`/sample mode.
  - Schema tests cover each rule type with a bad example.
- **You decide:**
  - F1 and F3 columns and formats are taken from the references (2.7). Confirm them. Padding is decided as none (Q18).
  - F2 columns and formats stay open (Q2/Q3 for F2, Q19). The F2 spec stays `draft` until they are answered.

  **This is the main business decision point.**

### Step 3: Generic engine
- **Purpose:** a deterministic conversion that uses no AI.
- **Files:** `src/converter/{classify,spans,context,convert,writer,engine}.py`, `cli convert <file> [--spec]`.
- **Logic (in this order, one streaming pass):**
  1. Fingerprint the file and select the approved spec. If none matches, the file goes to `needs_layout` (there is no fallback guess).
  2. Classify each row, with first match winning, in this order: noise (blank, footer, section title) → report field → section start → column header → block start or continuation → total row → special row → data row. An unclassifiable non-empty row is an **error**, not noise.
  3. Spans come from the column-header row. Each label owns the columns up to the next label, and duplicate labels are indexed `#1`, `#2`. A value is the first non-empty cell in its span.

     **On data rows only**, a span with more than one non-empty cell is an error, because it would mean unseen data. Block-start, totals and report-field rows are classified first and read by their own rules. For example, F1's `ID:` in H and F2's `Shift:`/`Manager:` are not span violations.
  4. Context: levels (for example org → employee → date) each reset their children. Fill-down happens only within the current block. Continuation keeps the block open only when the key equals the **immediately preceding** block's key. Orphan headers are excluded by a named rule and counted.
  5. Convert, using **only formats declared in the spec** (no built-in ISO defaults). Available format types include:
     - `text_verbatim` (the source string as is)
     - `text_trim`
     - `text_date` / `text_time` (verbatim output, strictly validated)
     - `datetime_fmt` (pattern given in the spec, for real Excel datetimes, date1904-aware)
     - `excel_general` (F1 Duration), which works like this:
       - 0 → `0`
       - integers → no decimals
       - otherwise the value is rounded half-up on its shortest decimal form to fit at most 11 characters, not counting a leading minus sign (this is an assumption about Excel), and trailing zeros are dropped
       - scientific notation (`d.ddddE±XX`, mantissa trimmed) is used when |v| ≥ 1e11, or when the plain-decimal form would keep fewer significant digits than scientific notation does (as with |v| < 1e-4)
       - **Fail-safe (unverified branches):** a value that is negative, has 0 < |v| < 0.0001, has |v| ≥ 1e10, or would render in scientific notation is **not written**. The file **fails for review** with the cell address and value kind (`excel_general_unverified_branch`). This stays until those branches are checked in real Excel and the fail-safe is lifted by a recorded decision.
     - `id_text` (always text, leading zeros kept)

     Calculation and validation always use the **stored** value. Only the output string uses the declared format.
  6. Write the CSV per the spec's `csv:` block (for F1/F3: UTF-8 **with BOM**, **CRLF**, `QUOTE_MINIMAL`, with a trailing CRLF). Write the source map: for each CSV cell, the Excel cell address. Context and report fields point at the cell they came from.
  7. Record the engine's own built-in checks (block sums vs totals, required fields, parseability) in a `convert_report.json`. The validator re-checks all of these independently.
  8. **Reference comparison (the first golden test).** When the spec links a reference and a reference file with the matching name exists, `cli compare` diffs our CSV against it byte for byte. It first reports **"reference has N trailing empty rows"** as a separate line, then compares the rest. The result is either `IDENTICAL`, or a full list of differences: byte-level (BOM, line endings, padding) and row/cell-level (row number, column, ours vs theirs). It is written to `output/reference_diff/`.
- **Acceptance:**
  - F3: all 3 files are **byte-identical** to the reference.
  - F1: both files are byte-identical once the separately reported trailing empty rows (2,190 / 2,045) are set aside.
  - F2: a diagnostic diff report only (2.7); no identity target.
  - The source map covers 100% of CSV cells.
  - Under 1 s for F1 (about 4.5k rows).
  - Unit tests cover each converter: AM/PM edge cases 12:00 AM and 12:00 PM, 2-digit years, the Excel General rounding edge cases (half-up, 11-character width, integers, values ≥ 10), leading zeros, verbatim versus trimmed text, embedded commas, quotes and newlines.
- **You decide:** review the reference-diff reports. F1 and F3 become golden on approval.

### Step 4: Independent validator and certificate
- **Purpose:** prove each CSV without trusting the engine.
- **Files:** `src/validator/*`, `cli validate <xlsx> <csv>`. **Rule:** `validator` must not import `converter`. This is enforced by a test that parses imports, and the validator gets its own normalisers.
- **Readers:**
  - values via `python-calamine`
  - structure (formulas, cached values, error cells, hidden rows/cols, merges, `date1904`, sheet visibility) via its own `zipfile` + `xml.etree` scan
  - CSV via strict UTF-8 decode (`errors="strict"`) + `csv.reader`, checking the column count on every row
- **Checks:**
  1. CSV validity: UTF-8, exact approved header, equal column count, no blank lines.
  2. CSV → Excel: every value equals its source cell after normalisation.
  3. Excel → CSV: every non-empty cell is source-mapped or excluded by a *named* spec rule. Leftovers must be 0, and any leftover is listed with its cell address.
  4. Control totals:
     - row count
     - block count = distinct block keys
     - per-numeric-column sums (CSV vs Excel data cells)
     - the report's own totals (F1 `Totals:` at 1e-9, summed over **all** block rows including excluded ones; F2 Daily Totals at 0.005)
     - distinct-value sets for categorical columns
  5. Number formatting (F1 Duration): the CSV value equals the stored value formatted by the validator's **own** `excel_general` (in `validator/normalise.py`, not imported from the converter), and |csv − stored| ≤ half a unit of the last written digit. The validator applies the same fail-safe independently: any stored value in an unverified branch (negative, 0 < |v| < 0.0001, |v| ≥ 1e10, or scientific) fails the file with its cell address, even if the CSV string looks plausible.
  6. Time order: End < Start is overnight and valid (no end date is inferred). The check fails on End == Start for a non-zero activity, or on unparseable values.
  7. Excel traps:
     - **fail:**
       - formulas without cached values
       - error cells
       - **hidden rows or columns that contain data** (until Q14 is decided)
     - **list only:**
       - hidden rows/cols that are empty
       - other sheets (processed or declared ignored)
       - date system
       - merges count
       - long numeric IDs (> 15 digits) stored as numbers
  8. Source totals: on a mismatch the whole file fails. It can be published only with a **recorded waiver** in `config/waivers/<spec>.yaml`, which records file SHA-256, check, block/row, who, when and why. The waiver is copied into the certificate. A block is never dropped to make a file pass.
- **Certificate JSON:**
  - source path and SHA-256, CSV and source map SHA-256s
  - spec name, version, approver, approval date
  - engine and validator versions
  - counts, every check with pass/fail and details, intentional exclusions by rule with counts (for example `day_off`, `orphan_agent_header`, `Records Merge Activity`), waivers applied, the reference-comparison result, timing
- **Optional:** a highlighted `.xlsx` copy in `output/…` (green = in CSV, grey = excluded by rule, red = leftover).
- **Acceptance:**
  - All 9 files produce a certificate. Expected:
    - the F1 and F3 files pass
    - `Schedules 112526-120126` fails on the Daily Totals mismatch at row 7013, unless a waiver is recorded
    - the F2 files are certified only after the F2 spec is approved
  - Mutation tests on synthetic fixtures each fail with the exact cell: change one CSV value, drop a row, add a row, swap two columns, delete a source row's mapping.
  - **Validator unit-test placeholders** (filled in Step 4):
    1. calamine returns a `date` (not a `datetime`) for a Start **or** End time of exactly midnight. Normalise it to datetime 00:00. Seen in 423–713 Start and 513–875 End cells per F2 file. Missing this silently drops rows: it caused two counting errors in the inspection scripts.
    2. `excel_general` fail-safe: negatives, 0 < |v| < 0.0001, |v| ≥ 1e10, scientific → FAIL with the cell address.
    3. Empty-string cells (`''`) count as empty in the leftover check.
    4. F1 block totals are summed over all rows, including `records_merge_activity` rows.
    5. A hidden row with data → FAIL; a hidden empty row → listed only.
- **You decide:** tolerance values; who may sign waivers.

### Step 5: Batch runner
- **Purpose:** process a root folder end to end.
- **Files:** `src/batch/*`, `cli run <root> [--dry-run] [--workers N] [--client X]`.
- **Stages:**
  1. **Discover:** recursive scan of `.xlsx`/`.xlsm`/`.xls`; SHA-256; fingerprint.
  2. **Group:** group files into families, matching against approved specs.
  3. **Unknown families:** send these to `needs_layout/` (and to Step 6 drafting if enabled).
  4. **Gate:** a family without an approved spec plus golden sample is not processed.
  5. **Convert and validate:** convert, then validate, in parallel (`ProcessPoolExecutor`, one file per task).
  6. **Publish:** write the CSV, source map and certificate atomically (temp file + rename) only if every check passes. Otherwise write `failed/…/reason.json`.
  7. **Summary:** write the run summary.
- **Manifest:** keyed on (source SHA-256, spec name@version). An identical file with the same spec version is skipped, while a new spec version triggers reprocessing. A renamed but identical file is detected as a duplicate.
- **Dry run:** discover + fingerprint + plan only, with no writes except the summary.
- **Acceptance:**
  - `cli run Raw/` gives 9 files in 3 families, with the published/failed split per Step 4.
  - A re-run gives 9 skipped.
  - Touching a spec version reprocesses that family only.
  - Nothing is written under `Raw/` (test: hash the whole input tree before and after).
- **You decide:** worker count; whether `needs_layout/` gets copies or pointers.

### Step 6: AI spec drafting (qwen3:14b) and approval workflow
- **Purpose:** draft specs for *new* families only. The model never sees whole files, never edits data, and never runs on daily files.
- **Files:** `src/ai/{preview,draft_spec}.py`, prompt template in `config/prompts/draft_spec.md`, `cli draft <file>`, `cli approve <spec> --by <name>`.
- **Preview:** the first about 60 non-empty rows, as `row | col=value` (as in section 2), plus type tags (`<datetime>`, `<num>`) and merges. Values are truncated to about 40 characters. There is an optional `--mask` that swaps letters and digits in non-label cells for shape tokens, which keeps names out of the prompt even locally.
- **Ollama call:** `POST /api/chat` with:
  - `model: qwen3:14b`, `stream: false`
  - `format: <spec JSON Schema>`
  - `options: {temperature: 0, seed: 42, num_ctx: 16384}` (configurable; the preview is estimated at well under 8k tokens)
  - `think: false` by default (configurable)

  The timeout is configurable.
- **Loop:**
  1. Parse the JSON.
  2. Validate against the schema.
  3. Compile the regexes.
  4. Dry-run the engine on the *sample file only*.
  5. Run the validator.
  6. On any error, feed back the concise error list (for example "leftover cells: B5 'Date Range: …' not covered") for up to N = 3 retries.
  7. Save as `status: draft` with a `drafted_by: qwen3:14b` note, along with the sample CSV, certificate and highlight copy, for review.

  Errors: Ollama is not running or the model is missing, so a clear message is shown and the file stays in `needs_layout`.
- **Approval:** `cli approve` sets `status: approved`, `approved_by`, `approved_on` and `version`. It freezes the sample CSV as golden (`output/golden/<spec>/<version>/`). It refuses to run if the sample certificate has any failure.
- **Acceptance:**
  - With F1/F2/F3 specs temporarily hidden, drafting reproduces a working spec for each family within N retries, measured as leftover = 0 and totals passing on the sample. Record which families succeed. This is an evaluation, not a hard gate.
  - With Ollama stopped, the command shows the clear message.
  - Daily runs make zero Ollama calls (asserted in a test via a mocked client).
- **You decide:** whether masking is on by default; N retries; who may approve.

### Step 7: Tests and performance
- **Unit tests:** converters, spans, classifier, context/continuation, writer quoting, validator normalisers, certificate schema.
- **Reference golden tests (first golden test):**
  - For each file in `reference/` with a matching raw file, convert the raw file and compare the result with the reference byte for byte.
  - The test passes on `IDENTICAL`, after the trailing empty rows the reference may have are reported separately (F1: 2,190 / 2,045). Any other difference fails the test and is listed.
  - The F2 reference is not a golden target. It gets a diagnostic report only.
- **`excel_general` tests:**
  - every Duration value in both F1 references (5,763 values)
  - edge cases: 0, 1, 10.5, 0.000277778, values < 1e-4 (scientific), values ≥ 1e10 and ≥ 1e11, negatives
  - the same cases run against the validator's separate implementation, plus the "≤ half a unit of the last written digit" bound

  The scientific and negative cases are marked *model, unverified*. While the fail-safe is active, the tests assert that the converter **refuses** these values and the validator **fails** the file. Each test checks the cell address in the error, for -1.5, 0.00005, 1e10, 1.5e11 and a value just under 0.0001. The formatting function itself is still tested against the model, ready for when the branches are verified.
  - Any other difference fails the test and lists all of them.
- **Golden tests (families without a reference):** re-convert the approved sample and compare it byte for byte with `output/golden/`.
- **Data location:** reference and golden files are client data and stay in git-ignored folders. The tests skip when the files are absent.
- **CI-safe tests:** these use synthetic fixtures built by `tests/make_fixtures.py` that mimic each family's structure and the reference byte format (BOM, CRLF).
- **Failure-case fixtures (synthetic):**
  - a broken totals row
  - an unknown layout
  - a bad time string
  - a hidden data row (must fail)
  - a hidden empty row (must pass and be listed)
  - a waiver present versus absent for a totals mismatch
  - a start or end time exactly at midnight (read as a date): placeholder **validator unit test**. calamine returns a bare `date` for an F2 Start or End time of exactly 00:00 (up to 713 Start and 875 End cells per file). The validator's normaliser must treat it as datetime 00:00, so these rows are neither reported as unparseable nor dropped.
  - a formula with no cached value
  - an error cell
  - a second sheet
  - a 1904 date system
  - a long numeric ID
  - an orphan or continuation block
  - an overnight time
  - an `Off` row
- **Performance:** about 1 s per 3,000 data rows, convert + validate, on this machine. Expected: F1 well under 1 s; F2 largest file under about 15 s.
- **Acceptance:** all tests pass; the timing table is recorded in the run summary.

### Step 8: README, runbook and demo
- **Files:**
  - `docs/RUNBOOK.md`: daily run, adding a client, handling `needs_layout` and `failed`, approving a spec, reading a certificate
  - a README section
  - `scripts/demo.sh`: doctor → profile → run on `Raw/` → show a certificate → show a failure
- **Acceptance:** a new person can follow the runbook from a clean clone (with data supplied separately) to a certified CSV.

### Use case 6: data cleansing (steps UC6-1 to UC6-4)

These steps are built one at a time, with a stop for approval after each. They apply to every step:

- approved F1/F3 outputs stay byte-identical;
- the converter and the validator stay independent;
- every rule is named and recorded in the certificate;
- no client data goes in tracked files, and nothing is committed;
- all tests pass at each stop, with screenshots for UI steps.

#### Step UC6-1: Record-level exceptions (highest priority)

**Status: approved (2026-12-10) with changes, which are built:** the exceptions file holds actual values and key fields
(amendment 48), real-data tests check the approved samples only plus a reviewed data-safety allow-list (49),
grouped reason.md (50) and the `report_date_consistency` check (51). See [exceptions.md](exceptions.md). Tests:
`tests/test_exceptions.py` (17), `tests/test_report_dates.py` (7). F1/F3 outputs are unchanged (no `records:` section,
so `fail_file`).

- **EDL option** (a client decision):

  ```yaml
  records:
    on_invalid_record: fail_file | quarantine   # default fail_file: today's behaviour
    max_exception_share: 0.05                   # required with quarantine
  ```

  F1 and F3 stay `fail_file` (their EDLs have no `records:` section).
- **Record-level issues only** can be quarantined:
  - `required_empty`: a required output value is empty;
  - `unmapped_value`: the value is not in the mapping table;
  - `unparseable_value`: a date, number or time in one row cannot be read.

  These problems **always fail the whole file**: layout, totals, report-date consistency, empty blocks, structure, traps, and any other check.
- **With `quarantine`:**
  - Good rows go to the CSV.
  - Each bad row goes to `<csv stem>.exceptions.csv`, one line per issue, with: source row, column, cell, issue kind, the actual source value, the row's key fields (`output.record_keys`), reason and suggested action (amendment 48).
  - The convert report and the certificate get an `exceptions` section: rows, issues, counts by kind, share, maximum, file and SHA-256.
  - The run status is `published_with_exceptions`. Exit code 4 means "published with exceptions" (1 and 3 take precedence).
  - `_ready.json` shows the exception count and file for each CSV.
  - If the share of quarantined data rows is above `max_exception_share`, the whole file fails.
- **Validator** (its own code):
  - Every non-empty cell is exactly one of `mapped | structure | dropped_by_design | quarantined`.
  - Each quarantined row must really fail the issue it claims, re-derived by the validator.
  - Each quarantined row has at least one issue.
  - The CSV contains no quarantined row.
  - CSV rows = data rows − quarantined rows = report rows.
  - The counts match the report, and the share is within the EDL maximum.
  - With `fail_file`, any exceptions file or section is a failure.
- **After a fix** (e.g. a mapping is added):
  - the file is reprocessed (the conversion fingerprint changed);
  - the exceptions shrink;
  - the old CSV and its exceptions file go to `superseded/`.
- **Demo:**
  - Client 3 gets its own layout and an EDL with `quarantine`, maximum 0.05.
  - A 40-row file with one blank and one unmapped customer ID is published with 2 exceptions (2/40 = 0.05).
- **Tests:**
  - engine and validator on the demo;
  - threshold reached and exceeded;
  - file-level problems still fail;
  - `fail_file` is unchanged;
  - mutations: a quarantined row also in the CSV; a missing exception; wrong counts; a wrong issue kind; the threshold.

#### Step UC6-2: Issue scan (read-only, before cleansing)

- **`cli scan <file>`** and a dashboard view. Per output column, they give counts and examples of each issue kind:
  - extra or irregular spaces;
  - inconsistent case;
  - the date formats found;
  - currency symbols and thousands separators;
  - negatives in parentheses;
  - blanks in required columns;
  - values not in the mapping table.

  For each, they name the chain rule that fixes it, or say "needs review".
- **Values:** shown locally in the UI only; reason files stay shape-only.

**Status: built, awaiting approval.** See [issue_scan.md](issue_scan.md). `src/converter/scan.py` reads the file through
the converter (a dry run into a throwaway temp folder, with a read-only observer), so it sees exactly the cells a run
converts; nothing is written. `cli scan <file> [--json] [--show-values]` (shapes by default) and the dashboard page
**Issue scan** (values, local). Tests: `tests/test_scan.py` (9). **Approved with one change** (statuses against the
EDL: fixed / info / needs review, amendment 52); the change is built.

#### Step UC6-3: Cleansing page (dashboard)

One page follows the use-case journey:

1. files with issues;
2. issue scan;
3. proposed corrections (rule → count);
4. run and approve;
5. before → after table (per column, sample rows);
6. exceptions list, with actions (Mappings, retry);
7. **Confirm cleansing complete** (audited), with downloads of the cleaned CSV and the exceptions file.

**Status: built, awaiting approval.** See [cleansing.md](cleansing.md) and amendment 53. Page **Cleansing**
(`src/dashboard/pages/14_Transformation_Cleansing.py`); "Approve cleansing" waits for UC6-4. Tests:
`tests/test_cleansing.py` (5: AppTest end to end on Demo Client 3; the scan stored by every run, amendment 54). Screenshots per step:
`screenshots/cleansing/cleansing_*.png`.

#### Step UC6-4: Optional per-file approval

- **EDL/layout option** `cleansing_approval: automatic | per_file` (default `automatic`).
- **With `per_file`:**
  - files stop at "awaiting cleansing approval", showing the proposed corrections;
  - the analyst approves in the Cleansing page (name and tick, audited);
  - then the file is published.

**Status: built, awaiting approval.** The option is `cleansing: {approval: per_file}` (EDL; a layout may override
it). See amendments 55–57 and [cleansing.md](cleansing.md#per-file-cleansing-approval-uc6-4). Tests:
`tests/test_cleansing_approval.py` (6). Screenshots: `screenshots/cleansing/approval_*.png`.

**Superseded by UC7-4 (2026-12-11).** UC6-4 and the use case 7 release confirmation become ONE release gate; there
are never two approvals for one file. UC7-4 adapts what is built here (see below).

### Use case 7: automated quality assurance (steps UC7-1 to UC7-4)

What exists: every run validates every file, only PASSED files are published, failures go to `failed/` with
reason.md, exceptions are quarantined per EDL. What is missing is the analyst's QA journey: one place to see the QA
result of every file (failed ones too), re-run QA without converting again, route a failure to someone, and an
optional release confirmation.

Same rules as use case 6 for every step: approved F1/F3 outputs stay byte-identical; converter and validator stay
independent; no client data in tracked files, certificates, summaries or reason.md (shape-only); nothing is
committed; every action carries a name (default: the OS user name) and is audited. Each step stops for approval with
its tests (AppTest + unit), the full suite and the Python 3.11 suite run and reported, and screenshots for UI steps.

#### Step UC7-1: QA page (dashboard)

- **List:** one row per processed file, from the manifest's latest record per source file: published,
  published_with_exceptions, failed, awaiting release (UC7-4; today `awaiting_cleansing_approval`). Columns: client,
  file, run, PASS/FAIL (certificate result; "no certificate" when the conversion stopped before validation), failed
  checks (names), warnings (count), exceptions (rows), release status. Filters: client, result.
- **Detail view for any file**, failed ones too (the certificate is read from wherever the file's outputs are:
  published folder, `failed/`, `awaiting_cleansing/`, `dryrun/`):
  - **QA summary in the use case's shape:**
    | Validation rule | Result |
    | --- | --- |
    | Expected record count | data rows in the source (`control_totals`: data-rule rows) |
    | Actual record count | CSV rows + quarantined rows, and whether they equal the expected count |
    | Required fields | each `required_fields` check and the EDL required columns: all present / n missing |
    | Uniqueness key | EDL `uniqueness_key` columns: no duplicates / n repeated / not defined |
    | Numeric fields | EDL number columns: valid / n invalid (from `edl_conformance`, `conversions`, sums) |
    | Business rules | each spec check and EDL business rule by name: pass / fail (+ count) |
    | Overall | PASSED / FAILED, failed checks by name |
  - then the full certificate check table (status, failures, warnings), the failing cells (row, column, problem;
    shapes unless the local view reads values like the other pages) and the exceptions file if any.
- **Download** the QA summary as .md and .xlsx, shape-only (counts, check names, row/column positions; no values).
- **Code:** the summary is built by one function (`src/batch/qa.py`, reads certificate + convert report only, no
  converter/validator imports in the UI); `cli qa <file> [--json] [--md PATH] [--xlsx PATH]` uses the same function.
- **Tests:** unit tests of the summary on demo certificates (passed, failed, with exceptions, no certificate);
  AppTest of the page (list, detail of a failed file, downloads); data-safety scan of the exported summary.

**Status: approved (2026-12-11).** Change built with UC7-2: the actual record count reads "CSV rows + quarantined rows" (e.g. `40 = 38 CSV rows + 2 quarantined rows`) in the page, CLI and exports.
`src/batch/qa.py` (summary, .md/.xlsx export), `cli qa [<file>] [--list]
[--json] [--md P] [--xlsx P]`, dashboard page **Transformation QA** (`src/dashboard/pages/3_Transformation_QA.py`,
between Run and Results; reads through `cli qa --json`, so the UI still imports no batch code). Expected count = the
source's data rows (`exceptions.data_rows`, else `control_totals.data_rule_rows`); actual = CSV rows + quarantined.
Required fields = the larger of the layout's required-field failures and the validator's (`csv_to_excel`,
`edl_conformance` kind `required`). A file whose conversion stopped gets an extra row **Conversion** (error count only;
the convert report's error strings can hold values and are never read). The failed file's reason.md is shown in the
detail. Tests: `tests/test_qa.py` (9). Screenshots: `screenshots/qa/qa_0*.png`.

#### Step UC7-2: Re-run QA

- **"Re-run QA"** button on the detail view: runs `cli validate` on the file's existing outputs (no re-conversion)
  and writes the new certificate as a new version (`<stem>.certificate.v<N>.json`; the latest is the certificate),
  audited `qa_rerun` (who, file, result, version).
- **Disabled**, with the reason, when an output is missing, the source file's SHA-256 differs from the manifest, or a
  run holds the lock.
- **Tests:** re-run on a published, a failed and an exceptions file; a tampered CSV gives FAILED; source changed and
  outputs missing → refused; audit row written; F1/F3 published files unchanged.

**Status: built, awaiting approval.** `src/batch/qa_rerun.py`, `cli qa-rerun <file> [--check] [--json] [--by NAME]`,
a **Re-run QA** section on the QA page (versions table, the reason when it is disabled). The validator runs on the
source workbook and the outputs already written, wherever they are (published, `failed/`, `awaiting_cleansing/`); the
first re-run keeps the run's certificate as `v1`; `<stem>.certificate.json` is always the latest. The manifest is not
changed (it records runs); a FAILED re-run of a published file does not unpublish it: the QA page shows FAILED with
release "released" (routing it is UC7-3, gating it UC7-4). Refused (audited `refused`) when the record or an output
the convert report names is missing, the source is gone or its SHA-256 differs, the layout version, EDL version or
conversion fingerprint (chains, mapping tables) changed, or a run holds the lock. Tests: `tests/test_qa_rerun.py`
(13). Screenshots: `screenshots/qa/qa_rerun_0*.png`.

Also in this step: tests no longer depend on git-ignored files. `test_time_24h` end-to-end runs twice, on a temp copy
of the layout and EDL: with a SYNTHETIC allowed-values file (pass) and without one (the documented `warn`, only
`values_file_missing`). The 3.11 suite now runs on a copy of exactly what git would keep (`git ls-files -co
--exclude-standard`); no other test needed a git-ignored file.

#### Step UC7-3: Route for correction

- On failed and published-with-exceptions files: **assign to** (name), **note**, **status** open | in progress |
  fixed | won't fix. Stored in a new `qa_items` table in `transform.db` (file, source SHA-256, run, assignee, status,
  note, created/updated by and at). Written by a new `cli qa-assign` (the UI never writes the DB itself).
- Shown on the QA page (list column + detail form) and on the Failures page.
- Every change is audited (`qa_assign`). When the file is re-run (or QA re-run) and passes, its open item closes
  automatically with status fixed, audited `qa_auto_close` (by the run's name).
- **Notifications are out of scope.** Production: integrate with ServiceNow (create/update an incident per item,
  close it on pass).
- **Tests:** create/update/close; auto-close on pass; no auto-close on a second failure; audit rows; Failures page
  shows the item.

#### Step UC7-4: Release gate (replaces UC6-4)

- **EDL option** `release: automatic | confirm` (default `automatic`: unchanged behaviour). Replaces
  `cleansing: {approval: per_file}`; the old key is read as `release: confirm` with a deprecation warning, and the
  demo and docs move to the new key. A layout may override it, as today.
- **`confirm`:** after PASSED (with or without exceptions) the file waits as **awaiting release** (status
  `awaiting_release`, folder `awaiting_release/`; renamed from `awaiting_cleansing_approval` /
  `awaiting_cleansing/`, existing held files are still found). Attention, exit 3, as today.
- **One review screen** (the QA page detail, also linked from Cleansing): cleansing results (before → after,
  exceptions) and the QA summary (UC7-1). **Confirm and release** (name + tick) or `cli release <file>` publishes
  exactly the validated outputs. Audited `release_confirmed` (renamed from `approve_cleansing`).
- **Refused, file must be re-run,** when: any held output's SHA-256 differs from the run's record (all files, not
  only the CSV as today); the source file changed; the layout, EDL or a mapping table/chain changed (version or
  conversion fingerprint, as today); a run holds the lock. `cli approve-cleansing` stays as an alias of `cli release`.
- **Demo:** one demo client with `release: confirm`, AMOUNT `decimals: 0` and dates MM/DD/YYYY, matching the use
  case 6 samples: Demo Client 4 (built in UC6-4, amendment 57) moves to the new key.
- **Confirmed requirements (2026-12-11):** the gate checks the SHA-256 of ALL held files against the run's record (certificate versions written by a QA re-run are recorded too, so a re-run does not block the release) and that the source file is unchanged, and the review screen shows the QA summary.
- **Tests:** UC6-4's tests adapted to the new names; hashes of every released file equal the validated ones; each
  refusal (output, source, layout, EDL, mapping, lock); old key still works; F1/F3 unchanged (`automatic`).

### Layout Builder (steps LB-1 to LB-8)

A new report layout is drafted automatically, tested on every sample file and handed to a person for approval. The
architecture is decided and generic: no client-specific code; every client is described only by configuration
(feeds, EDL, layout, mapping tables). Feasibility analysis: [LAYOUT_BUILDER_FEASIBILITY.md](LAYOUT_BUILDER_FEASIBILITY.md).

**Flow.**

1. A new file with no approved layout is `needs_layout`. A background builder drafts a layout for it automatically.
2. The EDL is picked automatically per client: the client's feeds map a file-name pattern to an EDL. No analyst
   selection.
3. **Main path: rules.** A structure detector classifies the report's rows and header spans; an EDL mapper links
   every EDL column to its source. Code (never AI) chooses every conversion from the EDL and the values.
4. **Fallback: AI repair mode.** Used only when the rules path cannot finish (unmapped EDL columns, unclassified
   rows, a failed test run). It receives the rules draft and the unresolved items, and returns only the missing
   pieces. The provider comes from settings (decided after the Claude test). Data sent to it is masked.
5. Both paths produce the same draft form → the existing compiler → a layout with status `draft` → a test run on all
   sample files → the read-only Layout Builder page → the existing Approve page (a person approves).
6. If both paths fail, the file stays `needs_layout` and is shown as "Needs an engineer", with the reasons.

**Answer key for the later steps.** The rules path must reproduce the approved layouts from the sample files and the
EDL alone, with identical output: Centene F3 first, then Ally F1 and the demo layouts.

Same rules as use cases 6 and 7 for every step: approved F1/F3/demo outputs stay byte-identical; the daily run is
unchanged until LB-5 wires the builder in; no client data in tracked files; nothing is committed. Each step stops
for approval with its tests, the full suite and the Python 3.11 suite run and reported.

| Step | What |
|---|---|
| LB-1 | EDL resolver + client feeds + EDL import |
| LB-2 | Structure detector + EDL mapper + conversion chooser → draft form |
| LB-3 | Compiler additions + test run on all sample files |
| LB-4 | Draft into config/specs + approval without golden references (reference role `sample`) |
| LB-5 | Background builder job |
| LB-6 | Read-only Layout Builder page |
| LB-7 | AI repair fallback: **DEFERRED** (see "Decisions after LB-6") |
| LB-8 | Unsupported-shape detection, then new rule types: **DEFERRED** (see "Decisions after LB-6") |

#### Step LB-1: EDL resolver, client feeds, EDL import

- **Client feeds** (`config/clients.yaml`, `feeds: [{name, file_regex, edl}]` per client; schema
  `config/clients.schema.json`; loader `src/builder/feeds.py`). Filled for every existing client from its current
  layouts. Validation: each regex compiles; each feed's EDL exists and lists the client (`identity.client` /
  `identity.clients`); two feeds of one client must not both match the same file names (overlaps are reported).
- **EDL resolver** (`src/builder/edl_resolve.py`, pure, no AI; `cli edl-resolve <file> [--json]`): exactly one feed
  matches → its EDL (it must load); none matches and the client has exactly one EDL and no feeds → that EDL, with the
  warning `edl_by_elimination`; none → `no_edl_for_feed`; several → `ambiguous_edl` (candidates listed). Result:
  client, feed, EDL name, version, status (inferred/confirmed), or the reason.
- **Client EDL workbook**, one canonical format used both ways ([edl/workbook_format.md](edl/workbook_format.md)):
  `cli edl-export` writes it; `cli edl-import <xlsx> --client <c> --name <edl_name> [--confirmed-by <name>]
  [--out <path>]` reads it into an EDL YAML that is valid against the schema. Never guesses: what it cannot translate
  goes to a "needs manual input" list, printed and written into the YAML as `open_items`; an EDL with open items
  cannot be loaded or linked to a layout until they are resolved. Mapping tables named in the workbook are imported
  from the workbook's folder into the mappings folder (versioned) or listed as missing. An existing EDL is never
  overwritten unless `--replace` (then it becomes a new version; the old one goes to `history/`).
- `src/builder/` is import-isolated: `src/batch`, `src/converter` and `src/validator` never import it (test).
  Nothing in the daily run uses the resolver yet (LB-5).
- **Tests:** resolve every Centene file in Raw/ (approved and newer), one Ally activities file and the demo files;
  synthetic no-match, ambiguous and elimination cases; feeds validation errors; export → import round trip for every
  existing EDL (equivalent YAML); broken workbooks (clear errors, nothing written); the Bluepeak workbook, when present
  in the project root, is imported to a temporary path and its open items reported (informational).

#### Step LB-2: rules path → draft form (no AI)

- **Structure detector** (`src/builder/detect.py`): every Excel row of every sample of the family gets a type
  (title, report field, header, repeated header, block start, block field, data, totals, exclusion, noise, blank)
  with a confidence and the evidence (labels and counts only, never cell values). It finds the header spans and the
  column each span's values are in, the block level (start label, key field, continuation, orphan headers as page
  breaks), report and block lines with their field shapes, and the data-row conditions. Totals rows are confirmed
  only by sums of the block (with or without the excluded rows) or by a stated row count. A block header with no rows
  whose key differs from both neighbours is an anomaly (an empty block), not an orphan. Unsupported shapes (two-row
  headings, dates across columns, several sheets with data, no header row) are reported and nothing is drafted.
- **EDL mapper** (`src/builder/edl_map.py`): each EDL column → a header column (label + occurrence) or a line field,
  from the labels quoted in the EDL's source text (with ordinals), else from the same words or a strict abbreviation
  of the name; the field of a line is chosen by the EDL type; trimming is decided by the EDL's observed pattern;
  fill_down when values are only on each block's first data row. The EDL's excluded rows are found in the samples
  and turned into conditions that match no data row. Everything else is dropped ("not in the client's EDL"). Checks:
  block totals from confirmed totals, row sums and time order from the EDL's business checks; the uniqueness key is
  left to the validator (edl_conformance). Anything not resolved with confidence is listed as unresolved.
- **Conversion chooser** (`src/builder/chains.py`): an existing named chain that reads every sample value and writes
  values that meet the EDL column (a mapped column only through a chain that uses its mapping table); otherwise a
  derived chain (date/time input formats, number step with the EDL decimals and rounding, Excel General display,
  text case/trim). Values no rule reads make the column unresolved.
- **Draft form + compile** (`src/builder/to_form.py`; `cli layout-draft <files...> --rules [--json] --out <scratch>
  [--clients] [--client] [--edl]`): emits the existing draft form, compiles it with the existing compiler, links the
  layout to its EDL (csv rules, required columns, feed, output file name) and writes form.json, the draft layout
  (status draft), rows.json and result.json into the scratch folder only; `--out` under config/ or a data folder is
  refused. If anything is unresolved, unsupported or odd, no layout is written ("needs an engineer").
- **Acceptance (answer key):** the drafted layouts for the Centene (3 approved files), Ally activities (2) and demo
  client 1 reproduce the approved layouts: same row types per Excel row, same sources and chains for every EDL
  column, byte-identical CSVs, identical source maps, validator PASSED. Demo client 2 (renamed headings) leaves the
  two columns without a matching heading unresolved. The edited Centene files are not drafted (empty agent blocks).
- **Not expressible in the draft form yet (LB-3):** a required-fields layout check, report-date consistency, a
  second time-order check the EDL does not list, a row-count check on a totals line. (Done in LB-3.)

#### Step LB-3: compiler additions, default safety checks, test run

- **Form / compiler / engine / validator:** `required_fields` and `report_date_consistency` in the draft form (range
  variant, and a single-date variant: every data date equals the report date field; data dates read with a list of
  formats); report-level grand totals (totals level `(report)` in the form, level `report` in the layout, exactly
  one such row per file); row-count totals (`count` on block_totals: the number in the totals line's count cell
  equals the block's data rows); a tolerance per check (from the EDL's `tolerance`, workbook column **Tolerance**);
  totals sums read text numbers the way the conversions do (currency, thousands separators, parentheses, minus), in
  the engine and, independently, in the validator; `origin` on every check (`default_safety_check`,
  `edl_business_check`, `layout`).
- **Default safety checks** (every draft, whatever the EDL lists): required values for the EDL's required columns;
  report-date consistency whenever a report date field is detected and the samples' data dates agree with it; a
  totals check for every totals line confirmed by sums or a row count. An EDL check of the same kind is linked
  (origin `edl_business_check`, with its tolerance); an EDL totals check whose line is not found, or an EDL
  report-date check with no report date field, is unresolved.
- **Totals confirmation:** a totals line is confirmed when at least 75% of its rows add up (block scope, or report
  scope for a grand total), within the EDL tolerance; rows that do not are listed as data problems.
- **Conversions:** a column with an EDL mapping table gets an inline chain through that table when no named chain
  uses it (key normalisation strictest first, the table's current version, an unknown code fails). When the EDL
  quarantines bad records, a chain may leave values it cannot write if they stay within the EDL limit in every
  file; they are listed as expected record exceptions. A required column empty on a few rows within the limit is
  read as record exceptions, not fill-down.
- **Test run** (`src/builder/testrun.py`; runs after every successful `layout-draft` unless `--no-test-run`;
  `--reference DIR` for reference CSVs): the draft runs on ALL sample files (dry run, validator incl. EDL
  conformance, issue scan, reference comparison by output name, and `<stem>.exceptions_expected.csv` when present).
  Each problem is classed: **layout** (unclassified rows, leftovers, an EDL format error the layout causes, an
  engine error, a reference that differs) → the draft is not proposed; **data** (a totals row that does not add up,
  duplicate keys, record exceptions, data dates that disagree with the report date) → reported per file, the draft
  can be proposed; **file** (structure the detector cannot explain, e.g. empty blocks) → the file is left out of the
  draft's basis and listed. result.json has one entry per sample file with its outcome and class, and `proposed`.
- **Layout change:** a family whose client, feed and EDL match an existing layout (config/specs, or a folder given
  with `--compare-with`) but whose fingerprint differs is labelled "layout change vs <layout> vN": same layout name,
  version N+1, with the headings added, removed and renamed. It is never a brand-new layout.
- **Acceptance:** Centene, Ally and demo client 1 drafts stay byte-identical (CSV, row ledger, source map) and now
  carry the approved layouts' checks (Centene's second time-order check is not in the EDL, so it is not drafted). A
  synthetic test client covers every addition. A test client's pack (outside the repository) drafted end to end:
  clean file identical to the expected CSV; record exceptions equal to the expected list; a totals mismatch and a
  duplicate key reported as data problems; a later file with an added column labelled a layout change.

#### Step LB-4: drafts into config, approval without golden references

- **Checks first.** The approved layouts' certificates were re-made with the LB-3 engine and validator: every file
  PASSED with the same checks and CSV hashes, and no field was added to the certificate or the convert report.
  - *Fill-down rule* (mapper; never a silent fill): a column is filled down ONLY when, in every block of every
    sample, its value is on the block's first data row (a page-break continuation carries it on) and every later
    data row of the block is empty, with at least one block of two or more rows. Any other empty cell is a missing
    value: for a required column a record exception (EDL quarantine, within the limit) or a failed file (EDL
    fail_file, or above the limit); for an optional column an empty field. The engine fills only within the same
    block, never from the block above.
  - *Exceptions file:* an empty required value names its cell (the span's first column on that row); fail_file
    layouts are unchanged.
  - *Default safety check:* a time-order check for every mapped start/end time-column pair (names that differ only
    in a start/end word); End == Start is a warning; End < Start is allowed as overnight when the EDL mentions
    overnight for the pair or the samples show it.
- **Write** (`cli layout-draft ... --write [--output <dashboard output folder>]`; `src/builder/write_draft.py`):
  only a proposed draft (test run: no layout problem) is written, as `config/specs/<client>_<feed>.yaml`, status
  draft, empty approval, `drafted_by: {path: rules, by, at, edl, edl_version, samples, left_out, result,
  layout_change, test_run}`; the builder's result.json (+ form, rows) goes to `config/builder/<layout>/v<N>/`
  (git-ignored). The layout is then dry-run on every sample file into the output folder, with certificates. One
  guard (`ensure_never_approved`) checks every write: the builder can never write an approved layout (test).
- **Versions:** a layout change is written as a new version of the same layout (`<layout>.v<N>.yaml`). Versions
  coexist, each matched by its own fingerprint, until a person retires the old one: `cli layout-retire <file stem>
  --by <name> [--reason]` or the Approve page (status `retired`, a `retired:` line; audited). A retired version
  matches no file and never runs; only a version with a newer, live version can be retired. Batch lookups use the
  layout name AND the version recorded for each file (`SpecIndex`).
- **Approval by sample** (no golden reference; the same rule for hand-written layouts; `cli approve <layout>
  --reviewed`, or the Approve page's tick): over the latest dry run of this version, at least one sample file fully
  PASSED (no problem, EDL conformance pass); no layout problem on any sample file; data and file problems are
  listed and recorded in approval.json; the approver is named and confirmed "I have reviewed the output". The fully
  passing files are frozen as the golden sample. `cli approve <layout> --check` prints the review as JSON.
  An EDL with status inferred is allowed for the POC with a clear warning. **Production: a confirmed EDL is
  required for approval.**
- **Approve page:** a builder draft shows its path (rules), the test-run outcome per sample file (pass / data /
  file problem), the checks with their origin (default safety check / EDL business check / layout), and "layout
  change vs vN" with the headings added, removed, renamed and moved; a "Layout versions" section retires an older
  version.
- **Test client:** its EDL (inferred) and mapping table were imported into config, its feed added, and two drafts
  written: v1 from the four samples of one shape, v2 (a layout change: one added column) from the fifth. Both are
  drafts awaiting a person's approval.

#### Step LB-5: background builder

- **When:** after every `cli run` has finished and released the run lock, the CLI starts `cli layout-build
  --pending` as a detached process (own session, output to `<output>/builder/builder.log`) and returns at once.
  Also by hand (`cli layout-build --pending`, `--status` for the families as JSON) and from the Ready page ("Build
  now"). Off: `cli run --no-builder`, settings `builder.after_run: false`, or `LAYOUT_BUILDER_AFTER_RUN=0` (the
  test suite sets it).
- **Never in the way of a run:** its own lock (`<output>/.builder.lock`, one builder at a time, stale takeover as
  for runs); it never takes the run lock. Started while a run is active it does nothing (the run starts it when it
  ends); a run that starts while it works makes it stop after the current family (the rest stays queued). Lower
  CPU priority (`builder.nice`, default 10). Layout files are written atomically (checked under a temporary name,
  then renamed), so a run reading the layouts folder never sees half a file.
- **Per family** (client + fingerprint; `src/builder/background.py`), oldest first: samples = the family's
  needs_layout records across runs, newest first, at most 5 distinct files whose content still has the recorded
  hash. A fingerprint that an approved layout of the client matches is never built (family state approved). EDL
  resolved (LB-1): none / ambiguous / unloadable → state `no_edl` with the reason. Rules path (LB-2/3) in a
  temporary folder → test run → proposed: written as a draft (LB-4; drafted_by.by `layout-builder`) and shown on
  the Approve page; a family with the same client + feed + EDL as an existing layout is drafted as a layout change
  (new version). Otherwise state `needs_engineer` with the reasons (unresolved columns / checks / conversions,
  unsupported structure, files left out, layout problems in the test run). The builder's result.json is kept under
  `<output>/builder/families/`.
- **Idempotency:** build key = fingerprint + sorted sample hashes + EDL name@version + builder version; table
  `builder_build` holds every key built, and a key is never built twice. A new sample file or a new EDL version
  gives a new key, so the family is built again; a rebuild replaces the builder's own unapproved draft of that
  family in place (same name and version; never a layout a person approved or one not drafted by the builder; its
  earlier result is kept as `v<N>.replaced-<time>`).
- **State** in transform.db `builder_family`: queued | building | proposed | needs_engineer | no_edl | approved, with
  queued / started / finished times, samples (name + hash), EDL and version, layout and version, layout change,
  reasons, number of builds. Audit rows: `layout_build` started and its result, `layout_build_write` written /
  replaced, `layout_build_start` (dashboard button). The Ready page shows one status line (and the families the
  builder could not draft, with their reasons) until LB-6 adds its page.
- **AI fallback:** not yet (LB-7). `ai_repair_hook()` is where the unresolved items will go; today it sends nothing
  and the family stays needs_engineer.
- **Decisions after LB-5 (approved):**
  1. *Generated names are namespaced* (compiler): rules `r_*`, levels `lvl_*`, captured fields `fld_*`, dropped
     items `drop_*`, checks `chk_*`, so they never collide with feed, client, EDL column or EDL check names (a feed
     `unit` with a report grouped by "Unit:" drafts and loads). Labels in the sheet are unchanged. The validator
     recognises the blank-row rule by its condition, not its name. Approved layouts are untouched; the rules path
     still reproduces them byte-identically (CSV, source map, row types).
  2. *Held files are samples:* every file held for a builder draft (dry run under the draft: awaiting approval or
     failed) is recorded by the run (`<output>/held/<client>/`) and trial-run by the builder once per draft revision,
     with certificates (so it joins the approver's per-file review; also listed in the builder result and the
     family's history). A passing or data-problem file never changes the draft. A layout problem or values the
     chains cannot convert (`unparseable_value`) → the family is drafted again with that file; only a re-draft that
     is proposed AND differs is written, as the next revision (`drafted_by.revision`, `revision_reason`; the Approve
     page shows it and its review tick is new). Otherwise the draft stays unchanged and the reason is recorded
     (needs an engineer for a layout problem). The file then stays a sample of every later build.
  3. *Client name:* the engine names output folders after the layout's registered client when no client is given
     (trial runs, `cli convert`), never after the source folder; batch runs already used it. Verified for trial,
     published, failed, `_ready.json`, manifest, run status and audit rows.
- The builder compares a new family only with its own workspace's layouts folder (`compare_only`); families first
  seen in the same run are built in file-name order (an older shape becomes v1, a newer one its layout change).

#### Step LB-6: Layout Builder page (read-only)

- `Rules → Layout Builder` (`views/15_Transformation_Layout_Builder.py`); data only from `cli layout-build --list`
  and `--show <family>` (JSON). A family can be linked directly (`?family=<client>:<fingerprint id>`).
- Families: client, report, feed, EDL (version, status), state, path (rules; AI later), layout / version /
  revision / "layout change vs vN", samples, last build.
- One family: a preview of the first sample file with each row coloured by its proposed type (values read from the
  file on this machine only, never stored), a table of row type, confidence and evidence; the mapping in plain
  words (EDL column ← Excel source ← rule, e.g. "date: MM/DD/YYYY, DD-Mon-YYYY, Excel dates → YYYY-MM-DD"); dropped
  items with reasons; checks with their source (EDL / default safety check / layout); what blocked the rules path,
  and what the AI would be asked (LB-7, not active); the trial run per sample and held file with its certificate
  and convert report; the layout-change differences; the build history (builds, rebuilds, held-file trials,
  revisions, approvals; who).
- Actions only (no editing): "Build now", "Rebuild this family" (forced: `--family --force --requested-by`, a name
  is required, audited; an approved layout is never rebuilt), "Open in Approve".

---

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Client data committed to git | Step 0 ignores the data paths and file types, plus an optional pre-commit guard. Fixtures are synthetic only. |
| Business meaning wrong even though mechanically perfect | One-time human approval per family, plus a golden sample. Open questions answered by the client before approval. |
| Engine and validator share a bug | Different readers (openpyxl vs calamine), separate code with no shared imports, separate normalisers, a test that enforces the import boundary, and mutation tests. |
| Source reports are internally inconsistent (seen: 1 F2 block) | The validator fails the whole file with the exact row. Publishing needs a recorded waiver that is written into the certificate. Nothing is silently "fixed" or dropped. |
| F2 output may be **n→1**: one CSV per period, merged from overlapping Attendance and Schedules files (the reference suggests this; Q19a) | If confirmed, Step 5 gets a **merge stage with its own validation**. Every output row traces to exactly one winning source row. Every source row is either output or superseded by a named rule (de-dup key and winning file per the client). The certificate covers all source files. |
| Client reference is itself wrong or comes from a different process (F2 reference: activity column shifted by one row) | The reference is used as golden only after reconciliation. Otherwise it is a diagnostic diff only, and the client is asked (Q19). |
| Reproducing reference quirks conflicts with the EDL template (padding rows, leading spaces) | Each quirk is listed explicitly and reproduced or dropped only by a recorded decision (Q12, Q18). |
| Layout drift (vendor adds a column or renames a label) | The fingerprint no longer matches, so the file goes to `needs_layout`, never a guess. The spec version is bumped after re-approval. |
| Fingerprint too loose (two meanings, one layout; e.g. Attendance vs Schedules) | Feed chosen by the file-name pattern in the spec. Confirm with the client (Q1). |
| Overnight/time-zone ambiguity | Explicit spec rules. The time zone is recorded as a report field where present. Open questions Q6/Q7. |
| Performance on 48k-row files | Streaming reader, one pass, process pool. calamine on the validator side. |
| LLM drafts a plausible but wrong spec | The draft is always validated by dry-run and the validator on the sample; a human approves; the model never touches daily data. |
| Ollama unavailable or the model changes | Health check; AI only needed for new layouts; daily runs are independent of the AI. Model name and options are pinned in config and recorded in the spec's draft notes. |
| Python 3.14 wheel availability | Verified: `python-calamine` and `openpyxl` work. Pin versions in `requirements.txt`. README says 3.10+, so test on 3.11 as well. |
| Private data inside the AI prompt | Ollama runs on localhost only (the configured host is checked to be loopback). Optional masking of the preview. |


#### Decisions after LB-6

- **LB-7 (AI repair fallback): DEFERRED.**
- **LB-8 (new report shapes, new rule types): DEFERRED.**
- **Why:**
  - The rules path onboarded Centene, Ally, Demo 1 and Bluepeak without AI.
  - A case the rules cannot resolve goes to "needs an engineer", with the reason shown on the Layout Builder page.
  - An unsupported report shape is stopped and reported. Nothing is drafted for it.
- **Instead of AI for renamed headings:** the client writes the exact heading of the report in single quotes in the
  "Source in the report" column of the EDL workbook (`docs/edl/workbook_format.md`), e.g. `the 'Agent Name' column`.
  The mapper uses a quoted heading before any name matching (`src/builder/edl_map.py`, how `edl_source_text`).
  For a repeated heading, the client names which one (first, second ...).
- `ai_repair_hook()` stays in place and sends nothing. The Layout Builder page keeps showing what the AI would be
  asked, so the decision can be revisited with real cases.
- **Bluepeak drafts:** both redrafted with the prefixed internal names as recorded revisions (revision 2,
  `cli layout-draft --write --replace <spec> --reason ...`, audited `layout_draft_revise`). Not approved. The trial
  CSVs are byte-identical to the earlier ones; the ledgers differ only in rule names.
- **Dashboard sidebar:**
  - Ingestion: Data acquisition.
  - Transformation: Ready, Run, Progress, QA, Results, Cleansing, Failures, Mappings, Completed, Approve,
    Layout Builder, Layouts & EDL, Issue scan, Audit, Demo controls.
  - Demo controls is listed in the Demo workspace only; Reset is opened from Settings.
  - The page scripts moved from `src/dashboard/pages/` to `src/dashboard/views/`, so Streamlit lists only the
    navigation entries and never stray entries such as "app".
  - Labels only; no behaviour change (`tests/test_dashboard_nav.py`).

---

## 6. Open questions (for you or the client)

Status key:
- **DEFAULT**: answered by the client reference or by the 2026-12-02 amendments. It can still be changed by a recorded decision.
- **OPEN**: needs the client.

| # | Question | Status |
|---|---|---|
| 1 | **F1/F2 feeds:** Are "Attendance" and "Schedules" two EDL feeds with the same columns, or does Attendance need different content? The two raw files are the same report type. The Attendance *reference* spans both windows (11/12–11/30). | **OPEN** |
| 2 | **Output columns.** | **F1, F3: DEFAULT** (from the reference, 2.7). **F2: OPEN.** Which columns? Should context fields such as Manager, Shift or time zone be included? |
| 3 | **Date/time output format.** | **F1, F3: DEFAULT** (as written in the source: `MM/DD/YYYY`; `MM/DD/YY` + `h:mm AM`). **F2: OPEN.** Keep the hidden seconds? Should the format be `M/D/YY h:mm AM` as in the unreconciled reference? If F2 drops seconds, that needs a named lossy conversion (e.g. `truncate_seconds`) counted in the certificate. |
| 4 | **Numbers (F1).** | **DEFAULT:** Duration = Total (col I), in Excel General at 11-character width (for example `0.167777778`). Validation uses the stored value. |
| 5 | **F3 `Off` days.** | **DEFAULT:** excluded by the named rule `day_off` and counted in the certificate (the reference has no `Off` rows). |
| 6 | **F3 overnight.** | **DEFAULT:** times are output as written and no end date is inferred. End < Start is valid. An end-date column is added only if the client asks for one. |
| 7 | **Time zones:** F1 states Central Time; F2 and F3 do not state one. Add a column or convert? | **DEFAULT for F1/F3:** no column and no conversion (the reference has none). **F2: part of Q2.** |
| 8 | **CSV details.** | **F1, F3: DEFAULT:** UTF-8 **with BOM**, **CRLF** with a trailing CRLF, minimal quoting, empty field for empty values. F3 name = raw stem + `.csv`. F1 name = `Ally Verint Export for Activities_<yyyymmdd>.csv`, where the date is the report `From:` date. **F2: OPEN** (booleans are `Yes`/`No` in the reference). |
| 9 | **Source totals anomalies.** | **OPEN (policy default set):** by default the whole file fails, and it is published only with a recorded waiver (who, when, why, which block) written into the certificate. The client must decide on the actual waiver for the row-7013 case in `Schedules 112526-120126`. |
| 10 | **Overlapping windows / merge:** F2 raw files overlap by 11 or 6 days, and the F2 reference merges one Attendance and one Schedules file. Does the EDL replace by window, or de-duplicate? | **F1, F3: n/a. F2: OPEN** (see Q19a) |
| 11 | **F3 sections:** each Centene file holds 4 sections with different generation times. What distinguishes them? Should the section be a column? | **OPEN** (the reference has no section column) |
| 12 | **Names.** | **F1: DEFAULT** (trimmed). **F3: DEFAULT** (`Agent Name` keeps the leading space as in the reference; it is flagged, so confirm it is intended). **F2: OPEN.** |
| 13 | **Activity `*` prefix (F2):** keep, strip, or move to a flag column? What does it mean? | **OPEN** (the reference keeps it) |
| 14 | **Hidden rows/columns with data.** | **OPEN (interim default):** hidden and empty rows/columns are ignored and listed. Hidden rows/columns with data **fail the file for review** until the client decides. |
| 15 | **`Processed/`:** what is it for? Should published CSVs go there, or to `output/`/`landing/`? | **OPEN** |
| 16 | **Approvers:** who may approve specs and sign waivers? Is a second person needed? | **OPEN** |
| 17 | **`source/`** | **DECIDED:** local-only and ignored. Committed demo or test data is synthetic (`tests/fixtures/`). |
| 18 | **Reference padding** (empty `,,,,` rows up to a fixed line count) | **DEFAULT:** no padding (EDL: no blank rows). The spec option `csv.pad_to_lines` defaults to `null`. `cli compare` reports trailing empty rows separately. |
| 19 | **F2 reference.** It is NOT golden; the shift is not reproduced. Verified: the activity comes from the previous Excel row in 100% of rows. Our same-row pairing is semantically consistent (Lunch unpaid 100% vs 0.3%), and the ~17% missing rows are fully explained by two shift side effects. For the client: **(a)** Is the F2 EDL output one CSV per raw file, or one CSV per period merged from several files (Attendance + following Schedules)? If merged, what is the de-dup key, and which file wins? **(b)** Confirm the references were built from the export pairs identified. **(c)** Confirm the one-row activity shift is a processing error, so the correct output keeps each row's own activity. **(d)** Confirm the intended filter: exclude rows whose *own* activity is one of the 15 listed codes? And keep the first activity of each day? | **OPEN** |
| 20 | **F1 filter:** confirm that dropping `Records Merge Activity` rows is intentional (the totals in the source include them). | **OPEN (default: exclude, as in the reference)** |
