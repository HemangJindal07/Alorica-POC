"""
Columns outside the approved layout / EDL rules (SYNTHETIC workbooks with the F1/F3 titles and headings; specs are
temp copies approved in place). Nothing is ever dropped silently:

| # | Incoming change                                              | Outcome                                   |
|---|--------------------------------------------------------------|-------------------------------------------|
| 1 | new heading inserted between known headings                  | needs_layout, "Layout changed" + diff     |
| 2 | new heading after the last known heading                     | needs_layout, "Layout changed" + diff     |
| 3 | heading renamed                                              | needs_layout, "Layout changed" + diff     |
| 4 | values in a column with no heading (right of the last one)   | failed, leftover cell listed              |
| 5 | value in an unused cell of the table area (no heading span)  | failed, leftover cell listed              |
| 6 | column in the Excel, not in the EDL, declared `dropped:`     | published, dropped_by_design + its reason |
| 7 | the same column NOT declared dropped                         | failed, leftover cells listed             |

A heading that changes only in a LATER repeated header row (F3 repeats the header per agent) cannot be caught by the
fingerprint (it reads the first header): the converter refuses the row and names it "Layout changed" with the diff.
"""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest
import yaml

from src.batch.runner import run
from src.converter.fingerprint import header_diff
from tests.test_batch import cfg, copy_specs
from tests.test_engine_synthetic import ROWS, F3Book, f1_book

ALLY, CEN = "Ally Verint Files Raw", "Centene_Schedules_Raw_20260101"


def _edit(p: Path, fn) -> Path:
    wb = openpyxl.load_workbook(p)
    fn(wb.active)
    wb.save(p)
    return p


def _hdr(ws) -> list[int]:
    return [c.row for row in ws.iter_rows() for c in row if c.value == "Scheduled Activity"]


def _f3(path: Path, fn=None, agents: int = 1) -> Path:
    b = F3Book(); b.section()
    for k in range(agents):
        b.agent(101 + k, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    b.save(path)
    return _edit(path, fn) if fn else path


F1_CASES = {   # day -> (case, edit of the F1 workbook)
    1: ("1 inserted heading", lambda ws: ws.__setitem__("F7", "Break Time (Hours)")),
    2: ("2 heading after the last", lambda ws: ws.__setitem__("K7", "Comments")),
    3: ("3 renamed heading", lambda ws: ws.__setitem__("H7", "Unpaid (Hours)")),
    4: ("4 values with no heading", lambda ws: [ws.__setitem__(f"L{r}", 0.25) for r in (10, 11)]),
    5: ("5a unused cell on a data row", lambda ws: ws.__setitem__("A10", "memo")),
    6: ("5b unused cell on a block-start row", lambda ws: ws.__setitem__("E8", "memo")),
    7: ("5c unused cell next to the title", lambda ws: ws.__setitem__("E1", "memo")),
    8: ("6 dropped by design (control)", None),
}
F3_CASES = {   # day -> (case, edit, agents)
    1: ("1 inserted heading", lambda ws: ws.__setitem__(f"I{_hdr(ws)[0]}", "Notes"), 1),
    2: ("2 heading after the last", lambda ws: ws.__setitem__(f"M{_hdr(ws)[0]}", "Notes"), 1),
    3: ("3 renamed heading", lambda ws: ws.__setitem__(f"F{_hdr(ws)[0]}", "Activity Code"), 1),
    4: ("4 values with no heading", lambda ws: ws.__setitem__(f"Z{_hdr(ws)[0] + 2}", 5), 1),
    5: ("5 unused cell left of the table", lambda ws: ws.__setitem__(f"A{_hdr(ws)[0] + 2}", "x"), 1),
    6: ("1b heading only in a later header row", lambda ws: ws.__setitem__(f"M{_hdr(ws)[1]}", "Notes"), 2),
}


@pytest.fixture(scope="module")
def drift(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("drift")
    ally, cen = tmp / "in" / ALLY, tmp / "in" / CEN
    ally.mkdir(parents=True); cen.mkdir(parents=True)
    for d, (_, fn) in F1_CASES.items():
        f1_book(ally / f"Ally Verint Activities 01{d:02d}26.xlsx", ROWS, extra=fn)
    for d, (_, fn, n) in F3_CASES.items():
        _f3(cen / f"Centene_Schedules_202601{d:02d}.xlsx", fn, n)
    specs = copy_specs(tmp, approved=("nice_agent_schedules", "verint_activity_rollup"))
    out = tmp / "out"
    run(cfg(tmp / "in", out, specs, workers=2))
    recs = {json.loads(x)["source_name"]: json.loads(x) for x in (out / "manifest.jsonl").read_text().splitlines()}
    return out, recs


def _md(out: Path, rec: dict) -> str:
    if rec["status"] == "needs_layout":
        return (out / rec["outputs"]["needs_layout"]).with_suffix(".reason.md").read_text()
    return next((out / "failed").rglob(f"{Path(rec['source_name']).stem}/reason.md")).read_text()


F1N = "Ally Verint Activities 01{:02d}26.xlsx".format
F3N = "Centene_Schedules_202601{:02d}.xlsx".format

LAYOUT_CHANGED = [
    (F1N(1), "Layout changed: new column 'Break Time (Hours)' in column F, between 'Paid Time (Hours)' and "
             "'Unpaid Time (Hours)'"),
    (F1N(2), "Layout changed: new column 'Comments' in column K, after the last known column 'Total Time (Hours)'"),
    (F1N(3), "Layout changed: column H renamed: missing column 'Unpaid Time (Hours)', new column 'Unpaid (Hours)'"),
    (F3N(1), "Layout changed: new column 'Notes' in column I, between 'Start' and 'End'"),
    (F3N(2), "Layout changed: new column 'Notes' in column M, after the last known column 'End'"),
    (F3N(3), "Layout changed: column F renamed: missing column 'Scheduled Activity', new column 'Activity Code'"),
]


@pytest.mark.parametrize("name,reason", LAYOUT_CHANGED, ids=[n for n, _ in LAYOUT_CHANGED])
def test_cases_1_to_3_header_changes_are_held_as_layout_changed(drift, name, reason):
    out, recs = drift
    rec = recs[name]
    assert rec["status"] == "needs_layout" and rec["reason"] == reason
    md = _md(out, rec)
    assert "## 1. Layout changed" in md and reason.split(": ", 1)[1] in md and "(header row)" in md
    assert not list(out.glob(f"*/*/{Path(name).stem}*.csv"))                       # nothing published


LEFTOVERS = [   # (file, failure kind, case in reason.md, cells listed)
    (F1N(4), "conversion_error", "Leftover cell: value with no column heading", ["L10", "L11"]),
    (F3N(4), "conversion_error", "Leftover cell: value with no column heading", None),
    (F1N(5), "conversion_error", "Leftover cell: value with no column heading", ["A10"]),
    (F3N(5), "conversion_error", "Leftover cell: value with no column heading", None),
    (F1N(6), "validation_failed", "Leftover cell: neither in the CSV nor dropped by design", ["E8"]),
    (F1N(7), "validation_failed", "Leftover cell: neither in the CSV nor dropped by design", ["E1"]),
]


@pytest.mark.parametrize("name,kind,case,cells", LEFTOVERS, ids=[n for n, *_ in LEFTOVERS])
def test_cases_4_and_5_cells_outside_every_heading_fail_with_the_cell(drift, name, kind, case, cells):
    out, recs = drift
    rec = recs[name]
    assert rec["status"] == "failed" and rec["failure_kind"] == kind and "excel_to_csv" in rec["failing_checks"]
    md = _md(out, rec)
    assert f"## 1. {case}" in md and "Nothing was published" in md
    for c in cells or []:
        assert f"Excel cell {c}" in md
    if cells is None:                                    # F3: the cell is found from the edited row
        assert "Excel cell Z" in md or "Excel cell A" in md


def test_a_heading_changed_only_in_a_later_header_row_fails_as_layout_changed(drift):
    out, recs = drift
    rec = recs[F3N(6)]
    assert rec["status"] == "failed" and rec["failure_kind"] == "conversion_error"
    md = _md(out, rec)
    assert "## 1. Layout changed: header row differs from the layout's header: new column 'Notes' in column M" in md


def _f1_alone(tmp: Path, drop_paid_time: bool):
    ally = tmp / "in" / ALLY
    ally.mkdir(parents=True)
    specs = copy_specs(tmp, approved=("verint_activity_rollup",))
    if not drop_paid_time:                               # the spec COPY loses its paid_time `dropped` entry
        p = specs / "verint_activity_rollup.yaml"
        d = yaml.safe_load(p.read_text())
        d["dropped"] = [x for x in d["dropped"] if x["name"] != "paid_time"]
        p.write_text(yaml.safe_dump(d, sort_keys=False))
    f1_book(ally / F1N(1), ROWS)
    run(cfg(tmp / "in", tmp / "out", specs, workers=1))
    rec = json.loads((tmp / "out/manifest.jsonl").read_text().splitlines()[-1])
    cert = json.loads(next((tmp / "out").rglob("*.certificate.json")).read_text())
    return rec, next(c for c in cert["checks"] if c["name"] == "excel_to_csv")


def test_case_6_a_dropped_column_is_published_and_counted_with_its_reason(tmp_path):
    rec, e2c = _f1_alone(tmp_path, True)
    assert rec["status"] == "published"
    d = e2c["details"]
    assert d["leftovers"] == 0
    assert d["dropped_by_design"]["paid_time"]["cells"] == 2
    assert d["dropped_by_design"]["paid_time"]["reason"].startswith("Paid Time (Hours) is not in the reference output")
    assert d["cell_categories"]["dropped_by_design"] == sum(v["cells"] for v in d["dropped_by_design"].values())


def test_case_7_the_same_column_not_declared_dropped_fails_with_its_cells(tmp_path):
    rec, e2c = _f1_alone(tmp_path, False)
    assert rec["status"] == "failed" and rec["failure_kind"] == "validation_failed"
    assert rec["reason"] == "validation failed: excel_to_csv"
    assert e2c["details"]["leftovers"] == 2 and "paid_time" not in e2c["details"]["dropped_by_design"]
    assert sorted(f["cell"] for f in e2c["failures"]) == ["D10", "D11"]
    md = next((tmp_path / "out" / "failed").rglob("reason.md")).read_text()
    assert ("## 1. Leftover cell: neither in the CSV nor dropped by design: span Paid Time (Hours)#1 on activity_row "
            "is neither output nor declared dropped (2 times)") in md
    assert "Excel cell D10; Excel cell D11" in md


def test_header_diff_sentences():
    w = (["A", "B", "C"], ["B", "D", "F"])
    assert header_diff(*w, ["A", "B", "C"], ["B", "D", "F"]) == []
    assert header_diff(*w, ["A", "X", "B", "C"], ["B", "C", "D", "F"]) == ["new column 'X' in column C, between 'A' and 'B'"]
    assert header_diff(*w, ["A", "B", "C", "Y"], ["B", "D", "F", "H"]) == \
        ["new column 'Y' in column H, after the last known column 'C'"]
    assert header_diff(*w, ["A", "Bee", "C"], ["B", "D", "F"]) == ["column D renamed: missing column 'B', new column 'Bee'"]
    assert header_diff(*w, ["A", "C"], ["B", "F"]) == ["missing column 'B' (column D in the layout)"]
    assert header_diff(*w, ["A", "B", "C"], ["B", "E", "F"]) == ["'B' moved from column D to E"]
    assert "columns reordered" in header_diff(*w, ["A", "C", "B"], ["B", "D", "F"])[-1]
