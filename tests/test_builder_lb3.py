"""
Layout Builder LB-3: compiler additions, default safety checks, totals confirmation with text numbers, the test run
and the layout-change label. Synthetic only (a generated family in tmp_path; no client data):

- a report with unit blocks, a mid-block repeated heading, 'Unit Total' rows, a report-level 'Grand Total' row, a
  single report date ('Period: 10 Jan 2027'), values as Excel numbers and as text ('1,184', '$1,234.50',
  'USD 12.00', '(4.25)', '-3.10'), dates as Excel dates and text, status codes through a mapping table;
- the draft carries the EDL's checks (tolerance from the EDL) and the default safety checks;
- the test run classifies a clean file (pass), record exceptions within the EDL limit, a totals mismatch and a
  duplicate key as data problems, a changed reference as a layout problem; a family with an added column is
  labelled a layout change of the first draft.
Nothing is written under config/.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
import yaml
from openpyxl import Workbook

from src.builder import chains as CH
from src.builder.testrun import test_run as run_test
from src.builder.to_form import draft, header_diff
from src.converter.engine import convert_file
from src.converter.spec import load_spec
from src.validator.checks import validate

UNITS = [("Unit: north  crew ", [("000101", "ann  lee", 1200, "$1,234.50", "A1"),
                                  ("000102", "BOB ray ", "1,184", 99.5, " b2 "),
                                  ("000103", "cy  moss", 300, "(4.25)", "A1")]),
         ("Unit: SOUTH crew", [("000201", "dee park", 410, "USD 12.00", "a1"),
                               ("000202", " eli  roe", "75", "-3.10", "C3"),
                               ("000203", "fay  kim", 600, 250.25, "A1"),
                               ("000204", "gus  ito", 120, "10", "B2")])]
STATUS = {"A1": "ACTIVE", "B2": "ON_LEAVE", "C3": "TRAINING"}


def _num(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    s = v.replace("$", "").replace("USD", "").replace(",", "").strip()
    return -float(s[1:-1]) if s.startswith("(") else float(s)


def _book(path: Path, day: dt.date, *, extra_col: bool = False, bad_total: bool = False, dup: bool = False,
          bad_code: bool = False, empty_id: bool = False, date_first_only: bool = False,
          no_first_date_in_unit: int | None = None) -> Path:
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "ACME CONTACT CENTRE"
    ws["A2"] = "Unit Daily Summary"
    ws["A3"] = "Site: Harbour One"
    ws["A4"] = f"Period: {day:%d %b %Y}"
    head = ["Emp No", "Agent Name", "Shift Date", "Calls Handled", "Sales", None, "Status"] + (
        ["Shrinkage %"] if extra_col else [])
    r = 6
    for c, h in enumerate(head, 1):
        if h:
            ws.cell(r, c, h)
    grand = [0.0, 0.0]
    shapes = [day.strftime("%d-%b-%Y"), day.strftime("%m/%d/%Y"), dt.datetime(day.year, day.month, day.day)]
    k = 0
    for ui, (unit, rows) in enumerate(UNITS):
        r += 1 if ui == 0 else 2
        ws.cell(r, 1, unit)
        r += 1
        ws.cell(r, 1, "Unit Lead: someone")
        tot = [0.0, 0.0]
        rows = list(rows)
        if dup and ui == 1:
            rows[1] = (rows[0][0],) + rows[1][1:]
        for j, (eid, name, calls, sales, code) in enumerate(rows):
            if ui == 1 and j == 2:          # the heading repeated after a page break
                r += 1
                for c, h in enumerate(head, 1):
                    if h:
                        ws.cell(r, c, h)
            r += 1
            if bad_code and ui == 1 and j == 3:
                code = "Z9"
            ws.cell(r, 1, None if (empty_id and ui == 0 and j == 2) else eid)
            ws.cell(r, 2, name)
            if not (date_first_only and j > 0) and not (no_first_date_in_unit == ui and j == 0):
                ws.cell(r, 3, shapes[k % 3])
            ws.cell(r, 4, calls)
            ws.cell(r, 6, sales)
            ws.cell(r, 7, code)
            if extra_col:
                ws.cell(r, 8, 0.05)
            k += 1
            tot[0] += _num(calls)
            tot[1] += _num(sales)
        r += 1
        ws.cell(r, 1, "Unit Total")
        ws.cell(r, 4, int(tot[0]) + (15 if bad_total and ui == 0 else 0))
        ws.cell(r, 6, round(tot[1], 2))
        grand[0] += tot[0]
        grand[1] += tot[1]
    r += 2
    ws.cell(r, 1, "Grand Total")
    ws.cell(r, 4, int(grand[0]) + (15 if bad_total else 0))
    ws.cell(r, 6, round(grand[1], 2))
    ws.cell(r + 2, 1, "Confidential - internal")
    wb.save(path)
    return path


def _edl(cfg: Path, policy: str = "quarantine") -> Path:
    (cfg / "edl").mkdir(parents=True)
    (cfg / "mappings").mkdir()
    (cfg / "mappings" / "acme_status.csv").write_text(
        "source,target\n" + "".join(f"{k},{v}\n" for k, v in STATUS.items()), encoding="utf-8")
    col = lambda name, typ, **kw: {"name": name, "type": typ, "required": True, "description": name,  # noqa: E731
                                   "source": kw.pop("source", name), **kw}
    doc = {
        "edl_schema_version": 1,
        "identity": {"name": "acme_unit_daily", "client": "acme", "report": "Unit Daily Summary", "version": 1,
                     "status": "inferred", "source_of_truth": "synthetic test", "confirmed_by": None,
                     "confirmed_on": None},
        "output": {"granularity": "one_csv_per_source_file"},
        "file": {"name_pattern": r"^Acme_Unit_(?P<date>\d{8})\.csv$", "name_example": "Acme_Unit_20270110.csv",
                 "name_date": {"group": "date", "format": "%Y%m%d", "meaning": "the report's Period date"},
                 "encoding": "utf-8", "bom": False, "delimiter": ",", "line_ending": "lf", "final_newline": True,
                 "quoting": "minimal", "header_row": True, "blank_rows": "none", "padding": "none"},
        "columns": [
            col("REPORT_DATE", "date", format="%Y-%m-%d", format_human="YYYY-MM-DD", example="2027-01-10",
                source="report column 'Shift Date'"),
            col("SITE", "text", example="X", source="the report header line 'Site: ...'"),
            col("UNIT", "text", case="upper", example="X", source="the 'Unit: ...' line above each group"),
            col("EMPLOYEE_ID", "id", example="000101", source="report column 'Emp No'"),
            col("AGENT_NAME", "text", case="upper", example="X", source="report column 'Agent Name'"),
            col("CALLS_HANDLED", "number", decimals=0, rounding="half_up", example="1", source="report column 'Calls Handled'"),
            col("SALES_AMOUNT", "number", decimals=2, rounding="half_up", example="1.00", source="report heading 'Sales'"),
            col("AGENT_STATUS", "text", case="upper", mapping_table="acme_status", example="ACTIVE",
                source="report column 'Status'"),
        ],
        "rows": {"represents": "One agent line of the report.", "excluded": []},
        "checks": {"business": [
            {"name": "unit_totals", "description": "Calls and Sales of each unit add up to its 'Unit Total' row.",
             "spec_check_kind": "block_totals", "tolerance": 0.01},
            {"name": "grand_total", "description": "All units add up to the 'Grand Total' row.",
             "spec_check_kind": "block_totals"}],
            "uniqueness_key": {"columns": ["EMPLOYEE_ID", "REPORT_DATE"], "scope": "per_file"}},
        "records": {"on_invalid_record": "quarantine", "max_exception_share": 0.3} if policy == "quarantine"
        else {"on_invalid_record": "fail_file"},
        "cleansing": {"approval": "automatic"},
    }
    p = cfg / "edl" / "acme_unit_daily.yaml"
    p.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return p


def _family(d: Path) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    return [_book(d / "Acme_Unit_20270110.xlsx", dt.date(2027, 1, 10)),
            _book(d / "Acme_Unit_20270111.xlsx", dt.date(2027, 1, 11), bad_code=True, empty_id=True),
            _book(d / "Acme_Unit_20270112.xlsx", dt.date(2027, 1, 12), bad_total=True),
            _book(d / "Acme_Unit_20270113.xlsx", dt.date(2027, 1, 13), dup=True)]


@pytest.fixture(scope="module")
def drafted(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("lb3")
    edl = _edl(tmp / "cfg")
    files = _family(tmp / "in")
    r = draft(files, tmp / "out", edl_path=edl)
    return tmp, edl, files, r


# --------------------------------------------------------------------------- unit

@pytest.mark.unit
def test_mapping_table_chain_and_record_exceptions(tmp_path):
    (tmp_path / "mappings").mkdir()
    (tmp_path / "mappings" / "t.csv").write_text("source,target\nA1,ACTIVE\n", encoding="utf-8")
    col = {"name": "S", "type": "text", "case": "upper", "required": True, "mapping_table": "t"}
    c = CH.choose(col, ["A1", " a1 "], tmp_path)
    assert c.how == "derived" and c.convert[0]["map"]["key"] == ["trim", "upper"]
    vals = ["A1"] * 9 + ["Z9"]
    where = [("f.xlsx", 10 + i) for i in range(10)]
    assert CH.choose(col, vals, tmp_path).convert is None                       # no limit: unresolved
    c = CH.choose(col, vals, tmp_path, where=where, max_share=0.1, rows_per_file={"f.xlsx": 10})
    assert c.convert is not None and c.problems == [{"file": "f.xlsx", "row": 19, "issue":
                                                     "refused (not in the mapping table)"}]
    assert CH.choose(col, vals, tmp_path, where=where, max_share=0.05, rows_per_file={"f.xlsx": 10}).convert is None


@pytest.mark.unit
def test_header_diff():
    fp = lambda cols, labs: {"fingerprint": {"header_cols": cols, "header_labels": labs}}  # noqa: E731
    d = header_diff(fp(["A", "B", "C"], ["Id", "Name", "Amt"]), fp(["A", "B", "C", "D"], ["Id", "Name", "Amt", "New"]))
    assert d["added"] == [{"col": "D", "label": "New"}] and not d["removed"] and not d["renamed"]
    d = header_diff(fp(["A", "B"], ["Id", "Name"]), fp(["A", "B"], ["Id", "Full Name"]))
    assert d["renamed"] == [{"col": "B", "from": "Name", "to": "Full Name"}] and not d["added"]
    d = header_diff(fp(["A", "B"], ["Id", "Name"]), fp(["A"], ["Id"]))
    assert d["removed"] == [{"col": "B", "label": "Name"}]


# --------------------------------------------------------------------------- synthetic family

@pytest.mark.synthetic
def test_draft_carries_edl_and_default_checks(drafted):
    tmp, edl, files, r = drafted
    assert r.status == "drafted", r.result.get("unresolved")
    checks = {(c["kind"], c.get("level")): c for c in r.spec["checks"]}
    unit = next(c for (k, lv), c in checks.items() if k == "block_totals" and lv != "report")
    grand = checks[("block_totals", "report")]
    assert unit["tolerance"] == 0.01 and unit["origin"] == "edl_business_check"
    assert grand["origin"] == "edl_business_check" and len(grand["sum"]) == 2
    rd = next(c for c in r.spec["checks"] if c["kind"] == "report_date_consistency")
    assert rd["origin"] == "default_safety_check" and "report_date" in rd
    req = next(c for c in r.spec["checks"] if c["kind"] == "required_fields")
    assert req["origin"] == "default_safety_check"
    assert r.result["expected_record_exceptions"] == [
        {"column": "AGENT_STATUS", "file": "Acme_Unit_20270111.xlsx", "row": 20, "issue":
         "refused (not in the mapping table)"}]
    st = r.result["structure"]["totals"]
    assert [t["level"] for t in st] == ["Unit:", "(report)"]
    assert st[0]["mismatches"] and all(m[0] == "Acme_Unit_20270112.xlsx" for m in st[0]["mismatches"])


@pytest.mark.synthetic
def test_test_run_classifies_per_file(drafted, tmp_path):
    tmp, edl, files, r = drafted
    ref = tmp_path / "ref"
    ref.mkdir()
    res = convert_file(files[0], spec=load_spec(r.spec_path), dry_run=True, out_root=tmp_path / "x", run_id="r")
    assert validate(files[0], Path(res.report_path), spec_name=str(r.spec_path), write=False)["result"] == "PASSED"
    (ref / res.csv_path.name).write_bytes(res.csv_path.read_bytes())
    tr = run_test(r.spec_path, files, tmp_path / "tr", [ref], r.result.get("files_left_out"))
    by = {e["file"]: e for e in tr["files"]}
    assert by["Acme_Unit_20270110.xlsx"]["outcome"] == "pass" and by["Acme_Unit_20270110.xlsx"]["reference"] == "identical"
    e = by["Acme_Unit_20270111.xlsx"]
    assert e["outcome"] == "data problem" and e["problems"][0]["what"] == "record exceptions within the EDL limit"
    assert e["problems"][0]["by_kind"] == {"required_empty": 1, "unmapped_value": 1}
    e = by["Acme_Unit_20270112.xlsx"]
    assert e["outcome"] == "data problem" and {p["what"] for p in e["problems"]} == {"totals row does not add up"}
    e = by["Acme_Unit_20270113.xlsx"]
    assert e["outcome"] == "data problem" and e["problems"][0]["what"] == "duplicate key"
    assert tr["proposed"] is True
    # a reference that differs is a layout problem: the draft is not proposed
    p = ref / res.csv_path.name
    p.write_bytes(p.read_bytes().replace(b"HARBOUR", b"HARBOR") if b"HARBOUR" in p.read_bytes()
                  else p.read_bytes() + b"x\n")
    tr = run_test(r.spec_path, files[:1], tmp_path / "tr2", [ref])
    assert tr["files"][0]["outcome"] == "layout problem" and tr["proposed"] is False


@pytest.mark.synthetic
def test_added_column_is_a_layout_change(drafted, tmp_path):
    tmp, edl, files, r = drafted
    d = tmp_path / "in2"
    d.mkdir()
    f = _book(d / "Acme_Unit_20270120.xlsx", dt.date(2027, 1, 20), extra_col=True)
    r2 = draft([f], tmp_path / "out2", edl_path=edl, compare_with=[r.spec_path.parent])
    assert r2.status == "drafted"
    lc = r2.result["layout_change"]
    assert lc["label"] == f"layout change vs {r.spec['name']} v1"
    assert lc["header"]["added"] == [{"col": "H", "label": "Shrinkage %"}]
    assert not lc["header"]["removed"] and not lc["header"]["renamed"]
    assert r2.spec["name"] == r.spec["name"] and r2.spec["version"] == 2
    # the unchanged family is not a change of itself
    r3 = draft(files[:1], tmp_path / "out3", edl_path=edl, compare_with=[r.spec_path.parent])
    assert "layout_change" not in r3.result
    assert json.loads((r2.out / "result.json").read_text())["layout_change"]["vs"] == r.spec["name"]
