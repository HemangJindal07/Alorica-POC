# Performance and scale

Measured with [scripts/perf_bench.py](../scripts/perf_bench.py) on **synthetic** data only (made-up names, IDs and
activities, generated in code). Reproduce: `python scripts/perf_bench.py <work_dir>` (about 15 minutes);
`--memory-only` repeats the memory table.

## Machine

| | |
|---|---|
| Model | Mac16,8 (MacBook Pro), Apple M4 Pro, 12 cores |
| RAM | 24 GB |
| OS | macOS 26.7.3 (arm64) |
| Python | 3.14.2 (`.venv`), pinned packages from requirements.txt |
| Storage | local SSD; input, output and staging on the same disk |

## Data set

| | |
|---|---|
| Client folders | 20 (+ 1 folder holding the big file), one client each in a bench `clients.yaml` |
| Files | 201: 10 per folder, alternating F3 (NICE Agent Schedules) and F1 (Verint Activity Roll Up) layouts |
| Size per file | 3,000–50,000 Excel rows, log-uniform (fixed seed), plus **one 200,000-row F3 file** |
| Total | 3,331,877 Excel rows, 2,219,274 data rows (CSV rows), 53.5 MB of .xlsx |
| Generation | 58 s (openpyxl write-only) |
| Mode | publish (approved spec copies): convert → validate (certificate) → publish, every file PASSED |

## Throughput (whole batch, publish mode)

| Workers | Wall time | Files / minute | Data rows / second | Σ convert time | Σ validate time | Peak RSS per worker (MB) |
|---:|---:|---:|---:|---:|---:|---|
| 1 | 376.5 s | 32.0 | 5,894 | 183.0 s | 175.0 s | 1,562 |
| 2 | 201.1 s | 60.0 | 11,037 | 182.8 s | 175.5 s | 483, **1,538** |
| 4 | 114.2 s | 105.6 | 19,434 | 186.0 s | 178.4 s | 470, 471, 500, **1,537** |
| 8 | 74.0 s | 163.1 | 30,005 | 202.9 s | 194.5 s | 352, 387, 436, 438, 439, 455, 461, **1,527** |

- Speed-up: 1.9× with 2 workers, 3.3× with 4, 5.1× with 8. Above 4 workers the per-file times rise a little
  (Σ convert +9 %), so the default `min(cpu-1, 4)` stays reasonable; 8 workers is still faster on this machine.
- **Convert vs validate:** the independent validator costs about the same as the conversion (≈ 0.96×), so a
  certificate roughly doubles the time per file. Both scale linearly with rows (~11 µs per Excel row each).
- The bold worker is the one that processed the 200k-row file; the others handled files up to 50k rows.
- All 201 files published, exit code 0, in every run.

## Memory per file (fresh process per measurement: convert + validate one file)

| Layout | Excel rows | Data rows | File size | Convert | Validate | **Peak RSS** |
|---|---:|---:|---:|---:|---:|---:|
| F3 | 10,000 | 6,656 | 0.2 MB | 0.6 s | 0.6 s | 131 MB |
| F3 | 50,000 | 33,320 | 1.0 MB | 2.9 s | 2.8 s | 447 MB |
| F3 | 100,000 | 66,656 | 2.0 MB | 5.8 s | 5.8 s | 778 MB |
| F3 | **200,000** | 133,320 | 4.0 MB | 11.7 s | 11.7 s | **1,497 MB** |
| F1 | 10,000 | 6,660 | 0.2 MB | 0.5 s | 0.5 s | 114 MB |
| F1 | 50,000 | 33,324 | 1.0 MB | 2.4 s | 2.3 s | 362 MB |
| F1 | 100,000 | 66,660 | 2.0 MB | 4.7 s | 4.6 s | 646 MB |
| F1 | **200,000** | 133,326 | 4.1 MB | 9.6 s | 9.6 s | **1,191 MB** |

(Process baseline after imports: 53 MB.)

### Finding: memory is NOT bounded; it grows linearly with the file

Peak memory grows by about **7 MB per 1,000 Excel rows** (F3) and 6 MB (F1). The requirement "bounded
(streaming)" is **not met** today. Where it goes (50k-row F3 file, measured separately):

| Phase | Peak RSS | Why it grows with the file |
|---|---:|---|
| Convert | ~230 MB | Reading streams (openpyxl read-only), but the CSV rows, the source map (one entry per non-empty CSV cell) and the row ledger are kept in memory until the end, so nothing is written when any check fails. |
| Validate | ~660 MB (was 830 MB) | By design the validator holds the whole sheet (every non-empty cell, needed for the two-way accounting: every Excel cell → CSV or dropped, every CSV cell → its Excel cell) plus every source-map entry and every mapped cell address. |

Improvements made in Step 7: the validator reads the sheet row by row instead of materialising a full 2-D list,
and keeps source-map entries as compact slotted objects instead of dicts (validator peak −20 %: 830 → 660 MB at
50k rows; 200k-row F3 1,557 → 1,497 MB end to end).

What it means in practice: the largest real file (F2, about 47,500 Excel rows) needs about 450 MB; 4 workers
need at most about 2 GB even if all four take the largest files at once. A 200k-row file needs ~1.5 GB in its
worker.

## Decision (Step 7 follow-up): large-file lane now, on-disk validator later

Approved: do the cheap fix now; true bounded memory is Part 2 hardening.

**Settings** ([config/settings.yaml](../config/settings.yaml), `batch:`):

| Setting | Default | Meaning |
|---|---:|---|
| `large_file_rows` | 100,000 | above this many Excel rows a file goes to the large lane (~0.8 GB peak) |
| `large_file_bytes` | 20,000,000 (20 MB) | or above this file size (catches files whose row count cannot be read) |
| `hard_limit_rows` | 500,000 | above this the file is **not converted**: `failed`, reason `too_large` (~3.5 GB peak expected) |

**Behaviour** ([src/batch/runner.py](../src/batch/runner.py), [src/batch/size.py](../src/batch/size.py)):

- Before any conversion every file is sized cheaply: the first sheet's `<dimension ref=…>` element, or, when a
  writer leaves it out, one streaming pass over the sheet XML for the last `<row r="N">` (no cell parsed;
  ~0.1 s per 100k rows). Unreadable workbooks are not guessed: only the byte limit applies, the conversion
  then fails with its own reason.
- Normal files run first in the worker pool as before. Large files run **after** them, **one at a time**, each in
  a fresh process (never two large files at once, never alongside the pool), so the batch peak is about
  `(workers × normal peak)` or `(one large file)`, whichever is larger — not their sum.
- Above `hard_limit_rows`: status `failed`, reason `too_large`, nothing converted or published; `reason.md`
  says in plain English the file's row count and size, the limit and where it is set, and what to do (split the
  export into smaller date ranges, or raise `batch.hard_limit_rows` on a machine with enough memory, about
  7 MB per 1,000 rows). The file is sized again on every run, so after
  raising the limit (or replacing the file) it is converted without `--force`. Exit code 1 (hard failure).
- The run summary (`run_summary.json` / `.md`) lists the files that ran in the large lane with their row
  count, status, **peak memory** and seconds, and records the three limits used.
- Tests: [tests/test_large_lane.py](../tests/test_large_lane.py) (a large synthetic file runs alone, after the
  normal ones, in its own process; above the hard limit → `failed` / `too_large` with the exact reason text;
  size probe with and without `<dimension>`).

## Known limitations / Part 2 hardening

- **Memory is still linear in file size inside one worker** (see the finding above). The large-file lane only
  keeps big files from running together; it does not make one file cheaper.
- **On-disk validator (cell index in SQLite/DuckDB) for production.** Keep the sheet's non-empty cells and the
  source map in an on-disk index in the staging folder (or walk the CSV and source map in lock-step and make
  the leftover-cell check a second streaming pass), so validator memory is bounded by the block size.
  Expected cost: validation ~1.5–2× slower. This is the dominant term (≈ 75 % of peak).
- **Converter streaming:** write the CSV, source map and ledger to the private staging file as rows are produced
  (already atomic per file) instead of buffering, and discard on failure.
- **Memory-aware worker count:** choose the pool size from free memory and the files' row counts instead of the
  fixed `min(cpu-1, 4)`.
