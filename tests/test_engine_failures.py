"""
Converter fail-safes on synthetic F1 workbooks (Step 7 coverage): each defect gives status 'error', no CSV,
and an error message naming the problem. Nothing here needs client data.
"""

from __future__ import annotations

import openpyxl
import pytest

from src.converter.engine import convert_file
from tests.test_engine_synthetic import F1, ROWS, f1_book

NAME = "Ally Verint Activities 010126.xlsx"


def _edit(path, fn):
    wb = openpyxl.load_workbook(path)
    fn(wb)
    wb.save(path)


def other_sheet(wb):
    wb.create_sheet("Extra")["A1"] = "x"


def hidden_col(wb):
    wb.active.column_dimensions["D"].hidden = True


def formula(wb):
    wb.active["Z40"] = "=1+1"


def error_cell(wb):
    wb.active["Z41"] = "#N/A"


def totals_before_block(wb):
    ws = wb.active
    ws["B6"], ws["D6"], ws["H6"], ws["I6"] = "Totals:", 0, 0, 0


def repeated_header(wb):
    ws = wb.active
    for col, lab in zip("BDHI", ["Activity", "Paid Time (Hours)", "Unpaid Time (Hours)", "Total Time (Hours)"]):
        ws[f"{col}20"] = lab


def bad_capture(wb):
    wb.active["H8"] = "ID:"


def text_in_number_column(wb):
    wb.active["D10"] = "abc"


CASES = {
    "other sheet with data": (other_sheet, "cells with data"),
    "hidden column with data": (hidden_col, "hidden columns WITH data"),
    "formula without cached value": (formula, "formulas without a cached value"),
    "error cell": (error_cell, "error cells"),
    "totals row outside a block": (totals_before_block, "outside any employee block"),
    "column header repeated": (repeated_header, "column header repeated"),
    "capture pattern does not match": (bad_capture, "capture pattern"),
    "text in a number column (row unclassified)": (text_in_number_column, "no rule matches"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_defect_fails_with_reason(case, tmp_path):
    fn, words = CASES[case]
    x = f1_book(tmp_path / NAME, ROWS)
    _edit(x, fn)
    res = convert_file(x, spec=F1, dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "error"
    assert res.csv_path is None or not res.csv_path.exists()
    assert any(words in e for e in res.report["errors"]), res.report["errors"][:5]


def test_file_name_matching_no_feed(tmp_path):
    x = f1_book(tmp_path / "Some Other Name.xlsx", ROWS)
    res = convert_file(x, spec=F1, dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "error" and any("matches no feed" in e for e in res.report["errors"])


def test_header_without_rows_then_totals(tmp_path):
    x = f1_book(tmp_path / NAME, [])
    res = convert_file(x, spec=F1, dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "error" and any("with no rows" in e for e in res.report["errors"]), res.report["errors"]
