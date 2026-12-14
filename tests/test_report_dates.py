"""
report_date_consistency (a file-level check) and grouped reason.md, on SYNTHETIC F3-shaped workbooks.

The check: every section states the same report Date Range, every data row's date lies in its section's range,
and the date in the file name lies in the range. The engine and the validator each implement it; failures name
rows and counts only. The real F3 layout is NOT changed here: the tests use a draft copy.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from src.batch import explain
from src.converter.engine import convert_file
from src.converter.spec import SpecError, load_spec
from src.validator.checks import validate
from tests.spec_util import draft_copies
from tests.test_engine_synthetic import FOOTER, HDR3, F3Book

CHECK = """\
  - name: report_dates_consistent
    kind: report_date_consistency
    range_from: range_from
    range_to: range_to
    range_format: '%m/%d/%y'
    data_date: Date
    data_date_format: '%m/%d/%y'
    filename_date_group: file_date
    filename_date_format: '%Y%m%d'
"""


@pytest.fixture()
def specs(tmp_path) -> Path:
    """A draft copy of the F3 layout with the check (and the EDLs beside it)."""
    d = tmp_path / "cfg"
    shutil.copytree(draft_copies().parent, d)                  # cfg/specs + cfg/edl
    p = d / "specs" / "nice_agent_schedules.yaml"
    t = re.sub(r"(?ms)^  - name: report_dates_consistent\b.*?(?=^  - |^\S|\Z)", "",   # F3 has it since v2: the
               p.read_text(encoding="utf-8"))                                     # tests use their own copy
    p.write_text(t.rstrip("\n") + "\n" + CHECK, encoding="utf-8")
    return p


def book(path: Path, sections: list[tuple[str, list[str]]]) -> Path:
    """sections: (Date Range text, data dates of its agents' shifts)."""
    b = F3Book()
    aid = 100
    for rng, dates in sections:
        b.blank()
        b.put(B="Agent Schedules")
        b.blank(2)
        b.put(B=f"Date Range: {rng}")
        for d in dates:
            aid += 1
            b.agent(aid, f"Doe{aid}, Jane")
            b.shift("Open", "9:00 AM", "5:00 PM", date=d)
        for line in FOOTER:
            b.put(B=line)
    assert HDR3
    return b.save(path)


def convert(xlsx: Path, spec_path: Path, tmp_path: Path):
    spec = load_spec(spec_path)
    res = convert_file(xlsx, spec=spec, dry_run=True, out_root=tmp_path / "out", run_id="t")
    ck = next(c for c in res.report["checks"] if c["name"] == "report_dates_consistent")
    return res, ck


def _problems(ck) -> list[str]:
    return [f["problem"] for f in ck["failures"]]


def test_consistent_file_passes_engine_and_validator(specs, tmp_path):
    x = book(tmp_path / "Centene_Schedules_20260101.xlsx",
             [("01/01/26 - 01/01/26", ["01/01/26", "01/01/26"]), ("01/01/26 - 01/01/26", ["01/01/26"])])
    res, ck = convert(x, specs, tmp_path)
    assert res.status == "ok" and ck["status"] == "pass" and ck["evaluated"] == 3
    cert = validate(x, res.report_path, spec_name=specs, write=False)
    assert cert["result"] == "PASSED", [c for c in cert["checks"] if c["status"] == "fail"]


def test_sections_disagree_and_rows_outside_their_range(specs, tmp_path):
    x = book(tmp_path / "Centene_Schedules_20260107.xlsx",
             [("01/07/26 - 01/07/26", ["01/07/26"]), ("12/31/25 - 12/31/25", ["01/07/26", "01/07/26"])])
    res, ck = convert(x, specs, tmp_path)
    assert res.status == "error" and ck["status"] == "fail"
    assert _problems(ck) == ["this section's report date range differs from the first section's",
                             "data rows dated outside the report date range of their section"]
    assert ck["failures"][1]["rows"] == 2
    assert "01/07/26" not in str(ck) and "12/31/25" not in str(ck)          # rows and counts, never values


def test_file_name_date_outside_the_range_is_a_warning_unless_strict(specs, tmp_path):
    x = book(tmp_path / "Centene_Schedules_20260109.xlsx", [("01/07/26 - 01/07/26", ["01/07/26"])])
    res, ck = convert(x, specs, tmp_path)
    assert res.status == "ok" and ck["status"] == "warn" and ck["failure_count"] == 0
    assert [w["problem"] for w in ck["warnings"]] == ["the date in the file name lies outside the report date range"]
    cert = validate(x, res.report_path, spec_name=specs, write=False)
    ct = next(c for c in cert["checks"] if c["name"] == "control_totals")
    assert cert["result"] == "PASSED" and any("file name" in w["problem"] for w in ct["warnings"])
    # the EDL makes the file name strict -> the file fails
    edl = specs.parent.parent / "edl" / "centene_agent_schedules.yaml"
    edl.write_text(edl.read_text(encoding="utf-8").replace("\n  encoding: utf-8", "\n  file_name_rule: strict\n"
                                                           "  encoding: utf-8", 1), encoding="utf-8")
    res, ck = convert(x, specs, tmp_path / "strict")
    assert res.status == "error" and _problems(ck) == ["the date in the file name lies outside the report date range"]


def test_validator_finds_it_on_its_own(specs, tmp_path):
    """Converted with the layout WITHOUT the check (engine passes, CSV written); the validator, given the layout
    with the check, must still find the inconsistency by itself."""
    x = book(tmp_path / "Centene_Schedules_20260107.xlsx",
             [("01/07/26 - 01/07/26", ["01/07/26"]), ("12/31/25 - 12/31/25", ["01/07/26"])])
    plain = specs.with_name("nice_plain.yaml")                 # same folder: same EDLs
    plain.write_text(specs.read_text(encoding="utf-8").replace(CHECK, ""), encoding="utf-8")
    res = convert_file(x, spec=load_spec(plain), dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "ok"
    cert = validate(x, res.report_path, spec_name=specs, write=False)
    ct = next(c for c in cert["checks"] if c["name"] == "control_totals")
    mine = [f["problem"] for f in ct["failures"] if f.get("check") == "report_dates_consistent"]
    assert mine == ["this section's report date range differs from the first section's",
                    "data rows dated outside the report date range of their section"]


def test_layout_must_name_real_fields_and_columns(specs):
    t = specs.read_text(encoding="utf-8")
    specs.write_text(t.replace("range_from: range_from", "range_from: nowhere").replace("data_date: Date",
                                                                                        "data_date: Day"),
                     encoding="utf-8")
    with pytest.raises(SpecError) as e:
        load_spec(specs)
    assert "'nowhere' is not captured" in str(e.value) and "data_date 'Day' is not an output column" in str(e.value)


# --------------------------------------------------------------------------- grouped reason.md

def test_reason_md_groups_the_same_problem_and_explains_it_once():
    errors = [f"row {r}: empty agent block (no data or excluded rows before the next agent header at row {r + 4}, "
              "which has a different key)" for r in range(10, 310, 10)]
    ex = explain.build({"status": "failed", "failure_kind": "conversion_error", "source_rel": "c/x.xlsx"},
                       converter_errors=errors)
    assert [e["case"] for e in ex] == ["Header with nothing under it", "No CSV written"] and ex[0]["count"] == 30
    md = explain.render_md({"source_name": "x.xlsx", "status": "failed"}, ex)
    assert md.count("## ") == 2 and "(30 times)" in md and "(10 of 30 shown" in md
    assert "**What it means:**" in md and "**Why it matters:**" in md and "Do not change the layout" in md
    assert explain.group(ex) == ex                                            # idempotent


def test_reason_md_lists_distinct_findings_of_one_case():
    cert = {"checks": [{"name": "control_totals", "status": "fail", "failures": [
        {"check": "rd", "row": 30, "first_range_row": 5,
         "problem": "this section's report date range differs from the first section's"},
        {"check": "rd", "row": 60, "first_range_row": 5,
         "problem": "this section's report date range differs from the first section's"},
        {"check": "rd", "range_row": 5, "problem": "the date in the file name lies outside the report date range"},
        {"check": "rd", "range_row": 30, "first_row": 35, "rows": 12,
         "problem": "data rows dated outside the report date range of their section"}]}]}
    ex = explain.build({"status": "failed", "failure_kind": "conversion_error", "source_rel": "c/x.xlsx"}, cert=cert)
    rd = next(e for e in ex if e["case"] == "Report dates inconsistent")
    assert rd["count"] == 4 and len(rd["findings"]) == 3
    md = explain.render_md({"source_name": "x.xlsx", "status": "failed"}, ex)
    assert "## 1. Report dates inconsistent (4 times)" in md
    assert "12 data row(s), first at row 35" in md and md.count("**What it means:**") == 1
