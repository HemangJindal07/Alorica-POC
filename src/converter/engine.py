"""
The conversion engine: one deterministic streaming pass, no AI.

convert_file() does the following:
 1. scans the workbook structure (raw XML) for traps: other sheets with data, hidden rows or
    columns WITH data, formulas without cached values, and error cells;
 2. checks the layout fingerprint (title + header labels + columns) against the spec, or picks
    the matching spec. If none matches, the file goes to needs_layout, and nothing is guessed;
 3. refuses to publish with a draft or blocked spec (dry-run only);
 4. streams the rows once (openpyxl read_only, cached values): it classifies every row by a
    named rule, keeps the context levels, reads spans, converts and validates the output
    values, runs the spec's checks, and records a source-map entry for every CSV cell;
 5. writes the CSV, source map and convert report. Any error means NO CSV: the report names
    the exact row or cell. Files are written to temp names and renamed only on success.

Record-level exceptions (EDL `records.on_invalid_record: quarantine`): a data row whose only problems are
record-level (a required value empty, a value not in a mapping table, a value a conversion chain cannot
read) is left out of the CSV and written to <csv stem>.exceptions.csv instead: the actual source value and the
row's key fields (layout `output.record_keys`), so the file is client data like the CSV. Everything
else still fails the whole file, and so does a share of quarantined rows above `max_exception_share`.
The default (`fail_file`, or no `records:` section) is unchanged: any such problem fails the file.

This module must not import src.validator.
"""

from __future__ import annotations

import collections
import datetime as dt
import hashlib
import json
import re
import time

from openpyxl.utils import get_column_letter
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from src.converter import convert as cv
from src.converter.chain import EXAMPLES, StepStats, as_text, parse_number_text, shape
from src.converter.classify import row_dict
from src.converter.context import Block, Context, ContextError, FieldValue
from src.converter.fingerprint import SCAN_ROWS, detect, header_diff, looks_like_header, norm_label
from src.converter.reader import iter_rows, scan_structure
from src.converter.spans import SpanMap
from src.converter.spec import REPORT_LEVEL, Spec
from src.converter.writer import atomic_write, render_csv, render_exceptions, render_ledger, render_sourcemap, write_json

ENGINE_VERSION = "0.3.0"
MAX_LISTED = 50


class NeedsLayout(Exception):
    pass


@dataclass
class Result:
    status: str                 # ok | error | parsed (dry run, spec has no output) | needs_layout
    source: Path
    spec: str | None
    csv_path: Path | None
    sourcemap_path: Path | None
    report_path: Path
    report: dict


ISSUE_ACTIONS = {
    "required_empty": "Ask for the missing value or correct the source file; then retry the file.",
    "unmapped_value": "Add the value to the mapping table (dashboard Mappings page); then retry the file.",
    "unparseable_value": "Correct the value in the source file, or extend the conversion chain; then retry the file.",
}


def record_policy(spec: Spec) -> tuple[str, float | None]:
    """(on_invalid_record, max_exception_share) from the linked EDL; fail_file when not declared."""
    rec = ((spec.edl.doc if spec.edl else {}) or {}).get("records") or {}
    return rec.get("on_invalid_record", "fail_file"), rec.get("max_exception_share")


def _mask(msg: str) -> str:
    """A message with every quoted value replaced by its shape (for reports and reasons, which stay shape-only)."""
    return re.sub(r"'((?:[^'\\]|\\.)*)'", lambda m: f"value shaped '{shape(m.group(1))}'", msg)


def _as_date(value: object, fmt: str) -> dt.date | None:
    """A date from a cell value (a date cell, or text in `fmt`); None when it is not one."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.datetime.strptime(str(value).strip(), fmt).date()
    except (TypeError, ValueError):
        return None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "unnamed"


def _fingerprint_matches(spec: Spec, fp) -> bool:
    f = spec.raw["fingerprint"]
    return fp.title == f["title"] and fp.header_labels == f["header_labels"] and fp.header_cols == f["header_cols"]


def match_spec(specs: list[Spec], fp, client: str | None = None) -> Spec | None:
    """The single spec whose fingerprint (title + header labels + columns) matches, else None. With a client
    (batch runs), only layouts listed for that client are considered: another client's layout never applies."""
    m = [s for s in specs if _fingerprint_matches(s, fp) and (client is None or client in s.clients)
         and s.status != "retired"]
    return m[0] if len(m) == 1 else None


def other_clients_layouts(specs: list[Spec], fp, client: str) -> list[tuple[str, list[str]]]:
    """Layouts of OTHER clients that this file's fingerprint matches: (layout name, its clients)."""
    return [(s.name, s.clients) for s in specs if _fingerprint_matches(s, fp) and client not in s.clients]


def _ranges(rows: list[int]) -> list:
    """Compress sorted row numbers: [1,2,3,7] -> [[1,3],7]."""
    out: list = []
    for r in rows:
        if out and isinstance(out[-1], list) and out[-1][1] == r - 1:
            out[-1][1] = r
        elif out and isinstance(out[-1], int) and out[-1] == r - 1:
            out[-1] = [out[-1], r]
        else:
            out.append(r)
    return out


class Check:
    """Accumulates one spec check's outcome."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.name = cfg["name"]
        self.kind = cfg["kind"]
        self.evaluated = 0
        self.failures: list[dict] = []
        self.failure_count = 0
        self.warnings: list[dict] = []
        self.warning_count = 0
        self.details: dict = {}

    def fail(self, **info) -> None:
        self.failure_count += 1
        if len(self.failures) < MAX_LISTED:
            self.failures.append(info)

    def warn(self, **info) -> None:
        self.warning_count += 1
        if len(self.warnings) < MAX_LISTED:
            self.warnings.append(info)

    def result(self) -> dict:
        status = "fail" if self.failure_count else ("warn" if self.warning_count else "pass")
        return {"name": self.name, "kind": self.kind, "status": status, "evaluated": self.evaluated,
                "failure_count": self.failure_count, "failures": self.failures,
                "warning_count": self.warning_count, "warnings": self.warnings, "details": self.details}


# how totals checks read a number written as text: the conversion rules' reading (currency, thousands separators,
# parentheses or a minus sign for negatives)
_TEXT_NUMBER = {"currency": ["$", "€", "£", "USD", "EUR", "GBP"], "thousands": ",", "decimal_point": ".",
                "parentheses_negative": True}


def _num(v: object) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str) and v.strip():
        try:
            return float(parse_number_text(v, _TEXT_NUMBER))
        except cv.ConvertError:
            return None
    return None


def _as_date_any(value: object, fmts) -> dt.date | None:
    for f in ([fmts] if isinstance(fmts, str) else list(fmts)):
        d = _as_date(value, f)
        if d is not None:
            return d
    return None


def convert_file(path: str | Path, *, specs: list[Spec] | None = None, spec: Spec | None = None,
                 dry_run: bool, out_root: Path, run_id: str, client: str | None = None,
                 observe=None, issue_scan: bool = True) -> Result:
    """observe (optional, read-only use: the issue scan): called once per data row with
    (excel_row, {output column: (source value, Excel cell)}); it never changes what is converted.
    issue_scan: build the issue scan (shape-only) from the same rows and store it as <stem>.scan.json beside the
    convert report (report["issue_scan"]); scan_file turns it off (it builds its own, with values if asked)."""
    t0 = time.perf_counter()
    path = Path(path)
    client_given = client
    client = client or slug(path.parent.name)       # no layout yet: the folder name is all there is
    base = out_root / "dryrun" / run_id if dry_run else out_root
    src_bytes = path.read_bytes()
    report: dict = {
        "engine_version": ENGINE_VERSION,
        "source": {"file": path.name, "sha256": hashlib.sha256(src_bytes).hexdigest(), "bytes": len(src_bytes)},
        "mode": "dry_run" if dry_run else "publish",
        "run_id": run_id,
    }
    errors: list[str] = []
    warnings: list[str] = []
    timing = {}
    scan_rows: list | None = [] if issue_scan else None

    # ---- 1. structure (raw XML)
    t = time.perf_counter()
    structure = scan_structure(path)
    timing["structure_scan_s"] = round(time.perf_counter() - t, 3)

    # ---- 2. fingerprint and spec
    t = time.perf_counter()
    rows_iter = iter_rows(path, 0, data_only=True)
    first: list = []
    for item in rows_iter:
        first.append(item)
        if len(first) >= SCAN_ROWS:
            break
    fp = detect(first)
    report["fingerprint"] = {"id": fp.id, "title": fp.title, "header_row": fp.header_row,
                             "header_labels": fp.header_labels, "header_cols": fp.header_cols}
    chosen = None
    if spec is not None:
        chosen = spec if _fingerprint_matches(spec, fp) else None
        reason = f"fingerprint does not match spec {spec.name}"
    else:
        matches = [s for s in (specs or []) if _fingerprint_matches(s, fp) and s.status != "retired"]
        chosen = matches[0] if len(matches) == 1 else None
        reason = "no spec matches the fingerprint" if not matches else f"{len(matches)} specs match"
    if chosen is None:
        report.update(status="needs_layout", reason=reason, seconds=round(time.perf_counter() - t0, 3))
        rp = base / "needs_layout" / client / f"{path.stem}.json"
        write_json(rp, report)
        return Result("needs_layout", path, None, None, None, rp, report)
    spec = chosen
    if client_given is None and len(spec.clients) == 1:
        client = spec.clients[0]                # the registered client name, never the folder's
    spec.ensure_runnable(dry_run=dry_run)       # raises SpecNotRunnable
    raw = spec.raw
    report["spec"] = {"name": spec.name, "version": spec.version, "status": spec.status,
                      "approved_by": raw["approval"]["approved_by"], "approved_on": raw["approval"]["approved_on"],
                      "path": spec.path, "edl": spec.edl.name if spec.edl else None,
                      "edl_version": spec.edl.version if spec.edl else None}

    # ---- feed
    feed = next((f for f in raw["feeds"] if re.fullmatch(f["filename_regex"], path.name)), None)
    if feed is None:
        errors.append(f"file name {path.name!r} matches no feed of spec {spec.name}")
    report["feed"] = feed["name"] if feed else None

    # ---- traps from the structure scan
    sheets = structure.sheets
    main = sheets[raw["source"]["sheet_index"]]
    others = [s for i, s in enumerate(sheets) if i != raw["source"]["sheet_index"]]
    traps = {
        "date_system": "1904" if structure.date1904 else "1900",
        "sheets": [{"name_digits_masked": re.sub(r"\d", "9", s.name), "state": s.state, "cells": s.cell_count} for s in sheets],
        "hidden_rows_empty": main.hidden_rows_empty, "hidden_cols_empty": main.hidden_cols_empty,
        "hidden_rows_with_data": main.hidden_rows_with_data, "hidden_cols_with_data": main.hidden_cols_with_data,
        "merged_ranges": main.merged_count, "formulas": main.formula_count,
        "formulas_without_cached_value": main.formulas_without_cached, "error_cells": main.error_cells,
        "broken_defined_names": [d["name"] for d in structure.defined_names if d["broken_ref"]],
    }
    report["traps"] = traps
    if raw["source"]["other_sheets"] == "fail":
        for s in others:
            if s.cell_count:
                errors.append(f"sheet {s.name!r} has {s.cell_count} cells with data; the spec processes only sheet "
                              f"{raw['source']['sheet_index']} and does not allow other sheets with data")
    if main.hidden_rows_with_data:
        errors.append(f"hidden rows WITH data (fail for review): {main.hidden_rows_with_data[:MAX_LISTED]}")
    if main.hidden_cols_with_data:
        errors.append(f"hidden columns WITH data (fail for review): {main.hidden_cols_with_data}")
    if main.formulas_without_cached:
        errors.append(f"formulas without a cached value: {main.formulas_without_cached[:MAX_LISTED]}")
    if main.error_cells:
        errors.append(f"error cells: {main.error_cells[:MAX_LISTED]}")
    if raw["source"]["sheet_index"] != 0:
        rows_iter.close()
        first, rows_iter = [], iter_rows(path, raw["source"]["sheet_index"], data_only=True)

    # ---- 4. stream
    spans = SpanMap(spec)
    ctx = Context(raw)
    out_cols = (raw.get("output") or {}).get("columns", [])
    checks = {c["name"]: Check(c) for c in raw["checks"]}
    by_kind = collections.defaultdict(list)
    for c in checks.values():
        by_kind[c.kind].append(c)
    counts: collections.Counter = collections.Counter()
    rows_by_rule: dict[str, list[int]] = collections.defaultdict(list)
    unclassified: list[int] = []
    csv_rows: list[list[str]] = []
    smap: list[tuple] = []
    header_seen = 0
    rows_seen = 0
    ledger: list[dict] = []
    consumed_cols = {r["name"]: _rule_cols(r, raw) for r in spec.rules}
    overnight = collections.Counter()
    policy, max_share = record_policy(spec)
    quarantine = policy == "quarantine"
    record_keys = list((spec.raw.get("output") or {}).get("record_keys") or [])
    exceptions: list[dict] = []
    quarantined_rows: set[int] = set()
    data_rows_emitted = 0
    # report_date_consistency: every Date Range seen (row, from, to) and the one in effect
    date_ranges: dict[str, list[tuple[int, dt.date | None, dt.date | None]]] = {
        c.name: [] for c in by_kind["report_date_consistency"]}
    out_of_range: dict[str, dict[int, list[int]]] = {c.name: {} for c in by_kind["report_date_consistency"]}

    def note_ranges(cap: dict, r: int) -> None:
        for c in by_kind["report_date_consistency"]:
            # single-date variant: the report date is a range of one day
            f = c.cfg.get("range_from") or c.cfg.get("report_date")
            t = c.cfg.get("range_to") or c.cfg.get("report_date")
            if f in cap or t in cap:
                fmt = c.cfg.get("range_format") or c.cfg.get("report_date_format")
                date_ranges[c.name].append((r, _as_date(cap[f].value, fmt) if f in cap else None,
                                            _as_date(cap[t].value, fmt) if t in cap else None))

    def date_in_range(src_vals: dict, r: int) -> None:
        for c in by_kind["report_date_consistency"]:
            c.evaluated += 1
            rs = date_ranges[c.name]
            if not rs:
                c.fail(row=r, problem="data row before any report date range")
                continue
            lo, hi = rs[-1][1], rs[-1][2]
            v = src_vals.get(c.cfg["data_date"])
            d = _as_date_any(v, c.cfg["data_date_format"]) if v is not None else None
            if d is None:
                c.fail(row=r, column=c.cfg["data_date"], problem="data date missing or not in the expected format")
            elif lo is None or hi is None:
                c.fail(row=r, range_row=rs[-1][0], problem="the report date range in effect cannot be read")
            elif not lo <= d <= hi:                      # counted per section, reported after the stream
                t = out_of_range[c.name].setdefault(rs[-1][0], [0, r])
                t[0] += 1

    def err(msg: str) -> None:
        errors.append(msg)

    def capture(rule: dict, row: dict, r: int) -> dict[str, FieldValue] | None:
        out: dict[str, FieldValue] = {}
        for cap in rule.get("_captures", []):
            v = row.get(cap["col"])
            m = cap["_re"].fullmatch(v) if isinstance(v, str) else None
            if not m:
                err(f"row {r}: rule {rule['name']}: cell {cap['col']}{r} does not match its capture pattern")
                return None
            for g, val in m.groupdict().items():
                out[g] = FieldValue(val if val is not None else "", f"{cap['col']}{r}", rule["name"], g)
        return out

    def end_of_block_checks() -> None:
        for b in ctx.closed:
            for c in by_kind["block_totals"] + by_kind["text_totals"]:
                if c.cfg["level"] == b.level and b.totals_rows != 1:
                    c.fail(block_start_row=b.start_row,
                           problem=f"{b.level} block has {b.totals_rows} totals rows (expected 1)")
        ctx.closed.clear()

    report_block = Block(REPORT_LEVEL, (), 1, 0, {})

    def block_of(level: str) -> Block | None:
        return report_block if level == REPORT_LEVEL else ctx.current(level)

    def accumulate(rule: dict, sv: dict, r: int, is_data: bool) -> None:
        for c in by_kind["block_totals"]:
            if not is_data and rule["name"] not in c.cfg["include_excluded"]:
                continue
            b = block_of(c.cfg["level"])
            if b is None:
                continue
            if is_data and c.cfg.get("count"):
                b.accum[f"{c.name}:#count"] += 1
            for ref in c.cfg["sum"]:
                key = ref if "#" in ref else f"{ref}#1"
                val = sv.get(key)
                n = _num(val.value) if val else None
                if n is None:
                    c.fail(cell=f"{val.col}{r}" if val else f"row {r}", problem=f"{key} is not a number")
                else:
                    b.accum[f"{c.name}:{key}"] += n
        if not is_data:
            return
        for c in by_kind["text_totals"]:
            b = ctx.current(c.cfg["level"])
            s, e = sv.get(_k(c.cfg["start"])), sv.get(_k(c.cfg["end"]))
            if b is None or s is None or e is None:
                continue
            try:
                hours = (cv.as_time_point(e.value) - cv.as_time_point(s.value)).total_seconds() / 3600
            except (cv.ConvertError, TypeError):
                continue      # time_order reports it
            for it in c.cfg["items"]:
                w = it["where"]
                if w == "all" or ((sv.get(_k(w["span"])) or _NONE).value == w["equals"]):
                    b.accum[f"{c.name}:{it['field']}"] += hours

    def row_checks(sv: dict, r: int) -> None:
        for c in by_kind["row_sum"]:
            terms = [sv.get(_k(t)) for t in c.cfg["terms"]]
            total = sv.get(_k(c.cfg["total"]))
            vals = [_num(x.value) if x else None for x in terms]
            tv = _num(total.value) if total else None
            c.evaluated += 1
            if tv is None or any(v is None for v in vals):
                c.fail(row=r, problem="missing or non-numeric term")
            elif abs(sum(vals) - tv) > c.cfg["tolerance"]:
                c.fail(cell=f"{total.col}{r}", expected=tv, computed=sum(vals))
        for c in by_kind["time_order"]:
            s, e = sv.get(_k(c.cfg["start"])), sv.get(_k(c.cfg["end"]))
            if s is None or e is None:
                continue
            c.evaluated += 1
            try:
                a, b = cv.as_time_point(s.value), cv.as_time_point(e.value)
            except cv.ConvertError as exc:
                c.fail(row=r, cells=[f"{s.col}{r}", f"{e.col}{r}"], problem=f"unparseable time: {exc}")
                continue
            if type(a) is not type(b):
                c.fail(row=r, problem="start and end are of different kinds")
            elif b == a:
                info = dict(row=r, cells=[f"{s.col}{r}", f"{e.col}{r}"], start=str(s.value), end=str(e.value),
                            problem="End == Start")
                (c.fail if c.cfg.get("on_equal", "warn") == "fail" else c.warn)(**info)
            elif b < a:
                if c.cfg["overnight_ok"]:
                    overnight[c.name] += 1
                else:
                    c.fail(row=r, cells=[f"{s.col}{r}", f"{e.col}{r}"], problem="End before Start")

    def totals_row(rule: dict, row: dict, r: int, cap: dict[str, FieldValue] | None) -> None:
        level = rule["level"]
        if level != REPORT_LEVEL and ctx.pending[level] is not None:
            err(f"row {r}: totals row {rule['name']} follows a {level} header with no rows")
            return
        b = block_of(level)
        if b is None:
            err(f"row {r}: totals row {rule['name']} outside any {level} block")
            return
        b.totals_rows += 1
        sv, _ = spans.read(row, strict=False)
        for c in by_kind["block_totals"]:
            if c.cfg["totals_rule"] != rule["name"]:
                continue
            c.evaluated += 1
            for ref in c.cfg["sum"]:
                key = _k(ref)
                tot = sv.get(key)
                tv = _num(tot.value) if tot else None
                got = b.accum.get(f"{c.name}:{key}", 0.0)
                if tv is None:
                    c.fail(row=r, problem=f"totals value for {key} missing or not a number")
                elif abs(got - tv) > c.cfg["tolerance"]:
                    c.fail(cell=f"{tot.col}{r}", span=key, report_total=tv, computed=got, difference=got - tv)
            cnt = c.cfg.get("count")
            if cnt:
                cell = sv.get(_k(cnt["span"]))
                m = re.search(cnt["regex"], cell.value) if cell and isinstance(cell.value, str) else None
                got = int(b.accum.get(f"{c.name}:#count", 0))
                if m is None:
                    c.fail(row=r, problem=f"row count in {cnt['span']} missing or not readable")
                elif int(m.group(1)) != got:
                    c.fail(cell=f"{cell.col}{r}", span=cnt["span"], report_count=int(m.group(1)), computed=got)
        for c in by_kind["text_totals"]:
            if c.cfg["totals_rule"] != rule["name"]:
                continue
            c.evaluated += 1
            for it in c.cfg["items"]:
                fv = (cap or {}).get(it["field"])
                got = b.accum.get(f"{c.name}:{it['field']}", 0.0)
                if fv is None:
                    c.fail(row=r, problem=f"field {it['field']} not captured")
                    continue
                want = float(fv.value)
                if abs(got - want) > c.cfg["tolerance"]:
                    c.fail(cell=fv.cell, field=it["field"], report_value=fv.value, computed=round(got, 4),
                           block_start_row=b.start_row)

    chains = spec.chains
    conv_stats = {c: [StepStats(lb, rounding=st["number"].get("rounding") if isinstance(st, dict) and "number" in st
                                else None) for lb, st in zip(ch.labels, ch.steps)] for c, ch in chains.items()}
    conv_examples: dict[str, list[dict]] = {c: [] for c in chains}
    conv_cells: collections.Counter = collections.Counter()
    unmapped_cells: dict[str, list[str]] = {c: [] for c in chains}

    def _run_chain(name: str, value: object, cell: str, pending: list) -> str:
        s, trace = chains[name].run(value)
        pending.append((name, value, cell, s, trace))          # counted only when the row is kept
        return s

    def _commit_chain(name: str, value: object, cell: str, s: str, trace: list) -> None:
        conv_cells[name] += 1
        src_text = as_text(value)
        if s != src_text and len(conv_examples[name]) < EXAMPLES:
            # the cell as it was in Excel -> the value written to the CSV (not one step's input/output)
            conv_examples[name].append({"cell": cell, "before": shape(src_text), "after": shape(s)})
        for stt, (before, after, unm) in zip(conv_stats[name], trace):
            if after != before:
                stt.changed += 1
            else:
                stt.unchanged += 1
            if unm:
                stt.unmapped += 1
                if len(unmapped_cells[name]) < MAX_LISTED:
                    unmapped_cells[name].append(cell)

    def emit_row(rule: dict, row: dict, sv: dict, r: int) -> None:
        if not out_cols:
            for c in by_kind["required_fields"]:
                c.evaluated += 1
                for f in c.cfg["fields"]:
                    fv = ctx.lookup(f)
                    if fv is None or fv.value == "":
                        c.fail(row=r, field=f, problem="missing")
            return
        nonlocal data_rows_emitted
        data_rows_emitted += 1
        csv_row_no = len(csv_rows) + 1
        values: list[str] = []
        entries: list[tuple] = []
        pending: list = []
        issues: list[dict] = []
        raw_vals: dict[str, str] = {}
        src_vals: dict[str, object] = {}
        src_cells: dict[str, str] = {}
        for col in out_cols:
            name = col["name"]
            src = col["source"]
            value, cell, origin, rname, group = None, "", "empty", "", ""
            if "span" in src:
                key = f"{src['span']}#{src.get('occurrence', 1)}"
                got = sv.get(key)
                lvl = col.get("fill_down")
                b = ctx.current(lvl) if lvl else None
                if got is not None:
                    value, cell, origin, rname = got.value, f"{got.col}{r}", "span", rule["name"]
                    if b is not None:
                        b.fill[name] = (value, cell, b.segment, rule["name"])
                elif b is not None and name in b.fill:
                    value, cell, seg, rname = b.fill[name]
                    origin = "fill_down" if seg == b.segment else "continuation_fill"
            else:
                fv = ctx.lookup(src["field"])
                if fv is not None:
                    value, cell, origin, rname, group = fv.value, fv.cell, "field", fv.rule, fv.group
            raw_vals[name] = as_text(value) if value is not None else ""
            src_vals[name] = value
            src_cells[name] = cell
            converted = False
            if value is None:
                s = ""
            else:
                try:
                    if name in chains:
                        s = _run_chain(name, value, cell, pending)
                    else:
                        s = cv.apply(col["convert"], value)
                    converted = True
                except cv.ConvertError as exc:
                    if quarantine and name in chains:        # record-level: a chain cannot convert this value
                        kind_ = "unmapped_value" if "no mapping for" in str(exc) else "unparseable_value"
                        issues.append({"excel_row": r, "column": name, "cell": cell, "issue_kind": kind_,
                                       "source_value": as_text(value),
                                       "reason": f"column {name}: {exc}",
                                       "suggested_action": ISSUE_ACTIONS[kind_]})
                        values.append("")
                        continue
                    err(f"cell {cell}: column {name!r}: {exc}")
                    s = ""
            prob = cv.validate(s, col.get("validate", {}))
            if prob and quarantine and s == "" and col.get("validate", {}).get("required"):
                if not cell and "span" in src:              # the empty cell: the span's first column on this row
                    sp_ = spec.spans.get(f"{src['span']}#{src.get('occurrence', 1)}")
                    cell = f"{get_column_letter(sp_.first_col)}{r}" if sp_ else ""
                issues.append({"excel_row": r, "column": name, "cell": cell, "issue_kind": "required_empty",
                               "source_value": as_text(value) if value is not None else "",
                               "reason": f"column {name}: required value is empty",
                               "suggested_action": ISSUE_ACTIONS["required_empty"]})
                values.append("")
                continue
            if prob:
                err(f"row {r}: column {name!r}" + (f" (cell {cell})" if cell else "") + f": {prob}")
            values.append(s)
            if s != "" or (converted and name in chains):     # a chain may turn a value into "" (e.g. trim)
                entries.append((csv_row_no, name, cell, origin, rname, group))
        if observe is not None or scan_rows is not None:
            seen = {k: (src_vals[k], src_cells[k]) for k in src_vals}
            if observe is not None:
                observe(r, seen)
            if scan_rows is not None:
                scan_rows.append((r, seen))
        date_in_range(src_vals, r)                   # file-level: every data row, quarantined ones too
        if issues:                                   # quarantined: not in the CSV, not counted in the chains
            for e in issues:
                e.update({f"key_{k}": raw_vals.get(k, "") for k in record_keys})
            exceptions.extend(issues)
            quarantined_rows.add(r)
            return
        for args in pending:
            _commit_chain(*args)
        for c in by_kind["required_fields"]:
            c.evaluated += 1
            for f, s in zip([c_["name"] for c_ in out_cols], values):
                if f in c.cfg["fields"] and s == "":
                    c.fail(row=r, column=f, problem="empty")
        csv_rows.append(values)
        smap.extend(entries)

    for r, cells in chain(first, rows_iter):
        rows_seen += 1
        row = row_dict(cells, spec)
        rule = spec.match_rule(row)
        if rule is None:
            if row:
                unclassified.append(r)
                counts["UNCLASSIFIED"] += 1
                ledger.append({"excel_row": r, "rule_name": "", "rule_kind": "UNCLASSIFIED", "level": "",
                               "block_key": "", "subtype": "", "cells_consumed": ""})
                cols_ = sorted(row, key=lambda c: (len(c), c))
                fpw = spec.raw["fingerprint"]
                if looks_like_header(row, fpw["header_labels"]):
                    got = [(norm_label(str(row[c])), c) for c in cols_ if isinstance(row[c], str)]
                    hd = header_diff(fpw["header_labels"], fpw["header_cols"], [g[0] for g in got], [g[1] for g in got])
                    err(f"row {r}: header row differs from the layout's header: " + "; ".join(hd or ["other cells"]))
                else:
                    err(f"row {r}: no rule matches (non-empty columns {cols_})")
            else:
                counts["UNCLASSIFIED_BLANK"] += 1
                err(f"row {r}: blank row and the spec has no blank rule")
            continue
        name, kind = rule["name"], rule["kind"]
        counts[name] += 1
        rows_by_rule[name].append(r)
        cap = capture(rule, row, r) if rule.get("_captures") else {}
        if cap is None:
            continue
        try:
            if kind == "column_header":
                header_seen += 1
                if header_seen > 1 and not rule["repeats"]:
                    err(f"row {r}: column header repeated, but the spec says it does not repeat")
            elif kind == "report_field":
                ctx.report_fields.update(cap)
                note_ranges(cap, r)
            elif kind == "block_start":
                ctx.header(rule["level"], r, cap)
            elif kind == "block_field":
                ctx.add_fields(rule["level"], r, cap)
            elif kind == "totals":
                totals_row(rule, row, r, cap)
            elif kind in ("exclude", "data"):
                ctx.row(r)
                end_of_block_checks()
                if kind == "data" or rule.get("data_like"):
                    sv, problems = spans.read(row, strict=True)
                    for p in problems:
                        err(f"row {r}: {p}")
                    accumulate(rule, sv, r, is_data=(kind == "data"))
                    if kind == "data":
                        row_checks(sv, r)
                        emit_row(rule, row, sv, r)
        except ContextError as exc:
            err(str(exc))
        if row:
            lvl, key = _ledger_level(rule, ctx)
            ledger.append({"excel_row": r, "rule_name": name, "rule_kind": kind, "level": lvl, "block_key": key,
                           "subtype": "quarantined" if r in quarantined_rows else "",
                           "cells_consumed": " ".join(f"{c}{r}" for c in consumed_cols[name] if c in row)})
        end_of_block_checks()
    ctx.finish()
    end_of_block_checks()
    errors.extend(ctx.errors)
    for e in ledger:
        if e["rule_kind"] == "block_start":
            e["subtype"] = ctx.stats[e["level"]].subtype_by_row.get(e["excel_row"], "")
    timing["stream_s"] = round(time.perf_counter() - t, 3)

    # ---- report dates: every section states the same range; the file-name date lies in it
    for c in by_kind["report_date_consistency"]:
        rs = date_ranges[c.name]
        c.details = {"date_ranges": len(rs)}
        if not rs:
            c.fail(problem="no report date range found")
            continue
        for rr, lo, hi in rs:
            if lo is None or hi is None:
                c.fail(row=rr, problem="report date range cannot be read")
            elif lo > hi:
                c.fail(row=rr, problem="report date range ends before it starts")
        if c.cfg.get("sections_agree", True):
            first = rs[0]
            for rr, lo, hi in rs[1:]:
                if (lo, hi) != first[1:]:
                    c.fail(row=rr, first_range_row=first[0],
                           problem="this section's report date range differs from the first section's")
        g = c.cfg.get("filename_date_group")
        if g:
            m = re.fullmatch(feed["filename_regex"], path.name) if feed else None
            fd = _as_date(m.group(g), c.cfg["filename_date_format"]) if m and m.groupdict().get(g) else None
            lo, hi = rs[0][1], rs[0][2]
            # file-name findings: a warning unless the EDL makes the file name strict (file.file_name_rule: strict)
            strict = (((spec.edl.doc if spec.edl else {}) or {}).get("file") or {}).get("file_name_rule") == "strict"
            if fd is None:
                (c.fail if strict else c.warn)(
                    problem=f"the file name has no date in group {g!r} in the expected format")
            elif lo is not None and hi is not None and not lo <= fd <= hi:
                (c.fail if strict else c.warn)(range_row=rs[0][0],
                                               problem="the date in the file name lies outside the report date range")
        for rr, (n, first) in sorted(out_of_range[c.name].items()):
            c.fail(range_row=rr, first_row=first, rows=n, column=c.cfg["data_date"],
                   problem="data rows dated outside the report date range of their section")

    # ---- report-level totals: exactly one totals row for the whole report
    for c in by_kind["block_totals"]:
        if c.cfg["level"] == REPORT_LEVEL and report_block.totals_rows != 1:
            c.fail(problem=f"the report has {report_block.totals_rows} report totals rows (expected 1)")

    # ---- distinct keys
    for c in by_kind["distinct_keys"]:
        st = ctx.stats[c.cfg["level"]]
        c.evaluated = st.new_blocks
        c.details = {"blocks": st.new_blocks, "distinct_keys": len(st.keys)}
        for k, n in st.keys.items():
            if n > 1:
                c.fail(problem=f"a key appears in {n} separate {c.cfg['level']} blocks")
    for name, n in overnight.items():
        checks[name].details["overnight_rows"] = n

    # ---- report
    check_results = [c.result() for c in checks.values()]
    failed_checks = [c["name"] for c in check_results if c["status"] == "fail"]
    for c in check_results:
        if c["status"] == "warn":
            warnings.append(f"check {c['name']}: {c['warning_count']} warning(s)")
    if chains:
        report["conversions"] = {
            "columns": {c: {"chain": ch.labels, "from": ch.source, "library_sha256": ch.library_sha256,
                            "cells": conv_cells[c], "steps": [st.as_dict() for st in conv_stats[c]],
                            "examples": conv_examples[c],
                            "unmapped_cells": unmapped_cells[c]}
                        for c, ch in chains.items()},
            "mappings": {t.name: {"version": t.version, "file": t.file, "sha256": t.sha256, "rows": t.rows}
                         for ch in chains.values() for t in ch.tables.values()},
            "examples_are": "source cell -> CSV value, as shapes (A capital letter, a small letter, 9 digit; "
                            "other characters kept)",
        }
        for c, ch in chains.items():
            for st, stt in zip(ch.steps, conv_stats[c]):
                if isinstance(st, dict) and "map" in st and stt.unmapped and st["map"]["on_unmapped"] == "warn":
                    warnings.append(f"column {c}: {stt.unmapped} value(s) not in mapping table {st['map']['table']} "
                                    "kept as written (on_unmapped: warn)")
    accounted = sum(counts.values())
    report.update({
        "rows_read": rows_seen,
        "rows_accounted_by_rules": accounted,
        "rule_counts": dict(sorted(counts.items())),
        "rows_by_rule": {k: _ranges(v) for k, v in sorted(rows_by_rule.items())},
        "unclassified_rows": unclassified[:MAX_LISTED],
        "levels": {lv: ctx.stats[lv].as_dict() for lv in ctx.names},
        "checks": check_results,
        "warnings": warnings,
    })
    breaks = set(main.row_breaks)
    for lv, st in report["levels"].items():
        st["reconciles"] = st["headers"] == st["new_blocks"] + st["continuations"] + st["orphans"]
        rep_rows = [r_ for r_, sub in ctx.stats[lv].subtype_by_row.items() if sub == "orphan:repeat_of_previous"]
        if rep_rows:
            st["page_break_diagnostic"] = (
                {"row_breaks_in_sheet": 0, "note": "the sheet has no <rowBreaks>; not verifiable"} if not breaks else
                {"row_breaks_in_sheet": len(breaks), "repeat_of_previous": len(rep_rows),
                 "right_after_a_page_break": sum(1 for r_ in rep_rows if (r_ - 1) in breaks)})
        if not st["reconciles"]:
            errors.append(f"level {lv}: headers {st['headers']} != new blocks + continuations + orphans")
    if accounted != rows_seen:
        errors.append(f"{rows_seen} rows read but {accounted} accounted for by rules")
    if failed_checks:
        errors.append(f"checks failed: {failed_checks}")
    if quarantine:
        share = len(quarantined_rows) / data_rows_emitted if data_rows_emitted else 0.0
        by_kind = collections.Counter(e["issue_kind"] for e in exceptions)
        report["exceptions"] = {"policy": "quarantine", "max_share": max_share, "data_rows": data_rows_emitted,
                                "rows": len(quarantined_rows), "issues": len(exceptions),
                                "by_kind": dict(sorted(by_kind.items())), "share": round(share, 6), "file": None}
        if quarantined_rows and (max_share is None or share > max_share + 1e-12):
            errors.append(f"exceptions: {len(quarantined_rows)} of {data_rows_emitted} data rows quarantined "
                          f"({share:.1%}), above max_exception_share {max_share}; the whole file fails")
            errors.extend(f"row {e['excel_row']}: {_mask(e['reason'])}" for e in exceptions[:MAX_LISTED])

    feed_name = feed["name"] if feed else "unknown-feed"
    out_dir = base / client / feed_name
    csv_name = None
    if out_cols and not errors:
        try:
            csv_name = _output_name(feed, path, ctx)
        except (KeyError, ValueError) as exc:
            errors.append(f"output file name: {exc}")
    report["errors"] = errors[:500]
    report["error_count"] = len(errors)
    report["output_rows"] = len(csv_rows)
    timing["total_s"] = round(time.perf_counter() - t0, 3)
    report["timing"] = timing

    led = render_ledger(ledger)
    report["rowledger"] = {"rows": len(ledger), "sha256": hashlib.sha256(led).hexdigest()}
    if errors:
        report["status"] = "error"
        fdir = base / "failed" / client / feed_name
        atomic_write(fdir / f"{path.stem}.rowledger.csv", led)
        report["rowledger"]["file"] = f"{path.stem}.rowledger.csv"
        _store_scan(report, fdir, path.stem, path.name, client, spec, scan_rows)
        rp = fdir / f"{path.stem}.convert_report.json"
        write_json(rp, report)
        return Result("error", path, spec.name, None, None, rp, report)
    if not out_cols:
        report["status"] = "parsed"
        report["note"] = "spec has no output defined (blocked); parsed and checked only, no CSV written"
        atomic_write(out_dir / f"{path.stem}.rowledger.csv", led)
        report["rowledger"]["file"] = f"{path.stem}.rowledger.csv"
        _store_scan(report, out_dir, path.stem, path.name, client, spec, scan_rows)
        rp = out_dir / f"{path.stem}.convert_report.json"
        write_json(rp, report)
        return Result("parsed", path, spec.name, None, None, rp, report)

    t = time.perf_counter()
    header = [c["name"] for c in out_cols]
    data = render_csv(header, csv_rows, raw["csv"])
    sm = render_sourcemap(smap)
    csv_path = out_dir / csv_name
    stem = csv_path.stem
    sm_path = out_dir / f"{stem}.sourcemap.csv"
    report["status"] = "ok"
    report["output"] = {"csv": csv_name, "csv_sha256": hashlib.sha256(data).hexdigest(), "csv_bytes": len(data),
                        "sourcemap": sm_path.name, "sourcemap_sha256": hashlib.sha256(sm).hexdigest(),
                        "sourcemap_entries": len(smap)}
    if quarantine and exceptions:
        ex = render_exceptions(exceptions, record_keys)
        ex_name = f"{stem}.exceptions.csv"
        atomic_write(out_dir / ex_name, ex)
        report["exceptions"].update(file=ex_name, sha256=hashlib.sha256(ex).hexdigest())
    atomic_write(csv_path, data)
    atomic_write(sm_path, sm)
    atomic_write(out_dir / f"{stem}.rowledger.csv", led)
    report["rowledger"]["file"] = f"{stem}.rowledger.csv"
    _store_scan(report, out_dir, stem, path.name, client, spec, scan_rows)
    timing["write_s"] = round(time.perf_counter() - t, 3)
    timing["total_s"] = round(time.perf_counter() - t0, 3)
    rp = out_dir / f"{stem}.convert_report.json"
    write_json(rp, report)
    return Result("ok", path, spec.name, csv_path, sm_path, rp, report)


def _store_scan(report: dict, folder: Path, stem: str, file_name: str, client: str, spec: Spec,
                scan_rows: list | None) -> None:
    """The issue scan of this conversion (shape-only) as <stem>.scan.json; a summary in the report."""
    if scan_rows is None:
        return
    from src.converter.scan import scan_observed            # scan imports this module
    t = time.perf_counter()
    doc = scan_observed(file_name, client, spec, scan_rows, report, show_values=False)
    doc["run_id"] = report.get("run_id")
    doc["source_sha256"] = report["source"]["sha256"]
    data = (json.dumps(doc, indent=1, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    atomic_write(folder / f"{stem}.scan.json", data)
    report["issue_scan"] = {"file": f"{stem}.scan.json", "sha256": hashlib.sha256(data).hexdigest(),
                            "by_status": doc.get("by_status"), "totals": doc.get("totals"),
                            "changes": doc.get("changes"), "seconds": round(time.perf_counter() - t, 3)}


class _None:
    value = None


_NONE = _None()


def _k(ref: str) -> str:
    return ref if "#" in ref else f"{ref}#1"


def _output_name(feed: dict, path: Path, ctx: Context) -> str:
    of = feed.get("output_filename")
    if not of:
        raise ValueError("feed has no output_filename")
    vals = {"stem": path.stem}
    for vn, v in (of.get("vars") or {}).items():
        fv = ctx.report_fields.get(v["field"])
        if fv is None:
            raise KeyError(f"field {v['field']!r} for {{{vn}}} was not captured")
        vals[vn] = dt.datetime.strptime(fv.value, v["parse"]).strftime(v["format"])
    return of["template"].format(**vals)


def _rule_cols(rule: dict, raw: dict) -> list[str]:
    """Columns a rule tests or captures (the cells it 'consumes'), left to right."""
    when = rule["when"]
    cols: list[str] = []
    if "matches_header" in when:
        cols += raw["fingerprint"]["header_cols"]
    elif "all" in when:
        cols += [c["col"] for c in when["all"] if c.get("type") != "empty"]
    elif "col" in when and when.get("type") != "empty":
        cols.append(when["col"])
    cols += [c["col"] for c in rule.get("captures", [])]
    return sorted(set(cols), key=lambda c: (len(c), c))


def _ledger_level(rule: dict, ctx: Context) -> tuple[str, str]:
    kind = rule["kind"]
    if kind == "totals" and rule["level"] == REPORT_LEVEL:
        return REPORT_LEVEL, ""
    if kind in ("block_start", "block_field", "totals"):
        lv = rule["level"]
        p, b = ctx.pending[lv], ctx.block[lv]
        key = (p.key if p else None) or (b.key if b else None)
        return lv, "|".join(map(str, key)) if key else ""
    if kind in ("data", "exclude"):
        for lv in reversed(ctx.names):
            b = ctx.block[lv]
            if b is not None:
                return lv, "|".join(map(str, b.key))
    return "", ""
