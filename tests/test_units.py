"""
Small pure functions on both sides (converter and validator), Step 7 coverage. In memory, no client data.
The converter and validator implement the same rules independently; several tests check they agree.
"""

from __future__ import annotations

import datetime as dt
import os

import pytest

from src.converter import convert as cv
from src.converter.compare import compare_bytes, render
from src.converter.writer import atomic_write, render_csv
from src.validator import csv_strict as cs
from src.validator import normalise as nz

BOM = b"\xef\xbb\xbf"
CFG = {"encoding": "utf-8", "bom": True, "line_ending": "crlf", "final_newline": True, "quoting": "minimal"}


# --------------------------------------------------------------------------- converter: passthrough / apply / validate

@pytest.mark.parametrize("v, out", [("a b", "a b"), (7, "7")])
def test_passthrough_ok(v, out):
    assert cv.passthrough(v) == out == nz.passthrough_v(v)


@pytest.mark.parametrize("v, words", [(True, "boolean"), (1.5, "decimals"), (dt.date(2026, 1, 1), "date/time"),
                                      (None, "NoneType")])
def test_passthrough_refuses(v, words):
    with pytest.raises(cv.ConvertError, match=words):
        cv.passthrough(v)
    with pytest.raises(nz.Refused):
        nz.passthrough_v(v)


def test_apply_dispatch():
    assert cv.apply({"strftime": "%m/%d/%Y"}, dt.datetime(2026, 1, 2, 3, 4)) == "01/02/2026"
    assert cv.apply({"strftime": "%m/%d/%Y"}, dt.date(2026, 1, 2)) == "01/02/2026"
    assert cv.apply({"excel_general": {"max_chars": 11, "fail_on_unverified_branch": True}}, 0.5) == "0.5"
    with pytest.raises(cv.ConvertError, match="strftime needs"):
        cv.apply({"strftime": "%Y"}, "2026")
    with pytest.raises(cv.ConvertError, match="unknown conversion"):
        cv.apply({"nope": 1}, "x")


def test_validate_rules():
    assert cv.validate("", {"required": True}) == "required value is empty"
    assert cv.validate("", {}) is None
    assert "does not match format" in cv.validate("13/45/2026", {"strptime": "%m/%d/%Y"})
    assert "does not match" in cv.validate("abc", {"regex": r"\d+"})
    assert cv.validate("12", {"regex": r"\d+"}) is None


def test_time_points_agree_between_sides():
    for v in ("9:00 AM", "12:30 PM", dt.datetime(2026, 1, 1, 8), dt.date(2026, 1, 1)):
        a = cv.as_time_point(v)
        b = nz.time_value(v)
        assert (a.hour, a.minute) == (b.hour, b.minute)
    for bad in ("13:00 PM", "noon", 5):
        with pytest.raises(cv.ConvertError):
            cv.as_time_point(bad)
        with pytest.raises(nz.Refused):
            nz.time_value(bad)


# --------------------------------------------------------------------------- excel_general: both sides agree

@pytest.mark.parametrize("v", [0, 1, 0.5, 1 / 3, 2 / 3, 123456.789012345, 9999999999.4, 0.0001, 7.0, 0.498333333333333])
def test_excel_general_agrees(v):
    assert cv.excel_general(v) == nz.excel_general_v(v)


@pytest.mark.parametrize("v", [-1, 0.00001, 1e10, 9999999999.6, float("nan"), float("inf"), "1", True])
def test_excel_general_refused_on_both_sides(v):
    with pytest.raises((cv.ConvertError, cv.UnverifiedBranch)):
        cv.excel_general(v)
    with pytest.raises(nz.Refused):
        nz.excel_general_v(v)


def test_normalise_helpers():
    assert nz.half_unit("0.167777778") == pytest.approx(5e-10) and nz.half_unit("1") == 0.5
    assert nz.expected_text("passthrough", "x") == "x"
    assert nz.expected_text({"strftime": "%H:%M"}, dt.datetime(2026, 1, 1, 9, 5)) == "09:05"
    with pytest.raises(nz.Refused, match="strftime needs"):
        nz.expected_text({"strftime": "%H"}, "x")
    with pytest.raises(nz.Refused, match="unknown conversion"):
        nz.expected_text({"x": 1}, 1)
    assert nz.unverified(-1) == "negative" and nz.unverified(1e-5) == "below 0.0001"
    assert nz.unverified(1e10) == "1e10 or more" and nz.unverified(1) is None


# --------------------------------------------------------------------------- writer

def test_render_csv_variants():
    assert render_csv(["a", "b"], [["1", "x,y"]], CFG) == BOM + b'a,b\r\n1,"x,y"\r\n'
    lf = dict(CFG, bom=False, line_ending="lf", final_newline=False)
    assert render_csv(["a"], [["1"]], lf) == b"a\n1"
    assert render_csv(["a", "b"], [["1", "2"]], dict(CFG, pad_to_lines=4)).endswith(b"1,2\r\n,\r\n,\r\n")
    with pytest.raises(ValueError, match="exceed pad_to_lines"):
        render_csv(["a"], [["1"], ["2"]], dict(CFG, pad_to_lines=2))
    with pytest.raises(ValueError, match="unsupported csv settings"):
        render_csv(["a"], [], dict(CFG, quoting="all"))
    with pytest.raises(UnicodeEncodeError):
        render_csv(["a"], [["\ud800"]], CFG)


def test_atomic_write_leaves_no_temp_on_failure(tmp_path, monkeypatch):
    p = tmp_path / "d" / "x.csv"
    atomic_write(p, b"one")
    assert p.read_bytes() == b"one"

    def boom(a, b):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write(p, b"two")
    assert p.read_bytes() == b"one" and [q.name for q in p.parent.iterdir()] == ["x.csv"]


# --------------------------------------------------------------------------- compare

def test_compare_bytes_cases():
    ref = BOM + b"A,B\r\n1,2\r\n,\r\n,\r\n"
    assert compare_bytes(BOM + b"A,B\r\n1,2\r\n", ref)["trailing_empty_rows_in_reference"] == 2
    r = compare_bytes(b"A,B\n1,3\n9,9\n", BOM + b"A,B\r\n1,2\r\n", show_values=True)
    whats = [d["what"] for d in r["differences"]]
    assert r["summary"] == "DIFFERENT" and "BOM" in whats and "values differ" in whats and "extra in ours" in whats
    assert r["line_endings_ours"]["lf_only"] == 3
    assert next(d for d in r["differences"] if d["what"] == "values differ")["columns"] == ["B"]
    assert "missing in ours" in [d["what"] for d in compare_bytes(b"A\r\n", b"A\r\n1\r\n")["differences"]]
    assert compare_bytes(b"\xff", b"A")["differences"][-1]["what"] == "encoding"
    q = compare_bytes(b'"A"\r\n', b"A\r\n")
    assert q["differences"][0]["what"].startswith("bytes differ but parsed rows are equal")
    text = render(compare_bytes(BOM + b"A\r\n", ref))
    assert "trailing empty rows" in text and "DIFFERENT" in text
    assert len(compare_bytes(b"A\n" + b"x\n" * 30, b"A\n" + b"y\n" * 30, max_diffs=5)["differences"]) == 5


# --------------------------------------------------------------------------- validator's own CSV tokenizer

@pytest.mark.parametrize("data, what", [
    (BOM + b'a,"b\r\n', "syntax"),                 # unterminated quote
    (BOM + b'a,"b"x\r\n', "syntax"),               # characters after a closing quote
    (BOM + b'a,b"c\r\n', "syntax"),                # quote inside an unquoted field
    (BOM + b"a,\xff\r\n", "utf-8"),
    (b"a,b\r\n", "bom"),
    (BOM + b"a\nb\r\n", "line_ending"),
    (BOM + b"a\r\nb", "line_ending"),              # no final newline
])
def test_strict_csv_problems(data, what):
    _, problems = cs.parse(data, CFG)
    assert what in [p["what"] for p in problems], problems


def test_strict_csv_good_and_final_newline_rules():
    recs, problems = cs.parse(BOM + b'a,"x ""q"", y"\r\n"multi\r\nline",2\r\n', CFG)
    assert problems == [] and recs[0].fields == ["a", 'x "q", y'] and recs[0].quoted == [False, True]
    assert recs[1].fields == ["multi\r\nline", "2"]
    nofinal = dict(CFG, final_newline=False)
    assert cs.parse(BOM + b"a\r\nb", nofinal)[1] == []
    assert [p["what"] for p in cs.parse(BOM + b"a\r\nb\r\n", nofinal)[1]] == ["final_newline"]
    assert cs.parse(b"a\rb\r", dict(CFG, bom=False))[1][0]["what"] == "line_ending"
    many = BOM + b"x\n" * 30
    assert sum(p["what"] == "line_ending" for p in cs.parse(many, CFG)[1]) == 20
    assert cs.needs_quotes("a,b") and cs.needs_quotes('a"') and not cs.needs_quotes("ab")


# --------------------------------------------------------------------------- validator workbook reader positions

def test_validator_reader_keeps_exact_cell_positions(tmp_path):
    import openpyxl
    from src.validator.xlsx_read import read_workbook
    for cells in ({"D5": "x", "F9": 2, "AB12": "far"}, {"A1": "a", "C3": 1.5}, {"B2": "", "C7": "y"}):
        wb = openpyxl.Workbook()
        for k, v in cells.items():
            wb.active[k] = v
        wb.create_sheet("Other")["Z99"] = "z"
        p = tmp_path / "t.xlsx"
        wb.save(p)
        got = {f"{c}{r}": v for r, row in read_workbook(str(p), 0, True).rows.items() for c, v in row.items()}
        assert got == {k: v for k, v in cells.items() if v != ""}
        assert read_workbook(str(p), 0, True).other_sheet_cells == {"Other": 1}
