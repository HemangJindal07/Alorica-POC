"""
Issue scan (use case 6, step UC6-2): read-only, before cleansing.

For one source file and its layout, per output column: how many values show each issue kind, examples, and how
each finding stands against the layout's EDL:

- fixed         a step of the column's conversion chain changes the value and the output meets the EDL (step named)
- info          "kept as written per EDL": no step changes it, and the value as written already meets the EDL
- needs review  the output would violate the EDL (or the chain refuses the value) and no step fixes it

Issue kinds:

- spaces          extra or irregular spaces (leading/trailing, double, tabs, non-breaking or other odd spaces)
- case            inconsistent case (values written in a different case style than most of the column)
- date_formats    the date formats found (Excel date cells and text formats; day/month-ambiguous text)
- currency        currency symbols or thousands separators in amounts
- parentheses     negatives written in parentheses, e.g. (300.50)
- required_blank  blanks in a required column
- unmapped        values not in the mapping table of the column's chain

The file is read through the converter itself (a dry run into a throwaway temp folder, with an observer that
receives each data row's source values), so the scan sees exactly the cells a run would convert. Nothing is
written to the workspace and the source file is only read.

Values: `show_values=False` (the default) gives shapes only (A capital, a small letter, 9 digit). The dashboard,
which runs on this machine, asks for values; reason files and certificates never contain them.
"""

from __future__ import annotations

import collections
import datetime as dt
import functools
import re
import tempfile
from pathlib import Path

from src.converter import convert as cv
from src.converter.chain import as_text, shape
from src.converter.convert import ConvertError
from src.converter.engine import _mask, convert_file, record_policy
from src.converter.spec import Spec

KINDS = {
    "spaces": "Extra or irregular spaces",
    "case": "Inconsistent case",
    "date_formats": "Date formats found",
    "currency": "Currency symbols or thousands separators",
    "parentheses": "Negatives in parentheses",
    "required_blank": "Blank in a required column",
    "unmapped": "Value not in the mapping table",
}
NEEDS_REVIEW = "needs review"
INFO = "kept as written per EDL"
EXAMPLES = 3
SAMPLES = 10            # before -> after sample rows (rows with a change first)

_ODD_SPACE = re.compile(r"[\t\n\r   -​  　]")
_NUMBERISH = re.compile(r"\s*[-+(]?\s*(?:[$€£¥]|USD|EUR|GBP)?\s*[-+]?\d[\d.,]*\s*(?:[$€£¥]|USD|EUR|GBP)?\s*\)?\s*")
_CURRENCY = re.compile(r"[$€£¥]|\b(?:USD|EUR|GBP)\b")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
# text date formats recognised by the scan (label -> strptime); day/month order is reported as ambiguous
DATE_FORMATS = [
    ("YYYY-MM-DD", "%Y-%m-%d"), ("YYYY/MM/DD", "%Y/%m/%d"),
    ("MM/DD/YYYY", "%m/%d/%Y"), ("DD/MM/YYYY", "%d/%m/%Y"), ("MM/DD/YY", "%m/%d/%y"), ("DD/MM/YY", "%d/%m/%y"),
    ("MM-DD-YYYY", "%m-%d-%Y"), ("DD-MM-YYYY", "%d-%m-%Y"), ("DD.MM.YYYY", "%d.%m.%Y"),
    ("DD-Mon-YYYY", "%d-%b-%Y"), ("DD Mon YYYY", "%d %b %Y"), ("Mon DD, YYYY", "%b %d, %Y"),
    ("Month DD, YYYY", "%B %d, %Y"),
]


def has_spaces(t: str) -> bool:
    return t != t.strip() or "  " in t or bool(_ODD_SPACE.search(t))


def case_style(t: str) -> str | None:
    letters = [c for c in t if c.isalpha()]
    if not letters:
        return None
    if all(c.isupper() for c in letters):
        return "UPPER"
    if all(c.islower() for c in letters):
        return "lower"
    if t == t.title():
        return "Title"
    return "Mixed"


def date_formats(v: object) -> list[str]:
    """The format labels a value can be read with ('Excel date cell' for a real date)."""
    if isinstance(v, (dt.date, dt.datetime)):
        return ["Excel date cell"]
    if not isinstance(v, str):
        return []
    return list(_text_date_formats(v.strip()))


_DATEISH = re.compile(r"[0-9]{1,4}[-/. ][0-9A-Za-z]{1,9}[-/., ]{1,2}[0-9]{2,4}|[A-Za-z]{3,9} [0-9]{1,2}, [0-9]{4}")


@functools.lru_cache(maxsize=65536)
def _text_date_formats(t: str) -> tuple[str, ...]:
    """Cached per distinct text (columns repeat values); a cheap shape test first, strptime only for date-like text."""
    if len(t) > 20 or not _DATEISH.fullmatch(t):
        return ()
    out = []
    for label, fmt in DATE_FORMATS:
        try:
            dt.datetime.strptime(t, fmt)
        except ValueError:
            continue
        out.append(label)
    return tuple(out)


def _date_label(labels: list[str], v: str) -> tuple[str, bool]:
    """One label per value; MM/DD vs DD/MM both readable with different dates -> ambiguous."""
    pairs = [("MM/DD/YYYY", "DD/MM/YYYY"), ("MM/DD/YY", "DD/MM/YY"), ("MM-DD-YYYY", "DD-MM-YYYY")]
    for a, b in pairs:
        if a in labels and b in labels:
            fa = dict(DATE_FORMATS)[a]
            fb = dict(DATE_FORMATS)[b]
            if dt.datetime.strptime(v.strip(), fa) != dt.datetime.strptime(v.strip(), fb):
                return f"{a} or {b} (ambiguous)", True
            return a, False
    return labels[0], False


def numberish(t: str) -> bool:
    return bool(_NUMBERISH.fullmatch(t))


# --------------------------------------------------------------------------- chain attribution

def _run(chain, v: object) -> tuple[list[tuple[str, str]] | None, str | None]:
    """(per-step (before, after) texts, refusal message) for a value through a chain."""
    if chain is None:
        return None, None
    try:
        _, trace = chain.run(v)
    except ConvertError as exc:
        return None, str(exc)
    return [(b, a) for b, a, _ in trace], None


# --------------------------------------------------------------------------- the EDL (engine-side reading)

def edl_column(spec: Spec, name: str) -> dict | None:
    doc = spec.edl.doc if spec.edl else None
    return next((c for c in (doc or {}).get("columns", []) if c["name"] == name), None)


def meets_edl(c: dict | None, v: str) -> bool:
    """Whether an output value meets its EDL column: required, date/time format, number and decimals, case and the
    observed pattern. (The certificate's EDL check is the validator's own; this only classifies scan findings.)"""
    if c is None:
        return False
    if v == "":
        return not c.get("required")
    if c.get("type") in ("date", "time") and c.get("format"):
        try:
            dt.datetime.strptime(v, c["format"])
        except ValueError:
            return False
    if c.get("type") == "number":
        dp = c.get("decimals")
        if not re.fullmatch(r"-?\d+(\.\d+)?", v) or (dp is not None and not re.fullmatch(
                r"-?\d+" + (r"\.\d{%d}" % dp if dp else ""), v)):
            return False
    case = c.get("case")
    if case and v != (v.upper() if case == "upper" else v.lower()):
        return False
    pr = (c.get("observed") or {}).get("pattern")
    if pr and not re.fullmatch(pr["rule"], v, re.S):
        return False
    return True


def _output(col: dict, chain, v: object, trace) -> str | None:
    """The value the CSV would get (None: it cannot be converted)."""
    if v is None:
        return ""
    if chain is not None:
        return trace[-1][1] if trace else as_text(v)
    try:
        return cv.apply(col["convert"], v)
    except ConvertError:
        return None


def _first_step(chain, kinds: tuple[str, ...]) -> int | None:
    """The first step of one of these kinds; a map step counts for a text kind when its key normalisation
    (e.g. key: [trim, upper]) applies it before the lookup."""
    for i, st in enumerate(chain.steps if chain else []):
        k = st if isinstance(st, str) else next(iter(st))
        if k in kinds or (k == "map" and set(st["map"].get("key") or []) & set(kinds)):
            return i
    return None


def _step(kind: str, chain, trace) -> str | None:
    """The chain step (label) that deals with this issue kind for this value, if any."""
    if chain is None or trace is None:
        return None
    if kind == "spaces":
        for i, (b, a) in enumerate(trace):
            if has_spaces(b) and not has_spaces(a):
                return chain.labels[i]
        return None
    want = {"case": ("upper", "lower", "title"), "date_formats": ("date",), "currency": ("number",),
            "parentheses": ("number",)}.get(kind)
    i = _first_step(chain, want) if want else None
    return chain.labels[i] if i is not None else None


def classify(kind: str, col: dict, ecol: dict | None, chain, v: object, trace, refused: str | None) -> str:
    """A chain step label (fixed), INFO (kept as written per EDL) or NEEDS_REVIEW."""
    if refused is not None:
        return NEEDS_REVIEW
    out = _output(col, chain, v, trace)
    if out is None or not meets_edl(ecol, out):
        return NEEDS_REVIEW
    return _step(kind, chain, trace) or INFO


# --------------------------------------------------------------------------- scan

class _Issue:
    def __init__(self, kind: str):
        self.kind = kind
        self.count = 0
        self.examples: list[dict] = []
        self.fixes: collections.Counter = collections.Counter()
        self.note = ""

    def add(self, r: int, cell: str, text: str, fix: str, show: bool, date_cell: bool = False) -> None:
        self.count += 1
        self.fixes[fix] += 1
        if len(self.examples) < EXAMPLES and all(e["_t"] != text for e in self.examples):
            ex = {"row": r, "cell": cell, "shape": shape(text), "_t": text, **({"date_cell": True} if date_cell else {})}
            if show:
                ex["value"] = text
            self.examples.append(ex)

    def as_dict(self) -> dict:
        nr, info = self.fixes.get(NEEDS_REVIEW, 0), self.fixes.get(INFO, 0)
        fixed = {k: n for k, n in self.fixes.items() if k not in (NEEDS_REVIEW, INFO)}
        return {"kind": self.kind, "label": KINDS[self.kind], "count": self.count,
                "status": "needs review" if nr else "fixed" if fixed else "info",
                "examples": [{k: v for k, v in e.items() if k != "_t"} for e in self.examples],
                "fixed_by": fixed, "info": info, "needs_review": nr, **({"note": self.note} if self.note else {})}


def scan_column(spec: Spec, col: dict, rows: list[tuple[int, object, str]], show_values: bool,
                quarantine: bool) -> dict:
    name = col["name"]
    chain = spec.chains.get(name)
    ecol = edl_column(spec, name)
    required = bool(col.get("validate", {}).get("required"))
    iss = {k: _Issue(k) for k in KINDS}
    texts = [(r, v, cell, as_text(v) if v is not None else "") for r, v, cell in rows]
    nonempty = [x for x in texts if x[3].strip() != ""]
    # which columns hold dates / text (for the date and case kinds)
    datey = [x for x in nonempty if date_formats(x[1])]
    is_date_col = bool(nonempty) and len(datey) * 2 >= len(nonempty)
    styles = collections.Counter(s for x in nonempty if not is_date_col and isinstance(x[1], str)
                                 and not numberish(x[3]) and (s := case_style(x[3])))
    major = styles.most_common(1)[0][0] if len(styles) > 1 else None
    formats: collections.Counter = collections.Counter()
    ambiguous = 0
    labels = list(chain.labels) if chain else (["convert"] if col.get("convert") else [])
    steps = [{"step": lab, "changes": 0, "examples": []} for lab in labels]
    refusals = {"count": 0, "examples": []}
    after: dict[int, tuple[str, str | None, str]] = {}

    def example(bucket: list, cell: str, b: str, a: str | None) -> None:
        if len(bucket) < EXAMPLES and all(e["_b"] != b for e in bucket):
            e = {"cell": cell, "_b": b}
            e.update({"before": b, "after": a} if show_values else
                     {"before_shape": shape(b), "after_shape": shape(a) if a is not None else None})
            bucket.append(e)
    for r, v, cell, t in texts:
        trace, refused = _run(chain, v) if v is not None else (None, None)
        out_v = _output(col, chain, v, trace) if refused is None else None
        after[r] = (t, out_v, cell)
        if refused is not None:
            refusals["count"] += 1
            example(refusals["examples"], cell, t, None)
        elif chain is not None and trace:
            for i, (b, a) in enumerate(trace):
                if b != a:
                    steps[i]["changes"] += 1
                    example(steps[i]["examples"], cell, b, a)
        elif steps and v is not None and out_v is not None and out_v != t:
            steps[0]["changes"] += 1
            example(steps[0]["examples"], cell, t, out_v)

        def fix(kind: str) -> str:
            return classify(kind, col, ecol, chain, v, trace, refused)
        if not t.strip():
            if required:
                iss["required_blank"].add(r, cell, t, fix("required_blank"), show_values)
            continue
        if isinstance(v, str) and has_spaces(t):
            iss["spaces"].add(r, cell, t, fix("spaces"), show_values)
        if major and isinstance(v, str) and not numberish(t):
            st = case_style(t)
            if st and st != major:
                iss["case"].add(r, cell, t, fix("case"), show_values)
        if is_date_col:
            labels = date_formats(v)
            if labels:
                lab, amb = _date_label(labels, t) if isinstance(v, str) else (labels[0], False)
                formats[lab] += 1
                ambiguous += amb
                iss["date_formats"].add(r, cell, t, fix("date_formats"), show_values,
                                        date_cell=not isinstance(v, str))
        if isinstance(v, str) and numberish(t):
            if _CURRENCY.search(t) or _THOUSANDS.search(t):
                iss["currency"].add(r, cell, t, fix("currency"), show_values)
            if t.strip().startswith("(") and t.strip().endswith(")"):
                iss["parentheses"].add(r, cell, t, fix("parentheses"), show_values)
        if refused and "no mapping for" in refused:
            iss["unmapped"].add(r, cell, t, NEEDS_REVIEW, show_values)        # the chain refuses it
    for i in iss.values():
        if i.fixes.get(INFO) and not i.note:
            i.note = ("kept as written per EDL: the value as written already meets the EDL column"
                      + (" (no conversion chain)" if chain is None else ""))
    if ecol is None:
        for i in iss.values():
            if i.count:
                i.note = "the EDL has no such column: every finding needs review"
    if iss["required_blank"].count:
        iss["required_blank"].note = ("quarantined as record-level exceptions (EDL on_invalid_record: quarantine)"
                                      if quarantine else "the file fails (EDL on_invalid_record: fail_file)")
    if iss["unmapped"].count:
        tables = sorted({t for t in (chain.tables if chain else {})})
        iss["unmapped"].note = f"add the value(s) to mapping table {', '.join(tables)} (Mappings page)"
    if iss["date_formats"].count:
        iss["date_formats"].note = (f"{len(formats)} format(s)" + (f"; {ambiguous} value(s) day/month-ambiguous"
                                                                  if ambiguous else ""))
    # dates are an issue when the formats are mixed or ambiguous, or the chain cannot read some of them;
    # one plain format is information only (listed under date_formats)
    date_issue = len(formats) > 1 or ambiguous or iss["date_formats"].fixes.get(NEEDS_REVIEW, 0)
    issues = [i.as_dict() for k, i in iss.items() if i.count and (k != "date_formats" or date_issue)]
    for s in steps + [refusals]:
        for e in s["examples"]:
            e.pop("_b")
    if refusals["count"]:
        refusals["note"] = "the chain refuses these values: they need review (Mappings page for unmapped values)"
    out = {"column": name, "required": required, "edl": bool(ecol), "chain": list(chain.labels) if chain else None,
           "rows": len(texts), "non_empty": len(nonempty), "issues": issues,
           "corrections": steps, "refused": refusals, "_after": after}
    if is_date_col:
        out["date_formats"] = dict(formats.most_common())
    return out


def scan_file(path: str | Path, *, specs: list[Spec] | None = None, spec: Spec | None = None,
              client: str | None = None, show_values: bool = False) -> dict:
    """Scan one source file (read-only). Returns the per-column issue report (values only with show_values)."""
    path = Path(path)
    if spec is None and client is not None:          # as a run recognises it: client + fingerprint
        specs = [s for s in specs or [] if client in s.clients]
    rows: list[tuple[int, dict]] = []
    with tempfile.TemporaryDirectory(prefix="issue_scan_") as tmp:
        res = convert_file(path, specs=specs, spec=spec, dry_run=True, out_root=Path(tmp), run_id="scan",
                           client=client, observe=lambda r, vals: rows.append((r, vals)), issue_scan=False)
    rep = res.report
    name = (rep.get("spec") or {}).get("name")
    used = spec or next((s for s in (specs or []) if s.name == name), None)
    return scan_observed(path.name, client, used, rows, rep, show_values)


def scan_observed(file_name: str, client: str | None, used: Spec | None, rows: list[tuple[int, dict]], rep: dict,
                  show_values: bool = False) -> dict:
    """The issue report from the rows a conversion observed (excel_row, {column: (value, cell)}) and its report.
    Used by scan_file and, shape-only, by every conversion (stored as <stem>.scan.json)."""
    out = {"file": file_name, "client": client, "layout": used.name if used else None,
           "layout_version": used.version if used else None,
           "sheet_index": (used.raw.get("source") or {}).get("sheet_index", 0) if used else 0,
           "values": "shown" if show_values else "shapes only (A capital, a small letter, 9 digit)",
           "conversion": rep.get("status"), "data_rows": len(rows), "columns": [], "totals": {}}
    if used is None or not used.raw.get("output"):
        out["problem"] = "no layout matches this file" if used is None else "the layout has no output columns"
        return out
    policy, _ = record_policy(used)
    for col in used.raw["output"]["columns"]:
        vals = [(r, v.get(col["name"], (None, ""))[0], v.get(col["name"], (None, ""))[1]) for r, v in rows]
        out["columns"].append(scan_column(used, col, vals, show_values, policy == "quarantine"))
    out["samples"] = _samples([r for r, _ in rows], out["columns"], show_values)
    out["changes"] = sum(s["changes"] for c in out["columns"] for s in c["corrections"])
    tot: collections.Counter = collections.Counter()
    for c in out["columns"]:
        for i in c["issues"]:
            tot[i["kind"]] += i["count"]
    out["totals"] = {k: tot[k] for k in KINDS if tot[k]}
    by = collections.Counter()
    for c in out["columns"]:
        for i in c["issues"]:
            by["fixed"] += sum(i["fixed_by"].values())
            by["info"] += i["info"]
            by["needs review"] += i["needs_review"]
    out["by_status"] = {k: by[k] for k in ("fixed", "info", "needs review")}
    errs = rep.get("errors") or []
    if errs:
        out["conversion_errors"] = len(errs)
        out["first_errors"] = [e if show_values else _mask(e) for e in errs[:5]]
    return out


def _samples(order: list[int], columns: list[dict], show_values: bool) -> list[dict]:
    """Up to SAMPLES data rows as before (the source cell) -> after (the CSV value): rows that become exceptions
    first (a value the chain refuses, a blank in a required column), then rows with a change; in row order.
    after None: the chain refuses the value. Consumes the columns' private _after maps."""
    maps = {c["column"]: c.pop("_after") for c in columns}
    req = {c["column"]: c["required"] for c in columns}

    def exception(r: int) -> bool:
        return any(m[r][1] is None or (req[col] and not m[r][0].strip()) for col, m in maps.items() if r in m)

    def rank(r: int) -> int:
        return 0 if exception(r) else 1 if any(m[r][0] != m[r][1] for m in maps.values() if r in m) else 2
    out = []
    for r in sorted(sorted(order, key=rank)[:SAMPLES]):
        cells = {}
        for col, m in maps.items():
            b, a, cell = m.get(r, ("", "", ""))
            cells[col] = ({"before": b, "after": a} if show_values else
                          {"before": shape(b), "after": shape(a) if a is not None else None}) | \
                {"changed": a != b, "cell": cell}
        out.append({"row": r, "exception": exception(r), "cells": cells})
    return out


def render_text(rep: dict) -> str:
    L = [f"Issue scan: {rep['file']}  (client {rep.get('client') or '-'}, layout {rep.get('layout') or '-'}"
         + (f" v{rep['layout_version']}" if rep.get("layout_version") else "") + ")",
         f"  data rows {rep['data_rows']} · conversion as it stands: {rep.get('conversion')} · values: {rep['values']}"]
    if rep.get("by_status"):
        b = rep["by_status"]
        L.append(f"  findings: fixed {b['fixed']} · {INFO} {b['info']} · needs review {b['needs review']}")
    if rep.get("problem"):
        return "\n".join(L + [f"  {rep['problem']}"]) + "\n"
    for c in rep["columns"]:
        chain = " → ".join(c["chain"]) if c["chain"] else "no chain (as is)"
        L.append(f"\n  {c['column']}{' (required)' if c['required'] else ''}: {c['non_empty']}/{c['rows']} "
                 f"non-empty; chain: {chain}")
        if c.get("date_formats"):
            L.append("    date formats: " + ", ".join(f"{k} ×{n}" for k, n in c["date_formats"].items()))
        if not c["issues"]:
            L.append("    no issues")
        for i in c["issues"]:
            parts = [f"fixed by {k} ×{n}" for k, n in i["fixed_by"].items()]
            if i["info"]:
                parts.append(f"{INFO} ×{i['info']}")
            if i["needs_review"]:
                parts.append(f"needs review ×{i['needs_review']}")
            fixes = ", ".join(parts)
            ex = "; ".join(f"{e['cell'] or 'row ' + str(e['row'])}: " +
                           (repr(e["value"]) if "value" in e else f"shape {e['shape']!r}")
                           + (" (Excel date cell)" if e.get("date_cell") else "") for e in i["examples"])
            L.append(f"    [{i['status']}] {i['label']}: {i['count']} → {fixes}"
                     + (f"  ({i['note']})" if i.get("note") else ""))
            L.append(f"      e.g. {ex}")
    if rep.get("conversion_errors"):
        L.append(f"\n  conversion errors as it stands: {rep['conversion_errors']}; first: {rep['first_errors'][0]}")
    return "\n".join(L) + "\n"
