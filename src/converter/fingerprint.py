"""
Layout fingerprint: title text + column-header labels.

The sheet name is deliberately NOT part of the fingerprint, because some
exports put a timestamp in it. Numbers, dates and report-field values (text
after a "Label:") are not part of it either, so daily files of the same
report share one fingerprint.

Step 1 detects the title and header row heuristically, for discovery only.
From Step 2 on, an approved spec declares them explicitly, and the engine
checks the file against the spec instead of guessing.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

SCAN_ROWS = 60
_SPACE = re.compile(r"\s+")
_LABEL_PREFIX = re.compile(r"^[A-Za-z][A-Za-z ]{0,30}:(\s|$)")
_DATE_OR_NUM = re.compile(r"^[\d\s/:.\-,AaPpMm]+$")


def norm_label(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


@dataclass
class Fingerprint:
    id: str                         # 12 hex chars; "" when no header row was found
    title: str | None
    title_cell: str | None
    header_row: int | None
    header_labels: list[str]
    header_cols: list[str]

    @property
    def key(self) -> str:
        return f"{self.title or ''}|" + "|".join(self.header_labels)


def _is_header_label(v: object) -> bool:
    if not isinstance(v, str):
        return False
    t = norm_label(v)
    return (
        0 < len(t) <= 40
        and ":" not in t
        and not _DATE_OR_NUM.match(t)
    )


def detect(rows: list[tuple[int, list]]) -> Fingerprint:
    """`rows`: the first rows as (row_number, [Cell]) from reader.iter_rows."""
    header_row = None
    labels: list[str] = []
    cols: list[str] = []
    for r, cells in rows[:SCAN_ROWS]:
        vals = [c for c in cells if c.value != ""]
        if len(vals) >= 3 and all(_is_header_label(c.value) for c in vals):
            header_row = r
            labels = [norm_label(c.value) for c in vals]
            cols = [c.col for c in vals]
            break

    title = title_cell = None
    for r, cells in rows[:SCAN_ROWS]:
        if header_row is not None and r >= header_row:
            break
        for c in cells:
            if isinstance(c.value, str) and c.value.strip() and not _LABEL_PREFIX.match(c.value.strip()) \
                    and ":" not in c.value:
                title, title_cell = norm_label(c.value), f"{c.col}{r}"
                break
        if title:
            break

    fp = Fingerprint("", title, title_cell, header_row, labels, cols)
    if header_row is not None:
        fp.id = hashlib.sha256(fp.key.encode("utf-8")).hexdigest()[:12]
    return fp


def _col_num(col: str) -> int:
    n = 0
    for ch in col:
        n = n * 26 + ord(ch) - 64
    return n


def header_diff(want_labels: list[str], want_cols: list[str], got_labels: list[str], got_cols: list[str]) -> list[str]:
    """How a header row differs from the layout's header, one plain sentence per difference, with columns:
    a new heading (inserted between two known headings, or after the last one), a renamed heading (another label in
    the same column), a missing heading, a heading that moved, or a reordered header. Empty when they are equal.
    Repeated labels are told apart by occurrence (Start, Start#2)."""
    def keyed(labels, cols):
        seen: dict[str, int] = {}
        out = []
        for lab, col in zip(labels, cols):
            seen[lab] = seen.get(lab, 0) + 1
            out.append((lab if seen[lab] == 1 else f"{lab}#{seen[lab]}", lab, col))
        return out
    want, got = keyed(want_labels, want_cols), keyed(got_labels, got_cols)
    wk, gk = {k: (lab, c) for k, lab, c in want}, {k: (lab, c) for k, lab, c in got}
    want_at = {c: lab for k, lab, c in want if k not in gk}          # columns whose known label is gone
    diff: list[str] = []
    renamed: set[str] = set()
    for i, (k, lab, col) in enumerate(got):
        if k in wk:
            continue
        if col in want_at:
            renamed.add(want_at[col])
            diff.append(f"column {col} renamed: missing column {want_at[col]!r}, new column {lab!r}")
            continue
        before = next((g[1] for g in reversed(got[:i]) if g[0] in wk), None)
        after = next((g[1] for g in got[i + 1:] if g[0] in wk), None)
        where = (f"between {before!r} and {after!r}" if before and after else
                 f"after the last known column {before!r}" if before else
                 f"before the first known column {after!r}" if after else "")
        diff.append(f"new column {lab!r} in column {col}" + (f", {where}" if where else ""))
    for k, lab, col in want:
        if k not in gk and lab not in renamed:
            diff.append(f"missing column {lab!r} (column {col} in the layout)")
    for k, lab, col in want:
        if k in gk and gk[k][1] != col:
            diff.append(f"{lab!r} moved from column {col} to {gk[k][1]}")
    common_w = [k for k, _, _ in want if k in gk]
    common_g = [k for k, _, _ in got if k in wk]
    if common_w != common_g:
        diff.append(f"columns reordered: {[gk[k][0] for k in common_g]}")
    return diff


def looks_like_header(values: dict[str, object], labels: list[str]) -> bool:
    """A row whose text cells include at least half of the layout's header labels (a repeated header row that
    differs from the layout's header)."""
    texts = {norm_label(v) for v in values.values() if isinstance(v, str)}
    known = set(labels)
    return len(known) > 0 and len(texts & known) * 2 >= len(known)
