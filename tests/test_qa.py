"""
QA page and summary (use case 7, UC7-1), on the SYNTHETIC demo.

One output tree holds every outcome: published (Clients 1-3), published with exceptions (Client 3, 2 of 40 rows
quarantined), awaiting release (Client 4, per-file approval) and failed (a later Client 1 file with an unmapped
customer code, so no CSV). The summary is built from the certificate and convert report only and is shape-only.
"""

from __future__ import annotations

import csv
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from src.batch.qa import latest, listing, summary, to_md, to_xlsx
from tests.test_dashboard_transform import _text, page
from tests.test_transform_status import ROOT, _approve_in_place, _cli_clients, _make_demo

FAILED = "demo-client-1/raw/Demo_Orders_Report_20260116.xlsx"
EXC = "demo-client-3/raw/Demo_Order_Export_20260201.xlsx"
HELD = "demo-client-4/raw/Demo_Order_Export_20261125.xlsx"
OK = "demo-client-1/raw/Demo_Orders_Report_20260115.xlsx"


def _run(demo: Path, out: Path, run_id: str) -> int:
    return subprocess.run([sys.executable, "-m", "src.cli", "run", "--clients", str(_cli_clients(demo)), "--specs",
                           str(demo / "config" / "specs"), "--out", str(out), "--settle", "0", "--no-prompt",
                           "--run-id", run_id], cwd=ROOT, capture_output=True, text=True).returncode


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    base = tmp_path_factory.mktemp("qa")
    demo = _make_demo(base)
    _make_demo(base, "--exceptions-demo")
    _make_demo(base, "--formats-demo")
    _approve_in_place(demo)
    out = base / "out"
    assert _run(demo, out, "r1") == 3                       # Client 4 waits for release
    _make_demo(base, "--unmapped")
    assert _run(demo, out, "r2") == 1                       # the unmapped file fails
    return demo, out


@pytest.fixture()
def env(tree, monkeypatch):
    demo, out = tree
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()
    return demo, out


def _edl(demo: Path) -> Path:
    return demo / "config" / "edl"


def _rows(s: dict) -> dict[str, dict]:
    return {r["rule"].split(" (")[0]: r for r in s["summary"]}


def test_listing_has_one_row_per_processed_file_with_its_release_status(tree):
    demo, out = tree
    got = {r["source_rel"]: (r["result"], r["release"], r["exceptions"]) for r in listing(out, _edl(demo))}
    assert got[OK] == ("PASSED", "released", 0)
    assert got[EXC] == ("PASSED", "released with exceptions", 2)
    assert got[HELD] == ("PASSED", "awaiting release", 0)
    assert got[FAILED] == ("FAILED", "blocked (not released)", 0)
    assert len(got) == 6
    failed = next(r for r in listing(out, _edl(demo)) if r["source_rel"] == FAILED)
    assert failed["failed_checks"] == ["conversions", "excel_to_csv", "control_totals"]


def test_summary_of_a_passed_file_in_the_use_case_shape(tree):
    demo, out = tree
    s = summary(out, next(r for r in latest(out) if r["source_rel"] == OK), _edl(demo))
    r = _rows(s)
    assert list(r) == ["Expected record count", "Actual record count", "Required fields", "Uniqueness",
                       "Numeric fields", "Business rule: required_values_present", "Overall"]
    assert r["Expected record count"]["result"] == "6 data rows in the source"
    assert r["Actual record count"]["result"] == "6 = 6 CSV rows + 0 quarantined rows" and r["Actual record count"]["status"] == "pass"
    assert r["Required fields"]["result"].startswith("All present") and r["Required fields"]["status"] == "pass"
    assert r["Uniqueness"]["result"] == "No duplicates" and "CUSTOMER_ID + ORDER_DATE + AMOUNT" in \
        s["summary"][3]["rule"]
    assert r["Numeric fields"]["result"] == "Valid numeric values" and "AMOUNT" in s["summary"][4]["rule"]
    assert r["Overall"]["result"] == "PASSED: all checks passed"
    assert {c["status"] for c in s["checks"]} <= {"pass", "not_applicable"} and s["cells"] == []


def test_summary_of_a_failed_file_names_the_failures(tree):
    demo, out = tree
    s = summary(out, next(r for r in latest(out) if r["source_rel"] == FAILED), _edl(demo))
    r = _rows(s)
    assert r["Expected record count"]["result"] == "2 data rows in the source"
    assert r["Actual record count"]["status"] == "fail" and r["Actual record count"]["result"] == "0 = 0 CSV rows + 0 quarantined rows (-2 vs expected)"
    assert r["Required fields"]["status"] == "fail" and r["Required fields"]["result"].startswith("1 missing")
    assert r["Uniqueness"]["status"] == "not checked" and r["Numeric fields"]["status"] == "not checked"
    assert r["Business rule: required_values_present"]["status"] == "fail"
    assert r["Conversion"]["status"] == "fail"
    assert r["Overall"]["result"] == "FAILED: failed checks conversions, excel_to_csv, control_totals"
    assert {"check": "layout: required_values_present", "row": 6, "column": "CUSTOMER_ID", "cell": "",
            "problem": "empty", "expected": ""} in s["cells"]
    assert any(c["check"] == "excel_to_csv" and c["cell"] == "E6" for c in s["cells"])
    assert s["files"]["certificate"].startswith("failed/")


def test_summary_counts_quarantined_rows_in_the_actual_record_count(tree):
    demo, out = tree
    s = summary(out, next(r for r in latest(out) if r["source_rel"] == EXC), _edl(demo))
    r = _rows(s)
    assert r["Expected record count"]["result"] == "40 data rows in the source"
    assert r["Actual record count"]["result"] == "40 = 38 CSV rows + 2 quarantined rows"
    assert "| Actual record count | 40 = 38 CSV rows + 2 quarantined rows | pass |" in to_md(s)
    assert "1 row(s) quarantined for an empty required value" in r["Required fields"]["result"]
    assert s["exceptions"] == 2 and s["files"]["exceptions"].endswith(".exceptions.csv")


def test_summary_of_a_held_file_and_of_a_file_without_certificate(tree):
    demo, out = tree
    s = summary(out, next(r for r in latest(out) if r["source_rel"] == HELD), _edl(demo))
    assert s["release"] == "awaiting release" and s["files"]["certificate"].startswith("awaiting_cleansing/")
    assert _rows(s)["Overall"]["status"] == "pass"
    bare = {"source_rel": "x/raw/gone.xlsx", "source_name": "gone.xlsx", "client": "x", "status": "failed",
            "outputs": {}}
    s = summary(out, bare, _edl(demo))
    assert s["result"] == "NO CERTIFICATE" and s["checks"] == [] and _rows(s)["Overall"]["status"] == "fail"
    to_md(s), to_xlsx(s)                                    # exports work without a certificate


def test_exports_are_shape_only(tree):
    """No source value (CSV cells, exceptions source values and key fields) appears in the .md or .xlsx."""
    demo, out = tree
    values = set()
    for p in out.rglob("*.csv"):
        if p.name.endswith((".csv",)) and not p.name.endswith((".sourcemap.csv", ".rowledger.csv")):
            for row in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))):
                for k, v in row.items():
                    if k in ("CUSTOMER_NAME", "CUSTOMER_ID", "source_value") or k.startswith("key_"):
                        if v and len(v) > 3:
                            values.add(v)
    assert len(values) > 20
    for r in latest(out):
        s = summary(out, r, _edl(demo))
        md = to_md(s)
        with zipfile.ZipFile(io.BytesIO(to_xlsx(s))) as z:
            xml = " ".join(z.read(n).decode("utf-8", "replace") for n in z.namelist())
        leaked = [v for v in values if v in md or v in xml]
        assert leaked == [], (r["source_rel"], leaked[:5])


def test_cli_qa(tree):
    demo, out = tree
    args = [sys.executable, "-m", "src.cli", "qa", "--out", str(out), "--specs", str(demo / "config" / "specs")]
    p = subprocess.run(args + ["--list", "--json"], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0 and len(json.loads(p.stdout.splitlines()[-1])) == 6
    p = subprocess.run(args + [FAILED, "--json"], cwd=ROOT, capture_output=True, text=True)
    s = json.loads(p.stdout.splitlines()[-1])
    assert s["result"] == "FAILED" and s["markdown"].startswith("# QA summary: Demo_Orders_Report_20260116.xlsx")
    p = subprocess.run(args + ["nope.xlsx"], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 2 and "REFUSED" in p.stdout


def test_qa_page_lists_every_file_and_shows_a_failed_files_summary(env):
    at = page("QA").run()
    assert not at.exception, at.exception
    table = at.dataframe[0].value
    assert len(table) == 6
    assert set(table["QA"]) == {"PASSED", "FAILED"}
    assert set(table["Release"]) == {"released", "released with exceptions", "blocked", "awaiting release"}
    assert [m.value for m in at.metric] == ["6", "5", "1", "1", "1"]
    at.selectbox(key="qa_result").select("FAILED").run()
    assert len(at.dataframe[0].value) == 1
    at.selectbox(key="qa_pick").select(FAILED).run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Validation status: FAILED" in text and "failed checks: conversions, excel_to_csv, control_totals" in text
    summ = at.dataframe[1].value
    assert list(summ["Validation rule"])[:2] == ["Expected record count", "Actual record count"]
    assert "fail" in set(summ["Status"])
    assert any("Failing cells" in h.value for h in at.subheader)
    assert at.button(key="qa_xlsx_go")
    at.button(key="qa_xlsx_go").click().run()
    assert not at.exception, at.exception
    assert at.session_state["qa_xlsx"][1][:2] == b"PK"


def test_qa_page_shows_exceptions_of_a_file_released_with_exceptions(env):
    at = page("QA").run()
    at.selectbox(key="qa_result").select("With exceptions").run()
    at.selectbox(key="qa_pick").select(EXC).run()
    assert not at.exception, at.exception
    assert any(h.value.startswith("Exceptions (2 quarantined") for h in at.subheader)
    exc = at.dataframe[-1].value
    assert len(exc) == 2 and set(exc["issue_kind"]) == {"required_empty", "unmapped_value"}
