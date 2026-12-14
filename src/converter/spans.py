"""
Column spans.

Each header label owns the columns from its own column up to the column before the next
label (the last label runs to spans.last_col). A span's value is its first non-empty cell,
which handles offset labels and merged cells. Repeated labels are told apart by
occurrence: 'Start#1', 'Start#2'.

On DATA rows, a span with more than one non-empty cell is an error, and so is a non-empty
cell outside every span (either would mean data the output cannot represent). Other rows
(block starts, totals, report fields) are classified first and read by their own rules.
"""

from __future__ import annotations

from dataclasses import dataclass

from openpyxl.utils import get_column_letter

from src.converter.spec import Spec


@dataclass
class SpanValue:
    value: object
    col: str


class SpanMap:
    def __init__(self, spec: Spec):
        self.col_to_span: dict[str, str] = {}
        for key, sp in spec.spans.items():
            for c in range(sp.first_col, sp.last_col + 1):
                self.col_to_span[get_column_letter(c)] = key
        self.keys = list(spec.spans)

    def read(self, row: dict[str, object], strict: bool) -> tuple[dict[str, SpanValue], list[str]]:
        """Return span values and problems. With strict=True (data rows), report extra values."""
        out: dict[str, SpanValue] = {}
        problems: list[str] = []
        # Columns in left-to-right order so "first non-empty cell" is well defined.
        for col in sorted(row, key=lambda c: (len(c), c)):
            key = self.col_to_span.get(col)
            if key is None:
                if strict:
                    problems.append(f"{col}: value outside every column span")
                continue
            if key in out:
                if strict:
                    problems.append(f"{col}: second value in span {key!r} (first in {out[key].col})")
                continue
            out[key] = SpanValue(row[col], col)
        return out, problems
