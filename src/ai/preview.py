"""
Compact preview of a workbook for the model (and for the review package).

- The first `first_n` rows, then ONE example of every other distinct row shape found anywhere in the
  file (up to `cap` extra rows), so footers, totals and rare lines deep in the file are seen.
- Shape = the non-empty columns + each cell's type + its leading label text ('Employee:') + short
  single-line texts such as 'Report Parameters'.
- Rows carry their Excel row numbers, cells their column letters. Values are truncated.
- mask=True replaces letters/digits with x/9 in RARE text (seen fewer than 3 times in the sheet), keeping
  any leading label. Names and IDs are rare; structure, codes, times and dates repeat and stay readable.
"""

from __future__ import annotations

import collections
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

from src.converter.reader import iter_rows

_LABEL = re.compile(r"^([A-Za-z][A-Za-z ()/]{0,30}:)")
MAX_LEN = 40


def cell_type(v: object) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, dt.datetime):
        return "datetime"
    if isinstance(v, dt.date):
        return "date"
    if isinstance(v, (int, float)):
        return "number"
    return "text"


FREQUENT = 3


def leading_label(v: object, n_cells: int, freq: collections.Counter | None = None) -> str:
    if not isinstance(v, str):
        return ""
    s = v.strip()
    m = _LABEL.match(s)
    if m:
        return m.group(1)
    # short lines on their own are usually structure (footers, titles), but only if they repeat
    if n_cells <= 2 and len(s) <= 30 and (freq is None or freq[s] >= FREQUENT):
        return s
    return ""


def row_shape(cells: list, freq: collections.Counter | None = None) -> str:
    vals = [c for c in cells if c.value not in (None, "")]
    if not vals:
        return "(blank)"
    out = []
    for c in vals:
        lab = leading_label(c.value, len(vals), freq)
        out.append(f"{c.col}:{cell_type(c.value)}" + (f"[{lab}]" if lab else ""))
    return " ".join(out)


def _keepable(t: str, freq: collections.Counter, alone: bool) -> bool:
    """Readable even when masking: comma-free text that repeats, or a short standalone line (footer/title)
    without digits. Anything with a comma (names like 'Last, First') or rare text is masked."""
    if not t or "," in t:
        return False
    if freq[t] >= FREQUENT:
        return True
    return alone and len(t) <= 40 and not any(ch.isdigit() for ch in t)


def mask_text(s: str, freq: collections.Counter, alone: bool = False) -> str:
    t = s.strip()
    m = _LABEL.match(t)
    if m:
        lead = s[: s.find(m.group(1)) + len(m.group(1))]
        rest = s[len(lead):]
        if _keepable(rest.strip(), freq, False) or not rest.strip():
            return s
        return lead + re.sub(r"\d", "9", re.sub(r"[A-Za-z]", "x", rest))
    if _keepable(t, freq, alone):
        return s
    return re.sub(r"\d", "9", re.sub(r"[A-Za-z]", "x", s))


def render_value(v: object, mask: bool, freq: collections.Counter, alone: bool = False) -> str:
    if isinstance(v, str):
        s = mask_text(v, freq, alone) if mask else v
        s = s.replace("\n", "\\n")
        return '"' + (s if len(s) <= MAX_LEN else s[:MAX_LEN] + "…") + '"'
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat(sep=" ") + " (datetime)" if isinstance(v, dt.datetime) else v.isoformat() + " (date)"
    if isinstance(v, float):
        return f"{v:.6g} (number)"
    return f"{v!r} (number)" if isinstance(v, int) else repr(v)


@dataclass
class Preview:
    text: str
    shapes: dict[int, str] = field(default_factory=dict)      # every row -> shape (for error feedback)
    shape_counts: collections.Counter = field(default_factory=collections.Counter)
    rows_shown: list[int] = field(default_factory=list)


def build_preview(path: Path, mask: bool = False, first_n: int = 40, cap: int = 40) -> Preview:
    freq: collections.Counter = collections.Counter()
    for _, cells in iter_rows(path, 0, data_only=True):          # pass 1: how often each text occurs
        for c in cells:
            if isinstance(c.value, str):
                t = c.value.strip()
                freq[t] += 1
                m = _LABEL.match(t)
                if m:
                    freq[t[len(m.group(1)):].strip()] += 1
    shapes: dict[int, str] = {}
    counts: collections.Counter = collections.Counter()
    first: list[tuple[int, list]] = []
    examples: dict[str, tuple[int, list]] = {}
    last_row = 0
    for r, cells in iter_rows(path, 0, data_only=True):          # pass 2: shapes and examples
        last_row = r
        sh = row_shape(cells, freq)
        shapes[r] = sh
        counts[sh] += 1
        if len(first) < first_n:
            first.append((r, cells))
        elif sh not in examples and sh != "(blank)":
            examples[sh] = (r, cells)
    seen = {shapes[r] for r, _ in first}
    extra = [(r, cells) for sh, (r, cells) in sorted(examples.items(), key=lambda kv: kv[1][0]) if sh not in seen][:cap]
    lines = [f"Sheet 1, {last_row} rows. Showing rows 1-{first[-1][0] if first else 0}, then one example of each other "
             f"row shape found further down ({len(extra)} rows). Cells are 'COLUMN=value'.", ""]

    def fmt(r, cells):
        vals = [c for c in cells if c.value not in (None, "")]
        return f"R{r}: " + (" | ".join(f"{c.col}={render_value(c.value, mask, freq, len(vals) == 1)}" for c in vals)
                            if vals else "(blank)")

    lines += [fmt(r, c) for r, c in first]
    if extra:
        lines += ["", "-- one example of each other row shape (row numbers are real) --"]
        lines += [fmt(r, c) for r, c in extra]
    lines += ["", "-- row shape counts for the whole sheet (most common first) --"]
    for sh, n in counts.most_common(25):
        lines.append(f"{n:7d} x {sh}")
    return Preview("\n".join(lines), shapes, counts, [r for r, _ in first] + [r for r, _ in extra])
