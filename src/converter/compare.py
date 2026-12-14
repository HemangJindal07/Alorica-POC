"""
Byte-level comparison of our CSV with a client reference CSV.

The reference's trailing empty rows (lines made only of commas) are counted and reported on a
separate line. Everything else is compared byte for byte. Differences are listed by line
number and column name; cell values are shown only with show_values=True (local use).
"""

from __future__ import annotations

import csv
import io
import re

BOM = b"\xef\xbb\xbf"
_TRAILING_EMPTY = re.compile(rb"(?:,*\r?\n)+\Z")


def split_trailing_empty_rows(data: bytes) -> tuple[bytes, int]:
    """Return (data without trailing comma-only lines, number of such lines)."""
    # Never strip the header or the last data line: find the last line containing a non-comma.
    lines = data.splitlines(keepends=True)
    n = 0
    while lines and re.fullmatch(rb",*\r?\n?", lines[-1]) and len(lines) > 1:
        lines.pop()
        n += 1
    return b"".join(lines), n


def compare_bytes(ours: bytes, ref: bytes, show_values: bool = False, max_diffs: int = 20) -> dict:
    core, trailing = split_trailing_empty_rows(ref)
    res: dict = {"trailing_empty_rows_in_reference": trailing, "identical": ours == core, "differences": []}
    if res["identical"]:
        res["summary"] = "IDENTICAL" if trailing == 0 else \
            "IDENTICAL (byte for byte, excluding the reference's trailing empty rows)"
        return res
    d = res["differences"]
    if ours.startswith(BOM) != core.startswith(BOM):
        d.append({"what": "BOM", "ours": ours.startswith(BOM), "reference": core.startswith(BOM)})
    for label, b in (("ours", ours), ("reference", core)):
        res[f"line_endings_{label}"] = {"crlf": b.count(b"\r\n"), "lf_only": b.count(b"\n") - b.count(b"\r\n")}
    try:
        o = list(csv.reader(io.StringIO(ours.decode("utf-8-sig"), newline="")))
        r = list(csv.reader(io.StringIO(core.decode("utf-8-sig"), newline="")))
    except UnicodeDecodeError as exc:
        d.append({"what": "encoding", "detail": str(exc)})
        res["summary"] = "DIFFERENT"
        return res
    res["rows_ours"], res["rows_reference"] = len(o), len(r)
    header = r[0] if r else []
    for i in range(max(len(o), len(r))):
        a = o[i] if i < len(o) else None
        b = r[i] if i < len(r) else None
        if a == b:
            continue
        item = {"line": i + 1}
        if a is None or b is None:
            item["what"] = "missing in ours" if a is None else "extra in ours"
        else:
            cols = [header[j] if j < len(header) else f"col{j+1}" for j in range(max(len(a), len(b)))
                    if (a[j] if j < len(a) else None) != (b[j] if j < len(b) else None)]
            item["what"] = "values differ"
            item["columns"] = cols
            if show_values:
                item["ours"], item["reference"] = a, b
        d.append(item)
        if len(d) >= max_diffs:
            break
    if not d:
        d.append({"what": "bytes differ but parsed rows are equal (quoting, line endings or final newline)"})
    res["summary"] = "DIFFERENT"
    return res


def render(res: dict) -> str:
    lines = []
    if res["trailing_empty_rows_in_reference"]:
        lines.append(f"reference has {res['trailing_empty_rows_in_reference']} trailing empty rows "
                     "(reported separately, not compared)")
    lines.append(res["summary"])
    for diff in res["differences"]:
        lines.append(f"  - {diff}")
    return "\n".join(lines)
