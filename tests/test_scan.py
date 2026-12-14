"""
Issue scan (UC6-2), on the SYNTHETIC demo: per column issue kinds, counts, examples and the fixing chain step;
read-only; shapes unless values are asked for; the CLI and the dashboard page.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.converter.engine import convert_file
from src.converter.scan import KINDS, NEEDS_REVIEW, scan_file
from src.converter.spec import load_all
from tests.test_transform_status import ROOT, _approve_in_place, _cli_clients, _make_demo

C1 = "demo-client-1/raw/Demo_Orders_Report_20260115.xlsx"


@pytest.fixture()
def demo(tmp_path) -> Path:
    return _make_demo(tmp_path)


def _specs(demo: Path):
    return load_all(demo / "config" / "specs", tolerate_edl_mismatch=True)


def _issues(rep: dict) -> dict:
    return {(c["column"], i["kind"]): i for c in rep["columns"] for i in c["issues"]}


def _tree(p: Path) -> dict:
    return {q.relative_to(p).as_posix(): hashlib.sha256(q.read_bytes()).hexdigest() for q in sorted(p.rglob("*"))
            if q.is_file()}


def test_issue_kinds_counts_and_the_step_that_fixes_them(demo):
    rep = scan_file(demo / "landing" / C1, specs=_specs(demo), client="demo_client_1")
    assert rep["layout"] == "demo_orders_report" and rep["data_rows"] == 6 and rep["conversion"] == "ok"
    assert all(i["status"] == "fixed" and i["info"] == 0 for i in _issues(rep).values())
    assert rep["by_status"] == {"fixed": 22, "info": 0, "needs review": 0}
    got = {k: (i["count"], i["fixed_by"], i["needs_review"]) for k, i in _issues(rep).items()}
    assert got == {
        ("CUSTOMER_NAME", "spaces"): (4, {"2:collapse_spaces": 3, "1:trim": 1}, 0),
        ("CUSTOMER_NAME", "case"): (3, {"3:upper": 3}, 0),
        ("ORDER_DATE", "date_formats"): (6, {"1:date": 6}, 0),
        ("AMOUNT", "currency"): (3, {"1:number": 3}, 0),
        ("AMOUNT", "parentheses"): (1, {"1:number": 1}, 0),
        ("CUSTOMER_ID", "spaces"): (2, {"1:map:demo_customer_ids": 2}, 0),     # the map's key: [trim, upper]
        ("CUSTOMER_ID", "case"): (3, {"1:map:demo_customer_ids": 3}, 0),
    }
    dates = next(c for c in rep["columns"] if c["column"] == "ORDER_DATE")["date_formats"]
    assert dates == {"DD-Mon-YYYY": 4, "Excel date cell": 2}
    assert rep["totals"] == {"spaces": 6, "case": 6, "date_formats": 6, "currency": 3, "parentheses": 1}
    assert set(rep["totals"]) <= set(KINDS)


def test_blanks_and_unmapped_values_need_review(tmp_path):
    demo = _make_demo(tmp_path)
    _make_demo(tmp_path, "--exceptions-demo")                  # adds Demo Client 3 to the demo
    x = demo / "landing" / "demo-client-3" / "raw" / "Demo_Order_Export_20260201.xlsx"
    rep = scan_file(x, specs=_specs(demo), client="demo_client_3")
    iss = _issues(rep)
    blank, unm = iss[("CUSTOMER_ID", "required_blank")], iss[("CUSTOMER_ID", "unmapped")]
    assert (blank["count"], blank["needs_review"], blank["examples"][0]["cell"], blank["status"]) == (1, 1, "", "needs review")
    assert "quarantined" in blank["note"]
    assert (unm["count"], unm["needs_review"], unm["examples"][0]["cell"]) == (1, 1, "A28")
    assert "mapping table demo_customer_ids" in unm["note"] and NEEDS_REVIEW == "needs review"


def test_shapes_by_default_values_only_when_asked(demo):
    rep = scan_file(demo / "landing" / C1, specs=_specs(demo), client="demo_client_1")
    ex = [e for i in _issues(rep).values() for e in i["examples"]]
    assert ex and all("value" not in e and e["shape"] for e in ex)
    assert "(300.50)" not in json.dumps(rep) and "(999.99)" in json.dumps(rep)
    shown = scan_file(demo / "landing" / C1, specs=_specs(demo), client="demo_client_1", show_values=True)
    assert "(300.50)" in json.dumps(shown)


def test_scan_is_read_only(demo):
    before = _tree(demo)
    scan_file(demo / "landing" / C1, specs=_specs(demo), client="demo_client_1")
    assert _tree(demo) == before and not (demo / "output").exists()


def test_observer_does_not_change_the_conversion(demo, tmp_path):
    specs, seen = _specs(demo), []
    a = convert_file(demo / "landing" / C1, specs=specs, dry_run=True, out_root=tmp_path / "a", run_id="t",
                     client="demo_client_1")
    b = convert_file(demo / "landing" / C1, specs=specs, dry_run=True, out_root=tmp_path / "b", run_id="t",
                     client="demo_client_1", observe=lambda r, v: seen.append((r, sorted(v))))
    assert a.csv_path.read_bytes() == b.csv_path.read_bytes() and len(seen) == 6
    assert seen[0][1] == ["AMOUNT", "CUSTOMER_ID", "CUSTOMER_NAME", "ORDER_DATE"]


def test_cli_scan_finds_the_client_and_prints_json(demo):
    def cli(*a):
        return subprocess.run([sys.executable, "-m", "src.cli", "scan", *a, "--clients", str(_cli_clients(demo)),
                               "--specs", str(demo / "config" / "specs")], cwd=ROOT, capture_output=True, text=True)
    p = cli(str(demo / "landing" / C1), "--json")
    rep = json.loads(p.stdout.splitlines()[-1])
    assert p.returncode == 0 and rep["client"] == "demo_client_1" and rep["totals"]["parentheses"] == 1
    p = cli(str(demo / "landing" / C1))
    assert "[fixed] Negatives in parentheses: 1 → fixed by 1:number ×1" in p.stdout and "(300.50)" not in p.stdout
    stray = demo / "stray.xlsx"
    stray.write_bytes((demo / "landing" / C1).read_bytes())
    p = cli(str(stray))
    assert p.returncode == 2 and "in no client's input folder" in p.stdout


def test_single_format_date_column_without_chain_is_not_an_issue(tmp_path):
    from tests.test_engine_synthetic import F3, happy_f3
    x = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    rep = scan_file(x, spec=F3, client="centene")
    date = next(c for c in rep["columns"] if c["column"] == "Date")
    assert date["date_formats"] == {"MM/DD/YY": sum(date["date_formats"].values())} and date["issues"] == []
    name = next(c for c in rep["columns"] if c["column"] == "Agent Name")
    sp = next(i for i in name["issues"] if i["kind"] == "spaces")         # the leading space kept by design
    assert (sp["status"], sp["info"], sp["needs_review"]) == ("info", sp["count"], 0)    # the EDL wants that space
    assert "kept as written per EDL" in sp["note"] and rep["by_status"]["needs review"] == 0


def test_needs_review_only_when_the_output_would_break_the_edl(tmp_path):
    """A trailing space in an agent name: no step removes it, and the EDL pattern (one leading space, no trailing
    space) would be broken -> needs review; the usual leading space alone stays info."""
    from tests.test_engine_synthetic import F3, F3Book
    b = F3Book()
    b.section()
    b.agent(101, "Doe, Jane ")                       # trailing space: breaks the EDL pattern
    b.shift("Open", "9:00 AM", "5:00 PM")
    b.agent(202, "Roe, Rick")
    b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    rep = scan_file(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), spec=F3, client="centene")
    sp = next(i for c in rep["columns"] if c["column"] == "Agent Name" for i in c["issues"] if i["kind"] == "spaces")
    assert (sp["count"], sp["info"], sp["needs_review"], sp["status"]) == (2, 1, 1, "needs review")


def test_dashboard_issue_scan_page(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])     # AppTest leaves __main__ changed
    demo = _make_demo(tmp_path)
    _approve_in_place(demo)
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()
    page = next((ROOT / "src" / "dashboard" / "views").glob("*_Transformation_Issue_scan.py"))
    at = AppTest.from_file(str(page), default_timeout=180).run()
    assert not at.exception, at.exception
    opts = at.selectbox(key="scan_file").options
    at.selectbox(key="scan_file").select(next(o for o in opts if "Demo_Orders_Report" in o)).run()
    assert not at.exception, at.exception
    table = next(d.value for d in at.dataframe if "Fixed by" in d.value.columns)
    rows = {(r["Column"], r["Issue"]): r for _, r in table.iterrows()}
    par = rows[("AMOUNT", "Negatives in parentheses")]
    assert par["Fixed by"] == "1:number (1)" and "(300.50)" in par["Examples"]         # values: local UI
    assert any("Excel date cell" == f for f in next(d.value for d in at.dataframe
                                                     if "Format" in d.value.columns)["Format"])
