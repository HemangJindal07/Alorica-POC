"""
Profiler and discovery report (Step 1).

Scans one or more input roots (read-only) and writes a JSON and Markdown
report covering:

- Excel workbooks (.xlsx/.xlsm): structure, data traps, the row-shape census,
  a layout preview, the fingerprint, and grouping into layout families.
- CSV files (for example client reference outputs): encoding, BOM, line
  endings, header, row counts, trailing empty rows, quoting, column shapes.

Cell values are REDACTED by default. Only layout text is printed verbatim:
the title, column-header labels and "Label:" prefixes. Every other value is
reduced to a kind (<text>, <num>, ...) or a character shape (letters -> a,
digits -> 9). `--show-values` turns redaction off for local use only.
"""

from __future__ import annotations

import collections
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

from src.converter import fingerprint as fpmod
from src.converter.reader import iter_rows, scan_structure

EXCEL_EXT = {".xlsx", ".xlsm"}
UNSUPPORTED_EXT = {".xls"}
CSV_EXT = {".csv"}
BOM = b"\xef\xbb\xbf"
PREVIEW_ROWS = 15
TOP_SHAPES = 15

_LABEL = re.compile(r"^([A-Za-z][A-Za-z ]{0,30}):(\s|$)")
_DATE_TXT = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$")
_TIME_TXT = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?\s?[AaPp][Mm]$")
_DATETIME_TXT = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}(:\d{2})?\s?([AaPp][Mm])?$")
_NUM_TXT = re.compile(r"^-?\d+(\.\d+)?$")


# --------------------------------------------------------------------------- redaction

def kind(v: object) -> str:
    """Redacted kind of a cell value. Only "Label:" prefixes are kept verbatim."""
    if isinstance(v, bool):
        return "BOOL"
    if isinstance(v, dt.datetime):
        return "DT"
    if isinstance(v, dt.date):
        return "DATE"
    if isinstance(v, dt.time):
        return "TIME"
    if isinstance(v, (int, float)):
        return "NUM"
    s = str(v).strip()
    if s == "":
        return "EMPTYSTR"
    m = _LABEL.match(s)
    if m:
        return f"'{m.group(1)}:'"
    if _DATETIME_TXT.match(s):
        return "DATETIME_TXT"
    if _DATE_TXT.match(s):
        return "DATE_TXT"
    if _TIME_TXT.match(s):
        return "TIME12_TXT"
    if s in ("Yes", "No"):
        return "YES_NO"
    if _NUM_TXT.match(s):
        return "NUM_TXT"
    if s.startswith("*"):
        return "STAR_TXT"
    if "total" in s.lower():
        return "TOTAL_TXT"
    return "TXT"


def char_shape(s: str) -> str:
    """Letters -> a (runs collapsed), digits -> 9. Keeps spaces and punctuation."""
    s = re.sub(r"[^\W\d_]+", "a", s)
    return re.sub(r"\d", "9", s)


def show(v: object, show_values: bool, layout: bool = False) -> str:
    """Render a value for the report: verbatim only for layout text or --show-values."""
    if show_values or layout:
        if isinstance(v, (dt.datetime, dt.date, dt.time)):
            return v.isoformat()
        return repr(v)[:60]
    return kind(v)


# --------------------------------------------------------------------------- workbook

def _fixed_decimals(fmt: str) -> int | None:
    """Decimals shown by a number format's first section; None for General/text."""
    if not fmt or fmt == "General" or fmt == "@":
        return None
    sec = fmt.split(";")[0]
    sec = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", sec)
    m = re.search(r"\.([0#?]+)", sec)
    if m:
        return len(m.group(1))
    return 0 if re.search(r"[0#?]", sec) else None


def _shows_seconds(fmt: str) -> bool:
    return bool(re.search(r"(?<![a-z])s", re.sub(r'"[^"]*"|\[[^\]]*\]', "", fmt or "").lower()))


def profile_workbook(path: str, show_values: bool = False) -> dict:
    t0 = time.perf_counter()
    p = Path(path)
    structure = scan_structure(p)
    out: dict = {
        "path": str(p),
        "kind": "workbook",
        "size_bytes": p.stat().st_size,
        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        "date_system": "1904" if structure.date1904 else "1900",
        "defined_names": [
            {**d, "value": d["value"] if (show_values or d["broken_ref"] or d["name"].startswith("_xlnm"))
             else "<redacted>"} for d in structure.defined_names
        ],
        "sheets": [],
    }
    for idx, s in enumerate(structure.sheets):
        sh: dict = {k: v for k, v in asdict(s).items() if k != "part"}
        sh["name"] = s.name if show_values else re.sub(r"\d", "9", s.name)
        sh.update(_profile_sheet_values(p, idx, show_values))  # hidden sheets too: they may hold data
        out["sheets"].append(sh)
    first = out["sheets"][0] if out["sheets"] else {}
    out["fingerprint"] = first.get("fingerprint")
    out["seconds"] = round(time.perf_counter() - t0, 3)
    return out


def _profile_sheet_values(p: Path, sheet_idx: int, show_values: bool) -> dict:
    types = collections.Counter()
    precision_loss = 0
    precision_examples: list[str] = []
    hidden_seconds = 0
    hidden_seconds_examples: list[str] = []
    empty_strings = 0
    padded_strings = 0
    leading_zero_text = 0
    long_digit_text = 0
    long_ints = 0
    blank_rows = 0
    shapes = collections.Counter()
    shape_first_row: dict[str, int] = {}
    first_rows: list[tuple[int, list]] = []
    preview: list[str] = []
    n_rows = 0
    fp = None
    header_set: tuple | None = None

    def census(r: int, cells: list) -> None:
        nonlocal blank_rows
        vals = [c for c in cells if c.value != ""]
        if not vals:
            blank_rows += 1
            sig = "(blank)"
        elif header_set and tuple(fpmod.norm_label(str(c.value)) for c in vals) == header_set:
            sig = "HEADER(" + " ".join(c.col for c in vals) + ")"
        else:
            sig = " ".join(f"{c.col}:{kind(c.value)}" for c in cells)
        shapes[sig] += 1
        shape_first_row.setdefault(sig, r)

    for r, cells in iter_rows(p, sheet_idx):
        n_rows = r
        if fp is None:
            first_rows.append((r, cells))
            if len(first_rows) == fpmod.SCAN_ROWS:
                fp = fpmod.detect(first_rows)
                header_set = tuple(fp.header_labels) if fp.header_row else None
                for br, bcells in first_rows:  # census for the buffered rows, now that the header is known
                    census(br, bcells)
        else:
            census(r, cells)
        for c in cells:
            v = c.value
            types[(type(v).__name__, c.number_format)] += 1
            if isinstance(v, float):
                d = _fixed_decimals(c.number_format)
                if d is not None and abs(v - round(v, d)) > 1e-12 * max(1.0, abs(v)):
                    precision_loss += 1
                    if len(precision_examples) < 3:
                        precision_examples.append(f"{c.col}{r}")
            elif isinstance(v, int) and not isinstance(v, bool) and abs(v) >= 10**15:
                long_ints += 1
            elif isinstance(v, dt.datetime):
                if (v.second or v.microsecond) and not _shows_seconds(c.number_format):
                    hidden_seconds += 1
                    if len(hidden_seconds_examples) < 3:
                        hidden_seconds_examples.append(f"{c.col}{r}")
            elif isinstance(v, str):
                if v == "":
                    empty_strings += 1
                else:
                    if v != v.strip() or "  " in v:
                        padded_strings += 1
                    t = v.strip()
                    if re.fullmatch(r"0\d+", t):
                        leading_zero_text += 1
                    if re.fullmatch(r"\d{16,}", t):
                        long_digit_text += 1
    if fp is None:  # sheet shorter than SCAN_ROWS
        fp = fpmod.detect(first_rows)
        header_set = tuple(fp.header_labels) if fp.header_row else None
        for br, bcells in first_rows:
            census(br, bcells)
    header_set = set(fp.header_labels)
    for r, cells in first_rows[:PREVIEW_ROWS]:
        parts = []
        for c in cells:
            layout = (fp.title_cell == f"{c.col}{r}") or (r == fp.header_row and isinstance(c.value, str)) \
                or (isinstance(c.value, str) and fpmod.norm_label(c.value) in header_set)
            parts.append(f"{c.col}={show(c.value, show_values, layout)}")
        preview.append(f"{r:4d} | " + " | ".join(parts))

    return {
        "rows_read": n_rows,
        "fingerprint": asdict(fp),
        "type_format_census": [
            {"type": t, "number_format": f, "count": n} for (t, f), n in types.most_common(12)
        ],
        "traps": {
            "precision_beyond_display": precision_loss,
            "precision_examples": precision_examples,
            "datetime_hidden_seconds": hidden_seconds,
            "hidden_seconds_examples": hidden_seconds_examples,
            "empty_string_cells": empty_strings,
            "padded_strings": padded_strings,
            "leading_zero_text": leading_zero_text,
            "long_digit_text_16plus": long_digit_text,
            "long_ints_16plus": long_ints,
            "blank_rows": blank_rows,
        },
        "row_shapes": [
            {"count": n, "first_row": shape_first_row[sig], "shape": sig}
            for sig, n in shapes.most_common(TOP_SHAPES)
        ],
        "row_shapes_distinct": len(shapes),
        "preview": preview,
    }


# --------------------------------------------------------------------------- csv

def profile_csv(path: str, show_values: bool = False) -> dict:
    t0 = time.perf_counter()
    p = Path(path)
    b = p.read_bytes()
    out: dict = {
        "path": str(p),
        "kind": "csv",
        "size_bytes": len(b),
        "sha256": hashlib.sha256(b).hexdigest(),
        "bom": b.startswith(BOM),
    }
    crlf = b.count(b"\r\n")
    out["line_endings"] = {"crlf": crlf, "lf_only": b.count(b"\n") - crlf, "cr_only": b.count(b"\r") - crlf}
    out["ends_with_newline"] = b.endswith(b"\n")
    try:
        text = b.decode("utf-8-sig")
        out["encoding"] = "utf-8 (valid)"
    except UnicodeDecodeError as exc:
        out["encoding"] = f"NOT valid UTF-8 at byte {exc.start}"
        text = b.decode("utf-8-sig", errors="replace")
    out["non_ascii_chars"] = sum(1 for ch in text if ord(ch) > 127)

    rows = list(csv.reader(io.StringIO(text, newline="")))
    header = rows[0] if rows else []
    body = rows[1:]
    empty = [i for i, r in enumerate(body) if all(f == "" for f in r)]
    trailing = 0
    for r in reversed(body):
        if all(f == "" for f in r):
            trailing += 1
        else:
            break
    data = [r for r in body if not all(f == "" for f in r)]
    out.update({
        "header": header,
        "header_raw": text.split("\n", 1)[0].rstrip("\r"),
        "columns": len(header),
        "column_count_distribution": dict(collections.Counter(len(r) for r in rows)),
        "lines_total": len(rows),
        "data_rows": len(data),
        "trailing_empty_rows": trailing,
        "internal_empty_rows": len(empty) - trailing,
    })

    # quoting style (physical-line scan; good enough for discovery)
    quoted = needed = 0
    for line in text.splitlines()[1:2001]:
        for m in re.finditer(r'(?:^|,)"((?:[^"]|"")*)"(?=,|$)', line):
            quoted += 1
            inner = m.group(1)
            if "," in inner or '""' in inner:
                needed += 1
    out["quoting"] = {
        "sampled_lines": min(2000, max(0, len(text.splitlines()) - 1)),
        "quoted_fields": quoted,
        "quoted_when_needed": needed,
        "quoted_unnecessarily": quoted - needed,
        "style": "minimal" if quoted == needed else "more than minimal",
    }

    cols = []
    for j, h in enumerate(header):
        col = [r[j] for r in data if j < len(r)]
        sh = collections.Counter((v if show_values else char_shape(v)) for v in col)
        cols.append({
            "header": h,
            "blank": sum(1 for v in col if v == ""),
            "leading_or_trailing_space": sum(1 for v in col if v != v.strip()),
            "top_shapes": [[s, n] for s, n in sh.most_common(4)],
            "distinct_shapes": len(sh),
        })
    out["column_profile"] = cols
    out["seconds"] = round(time.perf_counter() - t0, 3)
    return out


# --------------------------------------------------------------------------- run

def discover(roots: list[Path]) -> list[Path]:
    files = []
    for root in roots:
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.name.startswith((".", "~$")):
                if p.suffix.lower() in EXCEL_EXT | CSV_EXT | UNSUPPORTED_EXT:
                    files.append(p)
    return files


def _profile_one(args: tuple[str, bool]) -> dict:
    path, show_values = args
    ext = Path(path).suffix.lower()
    try:
        if ext in EXCEL_EXT:
            return profile_workbook(path, show_values)
        if ext in CSV_EXT:
            return profile_csv(path, show_values)
        return {"path": path, "kind": "unsupported", "error": f"{ext} is not supported (convert to .xlsx)"}
    except Exception as exc:  # report, never crash the whole run
        return {"path": path, "kind": "error", "error": f"{type(exc).__name__}: {exc}"}


def group_families(results: list[dict]) -> list[dict]:
    fams: dict[str, dict] = {}
    for r in results:
        if r.get("kind") != "workbook":
            continue
        fp = r.get("fingerprint") or {}
        fid = fp.get("id") or "no-header-detected"
        f = fams.setdefault(fid, {
            "id": fid, "title": fp.get("title"), "title_cell": fp.get("title_cell"),
            "header_row": fp.get("header_row"),
            "header": list(zip(fp.get("header_cols", []), fp.get("header_labels", []))),
            "files": [],
        })
        f["files"].append(r["path"])
    out = sorted(fams.values(), key=lambda f: (f["title"] or "", f["id"]))
    for i, f in enumerate(out, 1):
        f["label"] = f"FAM{i}"
    return out


def run(roots: list[Path], out_dir: Path, workers: int, show_values: bool, rel_to: Path) -> dict:
    for root in roots:
        try:
            out_dir.resolve().relative_to(root.resolve())
            raise SystemExit(f"Refusing to write the report inside an input root: {out_dir}")
        except ValueError:
            pass
    t0 = time.perf_counter()
    files = discover(roots)
    jobs = [(str(f), show_values) for f in files]
    with ProcessPoolExecutor(max_workers=max(1, min(workers, len(jobs) or 1))) as ex:
        results = list(ex.map(_profile_one, jobs))
    for r in results:
        r["path"] = os.path.relpath(r["path"], rel_to)
    report = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "roots": [os.path.relpath(r, rel_to) for r in roots],
        "redacted": not show_values,
        "files": results,
        "families": group_families(results),
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "profile.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    (out_dir / "profile.md").write_text(render_markdown(report), encoding="utf-8")
    return report


# --------------------------------------------------------------------------- markdown

def _md_escape(s: object) -> str:
    return str(s).replace("|", "\\|")


def render_markdown(rep: dict) -> str:
    L: list[str] = []
    w = L.append
    w("# Profile and discovery report")
    w("")
    w(f"Generated {rep['generated_at']} · roots: {', '.join(rep['roots'])} · "
      f"{'**values redacted**' if rep['redacted'] else '**VALUES SHOWN (local use only)**'} · "
      f"{rep['elapsed_seconds']} s")
    w("")
    wbs = [f for f in rep["files"] if f["kind"] == "workbook"]
    csvs = [f for f in rep["files"] if f["kind"] == "csv"]
    other = [f for f in rep["files"] if f["kind"] not in ("workbook", "csv")]
    w(f"Files: {len(wbs)} workbooks, {len(csvs)} CSV, {len(other)} unsupported/errors.")
    w("")

    w("## Layout families")
    w("")
    w("| Family | Title (cell) | Header row | Header labels (col) | Files |")
    w("|---|---|---|---|---|")
    for f in rep["families"]:
        hdr = ", ".join(f"{c}:{_md_escape(l)}" for c, l in f["header"])
        w(f"| {f['label']} `{f['id']}` | {_md_escape(f['title'])} ({f['title_cell']}) | {f['header_row']} | {hdr} | {len(f['files'])} |")
    w("")
    for f in rep["families"]:
        w(f"- **{f['label']}**: " + "; ".join(f"`{p}`" for p in f["files"]))
    w("")

    w("## Workbooks: structure and traps")
    w("")
    w("| File | Fam | Rows | Date sys | Sheets | Merges | Hidden rows empty / data | Hidden cols empty / data | Formulas (no cache) | Errors | Broken names | Precision > display | Hidden seconds | Empty-str | Padded str | Blank rows | Shapes | s |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    fam_of = {p: f["label"] for f in rep["families"] for p in f["files"]}
    for r in wbs:
        s = r["sheets"][0]
        t = s["traps"]
        broken = sum(1 for d in r["defined_names"] if d["broken_ref"])
        w("| " + " | ".join(str(x) for x in [
            f"`{r['path']}`", fam_of.get(r["path"], "-"), s["rows_read"], r["date_system"],
            f"{len(r['sheets'])} ({', '.join(x['state'] for x in r['sheets'])})", s["merged_count"],
            f"{len(s['hidden_rows_empty'])} / {len(s['hidden_rows_with_data'])}",
            f"{len(s['hidden_cols_empty'])} / {len(s['hidden_cols_with_data'])}",
            f"{s['formula_count']} ({len(s['formulas_without_cached'])})", len(s["error_cells"]), broken,
            t["precision_beyond_display"], t["datetime_hidden_seconds"], t["empty_string_cells"],
            t["padded_strings"], t["blank_rows"], s["row_shapes_distinct"], r["seconds"],
        ]) + " |")
    w("")
    flags = []
    for r in wbs:
        for s in r["sheets"]:
            if s["hidden_rows_with_data"] or s["hidden_cols_with_data"]:
                flags.append(f"- FAIL-FOR-REVIEW `{r['path']}`: hidden rows/cols WITH data "
                             f"{s['hidden_rows_with_data'][:10]} {s['hidden_cols_with_data'][:10]}")
            if s["hidden_rows_empty"]:
                flags.append(f"- note `{r['path']}`: hidden EMPTY rows {s['hidden_rows_empty'][:10]} (ignored, listed)")
            if s["formulas_without_cached"]:
                flags.append(f"- FAIL `{r['path']}`: formulas without cached value {s['formulas_without_cached'][:10]}")
            if s["error_cells"]:
                flags.append(f"- FAIL `{r['path']}`: error cells {s['error_cells'][:10]}")
        for d in r["defined_names"]:
            if d["broken_ref"]:
                flags.append(f"- note `{r['path']}`: defined name `{d['name']}` = `{d['value']}` (broken, not a cell error)")
        if r["date_system"] == "1904":
            flags.append(f"- note `{r['path']}`: 1904 date system")
    if flags:
        w("**Flags**")
        w("")
        L.extend(flags)
        w("")

    w("## Layout preview and row-shape census (first file of each family)")
    w("")
    by_path = {r["path"]: r for r in wbs}
    for f in rep["families"]:
        r = by_path[f["files"][0]]
        s = r["sheets"][0]
        w(f"### {f['label']}: {_md_escape(f['title'])}")
        w("")
        w(f"Sample `{r['path']}` · used range {s['dimension']} · freeze {s['freeze_top_left']} · "
          f"type/format: " + "; ".join(f"{c['type']} `{c['number_format']}` ×{c['count']}"
                                       for c in s["type_format_census"][:4]))
        w("")
        w("```")
        L.extend(s["preview"])
        w("```")
        w("")
        w("| Rows | First row | Shape |")
        w("|---|---|---|")
        for sh in s["row_shapes"]:
            w(f"| {sh['count']} | {sh['first_row']} | `{_md_escape(sh['shape'])}` |")
        w("")

    if csvs:
        w("## CSV files")
        w("")
        w("| File | Bytes | BOM | Encoding | CRLF / LF / CR | Ends NL | Cols | Lines | Data rows | Trailing empty | Internal empty | Quoting | s |")
        w("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for c in csvs:
            le = c["line_endings"]
            w("| " + " | ".join(str(x) for x in [
                f"`{c['path']}`", c["size_bytes"], "yes" if c["bom"] else "no", c["encoding"],
                f"{le['crlf']} / {le['lf_only']} / {le['cr_only']}", "yes" if c["ends_with_newline"] else "no",
                c["columns"], c["lines_total"], c["data_rows"], c["trailing_empty_rows"],
                c["internal_empty_rows"],
                f"{c['quoting']['style']} ({c['quoting']['quoted_fields']} quoted in first {c['quoting']['sampled_lines']} lines, "
                f"{c['quoting']['quoted_unnecessarily']} unnecessary)", c["seconds"],
            ]) + " |")
        w("")
        seen = set()
        for c in csvs:
            key = c["header_raw"]
            if key in seen:
                continue
            seen.add(key)
            same = [x["path"] for x in csvs if x["header_raw"] == key]
            w(f"**Header** `{_md_escape(key)}` ({len(same)} file(s))")
            w("")
            w("| Column | Blank | Lead/trail space | Top shapes |")
            w("|---|---|---|---|")
            for col in c["column_profile"]:
                tops = ", ".join(f"`{_md_escape(s)}`×{n}" for s, n in col["top_shapes"])
                w(f"| {_md_escape(col['header'])} | {col['blank']} | {col['leading_or_trailing_space']} | {tops} |")
            w("")

    if other:
        w("## Unsupported files and errors")
        w("")
        for o in other:
            w(f"- `{o['path']}`: {o.get('error')}")
        w("")
    return "\n".join(L) + "\n"
