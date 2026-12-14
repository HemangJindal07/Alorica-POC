"""
The validator's checks. Each check is named in the certificate and records pass, fail, warn
or not_applicable, with details.

  artifacts       SHA-256 of the source and each artifact equal the values in the convert report
  csv_format      BOM, line endings, final newline, header, column count, blank rows, UTF-8, minimal quoting
  ledger_claims   every non-empty row is in the ledger exactly once; the rule's condition holds on
                  the validator's own reading; first match wins; captures re-apply; block subtypes
                  are re-derived independently
  csv_to_excel    every CSV cell equals its source-map cell after the declared conversion
  excel_to_csv    every non-empty cell is mapped or consumed by its row's rule (leftovers = 0)
  control_totals  row/rule/block counts, numeric sums, the report's own totals, spec checks re-done
  excel_traps     formulas without cache, error cells, hidden rows/cols, other sheets, date system, long numbers
  reference_match byte comparison with a golden client reference, if the spec lists one
  exceptions      record-level quarantine (EDL records.on_invalid_record): every quarantined row really has the
                  issue it claims (re-derived here), is not in the CSV, the counts match and the share is within
                  the EDL maximum; with fail_file (default) no row may be quarantined

Cell values are redacted unless show_values=True.
"""

from __future__ import annotations

import bisect
import collections
import csv
import datetime as dt
import hashlib
import io
import json
import re
import time
from pathlib import Path

from src.validator import VALIDATOR_VERSION
from src.validator.csv_strict import needs_quotes, parse
from src.validator.edl_check import check_edl
from src.validator.conversions import _amount_text, shape_of, text_of
from src.validator.normalise import Refused, expected_text, half_unit, time_value
from src.validator.spec_data import VSpec, load
from src.validator.xlsx_read import col_letter, col_number, read_workbook, split_ref

MAX = 50


class Chk:
    def __init__(self, name: str):
        self.name = name
        self.failures: list[dict] = []
        self.failure_count = 0
        self.warnings: list[dict] = []
        self.warning_count = 0
        self.details: dict = {}
        self.applicable = True

    def fail(self, **kw):
        self.failure_count += 1
        if len(self.failures) < MAX:
            self.failures.append(kw)

    def warn(self, **kw):
        self.warning_count += 1
        if len(self.warnings) < MAX:
            self.warnings.append(kw)

    def result(self) -> dict:
        status = "not_applicable" if not self.applicable else (
            "fail" if self.failure_count else "warn" if self.warning_count else "pass")
        return {"name": self.name, "status": status, "failure_count": self.failure_count, "failures": self.failures,
                "warning_count": self.warning_count, "warnings": self.warnings, "details": self.details}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _red(v: object, show: bool) -> dict:
    return {"value": repr(v)[:80]} if show else {}


# =========================================================================== block derivation

REPORT_LEVEL = "report"      # reserved level: report-level (grand) totals
_TEXT_NUMBER = {"currency": ["$", "€", "£", "USD", "EUR", "GBP"], "thousands": ",", "decimal_point": ".",
                "parentheses_negative": True}


def _number_of(v: object) -> float | None:
    """The validator's own reading of a totals-check value: a number cell, or a number written as text."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and v.strip():
        try:
            return float(_amount_text(v, _TEXT_NUMBER))
        except (Refused, ArithmeticError, ValueError):
            return None
    return None


class Blocks:
    """Independent re-derivation of blocks from the ledger order and the validator's own captures."""

    def __init__(self, spec: VSpec):
        self.spec = spec
        self.parent: dict[int, int] = {}
        self.fields: dict[int, dict[str, tuple[str, int, str]]] = {}   # block -> field -> (value, row, col)
        self.key_of: dict[int, tuple] = {}
        self.subtype: dict[int, str] = {}                # header row -> subtype
        self.header_block: dict[int, int] = {}           # header row -> provisional block id
        self.row_block: dict[int, dict[str, int]] = {}   # data/excluded/totals/field row -> level -> prov id
        self.level_of_block: dict[int, str] = {}
        self.cont_rows: dict[str, list[int]] = collections.defaultdict(list)
        self.report_fields: dict[str, list[tuple[int, str, str]]] = collections.defaultdict(list)
        self._n = 0

    def find(self, b: int | None) -> int | None:
        while b is not None and self.parent.get(b, b) != b:
            b = self.parent[b]
        return b

    def run(self, ledger: list[dict], rows: dict[int, dict[str, object]]) -> list[str]:
        spec = self.spec
        names = spec.level_names
        cfg = {lv["name"]: lv for lv in spec.levels}
        open_h: dict[str, dict | None] = {n: None for n in names}
        cur: dict[str, int | None] = {n: None for n in names}
        last_key: dict[str, tuple | None] = {n: None for n in names}
        last_id: dict[str, int | None] = {n: None for n in names}
        new_count = collections.Counter()
        problems: list[str] = []

        def finalize(lv: str, nxt: tuple):
            h = open_h[lv]
            if h is None:
                return
            if h["rows"] > 0:
                if cfg[lv]["continuation"] == "adjacent_same_key" and last_key[lv] == h["key"] and last_id[lv] is not None:
                    self.subtype[h["row"]] = "continuation"
                    self.parent[h["id"]] = last_id[lv]
                    self.cont_rows[lv].append(h["row"])
                    for k, v in self.fields[h["id"]].items():
                        old = self.fields[last_id[lv]].get(k)
                        if old and old[0] != v[0]:
                            problems.append(f"row {h['row']}: continuation header field {k} differs")
                else:
                    self.subtype[h["row"]] = "new"
                    new_count[lv] += 1
                    last_key[lv], last_id[lv] = h["key"], h["id"]
            else:
                orphan = cfg[lv].get("orphan")
                if orphan and nxt[0] == "same" and nxt[1] == h["key"]:
                    self.subtype[h["row"]] = "orphan:before_same_key"
                elif orphan and nxt[0] == "same" and last_key[lv] == h["key"] and last_id[lv] is not None:
                    self.subtype[h["row"]] = "orphan:repeat_of_previous"
                else:
                    self.subtype[h["row"]] = "error:empty_block"
                    problems.append(f"row {h['row']}: empty {lv} header (no rows)")
                self.parent[h["id"]] = -1          # not a block
            open_h[lv] = None

        for e in ledger:
            r = e["excel_row"]
            rule = spec.by_name.get(e["rule_name"])
            if rule is None:
                continue
            row = rows.get(r, {})
            cap = spec.capture(rule, row) or {}
            if rule.kind == "report_field":
                for g, (v, col) in cap.items():
                    self.report_fields[g].append((r, v, col))
            elif rule.kind == "block_start":
                lv = rule.level
                i = names.index(lv)
                for inner in reversed(names[i + 1:]):
                    finalize(inner, ("outer",))
                    last_key[inner] = last_id[inner] = cur[inner] = None
                key = self._key(lv, cfg, cap, cur, new_count, r, open_h)
                finalize(lv, ("same", key))
                self._n += 1
                bid = self._n
                self.parent[bid] = bid
                self.fields[bid] = {g: (v, r, col) for g, (v, col) in cap.items()}
                self.key_of[bid] = key
                self.level_of_block[bid] = lv
                self.header_block[r] = bid
                open_h[lv] = {"row": r, "key": key, "rows": 0, "id": bid}
                cur[lv] = bid
            elif rule.kind == "block_field":
                b = cur[rule.level]
                if b is not None:
                    self.fields[b].update({g: (v, r, col) for g, (v, col) in cap.items()})
                self.row_block[r] = dict(cur)
            elif rule.kind in ("data", "exclude"):
                for lv in names:
                    if open_h[lv] is not None:
                        open_h[lv]["rows"] += 1
                self.row_block[r] = dict(cur)
            elif rule.kind == "totals":
                self.row_block[r] = dict(cur)
        for lv in reversed(names):
            finalize(lv, ("eof",))
        self.new_count = new_count
        return problems

    def _key(self, lv, cfg, cap, cur, new_count, r, open_h) -> tuple:
        kf = cfg[lv]["key"]
        if kf == ["#ordinal"]:
            # previous header at this level (if still open) is finalized right after; count it if it had rows
            h = open_h[lv]
            pending_new = 1 if (h and h["rows"] > 0) else 0
            return (new_count[lv] + pending_new + 1,)
        vals = []
        names = self.spec.level_names
        for k in kf:
            v = cap.get(k, (None,))[0]
            if v is None:
                for outer in reversed(names[: names.index(lv)]):
                    b = cur[outer]
                    if b is not None and k in self.fields.get(b, {}):
                        v = self.fields[b][k][0]
                        break
            vals.append(v)
        return tuple(vals)

    def block(self, row: int, level: str) -> int | None:
        if level == REPORT_LEVEL:
            return 0
        if row in self.header_block and self.level_of_block[self.header_block[row]] == level:
            b = self.find(self.header_block[row])
            return None if b == -1 else b
        b = self.row_block.get(row, {}).get(level)
        b = self.find(b)
        return None if b == -1 else b

    def merged_fields(self) -> dict[int, dict]:
        if not hasattr(self, "_merged"):
            m: dict[int, dict] = collections.defaultdict(dict)
            for bid, f in self.fields.items():
                root = self.find(bid)
                if root not in (None, -1):
                    for k, v in f.items():
                        m[root].setdefault(k, v)
            self._merged = m
        return self._merged

    def field_in_block(self, data_row: int, name: str) -> tuple[str, int, str] | None:
        merged = self.merged_fields()
        for lv in reversed(self.spec.level_names):
            b = self.block(data_row, lv)
            if b is not None and name in merged.get(b, {}):
                return merged[b][name]
        hist = [h for h in self.report_fields.get(name, []) if h[0] < data_row]
        return (hist[-1][1], hist[-1][0], hist[-1][2]) if hist else None


# =========================================================================== validate

def validate(xlsx: Path, report_path: Path, spec_name: str | None = None, show_values: bool = False,
             write: bool = True) -> dict:
    t0 = time.perf_counter()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    adir = report_path.parent
    sp = report["spec"].get("path")
    spec = load(spec_name or (sp if sp and sp != "<memory>" and Path(sp).exists() else report["spec"]["name"]))
    timing = {}

    src = xlsx.read_bytes()
    csv_name = (report.get("output") or {}).get("csv")
    csv_path = adir / csv_name if csv_name else None
    sm_path = adir / report["output"]["sourcemap"] if csv_name else None
    led_path = adir / report["rowledger"]["file"]
    exc_rec = report.get("exceptions") or {}
    exc_path = adir / exc_rec["file"] if exc_rec.get("file") else None

    # ---- artifacts
    art = Chk("artifacts")
    if _sha(src) != report["source"]["sha256"]:
        art.fail(problem="source SHA-256 differs from the convert report (workbook changed after conversion)")
    used = (report["spec"]["name"], report["spec"]["version"], report["spec"]["status"], report["spec"]["approved_by"])
    mine = (spec.name, spec.version, spec.status, spec.doc["approval"]["approved_by"])
    if used != mine:
        art.fail(problem=f"convert report used spec {used}, validating with {mine}")
    led_bytes = led_path.read_bytes()
    if _sha(led_bytes) != report["rowledger"]["sha256"]:
        art.fail(problem="row ledger SHA-256 differs from the convert report", file=led_path.name)
    csv_bytes = sm_bytes = b""
    if csv_path:
        csv_bytes, sm_bytes = csv_path.read_bytes(), sm_path.read_bytes()
        if _sha(csv_bytes) != report["output"]["csv_sha256"]:
            art.fail(problem="CSV SHA-256 differs from the convert report", file=csv_path.name)
        if _sha(sm_bytes) != report["output"]["sourcemap_sha256"]:
            art.fail(problem="source map SHA-256 differs from the convert report", file=sm_path.name)
    exc_bytes = b""
    if exc_path:
        if not exc_path.exists():
            art.fail(problem="exceptions file named in the convert report is missing", file=exc_path.name)
        else:
            exc_bytes = exc_path.read_bytes()
            if _sha(exc_bytes) != exc_rec.get("sha256"):
                art.fail(problem="exceptions file SHA-256 differs from the convert report", file=exc_path.name)
    art.details = {"engine_status": report.get("status"), "engine_errors": report.get("error_count", 0)}

    # ---- read
    t = time.perf_counter()
    wb = read_workbook(str(xlsx), spec.doc["source"]["sheet_index"], spec.empty_string_is_empty)
    timing["read_s"] = round(time.perf_counter() - t, 3)
    rows = wb.rows
    ledger = list(csv.DictReader(io.StringIO(led_bytes.decode("utf-8"), newline="")))
    for e in ledger:
        e["excel_row"] = int(e["excel_row"])
    ledger.sort(key=lambda e: e["excel_row"])
    led_by_row: dict[int, dict] = {}

    # ---- ledger_claims
    t = time.perf_counter()
    lc = Chk("ledger_claims")
    seen = collections.Counter(e["excel_row"] for e in ledger)
    for r, n in seen.items():
        if n > 1:
            lc.fail(row=r, problem=f"appears {n} times in the ledger")
    for e in ledger:
        led_by_row.setdefault(e["excel_row"], e)
    for r in sorted(set(rows) - set(led_by_row)):
        lc.fail(row=r, problem="non-empty row missing from the ledger")
    for r in sorted(set(led_by_row) - set(rows)):
        lc.fail(row=r, problem="ledger row is empty in the workbook")
    own_counts = collections.Counter()
    for r, e in sorted(led_by_row.items()):
        row = rows.get(r)
        if row is None:
            continue
        rule = spec.by_name.get(e["rule_name"])
        if rule is None:
            lc.fail(row=r, problem=f"ledger rule {e['rule_name']!r} ({e['rule_kind']}) is not a rule of the spec")
            continue
        if rule.kind != e["rule_kind"]:
            lc.fail(row=r, problem=f"ledger kind {e['rule_kind']} but rule {rule.name} is {rule.kind}")
        if not spec.matches(rule, row):
            lc.fail(row=r, rule=rule.name, problem="the rule's condition is false on this row")
            continue
        first = spec.first_match(row)
        if first is not None and first.index < rule.index:
            lc.fail(row=r, rule=rule.name, problem=f"row also matches earlier rule {first.name} (first match wins)")
            continue
        if rule.captures and spec.capture(rule, row) is None:
            lc.fail(row=r, rule=rule.name, problem="captures do not re-apply")
        want = " ".join(f"{c}{r}" for c in rule.consumed_cols if c in row)
        if e["cells_consumed"] != want:
            lc.fail(row=r, rule=rule.name, problem="cells_consumed differs from the rule's tested/captured cells")
        own_counts[rule.name] += 1
    blocks = Blocks(spec)
    for p in blocks.run([e for e in ledger if e["excel_row"] in rows], rows):
        lc.fail(problem=p)
    for r, e in led_by_row.items():
        if e["rule_kind"] == "block_start":
            if e["subtype"] != blocks.subtype.get(r, ""):
                lc.fail(row=r, problem=f"ledger subtype {e['subtype']!r}, validator derives {blocks.subtype.get(r)!r}")
            rule = spec.by_name.get(e["rule_name"])
            if rule and e["level"] != rule.level:
                lc.fail(row=r, problem="ledger level differs from the rule's level")
            bid = blocks.header_block.get(r)
            if bid and e["block_key"] != "|".join(map(str, blocks.key_of[bid])):
                lc.fail(row=r, problem="ledger block key differs from the validator's key")
    timing["ledger_s"] = round(time.perf_counter() - t, 3)

    all_data_rows = [e["excel_row"] for e in ledger if e["rule_kind"] == "data" and e["excel_row"] in rows]
    exc_reader = csv.DictReader(io.StringIO(exc_bytes.decode("utf-8"), newline="")) if exc_bytes else None
    exc_lines = list(exc_reader) if exc_reader else []
    exc_header = list(exc_reader.fieldnames or []) if exc_reader else []
    quarantined: set[int] = set()
    for x in exc_lines:
        try:
            quarantined.add(int(x["excel_row"]))
        except (KeyError, TypeError, ValueError):
            pass
    data_rows = [r for r in all_data_rows if r not in quarantined]      # the rows the CSV holds, in order

    # ---- csv_format
    cf = Chk("csv_format")
    records = []
    if csv_path:
        records, probs = parse(csv_bytes, spec.csv)
        for p in probs:
            cf.fail(**p)
        if records:
            hdr = records[0].fields
            if hdr != spec.csv["header"]:
                cf.fail(what="header", expected=spec.csv["header"], found=hdr)
            width = len(spec.csv["header"])
            for k, rec in enumerate(records):
                if len(rec.fields) != width:
                    cf.fail(what="column_count", line=rec.line, expected=width, found=len(rec.fields))
                if all(f == "" for f in rec.fields):
                    cf.fail(what="blank_row", line=rec.line)
                for j, (f, q) in enumerate(zip(rec.fields, rec.quoted)):
                    if q != needs_quotes(f):
                        cf.fail(what="quoting", line=rec.line,
                                column=hdr[j] if j < len(hdr) else j + 1,
                                problem="quoted but not needed" if q else "needs quotes but not quoted")
            if spec.csv.get("pad_to_lines") is None and len(records) - 1 != len(data_rows):
                cf.details["note"] = "row count differs from data rows; see control_totals"
        cf.details["records"] = len(records)
    else:
        cf.applicable = False

    # ---- csv_to_excel
    c2e = Chk("csv_to_excel")
    c2e.tally = {c: {"cells": 0, "steps": [[0, 0, 0] for _ in ch.steps], "examples": [],
                     "unmapped_cells": []} for c, ch in spec.chains.items()}
    mapped_cells: set[str] = set()
    if csv_path and records:
        by_key: dict[tuple[int, str], _Ent] = {}
        n_entries = 0
        rd = csv.reader(io.StringIO(sm_bytes.decode("utf-8"), newline=""))
        pos = {h: j for j, h in enumerate(next(rd, []))}
        for raw in rd:
            m = {h: raw[j] if j < len(raw) else "" for h, j in pos.items()}
            k = (int(m["csv_row"]), m["csv_col"])
            if k in by_key:
                c2e.fail(csv_row=k[0], column=k[1], problem="duplicate source-map entry")
            by_key[k] = _Ent(m["excel_cell"], m["origin"], m["rule"], m["capture_group"])
            mapped_cells.add(m["excel_cell"])
            n_entries += 1
        cols = spec.output
        body = records[1:]
        used = set()
        for i, rec in enumerate(body, start=1):
            d = data_rows[i - 1] if i - 1 < len(data_rows) else None
            for j, col in enumerate(cols):
                name = col["name"]
                val = rec.fields[j] if j < len(rec.fields) else ""
                ent = by_key.get((i, name))
                if ent:
                    used.add((i, name))
                if val == "":
                    if col.get("validate", {}).get("required"):
                        c2e.fail(csv_row=i, column=name, problem="required value is empty")
                    if ent and name in spec.chains and d is not None:
                        # a chain may legitimately turn a source value into "" (e.g. trim of spaces): check it
                        _check_cell(c2e, spec, blocks, rows, led_by_row, all_data_rows, col, ent, val, i, d,
                                    show_values)
                    elif ent:
                        c2e.fail(csv_row=i, column=name, problem="source-map entry for an empty CSV cell")
                    continue
                if ent is None:
                    c2e.fail(csv_row=i, column=name, problem="CSV cell has no source-map entry")
                    continue
                if d is None:
                    c2e.fail(csv_row=i, column=name, problem="CSV row has no matching data row in the ledger")
                    continue
                _check_cell(c2e, spec, blocks, rows, led_by_row, all_data_rows, col, ent, val, i, d, show_values)
        for (row_i, cname), ent in by_key.items():
            if ent.origin == "span":
                try:
                    if split_ref(ent.excel_cell)[1] in quarantined:
                        c2e.fail(csv_row=row_i, column=cname, cell=ent.excel_cell,
                                 problem="a quarantined row's cell is in the CSV")
                except ValueError:
                    pass
        for k in set(by_key) - used:
            c2e.fail(csv_row=k[0], column=k[1], problem="source-map entry points to no CSV cell")
        c2e.details = {"csv_rows": len(body), "sourcemap_entries": n_entries}
    else:
        c2e.applicable = False

    # ---- excel_to_csv: every non-empty cell is exactly one of mapped | structure | dropped_by_design
    e2c = Chk("excel_to_csv")
    cats, dropped_counts, leftovers = _classify_cells(e2c, spec, rows, led_by_row, mapped_cells, blocks, data_rows,
                                                      show_values, quarantined)
    e2c.details = {"non_empty_cells": sum(cats.values()) + leftovers, "cell_categories": cats, "leftovers": leftovers,
                   "dropped_by_design": dropped_counts}

    # ---- control_totals
    ct = Chk("control_totals")
    _control_totals(ct, spec, report, rows, ledger, led_by_row, data_rows, blocks, own_counts, records,
                    mapped_cells, show_values, all_data_rows, source_name=xlsx.name)

    # ---- exceptions (record-level quarantine)
    ex = _exceptions(spec, report, exc_rec, exc_path, exc_lines, quarantined, led_by_row, all_data_rows, rows,
                     blocks, exc_header)

    # ---- excel_traps
    tr = Chk("excel_traps")
    si = spec.doc["source"]["sheet_index"]
    main = wb.sheets[si]
    for c in main.formulas_without_cache:
        tr.fail(cell=c, problem="formula without a cached value")
    for c in main.error_cells:
        tr.fail(cell=c, problem="error cell")
    hidden_empty = []
    for r in sorted(main.hidden_rows):
        (tr.fail(row=r, problem="hidden row WITH data") if r in rows else hidden_empty.append(r))
    hidden_cols_empty = []
    for lo, hi in main.hidden_col_ranges:
        for n in range(lo, hi + 1):
            hits = [f"{c}{r}" for r, row in rows.items() for c in row if col_number(c) == n]
            if hits:
                tr.fail(column=n, cells=hits[:5], problem="hidden column WITH data")
            else:
                hidden_cols_empty.append(n)
    if spec.doc["source"]["other_sheets"] == "fail":
        for name, n in wb.other_sheet_cells.items():
            if n:
                tr.fail(sheet_index=[s.name for s in wb.sheets].index(name), cells=n, problem="another sheet has data")
    big = [f"{c}{r}" for r, row in rows.items() for c, v in row.items()
           if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) >= 1e15]
    for c in big[:MAX]:
        tr.fail(cell=c, problem="number with 16+ digits (precision lost)")
    tr.details = {"date_system": "1904" if wb.date1904 else "1900", "merged_ranges": main.merges,
                  "hidden_rows_empty": hidden_empty, "hidden_cols_empty": hidden_cols_empty,
                  "formulas": main.formulas, "sheets": len(wb.sheets), "row_breaks": len(main.row_breaks)}

    # ---- reference_match
    rm = Chk("reference_match")
    refs = [f for f in spec.doc["references"]["files"] if f["source"] == xlsx.name and f["role"] == "golden"]
    if refs and csv_path:
        rf = refs[0]
        ref_path = Path(__file__).resolve().parents[2] / spec.doc["references"]["dir"] / rf["reference"]
        if ref_path.exists():
            ref = ref_path.read_bytes()
            core, pad = _strip_pad(ref)
            rm.details = {"reference": rf["reference"], "trailing_empty_rows_in_reference": pad,
                          "expected_trailing": rf.get("trailing_empty_rows", 0)}
            declared = [d["column"] for d in spec.doc["references"].get("declared_changes", [])]
            same = csv_bytes == core
            if not same and declared:
                fails, changed = reference_compare(csv_bytes, core, spec, declared, show_values)
                for f in fails[:MAX]:
                    rm.fail(**f)
                if len(fails) > MAX:
                    rm.fail(problem=f"{len(fails) - MAX} more differences not listed")
                rm.details["declared_changes"] = {c: {"values_converted": changed.get(c, 0)} for c in declared}
                same = not fails
            elif not same:
                rm.fail(problem="CSV differs from the reference (outside its trailing empty rows)")
            if pad != rf.get("trailing_empty_rows", 0):
                rm.fail(problem=f"reference has {pad} trailing empty rows, spec expects {rf.get('trailing_empty_rows', 0)}")
            exact = csv_bytes == core
            rm.details["summary"] = (
                ("IDENTICAL" if pad == 0 else "IDENTICAL after the reference's trailing empty rows") if exact else
                f"IDENTICAL except the declared format changes ({', '.join(declared)})" if same else "DIFFERENT")
        else:
            rm.applicable = False
            rm.details = {"note": "reference file not present"}
    else:
        rm.applicable = False

    # ---- edl_conformance (the client's target contract, not the spec)
    ec = Chk("edl_conformance")
    if spec.edl_error:
        ec.fail(kind="edl_link", what="EDL template unreadable", where={"file": spec.doc.get("edl")},
                expected="a valid EDL template", found=spec.edl_error, action="Fix the EDL template file.")
    elif spec.edl and csv_path:
        check_edl(ec, csv_bytes, csv_path.name, spec.edl, show_values)
    else:
        ec.applicable = False
        ec.details = {"note": "spec not linked to an EDL template" if not spec.edl else "no CSV written"}

    cv = _conversions(spec, report, getattr(c2e, "tally", {}))
    checks = [art, cf, lc, c2e, cv, e2c, ct, ex, tr, rm, ec]
    results = [c.result() for c in checks]
    passed = all(r["status"] in ("pass", "warn", "not_applicable") for r in results)
    exclusions = {k: v for k, v in sorted(own_counts.items()) if spec.by_name[k].kind != "data"}
    for st in ("orphan:before_same_key", "orphan:repeat_of_previous"):
        n = sum(1 for s in blocks.subtype.values() if s == st)
        if n:
            exclusions[st.replace("orphan:", "orphan_")] = n
    cert = {
        "certificate_version": 1,
        "result": "PASSED" if passed else "FAILED",
        "validator_version": VALIDATOR_VERSION,
        "engine_version": report.get("engine_version"),
        "redacted": not show_values,
        "source": {"file": xlsx.name, "sha256": _sha(src)},
        "artifacts": {
            "csv": {"file": csv_path.name, "sha256": _sha(csv_bytes)} if csv_path else None,
            "sourcemap": {"file": sm_path.name, "sha256": _sha(sm_bytes)} if csv_path else None,
            "rowledger": {"file": led_path.name, "sha256": _sha(led_bytes)},
            "convert_report": {"file": report_path.name, "sha256": _sha(report_path.read_bytes())},
            **({"exceptions": {"file": exc_path.name, "sha256": _sha(exc_bytes)}} if exc_path else {}),
        },
        "spec": {"name": spec.name, "version": spec.version, "status": spec.status,
                 "approved_by": spec.doc["approval"]["approved_by"], "approved_on": spec.doc["approval"]["approved_on"],
                 "edl": spec.edl.doc["identity"]["name"] if spec.edl else None,
                 "edl_version": spec.edl.doc["identity"]["version"] if spec.edl else None,
                 "status_note": spec.status_note or None},
        "mode": report.get("mode"),
        "counts": {"non_empty_rows": len(rows), "csv_rows": max(0, len(records) - 1) if records else 0,
                   "rule_counts": dict(sorted(own_counts.items()))},
        "exclusions_by_rule": exclusions,
        "cell_categories": {**e2c.details["cell_categories"], "leftover": e2c.details["leftovers"]},
        "dropped_by_design": e2c.details["dropped_by_design"],
        "exceptions": ({k: ex.details.get(k) for k in ("policy", "rows", "issues", "by_kind", "data_rows", "share",
                                                         "max_share", "file")}
                       if ex.applicable else None),
        "checks": results,
        "warnings": [f"{r['name']}: {r['warning_count']} warning(s)" for r in results if r["warning_count"]],
    }
    timing["total_s"] = round(time.perf_counter() - t0, 3)
    cert["timing"] = timing
    if write:
        stem = csv_path.stem if csv_path else xlsx.stem
        out = adir / f"{stem}.certificate.json"
        tmp = out.with_name(f".{out.name}.tmp")
        tmp.write_text(json.dumps(cert, indent=2, default=str) + "\n", encoding="utf-8")
        tmp.replace(out)
        cert["_path"] = str(out)
    return cert


def reference_compare(ours: bytes, ref: bytes, spec, declared: list[str], show: bool = False) -> tuple[list, dict]:
    """Our CSV against a golden reference with declared format changes (spec references.declared_changes):
    same BOM, line endings and records; every undeclared column identical; each declared column equal to the
    reference value converted by that column's own chain, computed with the VALIDATOR's chain code
    (src/validator/conversions.py). Returns (failures, values converted per declared column)."""
    fails: list[dict] = []
    changed: dict[str, int] = {}
    if ours.startswith(b"\xef\xbb\xbf") != ref.startswith(b"\xef\xbb\xbf"):
        fails.append({"problem": "byte-order mark differs from the reference"})
    if (b"\r\n" in ours) != (b"\r\n" in ref):
        fails.append({"problem": "line endings differ from the reference"})

    def records(b: bytes) -> list[list[str]]:
        return list(csv.reader(io.StringIO(b.decode("utf-8-sig"), newline="")))

    try:
        a, b = records(ours), records(ref)
    except (UnicodeDecodeError, csv.Error) as exc:
        return [{"problem": f"cannot read the CSVs to compare them: {exc}"}], changed
    if not a or not b or a[0] != b[0]:
        return fails + [{"problem": "header differs from the reference"}], changed
    if len(a) != len(b):
        fails.append({"problem": f"{len(a) - 1} data rows, the reference has {len(b) - 1}"})
    hdr = a[0]
    missing = [c for c in declared if c not in hdr or c not in spec.chains]
    for c in missing:
        fails.append({"column": c, "problem": "declared change without a conversion chain in the layout"})
    idx = {c: hdr.index(c) for c in declared if c not in missing}
    for line, (x, y) in enumerate(zip(a[1:], b[1:]), start=2):
        if len(x) != len(y):
            fails.append({"line": line, "problem": "number of fields differs from the reference"})
            continue
        for j, (u, v) in enumerate(zip(x, y)):
            col = hdr[j]
            if col in idx:
                try:
                    want, _ = spec.chains[col].apply(v)
                except Refused as exc:
                    fails.append({"line": line, "column": col, "problem": f"reference value refused by the declared "
                                  f"conversion: {exc}", **_red(v, show)})
                    continue
                if u != want:
                    fails.append({"line": line, "column": col, "problem": "value is not the reference value converted "
                                  "by the declared conversion", **_red(u, show)})
                elif u != v:
                    changed[col] = changed.get(col, 0) + 1
            elif u != v:
                fails.append({"line": line, "column": col, "problem": "value differs from the reference (column not "
                              "declared as changed)", **_red(u, show)})
    return fails, changed


STRUCTURE_KINDS = {"noise", "report_title", "column_header", "section_start", "totals"}


def _classify_cells(chk, spec, rows, led_by_row, mapped_cells, blocks, data_rows, show, quarantined=frozenset()):
    """mapped: referenced by the source map. structure: labels, titles, headers, footers, totals rows,
    and block-start label cells the rule only tests. dropped_by_design: covered by a named `dropped` entry
    (or the implicit output_blocked entry while a blocked spec has no output). Anything else: leftover."""
    blocked = not spec.output
    reasons = {d["name"]: d["reason"] for d in spec.dropped}
    if blocked:
        reasons["output_blocked"] = "spec is blocked; output not defined yet (open items: " + \
            "; ".join(b["question"] for b in spec.doc.get("blocked_by", [])) + ")"
    drop_fields = {f: d["name"] for d in spec.dropped for f in d["covers"].get("fields", [])}
    drop_rows = {r: d["name"] for d in spec.dropped for r in d["covers"].get("rows", [])}
    drop_spans = {(sp if "#" in sp else f"{sp}#1", rule): d["name"] for d in spec.dropped
                  for sp in d["covers"].get("spans", []) for rule in d["covers"].get("on_rules", [])}
    out_spans = {f"{c['source']['span']}#{c['source'].get('occurrence', 1)}" for c in spec.output if "span" in c["source"]}
    orphan_rule = {lv["name"]: lv["orphan"]["name"] for lv in spec.levels if "orphan" in lv}
    # per block: number of data rows and the rules of its excluded rows
    block_data = collections.Counter()
    block_excl: dict = collections.defaultdict(set)
    for r, e in led_by_row.items():
        if e["rule_kind"] in ("data", "exclude"):
            for lv in spec.level_names:
                b = blocks.block(r, lv)
                if b is not None:
                    (block_data.__setitem__(b, block_data[b] + 1) if e["rule_kind"] == "data"
                     else block_excl[b].add(e["rule_name"]))
    cats = collections.Counter({"mapped": 0, "structure": 0, "dropped_by_design": 0})
    if quarantined:
        cats["quarantined"] = 0
    dropped = collections.Counter()
    leftovers = 0

    def drop(name):
        cats["dropped_by_design"] += 1
        dropped[name] += 1

    for r, row in rows.items():
        e = led_by_row.get(r)
        rule = spec.by_name.get(e["rule_name"]) if e else None
        sub = blocks.subtype.get(r, "")
        for col, v in row.items():
            addr = f"{col}{r}"
            if addr in mapped_cells:
                cats["mapped"] += 1
                continue
            why = None
            if rule is None:
                why = "row has no rule"
            elif sub.startswith("orphan:"):
                name = drop_rows.get(orphan_rule.get(rule.level, ""))
                if name:
                    drop(name); continue
                why = "orphan header not declared dropped"
            elif rule.kind in STRUCTURE_KINDS:
                if col in rule.consumed_cols:          # only the cells the rule tests or captures
                    cats["structure"] += 1; continue
                why = f"value next to the {rule.kind} row's tested cells (rule {rule.name})"
            elif rule.kind in ("report_field", "block_start", "block_field"):
                groups = [g for c, rx in rule.captures if c == col for g in rx.groupindex]
                if not groups:
                    if col in rule.consumed_cols:
                        cats["structure"] += 1; continue
                    why = "cell is neither tested nor captured by its rule"
                elif all(g in drop_fields for g in groups):
                    drop(drop_fields[groups[0]]); continue
                elif blocked:
                    drop("output_blocked"); continue
                elif rule.kind == "block_start":
                    b = blocks.block(r, rule.level)
                    excl = block_excl.get(b, set())
                    if b is not None and block_data[b] == 0 and excl and all(x in drop_rows for x in excl):
                        drop(drop_rows[sorted(excl)[0]]); continue
                    why = f"captured field(s) {groups} neither mapped nor dropped"
                else:
                    why = f"captured field(s) {groups} neither mapped nor dropped"
            elif rule.kind == "exclude":
                if rule.name in drop_rows:
                    drop(drop_rows[rule.name]); continue
                if blocked:
                    drop("output_blocked"); continue
                why = f"excluded row rule {rule.name} is not declared dropped"
            elif rule.kind == "data":
                span = spec.col_span(col)
                if span is None:
                    why = "data cell outside every span"
                elif blocked:
                    drop("output_blocked"); continue
                elif span in out_spans and r in quarantined:
                    cats["quarantined"] += 1; continue
                elif span in out_spans:
                    why = f"value of output span {span} not in the CSV"
                elif (span, rule.name) in drop_spans:
                    drop(drop_spans[(span, rule.name)]); continue
                else:
                    why = f"span {span} on {rule.name} is neither output nor declared dropped"
            leftovers += 1
            chk.fail(cell=addr, rule=rule.name if rule else None, problem=f"leftover: {why}", **_red(v, show))
    return dict(cats), {k: {"cells": n, "reason": reasons.get(k, "")} for k, n in sorted(dropped.items())}, leftovers


ISSUE_KINDS = ("required_empty", "unmapped_value", "unparseable_value")


def _exceptions(spec, report, exc_rec, exc_path, lines, quarantined, led_by_row, all_data_rows, rows, blocks,
                header=()) -> Chk:
    """Record-level quarantine, re-derived from the workbook with the validator's own conversions. The exceptions
    file holds the actual source value of each problem cell and the row's key fields (layout output.record_keys);
    both are re-derived here and must match."""
    ex = Chk("exceptions")
    rec = ((spec.edl.doc if spec.edl else {}) or {}).get("records") or {}
    policy, max_share = rec.get("on_invalid_record", "fail_file"), rec.get("max_exception_share")
    claimed = {r for r, e in led_by_row.items() if e.get("subtype") == "quarantined"}
    if policy != "quarantine":
        if exc_path or exc_rec or lines or claimed:
            ex.fail(problem=f"rows are quarantined but the EDL says on_invalid_record {policy}")
        else:
            ex.applicable = False
        return ex
    keys = list(getattr(spec, "record_keys", []) or [])
    want = ["excel_row", "column", "cell", "issue_kind", "source_value"] + [f"key_{k}" for k in keys] + \
        ["reason", "suggested_action"]
    if lines and list(header) != want:
        ex.fail(problem="exceptions file columns differ from the expected ones (row, column, cell, issue kind, "
                        "source value, the layout's record keys, reason, suggested action)",
                expected=want, found=list(header))
    cols = {c["name"]: c for c in spec.output}

    def derive(col: dict, r: int) -> tuple[object, str]:
        return _source_of(spec, blocks, rows, all_data_rows, col, r)

    data_set = set(all_data_rows)
    for r in sorted(claimed ^ quarantined):
        ex.fail(row=r, problem="the ledger and the exceptions file disagree on whether this row is quarantined")
    by_kind = collections.Counter()
    for k, x in enumerate(lines, start=1):
        where = {"line": k + 1}
        try:
            r = int(x["excel_row"])
        except (KeyError, TypeError, ValueError):
            ex.fail(**where, problem="exception line without a valid excel_row")
            continue
        kind = x.get("issue_kind")
        by_kind[kind] += 1
        where.update(row=r, column=x.get("column"), issue_kind=kind)
        if r not in data_set:
            ex.fail(**where, problem="quarantined row is not a data row")
            continue
        if kind not in ISSUE_KINDS:
            ex.fail(**where, problem="not a record-level issue kind")
            continue
        col = cols.get(x.get("column"))
        if col is None:
            ex.fail(**where, problem="column is not an output column")
            continue
        value, cell = derive(col, r)
        if not cell and value is None and kind == "required_empty" and "span" in col["source"]:
            lo, _ = spec.span_of(f"{col['source']['span']}#{col['source'].get('occurrence', 1)}")
            cell = f"{col_letter(lo)}{r}"              # an empty cell is named by the span's first column
        if x.get("cell", "") != cell:
            ex.fail(**where, problem="the exception names another cell than the validator derives")
            continue
        if x.get("source_value") != (text_of(value) if value is not None else ""):
            ex.fail(**where, problem="source_value is not the value of that cell (re-derived by the validator)")
        for kc in keys:
            kv, _ = derive(cols[kc], r) if kc in cols else (None, "")
            if x.get(f"key_{kc}") != (text_of(kv) if kv is not None else ""):
                ex.fail(**where, key=kc, problem="key field value is not the row's source value for that column")
        got, refused = "", None
        if value is not None:
            try:
                got = spec.chains[col["name"]].apply(value)[0] if col["name"] in spec.chains else \
                    expected_text(col["convert"], value)
            except Refused as exc:
                refused = str(exc)
        mapping_refusal = bool(refused) and refused.startswith("value not in mapping table")
        ok = {"required_empty": refused is None and got == "" and bool(col.get("validate", {}).get("required")),
              "unmapped_value": mapping_refusal,
              "unparseable_value": refused is not None and not mapping_refusal and col["name"] in spec.chains}[kind]
        if not ok:
            ex.fail(**where, problem="the value does not have the issue claimed (re-derived by the validator)")
    n_data = len(all_data_rows)
    share = len(quarantined) / n_data if n_data else 0.0
    mine = {"policy": policy, "rows": len(quarantined), "issues": len(lines), "by_kind": dict(sorted(by_kind.items())),
            "data_rows": n_data, "share": round(share, 6), "max_share": max_share,
            "file": exc_path.name if exc_path else None}
    for key in ("rows", "issues", "by_kind", "data_rows", "max_share"):
        if exc_rec.get(key) != mine[key]:
            ex.fail(field=key, problem="exception count differs from the convert report", validator=mine[key],
                    report=exc_rec.get(key))
    if quarantined and not exc_path:
        ex.fail(problem="rows are quarantined but no exceptions file is recorded")
    if max_share is None or share > max_share + 1e-12:
        if quarantined:
            ex.fail(problem=f"{len(quarantined)} of {n_data} data rows quarantined ({share:.1%}), above "
                            f"max_exception_share {max_share}")
    ex.details = mine
    return ex


def _source_of(spec, blocks, rows, all_data_rows, col: dict, r: int) -> tuple[object, str]:
    """The source value (and its cell) of an output column on data row r, derived by the validator."""
    src, cell, value = col["source"], "", None
    if "span" in src:
        ref = f"{src['span']}#{src.get('occurrence', 1)}"
        sv = spec.span_value(rows.get(r, {}), ref)
        if sv is None and col.get("fill_down"):
            latest = _latest_value_row(blocks, spec, rows, all_data_rows, col["fill_down"], ref).get(r)
            sv = spec.span_value(rows.get(latest, {}), ref) if latest else None
            cell = f"{sv[0]}{latest}" if sv else ""
        elif sv is not None:
            cell = f"{sv[0]}{r}"
        value = sv[1] if sv else None
    else:
        fv = blocks.field_in_block(r, src["field"])
        if fv is not None:
            value, cell = fv[0], f"{fv[2]}{fv[1]}"
    return value, cell


def _day(value: object, fmt) -> dt.date | None:
    """The validator's own date reading: a date cell as it is, text with strptime(fmt) (one format or a list)."""
    if not isinstance(fmt, str):
        for f in fmt:
            d = _day(value, f)
            if d is not None:
                return d
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.strptime(value.strip(), fmt).date()
    except ValueError:
        return None


def _report_dates(ct, c, spec, blocks, rows, src_rows, source_name) -> None:
    """report_date_consistency, re-done from the workbook: section ranges agree, data dates lie in their
    section's range, the file-name date lies in the range. Rows only, never values."""
    f_name = c.get("range_from") or c["report_date"]          # single-date variant: a range of one day
    t_name = c.get("range_to") or c["report_date"]
    fmt = c.get("range_format") or c["report_date_format"]
    fr = sorted(blocks.report_fields.get(f_name, []))
    to = {h[0]: h[1] for h in blocks.report_fields.get(t_name, [])}
    ranges = [(r, _day(v, fmt), _day(to.get(r), fmt)) for r, v, _ in fr]
    for r in sorted(set(to) - {x[0] for x in ranges}):
        ranges.append((r, None, _day(to[r], fmt)))
    ranges.sort()
    ct.details[f"{c['name']}_date_ranges"] = len(ranges)
    if not ranges:
        ct.fail(check=c["name"], problem="no report date range found")
        return
    for r, lo, hi in ranges:
        if lo is None or hi is None:
            ct.fail(check=c["name"], row=r, problem="report date range cannot be read")
        elif lo > hi:
            ct.fail(check=c["name"], row=r, problem="report date range ends before it starts")
    if c.get("sections_agree", True):
        for r, lo, hi in ranges[1:]:
            if (lo, hi) != ranges[0][1:]:
                ct.fail(check=c["name"], row=r, first_range_row=ranges[0][0],
                        problem="this section's report date range differs from the first section's")
    col = next(x for x in spec.output if x["name"] == c["data_date"])
    starts = [x[0] for x in ranges]
    out_of_range: dict[int, list[int]] = {}
    for r in src_rows:
        k = bisect.bisect_left(starts, r) - 1
        if k < 0:
            ct.fail(check=c["name"], row=r, problem="data row before any report date range")
            continue
        _, lo, hi = ranges[k]
        value, _cell = _source_of(spec, blocks, rows, src_rows, col, r)
        d = _day(value, c["data_date_format"])
        if d is None:
            ct.fail(check=c["name"], row=r, column=c["data_date"],
                    problem="data date missing or not in the expected format")
        elif lo is None or hi is None:
            ct.fail(check=c["name"], row=r, range_row=ranges[k][0], problem="the report date range in effect cannot be read")
        elif not lo <= d <= hi:
            t = out_of_range.setdefault(ranges[k][0], [0, r])
            t[0] += 1
    g = c.get("filename_date_group")
    if g:
        m = next((m for f in spec.feeds if (m := re.fullmatch(f["filename_regex"], source_name or ""))), None)
        fd = _day(m.group(g), c["filename_date_format"]) if m and m.groupdict().get(g) else None
        lo, hi = ranges[0][1], ranges[0][2]
        strict = (((spec.edl.doc if spec.edl else {}) or {}).get("file") or {}).get("file_name_rule") == "strict"
        if fd is None:
            (ct.fail if strict else ct.warn)(check=c["name"],
                                             problem=f"the file name has no date in group {g!r} in the expected format")
        elif lo is not None and hi is not None and not lo <= fd <= hi:
            (ct.fail if strict else ct.warn)(check=c["name"], range_row=ranges[0][0],
                                             problem="the date in the file name lies outside the report date range")
    for rr, (n, first) in sorted(out_of_range.items()):
        ct.fail(check=c["name"], range_row=rr, first_row=first, rows=n, column=c["data_date"],
                problem="data rows dated outside the report date range of their section")


def _strip_pad(b: bytes) -> tuple[bytes, int]:
    lines = b.splitlines(keepends=True)
    n = 0
    while len(lines) > 1 and re.fullmatch(rb",*\r?\n?", lines[-1]):
        lines.pop()
        n += 1
    return b"".join(lines), n


def _latest_value_row(blocks, spec, rows, data_rows, lv, ref) -> dict[int, int]:
    """For each data row d: the latest data row <= d in the same lv-block with a value in span ref."""
    cache = blocks.__dict__.setdefault("_latest", {})
    if (lv, ref) not in cache:
        out, last = {}, {}
        for r in data_rows:
            b = blocks.block(r, lv)
            if spec.span_value(rows.get(r, {}), ref) is not None:
                last[b] = r
            if b in last:
                out[r] = last[b]
        cache[(lv, ref)] = out
    return cache[(lv, ref)]


class _Ent:
    """One source-map entry, compact (__slots__): a file has one per non-empty CSV cell."""
    __slots__ = ("excel_cell", "origin", "rule", "capture_group")

    def __init__(self, excel_cell: str, origin: str, rule: str, capture_group: str):
        self.excel_cell, self.origin, self.rule, self.capture_group = excel_cell, origin, rule, capture_group

    def __getitem__(self, k: str) -> str:
        return getattr(self, k)


def _tally(t: dict, steps: list, cell: str, show: bool, source: object, final: str) -> None:
    t["cells"] += 1
    first = text_of(source)
    if final != first and len(t["examples"]) < 3:
        # the Excel cell as it was -> the CSV value (the whole chain, not one step)
        t["examples"].append({"cell": cell, "before": first if show else shape_of(first),
                              "after": final if show else shape_of(final)})
    for k, (before, after, missing) in enumerate(steps):
        n = t["steps"][k]
        if after != before:
            n[0] += 1
        else:
            n[1] += 1
        if missing:
            n[2] += 1
            if len(t["unmapped_cells"]) < MAX:
                t["unmapped_cells"].append(cell)


def _conversions(spec, report: dict, tally: dict) -> Chk:
    """Every conversion chain named in the spec, re-resolved by the validator: same steps and sources,
    same mapping tables (version and SHA-256), and the same changed / unchanged / unmapped counts per step
    as the converter recorded. (Each converted value itself is checked cell by cell in csv_to_excel.)"""
    ch = Chk("conversions")
    rec = report.get("conversions")
    if not spec.chains and not spec.chain_errors:
        ch.applicable = bool(rec)
        if rec:
            ch.fail(problem="the convert report lists conversions but the spec declares no conversion chain")
        return ch
    for name, why in spec.chain_errors.items():
        ch.fail(column=name, problem=f"conversion chain unreadable by the validator: {why}")
    if not rec:
        ch.fail(problem="the spec declares conversion chains but the convert report records none")
        return ch
    cols_rec = rec.get("columns", {})
    details = {"columns": {}, "mappings": {}}
    for name, vc in spec.chains.items():
        r = cols_rec.get(name)
        t = tally.get(name, {"cells": 0, "steps": [], "examples": [], "unmapped_cells": []})
        steps_out = []
        for k, lab in enumerate(vc.labels):
            c, u, m = t["steps"][k] if k < len(t["steps"]) else (0, 0, 0)
            st = {"step": lab, "changed": c, "unchanged": u}
            stp = vc.steps[k]
            if isinstance(stp, dict) and "number" in stp:
                st["rounding"] = stp["number"].get("rounding")
            if ":map:" in lab:
                st["unmapped"] = m
            steps_out.append(st)
        details["columns"][name] = {"chain": vc.labels, "from": vc.source, "cells": t["cells"], "steps": steps_out,
                                    "examples": t["examples"]}
        if r is None:
            ch.fail(column=name, problem="no conversion record for this column in the convert report")
            continue
        if r.get("chain") != vc.labels or r.get("from") != vc.source:
            ch.fail(column=name, problem="the convert report used a different chain",
                    expected=vc.labels, found=r.get("chain"))
        if r.get("library_sha256") != vc.library_sha256:
            ch.fail(column=name, problem="named chain changed after conversion (SHA-256 differs)")
        if r.get("cells") != t["cells"]:
            ch.fail(column=name, problem="number of converted cells differs from the convert report",
                    expected=t["cells"], found=r.get("cells"))
        for mine, theirs in zip(steps_out, r.get("steps", [])):
            for key in ("changed", "unchanged", "unmapped", "rounding"):
                if mine.get(key) != theirs.get(key):
                    ch.fail(column=name, step=mine["step"], problem=f"'{key}' count differs from the convert report",
                            expected=mine.get(key), found=theirs.get(key))
        for k, st in enumerate(vc.steps):
            if isinstance(st, dict) and "map" in st and steps_out[k].get("unmapped"):
                if st["map"]["on_unmapped"] == "warn":
                    ch.warn(column=name, step=steps_out[k]["step"], cells=t["unmapped_cells"][:10],
                            problem=f"{steps_out[k]['unmapped']} value(s) not in mapping table "
                                    f"{st['map']['table']} kept as written")
        for tname, tab in vc.tables.items():
            got = rec.get("mappings", {}).get(tname)
            details["mappings"][tname] = {"version": tab.version, "file": tab.file, "sha256": tab.sha256,
                                          "rows": tab.rows}
            if got is None:
                ch.fail(table=tname, problem="mapping table not recorded in the convert report")
            elif got.get("sha256") != tab.sha256:
                ch.fail(table=tname, problem="mapping table changed after conversion (SHA-256 differs)",
                        expected=got.get("sha256"), found=tab.sha256)
            elif got.get("version") != tab.version or got.get("rows") != tab.rows:
                ch.fail(table=tname, problem="mapping table version or row count differs from the convert report")
    ch.details = details
    return ch


def _check_cell(c2e, spec, blocks, rows, led_by_row, data_rows, col, ent, val, i, d, show):
    name = col["name"]
    try:
        cc, cr = split_ref(ent["excel_cell"])
    except ValueError:
        c2e.fail(csv_row=i, column=name, problem="bad cell reference in source map")
        return
    cell_v = rows.get(cr, {}).get(cc)
    where = dict(csv_row=i, column=name, cell=ent["excel_cell"])
    if cell_v is None:
        c2e.fail(**where, problem="mapped cell is empty")
        return
    src = col["source"]
    origin = ent["origin"]
    if "span" in src:
        ref = f"{src['span']}#{src.get('occurrence', 1)}"
        lo, hi = spec.span_of(ref)
        if not (lo <= col_number(cc) <= hi):
            c2e.fail(**where, problem=f"mapped cell is outside span {ref}")
            return
        if origin == "span":
            if cr != d:
                c2e.fail(**where, problem=f"origin span but the cell is not on the data row {d}")
                return
        elif origin in ("fill_down", "continuation_fill"):
            lv = col.get("fill_down")
            if not lv:
                c2e.fail(**where, problem="fill-down origin for a column without fill_down")
                return
            if not (cr < d and led_by_row.get(cr, {}).get("rule_kind") == "data"):
                c2e.fail(**where, problem="fill-down source must be an earlier data row")
                return
            bd, bc = blocks.block(d, lv), blocks.block(cr, lv)
            if bd is None or bd != bc:
                c2e.fail(**where, problem=f"fill-down source is outside the {lv} block of data row {d}")
                return
            latest = _latest_value_row(blocks, spec, rows, data_rows, lv, ref)
            if latest.get(d) != cr:
                c2e.fail(**where, problem=f"the nearest earlier value in the block is in row {latest.get(d)}")
                return
            cr_list = blocks.cont_rows.get(lv, [])
            k = bisect.bisect_right(cr_list, cr)
            want = "continuation_fill" if (k < len(cr_list) and cr_list[k] < d) else "fill_down"
            if origin != want:
                c2e.fail(**where, problem=f"origin {origin} but the validator derives {want}")
                return
        else:
            c2e.fail(**where, problem=f"origin {origin} not valid for a span column")
            return
        raw = cell_v
    else:
        if origin != "field":
            c2e.fail(**where, problem=f"origin {origin} not valid for a field column")
            return
        rule = spec.by_name.get(ent["rule"])
        if rule is None or led_by_row.get(cr, {}).get("rule_name") != rule.name:
            c2e.fail(**where, problem="the cell's row is not classified by the rule named in the source map")
            return
        cap = spec.capture(rule, rows.get(cr, {})) or {}
        got = cap.get(ent["capture_group"])
        if got is None or got[1] != cc or ent["capture_group"] != src["field"]:
            c2e.fail(**where, problem="capture group does not come from this cell")
            return
        if rule.kind in ("block_start", "block_field"):
            if blocks.block(cr, rule.level) is None or blocks.block(cr, rule.level) != blocks.block(d, rule.level):
                c2e.fail(**where, problem=f"field cell is outside the {rule.level} block of data row {d}")
                return
        elif rule.kind == "report_field":
            later = [h for h in blocks.report_fields.get(src["field"], []) if cr < h[0] < d]
            if cr > d or later:
                c2e.fail(**where, problem="a nearer report field exists")
                return
        raw = got[0]
    try:
        if name in spec.chains:
            exp, steps = spec.chains[name].apply(raw)
            _tally(c2e.tally[name], steps, ent["excel_cell"], show, raw, exp)
        elif name in spec.chain_errors:
            raise Refused(f"conversion chain unreadable: {spec.chain_errors[name]}")
        else:
            exp = expected_text(col["convert"], raw)
    except Refused as exc:
        c2e.fail(**where, problem=f"conversion refused: {exc}")
        return
    if exp != val:
        c2e.fail(**where, problem="CSV value differs from the converted source value",
                 **({"csv": val, "expected": exp} if show else {}))
        return
    if isinstance(col["convert"], dict) and "excel_general" in col["convert"]:
        if abs(float(val) - float(raw)) > half_unit(val) + 1e-12 * max(1.0, abs(float(raw))):
            c2e.fail(**where, problem="more than half a unit of the last digit from the stored value")
    v = col.get("validate", {})
    if val == "":
        return
    if "strptime" in v:
        try:
            dt.datetime.strptime(val, v["strptime"])
        except ValueError:
            c2e.fail(**where, problem=f"does not match {v['strptime']}")
    if "regex" in v and not re.fullmatch(v["regex"], val):
        c2e.fail(**where, problem=f"does not match {v['regex']}")


def _control_totals(ct, spec, report, rows, ledger, led_by_row, data_rows, blocks, own_counts, records,
                    mapped_cells, show, all_data_rows=None, source_name=None):
    """data_rows: the rows in the CSV; all_data_rows: every data row of the source (quarantined ones too),
    for the source-side checks (row sums, time order, block totals, blocks)."""
    d = ct.details
    src_rows = data_rows if all_data_rows is None else all_data_rows
    # row counts
    if spec.output:
        n_csv = max(0, len(records) - 1)
        d["csv_rows"], d["data_rule_rows"], d["report_output_rows"] = n_csv, len(data_rows), report.get("output_rows")
        if not (n_csv == len(data_rows) == report.get("output_rows")):
            ct.fail(problem=f"CSV rows {n_csv}, data-rule rows {len(data_rows)}, report {report.get('output_rows')}")
    # rule counts vs convert report (blank rows are counted by the engine only)
    blank_rules = {"blank"} | {r.name for r in spec.rules if "blank" in r.when}    # by condition: any name
    rep_counts = {k: v for k, v in report.get("rule_counts", {}).items() if k not in blank_rules}
    mine = dict(own_counts)
    if rep_counts != mine:
        diff = {k: (mine.get(k, 0), rep_counts.get(k, 0)) for k in set(mine) | set(rep_counts)
                if mine.get(k, 0) != rep_counts.get(k, 0)}
        ct.fail(problem="rule counts differ from the convert report", differences=diff)
    d["rule_counts_match_report"] = rep_counts == mine
    # blocks
    lvl = {}
    for lv in spec.level_names:
        sub = collections.Counter(s for r, s in blocks.subtype.items()
                                  if blocks.level_of_block.get(blocks.header_block.get(r)) == lv)
        keys = collections.Counter(blocks.key_of[b] for b in blocks.key_of
                                   if blocks.level_of_block[b] == lv and blocks.find(b) == b and b in blocks.parent
                                   and blocks.parent[b] == b)
        mine_l = {"headers": sum(sub.values()), "new_blocks": sub["new"], "continuations": sub["continuation"],
                  "orphans": sub["orphan:before_same_key"] + sub["orphan:repeat_of_previous"],
                  "distinct_keys": len(keys)}
        lvl[lv] = mine_l
        rl = report.get("levels", {}).get(lv, {})
        for k, v in mine_l.items():
            if rl.get(k) != v:
                ct.fail(level=lv, field=k, validator=v, report=rl.get(k))
        if mine_l["headers"] != mine_l["new_blocks"] + mine_l["continuations"] + mine_l["orphans"] + sub["error:empty_block"]:
            ct.fail(level=lv, problem="headers do not reconcile")
    d["levels"] = lvl
    # spec checks, re-done independently
    data_set = set(src_rows)
    for c in spec.checks:
        kind = c["kind"]
        if kind == "report_date_consistency":
            _report_dates(ct, c, spec, blocks, rows, src_rows, source_name)
        elif kind == "distinct_keys":
            lv = c["level"]
            if lvl[lv]["distinct_keys"] != lvl[lv]["new_blocks"]:
                ct.fail(check=c["name"], problem=f"{lvl[lv]['new_blocks']} {lv} blocks but {lvl[lv]['distinct_keys']} distinct keys")
        elif kind == "row_sum":
            for r in src_rows:
                row = rows[r]
                terms = [spec.span_value(row, t) for t in c["terms"]]
                tot = spec.span_value(row, c["total"])
                if tot is None or any(x is None for x in terms):
                    ct.fail(check=c["name"], row=r, problem="missing term")
                elif abs(sum(float(x[1]) for x in terms) - float(tot[1])) > c["tolerance"]:
                    ct.fail(check=c["name"], cell=f"{tot[0]}{r}", problem="terms do not add up to the total")
        elif kind == "time_order":
            overnight = 0
            for r in src_rows:
                row = rows[r]
                s, e = spec.span_value(row, c["start"]), spec.span_value(row, c["end"])
                if s is None or e is None:
                    continue
                try:
                    a, b = time_value(s[1]), time_value(e[1])
                except Refused:
                    ct.fail(check=c["name"], cells=[f"{s[0]}{r}", f"{e[0]}{r}"], problem="unparseable time")
                    continue
                if type(a) is not type(b):
                    ct.fail(check=c["name"], row=r, problem="start/end of different kinds")
                elif a == b:
                    info = dict(check=c["name"], cells=[f"{s[0]}{r}", f"{e[0]}{r}"], problem="End == Start")
                    (ct.fail if c.get("on_equal", "warn") == "fail" else ct.warn)(**info)
                elif b < a:
                    if c["overnight_ok"]:
                        overnight += 1
                    else:
                        ct.fail(check=c["name"], cells=[f"{s[0]}{r}", f"{e[0]}{r}"], problem="End before Start")
            d[f"{c['name']}_overnight_rows"] = overnight
        elif kind in ("block_totals", "text_totals"):
            lv = c["level"]
            trule = spec.by_name[c["totals_rule"]]
            sums: dict[int, collections.Counter] = collections.defaultdict(collections.Counter)
            incl = set(c.get("include_excluded", []))
            for e in ledger:
                r = e["excel_row"]
                if r not in rows:
                    continue
                is_data = r in data_set
                if not (is_data or (kind == "block_totals" and e["rule_name"] in incl)):
                    continue
                b = blocks.block(r, lv)
                row = rows[r]
                if kind == "block_totals":
                    for ref in c["sum"]:
                        sv = spec.span_value(row, ref)
                        n = _number_of(sv[1]) if sv is not None else None
                        if n is not None:
                            sums[b][ref] += n
                    if c.get("count") and is_data:
                        sums[b]["#count"] += 1
                else:
                    s, en = spec.span_value(row, c["start"]), spec.span_value(row, c["end"])
                    try:
                        hours = (time_value(en[1]) - time_value(s[1])).total_seconds() / 3600
                    except (Refused, TypeError):
                        continue
                    for it in c["items"]:
                        w = it["where"]
                        if w == "all" or (spec.span_value(row, w["span"]) or (None, None))[1] == w["equals"]:
                            sums[b][it["field"]] += hours
            seen_blocks = collections.Counter()
            for e in ledger:
                if e["rule_name"] != trule.name or e["excel_row"] not in rows:
                    continue
                r = e["excel_row"]
                b = blocks.block(r, lv)
                seen_blocks[b] += 1
                row = rows[r]
                if kind == "block_totals":
                    for ref in c["sum"]:
                        sv = spec.span_value(row, ref)
                        got = sums[b][ref]
                        tv = _number_of(sv[1]) if sv is not None else None
                        if tv is None or abs(got - tv) > c["tolerance"]:
                            ct.fail(check=c["name"], cell=f"{sv[0] if sv else '?'}{r}", span=ref,
                                    problem="block sum differs from the report's totals row",
                                    difference=None if tv is None else round(got - tv, 6))
                    if c.get("count"):
                        sv = spec.span_value(row, c["count"]["span"])
                        m = re.search(c["count"]["regex"], sv[1]) if sv and isinstance(sv[1], str) else None
                        if m is None or int(m.group(1)) != sums[b]["#count"]:
                            ct.fail(check=c["name"], cell=f"{sv[0] if sv else '?'}{r}", span=c["count"]["span"],
                                    problem="the totals row's row count differs from the block's data rows")
                else:
                    cap = spec.capture(trule, row) or {}
                    for it in c["items"]:
                        f = cap.get(it["field"])
                        got = sums[b][it["field"]]
                        if f is None:
                            ct.fail(check=c["name"], row=r, problem=f"{it['field']} not captured")
                        elif abs(got - float(f[0])) > c["tolerance"]:
                            ct.fail(check=c["name"], cell=f"{f[1]}{r}", field=it["field"], report_value=f[0],
                                    computed=round(got, 4))
            blocks_at_level = ({0} if lv == REPORT_LEVEL else {blocks.block(r, lv) for r in src_rows}) - {None}
            missing = [b for b in blocks_at_level if seen_blocks[b] != 1]
            if missing:
                ct.fail(check=c["name"], problem=f"{len(missing)} {lv} blocks without exactly one totals row")
            d[f"{c['name']}_blocks_checked"] = sum(seen_blocks.values())
        elif kind == "required_fields" and not spec.output:
            for r in src_rows:
                for f in c["fields"]:
                    fv = blocks.field_in_block(r, f)
                    if fv is None or fv[0] == "":
                        ct.fail(check=c["name"], row=r, field=f, problem="missing")
    # numeric column sums and distinct-value sets (CSV vs source)
    if spec.output and records:
        body = records[1:]
        for j, col in enumerate(spec.output):
            src = col["source"]
            if "span" not in src:
                continue
            ref = f"{src['span']}#{src.get('occurrence', 1)}"
            csv_vals = [rec.fields[j] for rec in body if j < len(rec.fields)]
            if isinstance(col["convert"], dict) and "excel_general" in col["convert"]:
                stored = [spec.span_value(rows[r], ref) for r in data_rows]
                s_src = sum(float(v[1]) for v in stored if v)
                s_csv = sum(float(v) for v in csv_vals if v)
                # per value: exact when the written text equals the stored number (integers), else half a unit
                tol = sum(0.0 if (sv and float(t) == float(sv[1])) else half_unit(t)
                          for t, sv in zip(csv_vals, stored) if t) + 1e-9
                d[f"sum_{col['name']}"] = {"csv": round(s_csv, 6), "source": round(s_src, 6), "tolerance": tol}
                if abs(s_csv - s_src) > tol:
                    ct.fail(column=col["name"], problem="column sum differs from the source beyond n x half-unit")
            elif col["convert"] == "passthrough" and not col.get("fill_down"):
                src_set = set()
                for r in data_rows:
                    sv = spec.span_value(rows[r], ref)
                    if sv is not None:
                        try:
                            src_set.add(expected_text("passthrough", sv[1]))
                        except Refused:
                            pass
                csv_set = set(csv_vals) - {""}
                d[f"distinct_{col['name']}"] = {"csv": len(csv_set), "source": len(src_set)}
                if csv_set != src_set:
                    ct.fail(column=col["name"], problem="distinct values differ",
                            only_in_csv=len(csv_set - src_set), only_in_source=len(src_set - csv_set))
