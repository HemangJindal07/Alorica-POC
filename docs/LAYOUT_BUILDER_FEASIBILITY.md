# Layout Builder: feasibility and validation

**Status: PARTIAL.** The test runs were stopped early on 2026-12-13 at the owner's request. Each section says what was **measured** and what was **not run**. This is an analysis document only. No project code or config was changed. All experiments ran on a scratch copy of `src/` + `config/`, with the data read in place (read-only), and nothing was committed. There are no client values in this document, only shapes, counts, labels and rule names.

## Verdict (short)

| Question | Answer |
|---|---|
| Can we build the Layout Builder on our code? | **YES.** Compiler, engine, validator, EDL link, approval and dashboard patterns are all reusable. Missing pieces: EDL mode in the draft path, an EDL resolver per feed, approval without golden references, and the builder job and page (see the plan). |
| Can our AI be the main path as it is? | **NO.** 0 of 5 layouts succeeded (think off, 4 attempts each). Think on: no reply within 9 minutes for F1's first attempt, so the run was stopped. The prompt has no EDL. The form cannot express conversion chains, and 7 of 16 attempts repeated a previous reply exactly. |
| What must change? | Use the EDL in the prompt. **Code**, not the model, chooses conversions from the EDL. Add detector hints. Add deterministic item normalisation (column letter → header label). Vary the retries (temperature/seed). Fix one compiler bug. With an ideal form, this EDL mode already reproduces approved F1 and F3 **byte for byte** (measured). Whether qwen3:14b produces that form was **not measured** (runs stopped). |
| Which path should be main now? | **The deterministic detector + EDL mapper as main, with AI as the second opinion and the repair path** until the AI in EDL mode is measured at ≥ 4/5 on the acceptance set. The detector scored 100 % / 99.99 % on row types and 5/5 and 8/8 on F1/F3 columns, but is weak on renamed headers (Demo 2). |

## What was tested

| # | Test | Status |
|---|---|---|
| T1 | AI as it is (reference mode; Bluepeak in proposal mode because it has no reference), qwen3:14b, **think off**, approved layouts hidden: F1, F3, Demo 1, Demo 2, Bluepeak | **Done** (5 layouts, 17 attempts) |
| T2 | Same, **think on** | **Stopped.** F1's first attempt was still running after about 9 minutes. Demo 1 was not started. The other three were not planned (cut to save time). |
| T3 | Approved layouts dry-run on the same samples (gold outputs + row ledgers) | **Done.** F1 (2 files), F3, Demo 1, Demo 2: all PASSED, EDL conformance pass |
| T4 | Deterministic structure detector vs the approved row ledgers | **Done** (5 layouts) |
| T5 | EDL mapper (column → source + chain) vs the approved layouts | **Done** (v1 simple rules, v2 + 2 fixes) |
| T6 | EDL mode **plumbing** with an ideal ("oracle") form: EDL linked, code-derived chains, compile → dry run → validator → compare with the approved output | **Done** for F1 and F3 |
| T7 | EDL mode with the **real model** (EDL in prompt, code chains), with and without detector hints, think off | **Not run** (harness ready in scratch; stopped before start) |
| T8 | Code reading for Q4–Q9 (EDL linkage, runner/lock, dashboard pattern, safety guards) | **Done** |

Inputs used: one sample per layout.

- **F1:** activity roll-up, 4,449 rows.
- **F3:** agent schedules, 12,618 rows, 4 sections.
- **Demo 1:** orders report.
- **Demo 2:** order export.
- **Bluepeak:** fictional test client, 61 rows.

The machine was an Apple M4 Pro with 24 GB RAM, Ollama 0.40.19, `qwen3:14b` Q4_K_M (digest `bdbd181c33f2`), temperature 0, seed 42, `num_ctx` 16K (2^14, the project default).

**Bluepeak inputs that do not exist in the repo:**

- `reference/bluepeak` (no reference CSV);
- "the README's expected outcomes" (the README has no Bluepeak section);
- an EDL in YAML (only `Bluepeak_EDL_Agent_Daily_Performance.xlsx` in the project root; scratch tests used a hand transcription);
- the status mapping table `bluepeak_status_codes.csv` that the EDL names.

Bluepeak was therefore judged against the EDL workbook's own rules ("Row rules", "Columns", "Checks").

---

## Q1. Can the AI drafting we built be the MAIN path as it is?

**NO.**

### Results: think off (T1)

Success means: schema-valid, 0 unclassified rows, 0 leftovers, all checks pass, validator PASSED, and reference IDENTICAL where a reference exists.

| Layout | Mode | Success | Attempts | Seconds per attempt | Prompt tokens (1st → last) | Error kinds per attempt |
|---|---|---|---|---|---|---|
| F1 | reference | **no** | 4 | 101, 97, 94, 105 | 3,393 → 11,074 | 1: compile (totals columns given as letters D/H/I; `Employee:#2` on a 1-field line), invented checks · 2: compile (`time_order`/`text_totals` on the From/To report lines) · 3: dry run (totals capture mismatch, 499 × "block has 0 totals rows", 2,945 × time_order on hour numbers), validator ledger 499 · 4: compile (output columns also listed as dropped; invented checks again) |
| F3 | reference | **no** | 1 | — (call timed out at 900 s) | — | Ollama timeout: no reply within 900 s, so no form |
| Demo 1 | reference | **no** | 4 | 43, 40, 41, 43 | 2,238 → 6,384 | compile × 4: output items written as **column letters** (`B`, `C`, …) instead of header labels; the same 9 errors each time; **all 4 replies byte-identical** |
| Demo 2 | reference | **no** | 4 | 48, 54, 55, 56 | 2,193 → 7,093 | compile × 4: header columns written as line fields (`Client:#1`); a level invented for a flat table (key `A`); replies 2 and 4 identical |
| Bluepeak | proposal (no reference) | **no** | 4 | 58, 53, 55, 55 | 3,500 → 7,048 | 1–2 compile (totals columns as letters) · 3–4 spec schema (`rows/2: 'captures' is a required property`): a **compiler bug** (a report line without fields compiles to a `report_field` rule without captures), so the model cannot fix it; replies 1=2 and 3=4 |

Totals:

- **0/5 succeeded.** No attempt reached validator PASSED.
- 17 model calls, 16 with replies. Mean 63 s per attempt (F1 about 100 s, demos about 50 s). Wall time 7 min (F1), up to 15 min (F3 timeout).
- **7 of 16 replies were byte-identical to an earlier reply.** At temperature 0 and a fixed seed the retry loop often makes no progress: the feedback does not move the model.
- 4 recorded normalisations were applied on every Bluepeak attempt and 1 on every F1 attempt (`normalize_form`). They did not change the outcome.

### Results: think on (T2)

- F1: the first attempt had produced no reply after about 9 minutes (00:23–00:32). It was stopped by request, before the 900 s timeout.
- Demo 1: not run.

**Finding:** think on is at least 5× slower per attempt than think off on this machine. A full 4-attempt run per family would take 30–60 minutes. Its success rate was **not measured**.

### Does the current prompt include the EDL?

**NO.**

- `build_messages` (`src/ai/draft.py:102-114`) sends: the system prompt (`config/prompts/draft_form.md`), the code-detected facts (title, header, label prefixes), and in reference mode the **reference CSV header + 5 data rows** (`reference_block`, `src/ai/draft.py:76-84`).
- Proposal mode outputs every field, with code-made names.
- No EDL column, type, format, source text, excluded rows or business check reaches the model.
- Consequence: without a reference CSV (the normal case for a new client), the model cannot produce EDL column names at all.

### Does the draft form cover what these layouts need?

| Need | Form (`src/ai/draft_form.schema.json`) / compiler (`src/ai/compile_spec.py`) | Needed by |
|---|---|---|
| Block levels, keys, outer-level keys | covered (`levels`, `key`) | all |
| Continuation / orphan headers | covered (`continuation: adjacent_same_key`, `has_orphan_headers`); both F3 orphan subtypes work (oracle F3 identical) | F3 |
| Report fields | covered (`report_lines`); **bug**: a report line without fields fails the spec schema (Bluepeak attempts 3–4) | all; Bluepeak's second title line |
| Value offsets (value one column right of its label) | covered by the header-span rule (a label owns the columns up to the next label) | F3 Activity (F..G), Bluepeak Sales (E..F) |
| **Conversion chains** (date / number / map / time / text case) | **GAP**: `convert` is `passthrough \| excel_general \| datetime` only (`draft_form.schema.json:46`, `compile_spec.py:553-558`); no `date{input,output}`, `number{…}`, `map`, `trim/collapse_spaces/upper`, `use: <named chain>` | F3 v3 (4 time chains), Demo 1/2 (4 chains each), Bluepeak (7 of 8 columns) |
| Dropped items with reasons | covered (`dropped`) | all |
| Exclusions with reasons | covered (`excludes`), conditions limited to the kinds `text/number/datetime/date_text/time_text/yes_no/empty/equals` | F1, F3 |
| Checks | `block_totals`, `row_sum`, `time_order`, `text_totals` (+ automatic `distinct_keys`) | — |
| Check tolerances | **GAP**: fixed by the compiler (1e-9 / 0.005, `compile_spec.py:478,485,509`) | Bluepeak "Sales within 0.01" |
| Report-level total (no block-start line) | **GAP**: `totals.level` must be the start label of a level; a "Site Total" closing the whole report cannot be expressed | Bluepeak |
| `report_date_consistency` | **GAP**: not in the form or compiler (the spec supports it: `src/converter/spec.py:508`) | F3 v3; Bluepeak "every Shift Date = Period" (also needs a single-date variant of the check) |
| `required_fields` check | partial: the compiler sets `validate.required` per column in reference mode only | F1, F3 |
| Records policy (quarantine, max share) | not a form concern: the engine reads it from the **EDL** (`src/converter/engine.py:76`), **but the compiler never links the EDL** (`edl:` is not set) | Bluepeak (quarantine, 10 %) |
| `inherits` | **GAP**: no way to say "same as layout X" (the spec supports it: `src/converter/spec.py:250-279`) | demo layouts sharing chains; future variants |
| `clients` | **GAP**: not set, so `match_spec` (`src/converter/engine.py:106-110`) never matches a drafted spec in a batch run | all |
| `edl:` link | **GAP**: not set, so no EDL conformance, no records policy, no rounding (`spec.py:557-580`) | all |
| Output file name from the EDL | partial: from the reference file name only; report dates parse only as `%m/%d/%Y` / `%m/%d/%y` (`compile_spec.py:621`) | Bluepeak (`05 Dec 2026` → `YYYYMMDD`) |
| Golden / sample references | reference mode only; `approve` needs golden references (`src/batch/approve.py:64-66`) | every new client |

---

## Q2. What must change to make AI the main path?

**Tried in scratch (T6): EDL mode with code-derived conversions.** The patch was about 200 lines, by monkeypatching; the project code is unchanged.

1. The prompt carries the EDL instead of reference rows: columns (name, type, format, required, description, source), excluded rows with `detect`, business checks with their spec check kinds, and what one row represents.
2. The model maps **EDL column → item (+ fill_down)** only. **Code derives every conversion chain** from the EDL column + the sample values of the chosen item:
   - date/time input formats tried strictly;
   - `excel_date` when real dates occur;
   - number with decimals, currency, thousands and parentheses as observed;
   - text case from the EDL;
   - `map` → the named mapping chain.
3. The compiled spec gets `edl:` and `clients:` from the EDL, and its csv block from the EDL file rules. It is then built **strictly** (EDL link check), dry-run, validated (with `edl_conformance`) and compared byte for byte with the approved layout's output.

**Measured with an ideal form** (the hand-filled F1/F3 forms from `tests/ai_forms.py`, output trimmed to the EDL columns):

| Layout | Compile + strict EDL link | Validator | CSV vs the approved layout's output | Chains derived by code |
|---|---|---|---|---|
| F1 | pass | PASSED | **IDENTICAL** | 4 passthrough + `excel_general` |
| F3 (v3) | pass | PASSED | **IDENTICAL** | 4 × `date{input [%I:%M %p], output %H:%M}` + 4 passthrough |

So the pipeline after the model is ready: if the model fills structure + mapping correctly, code produces the approved layouts without the model ever choosing a conversion.

**Not measured (T7, stopped):** whether qwen3:14b fills the structure + mapping correctly in EDL mode, with and without detector hints. The scratch harness is ready (`run_q2.py`, variants `edl` and `hints`).

**What should change, in order of expected effect.** Items 1–3 below are suggested directly by the T1 error log.

| # | Change | Why (evidence) | Effort |
|---|---|---|---|
| 1 | **Deterministic item normalisation:** a column letter (`B`, `D`) → the header label owning that column; `Label:#1` where `Label` is a header column → the header column; output items also listed in dropped → removed from dropped (recorded, like the existing `normalize_form`) | T1: Demo 1 failed 4/4 only on letters; Demo 2 on `Client:#1`; F1 and Bluepeak on totals columns as letters | S |
| 2 | **Fix the compiler bug:** a report line without fields → `noise` (or a report title), not a `report_field` without captures | T1: Bluepeak attempts 3–4 | XS |
| 3 | **Vary the retries:** temperature 0.3 or a new seed per retry, or regenerate with only the remaining errors + the last form; stop early when a reply repeats | T1: 7/16 replies identical | XS |
| 4 | **EDL in the prompt + chains by code + `edl:`/`clients:` link** (the T6 patch) | Removes the conversion gap; T6 identical on F1/F3 | M |
| 5 | **Detector hints in the facts** (row types with counts, block start, context lines, totals, repeated header, exclusion candidates) | Detector 99.99–100 % on row types (Q3); the model's errors are mostly structural | S (detector exists, Q3) |
| 6 | **Drop invented checks:** the model proposes checks only from the EDL's business checks; code adds `distinct_keys`/`required` | T1 F1: `time_order`/`text_totals` on the From/To lines in 3/4 attempts | S |
| 7 | Form additions: tolerance per check, report-level totals, `report_date_consistency` (range and single-date variants), report-date formats for file names | Bluepeak, F3 v3 | M |
| 8 | Model settings: think off for drafting (think on was ≥ 5× slower, success unmeasured); per-call timeout 300 s; family budget 15 min | T1/T2 timings; F3 timeout | XS |
| 9 | Another local model (e.g. a larger qwen or a coder model) | not tested; only worth trying after 1–6, since most T1 errors are mechanical | — |

**Honest recommendation: AI main is "viable with conditions", not viable now.**

- **Conditions:** changes 1–6 are made, and the AI path in EDL mode reaches **≥ 4 of 5** on the acceptance set (F1, F3, Demo 1, Demo 2, Bluepeak), reproducing the approved outputs, within a 15-minute budget per family.
- **Until then:** the detector + EDL mapper is the **main** path. The AI runs alongside it as a second opinion, and takes over where the detector cannot map columns (renamed headers, vague EDL source text: the Demo 2 case).

---

## Q3. Can the fallback (Structure detector + EDL mapper) be built on existing code?

**YES.** The structure part is close to ready. The EDL mapping part is good when the EDL says where each value comes from, and weak when the source headers are renamed and the EDL is vague.

**Experiment** (about 300 lines, scratch only). It reuses `iter_rows` (`src/converter/reader.py`), `detect` (`src/converter/fingerprint.py`), the label rule of `src/ai/preview.py` and the header-span rule ("a label owns the columns up to the next label"). There is no model. Gold labels come from the row ledgers of the **approved** layouts, dry-run on the same sample in scratch (all 4 certificates PASSED).

The rules:

- **Header row:** the cells equal the fingerprint's header (label + column).
- **Title:** the fingerprint title. If the title repeats, it is a section start.
- **Rows above the header:** report lines (`Label:` text).
- **`…Total…` rows:** totals, when the text has numbers beside it.
- **Body `Label:` lines:**
  - lines that occur at most once per section are report lines (date-bearing) or noise;
  - otherwise, a label that opens a run of labelled lines is a **block start**, and the labels that follow it are **block fields**.
- **Data rows:** two or more cells under the header.
- **Exclusions (structure-only):** a data row whose cell kind differs from its column's majority kind (below 5 %, and at least 20 rows).
- **Exclusions (with EDL):** a row matching an EDL `rows.excluded[].detect` (column equals value), found through the mapper.

**Rows classified correctly, compared with the approved row ledgers (non-blank rows):**

| Layout | Structure only | With EDL exclusions | Misses |
|---|---|---|---|
| F1 | 4,310 / 4,446 | **4,446 / 4,446** | Structure only: the 136 activity-name exclusions. This is a business rule, and only the EDL knows it. |
| F3 | 9,833 / 9,952 | **9,951 / 9,952** | 118 day-off rows are found by structure (the column kind deviates) once the EDL names them. 1 block-start row was read as a report line. |
| Demo 1 | **14 / 14** | 14 / 14 | — |
| Demo 2 | **10 / 10** | 10 / 10 | — |
| Bluepeak (no approved layout) | 55 / 55 by manual count against the EDL workbook's "Row rules" | same | 2 title lines, 2 report lines, 2 header rows (one repeat), 4 `Team:` starts, 4 `Team Lead:` fields, 34 agent rows, 4 team totals + 1 site total, 2 footer lines |

Per row type, with EDL exclusions:

- **F1:** block_start 499/499, block_field 499/499, totals 499/499, data 2,809/2,809, exclude 136/136, report 2/2, title 1/1, header 1/1.
- **F3:** header 1,327/1,327 (repeated), data 7,140/7,140, exclude 118/118, noise 28/28, report 8/8, title 4/4, block_start 1,326/1,327. The block starts include the 74 continuations and 51 orphans, which are a block-level matter: the existing `continuation`/`orphan` logic in `src/converter/context.py` handles them once the level is known.

The runtime is about 0.4 s per file. All 15 detector passes took 5.9 s in total.

**EDL columns mapped (source + conversion chain), compared with the approved layouts:**

| Layout | Simple rules v1: source / chain | v1 + 2 fixes (v2): source / chain | What still differs |
|---|---|---|---|
| F1 | 4/5 / 3/4 | **5/5 / 5/5** | v1 missed `ID:` (a label in column H, not the first cell) and took the whole `From:` value (date + time). v2 reads labels in any cell and splits the date token. |
| F3 | **8/8 / 8/8** | 8/8 / 8/8 | Including the four 12-hour → 24-hour time chains of v3 and `Start`/`End` occurrence 1 vs 2 ("first"/"second report column" in the EDL). |
| Demo 1 | 4/4 / 2/4 | 4/4 / 2/4 | The chains are inferred from the sample, so they are narrower than the approved **named** chains. The date chain has 1 of 3 input formats, and the amount chain lacks `USD`, because the sample only shows those. |
| Demo 2 | 1/4 (1 wrong) / 1/4 | 2/4 / 3/4 | The headers are renamed ("Client", "Cust ID", …) and the EDL source text is generic. Value-shape matching picks the right date and amount columns but swaps the name and ID columns (both are text). |
| Bluepeak | 8/8 consistent with the EDL workbook's "Source in the report" and "Rule" | 8/8 | `AGENT_STATUS` needs the `bluepeak_status_codes.csv` table, which is **not in the repo**. |

What this means:

- **Structure detection is reliable on these files.** Every miss is either a business rule that the EDL carries or a 1-row edge case.
- **Mapping relies on the EDL's `source` text.** For F1/F3 that text was derived from the approved layouts (`docs/edl/derivation_report.md`), so those scores are optimistic. Bluepeak (written like a client EDL, with column letters) is the realistic good case. Demo 2 is the realistic bad case.
- **Chains inferred from one sample under-cover the formats.** The fix is to infer over **all** sample files of the family, and to prefer an existing named conversion (`conversions/`) that accepts every observed value.

**What it would take:**

- `src/builder/detect.py` (row types, levels, totals, report lines, exclusion candidates), built on reader, fingerprint and preview, about 400 lines.
- `src/builder/edl_map.py` (EDL column → item, chain inference, named-chain matching), about 300 lines.
- `src/builder/to_form.py`, which emits the **same draft form** so `compile_spec` is reused.
- Tests, built on the approved ledgers as above.

## Q4. Fallback triggers and recording

The AI path counts as **failed** for a family when any of these happens. They are checked in this order, and each one ends the AI path:

| Trigger | Detected by | Reason code |
|---|---|---|
| Ollama not reachable / model not pulled | `health_check` (`src/ai/ollama_client.py`) | `ai_unavailable` |
| Non-loopback URL | `ensure_loopback` | `ai_refused` (configuration error; fallback still runs) |
| One call exceeds `ollama.request_timeout_s` (600 s) or the AI path exceeds a family budget (proposed `layout_builder.ai_budget_s`, 900 s) | client timeout, wall clock | `ai_timeout` |
| After 1 + `retries` attempts (default 3 retries), no attempt is valid. The checks per attempt: JSON + schema, lint, compile, spec/EDL link, dry run (0 unclassified rows, 0 leftovers, spec checks pass), validator PASSED, EDL conformance | `draft.evaluate` | `ai_invalid` (with the last attempt's error kinds) |
| A valid draft that then **fails the test run on another sample file** of the family | builder test run | `ai_failed_test_run` |
| A valid draft that **disagrees with the detector** on more than 2 % of row types, or on any EDL column's source | builder comparison | `ai_low_agreement`: **not** a fallback by itself. Both drafts are kept, the AI draft stays the proposal, and the disagreement is shown. If the detector draft passes everything and the AI draft does not, the detector draft is proposed. |

The result is recorded in the draft spec (the `drafted_by` key already exists and is allowed by `config/spec.schema.json`) and in the builder's `result.json`:

```yaml
drafted_by:
  path: ai | detector            # which path produced the proposed layout
  model: qwen3:14b               # ai only
  model_digest: bdbd181c33f2     # ai only
  think: false
  prompt_sha256: …
  attempts: 3                    # ai attempts used
  fallback_reason: null | ai_unavailable | ai_timeout | ai_invalid | ai_failed_test_run
  agreement: {rows: 0.999, columns: 8/8}     # AI vs detector
  edl: {name: …, version: …}
  samples: [sha256 …]            # the sample files used (never daily files)
  at: 2026-…
```

## Q5. Both paths fail

**What happens:**

- The family stays `needs_layout`.
- The builder writes `result.json` + `reason.md` with the reasons of both paths (AI attempt error kinds, and the detector's unresolved rows/columns, with Excel rows and shapes only).
- The family is listed on the Layout Builder page as **"Needs an engineer"**.
- An audit row is recorded with `record_audit` (`src/batch/status_db.py`).
- Later runs do **not** re-draft the same family + same sample hashes. The idempotency key is fingerprint id + sorted sample SHA-256 + EDL version + builder version. A new sample file, a new EDL version or an explicit "Draft again" (CLI) starts a new attempt.
- An engineer writes or edits the spec by hand. It goes through the same test run + approval as any other spec.

**Option: "Reject with comment" on the Approve page:** **feasible, with limits.**

- How it works: the Approve page gets a second button that runs `cli layout-reject <draft> --comment "…" --by …` (a subprocess, like `approve`). The comment is stored with the draft (audit + `rejections.jsonl`). The builder starts a new draft with the comment added to the prompt as an extra user message ("A reviewer rejected the previous draft: …"), together with the previous form. The new draft goes through the same test run and approval. This fits the existing loop: `draft.feedback()` already feeds errors back as a user message.
- **Risks:**
  1. **Prompt injection by a person.** The comment is free text inside the prompt. The impact is limited, because the model only fills a form that code compiles and tests, and it cannot publish. Still: cap the comment length and store it.
  2. **Non-convergence.** qwen3:14b already oscillates on machine-written feedback (Q1). Comments like "the dates are wrong" are vaguer than validator errors. Cap it at 2 reject cycles per family, then escalate to an engineer.
  3. **The detector cannot use a comment.** A rejection of a detector draft can only escalate.
  4. **Approvers may start using comments as specifications** ("also drop column X"). This becomes a hidden spec change outside version control. Keep every comment in the audit and in the next draft's `drafted_by.reject_comments`.
- **Recommendation:** build it after LB-6, limited to AI drafts, max 2 cycles. Detector drafts, and the case where both paths fail, go to an engineer.

## Q6. Automatic EDL per client

**How client, feed and EDL are linked today:**

- `config/clients.yaml`: each client has `name` + `folder_regex` (+ `source`, `display_name`). There is **no feed and no EDL**. The comment at the top says "the feed comes from the matching spec's feeds".
- EDL `identity.client` (one name) or `identity.clients` (a list; the demo EDL has two). `build_spec` refuses a spec whose `clients` are not clients of its EDL (`src/converter/spec.py:539-545`).
- A spec has `clients: [...]` + `edl: <name>` + `feeds[].filename_regex` (source file name → feed). `match_spec` picks the one spec whose fingerprint matches and whose `clients` include the file's client (`src/converter/engine.py:106-110`).
- So **client → EDL is only known through an existing spec, or through `identity.client(s)`**. For a new family there is no spec, so the only link is "the EDLs that name this client".

**Where that breaks today:**

- **Ally:** one EDL (`ally_activities`), but at least 3 report types (activities, schedule-by-agent which is blocked and has no EDL, and an attendance export in `reference/`). A new Ally family would get `ally_activities` by elimination, which is **wrong** for an attendance or schedule report.
- **Bluepeak:**
  - The EDL exists only as `Bluepeak_EDL_Agent_Daily_Performance.xlsx` in the project root. There is no `config/edl/*.yaml` and no xlsx → YAML importer (`src/edl/export.py` only exports).
  - The clients.yaml entry is named after the folder (`Bluepeak_Performance_Raw`), not after the client.
  - The status mapping table is missing.
  - `Processed/failed/.../reason.json` shows the earlier `no_client_mapping`.
- **Demo:** `demo_orders` names both clients, so this case works.

**What is needed:**

1. A **feeds section per client** in `clients.yaml` (or in a new `config/feeds.yaml`), written at onboarding:
   ```yaml
   - name: bluepeak
     folder_regex: 'Bluepeak_Performance_Raw'
     feeds:
       - {name: daily_performance, file_regex: '^Bluepeak_Performance_\d{8}\.xlsx$', edl: bluepeak_agent_daily_performance}
   ```
2. A resolver `src/builder/edl_resolve.py` (pure, no AI):
   - match the file against the client's `feeds[].file_regex`;
   - **exactly one** match → that EDL;
   - none → if the client has exactly one EDL in total and **no** feeds declared, use it, with the warning `edl_by_elimination` shown on the page;
   - otherwise → `needs_layout` with the reason `no_edl_for_feed`;
   - more than one match → `needs_layout` with the reason `ambiguous_edl` (candidates listed).
   - The EDL must load (`load_edl`). If its status is `inferred`, the page says so.
3. An **EDL importer** for the client workbook format (`cli edl-import <xlsx>` → `config/edl/<name>.yaml`, status `confirmed` only with `confirmed_by`), so that onboarding produces YAML. Bluepeak's workbook has a fixed shape (Columns / File rules / Row rules / Checks / Record handling / About), so this is mechanical, plus a person reviewing the result.
4. A linter at onboarding: every feed's EDL lists this client in `identity.client(s)`, which is the same rule `build_spec` enforces.

## Q7. Automatic trigger

**YES, PARTLY in place.**

- `cli run --draft-new-layouts` (`src/cli.py:325-334`) already drafts **one spec per needs_layout family** of the run (grouped by fingerprint id, first file as sample: `src/ai/draft.py:550-565`).
- It runs **after** `run()` returns, so the **run lock is already released** (`src/batch/runner.py:208-224`) and file processing is never blocked.
- But it is synchronous inside the same CLI process, has no EDL, is not idempotent, and uses only the first file of each family.

**Measured cost:**

- AI path: about 95-105 s per attempt with think off (F1: 4 attempts, 399 s wall), so up to about 7 min per family with think off. Think on is slower (see Q1).
- Detector path: under 1 s per file.
- Test run: one dry run + validation per sample file (F3: about 1-2 s per file; `docs/performance.md`).

**Proposal:**

- At the end of `run()`, after the lock is released, the runner (or `cli run`) **spawns a detached** `python -m src.cli layout-build --pending` (`subprocess.Popen(start_new_session=True)`, the same pattern the dashboard uses in `transform_data.py:212`) and does not wait for it.
- `layout-build` takes **its own lock** (`output/.layout_build.lock`, same `acquire_lock` code) so two builders never run at once. Ollama serves one request at a time anyway.
- For each `needs_layout` family not yet built (idempotency key from Q5), oldest first:
  1. resolve the EDL (Q6);
  2. collect **all** sample files of the family across runs, up to 5, never daily files of an approved layout;
  3. run AI then fallback;
  4. compile, then run the test run;
  5. write the result.
- **Effect on run time: none.** The run lock is unaffected. A run that starts while the builder works proceeds normally, and its needs_layout files stay needs_layout.
- The builder never touches `published/` or the manifest. It writes only `output/layout_builder/` and, on success, a `status: draft` spec (LB-7).
- **No scheduler is needed.** The existing run trigger, the dashboard Run button or a manual `cli layout-build` are enough. A cron/launchd entry can call `cli layout-build --pending` later.

## Q8. Read-only Layout Builder page

**YES, it fits.** The dashboard reads with `cli … --json` subprocesses and acts only through CLI subprocesses (`src/dashboard/transform_data.py:154-213, 797-851`). The page needs only read commands:

| Command | JSON output |
|---|---|
| `cli layout-build --list --json` | families: fingerprint id, client, sample files, EDL (or reason), state `queued \| drafting \| proposed \| failed_both \| approved`, path used, timestamps |
| `cli layout-build --show <draft_id> --json` | the proposed layout in plain words: row types with their Excel rows (for colouring the preview), EDL column → source item → chain steps, dropped items + reasons, exclusions + reasons, checks + tolerances, levels (key, continuation, orphans); `drafted_by`; AI attempts log (seconds, error kinds, normalisations); detector agreement; test run per sample file (certificate result, checks, issue scan counts, reference comparison if a reference exists) |
| `cli cells <file> --cell …` (exists) | Excel preview values (local UI only, as on other pages) |

What the page shows:

| State | Shown |
|---|---|
| **AI draft** | badge "Drafted by AI (qwen3:14b, 3 attempts)"; Excel preview with row types coloured; the column mapping table; dropped items; checks; test-run table; the attempts log (collapsed); detector agreement ("rows 99.9 % agree; columns 8/8 agree", or the disagreements listed) |
| **Fallback draft** | badge "Drafted by rules: the AI path failed because …" (fallback reason + the AI attempts log); the same tables |
| **Both failed** | "Needs an engineer": the reasons of both paths, unresolved rows by shape with Excel row numbers, unmapped EDL columns; no proposal |
| **No EDL** | "No output format linked for this file type": the `no_edl_for_feed` / `ambiguous_edl` reason and the candidates |

There is no edit control on the page. The only link is "Open in Approvals" for a proposed draft that passed its test run.

## Q9. Safety

| Claim | Status | Evidence / what is needed |
|---|---|---|
| The AI sees no more than the preview | **PARTLY** | The prompt is the preview (first 40 rows + one example per other row shape, at most 40, + shape counts; values cut at 40 characters: `src/ai/preview.py`) + code-detected facts + (reference mode) the reference CSV header + 5 rows (`src/ai/draft.py:76-84`). **Masking is off by default** (`draft(mask=False)`; `cli draft --mask` is opt-in), so names and IDs in those rows reach the local model. With the EDL design, the reference rows go away (the EDL replaces them). **Needed:** builder default `mask: true` for the preview; the EDL text is the client's contract (no data rows). Masking costs accuracy on labels mixed with values; test it in LB-3. |
| Runs only on localhost | **YES** | `ensure_loopback` refuses any non-loopback host (`src/ai/ollama_client.py:33-50`), called again in `draft()` (`src/ai/draft.py:378`) and in every `chat()`; test `tests/test_ai.py:277`. Measured: all runs here went to `127.0.0.1:11434`. |
| Never runs on daily files | **YES today, keep it** | Daily conversion makes zero model calls (`tests/test_ai.py:285`). `src/batch`, `src/converter`, `src/validator` never import `src/ai` (`tests/test_ai.py:302`). The builder only reads files of **needs_layout** families (no approved layout), and stops using a family's files once a layout is approved (LB-5 test). |
| AI draft held to the same test run + approval | **YES, by construction; must stay so** | Drafts are `status: draft` and never auto-approved (`src/ai/compile_spec.py:528-531`; `tests/test_ai.py:328`). The runner never publishes with a draft spec. `cli approve` re-checks certificates (`src/batch/approve.py`). The builder adds **no** approval path. One gap to close (LB-7): `approve` **requires golden reference files** (`src/batch/approve.py:64-66`), which a new client usually does not have. Add a `role: sample` approval (certificate PASSED + EDL conformance + the reviewer has seen the output), the **same rule for hand-written and drafted layouts**. |

---

## Proposed architecture

```
needs_layout family ─▶ edl_resolve ─▶ (EDL) ─┬─▶ ai_path (draft.py, EDL mode) ─┐
   (fingerprint id)        │ no / several   │                                 ├─▶ same draft form ─▶ compile_spec ─▶ spec (status: draft)
                           ▼                └─▶ detector + edl_map ───────────┘          │
                   needs_layout + reason                                               test run (all samples)
                                                                                         │
                                         Layout Builder page (read-only) ◀── result.json ┤
                                         Approve page (person) ◀── spec in config/specs ─┘ (only if test run passed)
```

### New modules (`src/builder/`, all import-isolated from `src/batch`, `src/converter`, `src/validator`)

| Module | Input | Output |
|---|---|---|
| `edl_resolve.py` | client, file name, `clients.yaml` feeds, `config/edl/` | EDL name + version, or reason `no_edl_for_feed` / `ambiguous_edl` / `edl_by_elimination` |
| `detect.py` | sample workbook(s) | row types per Excel row, header, levels, context lines, totals, report lines, noise, exclusion candidates |
| `edl_map.py` | detector result + EDL + sample values | EDL column → item, fill_down, inferred chain (or named chain that covers every observed value), confidence per column |
| `to_form.py` | detector + mapper result | a **draft form** (same schema as the AI) |
| `ai_path.py` | sample preview (masked) + EDL + detector hints | a draft form (wraps `src/ai/draft.py` in EDL mode) |
| `chains.py` | EDL column + sample values | conversion chain (shared by both paths, so the model never chooses conversions) |
| `testrun.py` | compiled spec + all sample files of the family | per-file dry run + validator certificate + issue scan counts + reference comparison when a reference exists |
| `build.py` | family | orchestration: resolve → AI (budget) → fallback → compile → test run → `result.json`; idempotency key; audit |

### Minimal changes to existing modules

1. `src/ai/draft.py`: EDL mode (prompt with the EDL instead of reference rows), varied retries, early stop on a repeated reply, `drafted_by.path`.
2. `src/ai/compile_spec.py`: item normalisation, the fieldless report-line fix, `edl:` / `clients:` / csv block from the EDL, chains from `chains.py`, tolerances, report-level totals, `report_date_consistency`.
3. `src/ai/draft_form.schema.json`: check tolerance, report-level totals, report-date check; `convert` becomes ignored in EDL mode.
4. `config/clients.yaml` (+ `src/batch/sources.py` loader): `feeds: [{name, file_regex, edl}]` per client.
5. `src/batch/approve.py`: approval with `role: sample` (certificate PASSED + `edl_conformance` pass + the reviewer has seen the output) when no golden reference exists; the same rule for hand-written layouts.
6. `src/cli.py`: new commands (below). After `cmd_run` (lock released), spawn `layout-build --pending` detached.
7. `src/edl/`: `edl-import` for the client EDL workbook (Bluepeak format).
8. Dashboard: a new page `15_Transformation_Layout_Builder.py` + read functions in `transform_data.py`; Approve page unchanged, apart from the optional "Reject with comment" (Q5).

### CLI

- `cli layout-build --pending` builds every unbuilt family. `cli layout-build --family <fp>` builds one, with `--force` to rebuild.
- `cli layout-build --list --json` and `cli layout-build --show <draft_id> --json` are read-only and serve the page.
- `cli layout-reject <draft_id> --comment … --by …` (optional, Q5).
- `cli edl-import <xlsx>`.

### Storage and audit

- `output/layout_builder/<family>/<draft_id>/`:
  - `result.json` (state, path, reasons, agreement, test run);
  - `ai/attempts.jsonl` + `ai/review.md` (existing package);
  - `detector/form.json` + `detector/report.json`;
  - `spec.yaml`;
  - `testrun/<sample>/…` (certificates, convert reports, redacted CSV heads);
  - `preview_masked.txt`.
- On a successful test run the spec is copied to `config/specs/<name>.yaml` with `status: draft` and `drafted_by`. The existing runner already treats draft specs as dry-run only (`awaiting_approval`), and the Approve page lists them (`transform_data.awaiting_approval`).
- This reverses one Step-6 guard: "drafts never written to `config/specs`". The replacement guard is a test that a builder-written spec always has `status: draft` and that nothing in the builder can write `status: approved`.
- Audit: `record_audit` rows for build started, path used, fallback reason, proposal written, rejection; plus `drafted_by` in the spec.

### Converter and validator independence

- `src/batch`, `src/converter`, `src/validator` keep never importing `src/ai` or `src/builder` (extend `tests/test_ai.py:302`).
- The builder calls the engine and validator as libraries, the same way `draft.py` does today.
- The validator keeps its own conversion implementation (`src/validator/conversions.py`).
- Daily runs make zero model calls (`tests/test_ai.py:285` stays).

---

## Plan

| Step | Content | Acceptance | Effort | Risks |
|---|---|---|---|---|
| **LB-1** | EDL resolver + `clients.yaml` feeds + `edl-import` (Bluepeak workbook → YAML) | Ally, Centene, demo and Bluepeak files resolve to exactly one EDL. An Ally file of another report type gets `no_edl_for_feed`. A Bluepeak YAML that round-trips the workbook, reviewed by a person. | M | The Bluepeak mapping table is missing (client must supply it). EDL workbook variants from other clients. |
| **LB-2** | Detector + EDL mapper + chain inference (Q3 code, hardened) + `to_form` | **Fallback alone**, from sample + EDL only: compiles to specs whose output is **byte-identical** to the approved F1, F3 and Demo 1 outputs, with validator PASSED. Demo 2 likewise, or `failed` with the unmapped columns named (no wrong mapping published). Bluepeak: all rows classified as in the EDL "Row rules"; columns per the EDL "Columns" sheet. | L | Renamed headers (Demo 2: value-shape matching swapped two text columns). Chains under-covered by one sample: use all samples and named chains. |
| **LB-3** | AI path in EDL mode: changes 1–6 of Q2, masked preview by default | **AI path alone** reproduces approved F1, F3 and Demo 1 byte for byte (Demo 2 too, or a stated failure) within 15 min per family, think off. Success rate reported over 3 seeds. | M | qwen3:14b may still fail structurally; then AI stays the second opinion (the decision point). Masking may cost accuracy. |
| **LB-4** | Form/compiler additions: tolerances, report-level totals, `report_date_consistency` (range + single date), report-date file names, fieldless report lines | Bluepeak (either path) reaches the EDL workbook's outcomes. Team totals and site total checked (Sales within 0.01). Every Shift Date = Period. Uniqueness Emp No + date. File name `Bluepeak_Agent_Performance_YYYYMMDD.csv`, UTF-8 without BOM, LF. Bad records quarantined ≤ 10 %. Status mapped **once the table exists**. | M | Missing mapping table. A new check kind needs its own validator implementation. |
| **LB-5** | `build.py`: orchestration, triggers (Q4), idempotency, budget, detached start after the run, own lock, audit | A run with 3 needs_layout families finishes in the same time as without the builder. Families are drafted once, not again on the next run. Ollama off → fallback with reason `ai_unavailable`. | M | Long AI runs piling up (one builder at a time, oldest first). |
| **LB-6** | Test run on all sample files + comparison AI vs detector + `result.json` | Each draft has a certificate per sample. Disagreements are listed. A draft failing any sample is never proposed. | S | — |
| **LB-7** | Proposal into `config/specs` as `status: draft` + `approve` with `role: sample` | An AI or detector draft reaches the Approve page. `cli approve` refuses without a PASSED certificate per sample. A hand-written layout follows the same rule. Tests: the builder cannot write `approved`. | S | Changes the Step-6 "never in config/specs" guard (decision). |
| **LB-8** | Read-only Layout Builder page + `--list/--show --json` | Shows the AI, fallback, failed and no-EDL states as in Q8, with no edit control. Dashboard tests extended. | M | — |
| **LB-9** (optional) | "Reject with comment" → re-draft, max 2 cycles | A comment reaches the next AI prompt and is audited. After 2 cycles, escalation to an engineer. | S | Q5 risks. |

**Rough total:** 4–6 weeks for one developer. LB-2 and LB-3 can run in parallel. **Decision point after LB-3:** which path is main.

---

## Not done in this study (and why)

- **T2 think on:** stopped after F1's first attempt ran for about 9 minutes with no reply. No success figure.
- **T7 AI in EDL mode with the real model** (with and without detector hints): stopped before it started. This is the key open measurement for Q2. The harness is ready in scratch (`run_q2.py`, variants `edl` and `hints`; about 1 hour of model time for 5 layouts × 2 variants).
- **Q2 "another local model":** not tried.
- **Detector → form → compile end to end:** row types and column mappings were measured, but the detector's output was not yet compiled into a spec (LB-2 work). The oracle test (T6) shows the compile step works once the form is right.
- **Bluepeak against "the README's expected outcomes":** that section and `reference/bluepeak` do not exist. Judged against the EDL workbook instead.

---

## Final verdict

**Can we build it on our code?** Yes. Every stage after the draft form (compiler, engine, validator with EDL conformance, approval, dashboard pattern) is in place. With an ideal form, EDL mode reproduces the approved F1 and F3 outputs byte for byte. Missing: EDL resolution per feed, an EDL import, approval without golden references, and the builder job and page.

**Can our AI be the main path as it is?** No. It succeeded on 0 of 5 layouts with think off. With think on there was no reply after 9 minutes. The prompt has no EDL, the form cannot express conversion chains, and nearly half of the retries repeated themselves.

**If not, what changes?**
- Give the model the EDL and let code, not the model, choose conversions.
- Add detector hints.
- Normalise the model's item references.
- Vary the retries.
- Fix the fieldless report-line compiler bug.
- Add tolerances, report-level totals and the report-date check to the form.

Until the AI path in EDL mode is measured at ≥ 4/5 on F1, F3, Demo 1, Demo 2 and Bluepeak, make the **deterministic detector + EDL mapper the main path** and use the AI as the second opinion and fallback for column mapping. The approval rule for any draft stays exactly the same as for a hand-written layout.
