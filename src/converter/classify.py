"""
Row classification.

A row is the dict {column letter: value} of its non-empty cells. Empty strings count as
empty when the spec says so (parsing.empty_string_is_empty). The first spec rule whose
condition matches wins. A non-empty row that matches no rule is an ERROR, never noise.
"""

from __future__ import annotations

from src.converter.spec import Spec


def row_dict(cells: list, spec: Spec) -> dict[str, object]:
    empty_str = spec.raw.get("parsing", {}).get("empty_string_is_empty", False)
    return {c.col: c.value for c in cells if not (empty_str and c.value == "")}


def classify(spec: Spec, row: dict[str, object]) -> dict | None:
    return spec.match_rule(row)
