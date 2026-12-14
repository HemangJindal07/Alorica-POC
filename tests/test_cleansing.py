"""
Cleansing page (UC6-3), Streamlit AppTest on the SYNTHETIC demo (Demo Client 3 with exceptions): files with
issues, issue scan, proposed corrections, apply (the real CLI in its own process), before -> after against the
published CSV, the exceptions list, and the audited "Confirm cleansing complete".
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from src.converter.scan import scan_file
from src.converter.spec import load_all
from tests.test_dashboard_transform import _frames, _text, _wait_for_run, page
from tests.test_transform_status import ROOT, _approve_in_place, _cli_clients, _make_demo

X3 = "Demo_Order_Export_20260201.xlsx"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])     # AppTest leaves __main__ changed
    demo = _make_demo(tmp_path)
    _make_demo(tmp_path, "--exceptions-demo")                  # Demo Client 3: one blank ID, one unmapped ID
    _approve_in_place(demo)
    out = tmp_path / "out"
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()
    return demo, out


def _frame(at, column: str):
    return next(d for d in _frames(at) if column in d.columns)


def _open(at, name: str = X3):
    at.selectbox(key="cl_client").select("demo_client_3").run()
    at.selectbox(key="cl_file").select(next(o for o in at.selectbox(key="cl_file").options if name in o)).run()
    assert not at.exception, at.exception
    return at


def test_scan_proposes_corrections_per_step_and_samples(env):
    demo, _ = env
    rep = scan_file(demo / "landing" / "demo-client-3" / "raw" / X3,
                    specs=load_all(demo / "config" / "specs", tolerate_edl_mismatch=True), client="demo_client_3",
                    show_values=True)
    cid = next(c for c in rep["columns"] if c["column"] == "CUSTOMER_ID")
    assert [(s["step"], s["changes"]) for s in cid["corrections"]] == [("1:map:demo_customer_ids", 38)]
    assert cid["refused"]["count"] == 1 and cid["refused"]["examples"][0]["cell"] == "A28"
    ids = [s["cells"]["CUSTOMER_ID"] for s in rep["samples"]]                 # both exception rows are sampled
    assert len(rep["samples"]) == 10 and sum(v["after"] is None or v["before"] == "" for v in ids) == 2
    assert sum(s["exception"] for s in rep["samples"]) == 2
    shapes = scan_file(demo / "landing" / "demo-client-3" / "raw" / X3,
                       specs=load_all(demo / "config" / "specs", tolerate_edl_mismatch=True), client="demo_client_3")
    ex = shapes["columns"][0]["corrections"][-1]["examples"][0]
    assert "before" not in ex and ex["before_shape"]                      # shapes unless values are asked for


def test_cleansing_page_end_to_end(env):
    demo, out = env
    at = _open(page("Cleansing").run())
    files = _frame(at, "Needs review")
    assert X3 in set(files["File"])
    # 2. issue scan with statuses
    assert any("needs review" in s for s in _frame(at, "Fixed by")["Status"])
    # 3. proposed corrections with change counts and before -> after examples
    corr = _frame(at, "Will change")
    steps = {(r["Column"], r["Step"]): r for _, r in corr.iterrows()}
    assert steps[("CUSTOMER_NAME", "3:upper")]["Will change"] == 40
    assert "'Ana Ross' → 'ANA ROSS'" in steps[("CUSTOMER_NAME", "3:upper")]["Examples (before → after)"]
    assert steps[("CUSTOMER_ID", "refused (needs review)")]["Will change"] == 1
    assert "Apply first" in _text(at) and "Available once this version of the file is published" in _text(at)
    # 4. apply: runs only this file
    at.button(key="cl_apply").click().run()
    assert not at.exception, at.exception
    run_id = at.session_state["last_run"]
    _wait_for_run(out, run_id)
    at.run()
    assert not at.exception, at.exception
    assert "published with exceptions" in _text(at)
    # 5. before -> after, checked against the published CSV through its source map
    ba = _frame(at, "In the CSV")
    assert (ba["Change"] == "exception (row)").sum() >= 1
    ok = ba[ba["Change"] != "exception (row)"]
    assert len(ok) and (ok["After"] == ok["In the CSV"]).all()
    assert (ba[ba["Change"] == "exception (row)"]["In the CSV"] == "— not in the CSV").all()
    # 6. exceptions with actual values, reasons and actions
    exc = _frame(at, "suggested_action")
    assert len(exc) == 2 and set(exc["issue_kind"]) == {"required_empty", "unmapped_value"}
    assert "source_value" in exc.columns and "key_CUSTOMER_NAME" in exc.columns
    assert any(b.key == "cl_retry" for b in at.button)
    # 7. confirm: name + tick, audited; downloads
    assert at.button(key="cl_confirm").disabled
    at.text_input(key="cl_name").input("Test Reviewer").run()
    at.checkbox(key="cl_tick").check().run()
    at.button(key="cl_confirm").click().run()
    assert not at.exception, at.exception
    assert "Reviewed by Test Reviewer" in _text(at)
    con = sqlite3.connect(out / "transform.db")
    who, target, details, result = con.execute(
        "SELECT who, target, details, result FROM audit WHERE action = 'cleansing_confirmed'").fetchone()
    con.close()
    d = json.loads(details)
    assert (who, result, d["run_id"], d["exceptions"]) == ("Test Reviewer", "reviewed", run_id, 2)
    assert target.endswith(X3) and len(d["sha256"]) == 64
    assert len(at.get("download_button")) == 2                      # cleaned CSV and exceptions
    files = _frame(at, "Reviewed")
    assert any("Test Reviewer" in str(v) for v in files["Reviewed"])


# --------------------------------------------------------------------------- the scan stored by every conversion

def _cli_run(demo: Path, out: Path, run_id: str, *extra: str) -> int:
    return subprocess.run([sys.executable, "-m", "src.cli", "run", "--clients", str(_cli_clients(demo)), "--specs",
                           str(demo / "config" / "specs"), "--out", str(out), "--settle", "0", "--no-prompt",
                           "--run-id", run_id, *extra], cwd=ROOT, capture_output=True, text=True).returncode


def _records(out: Path) -> dict:
    return {r["source_rel"].split("/")[-1] + "@" + r["client"]: r
            for r in map(json.loads, (out / "manifest.jsonl").read_text().splitlines())}


def test_a_cli_run_stores_the_scan_per_file_and_run(env):
    """A run (as the scheduler starts it) stores each file's issue scan beside its convert report: shape-only,
    the same result as a separate scan, listed in the manifest with its status counts."""
    demo, out = env
    assert _cli_run(demo, out, "r1") == 4                       # published, with exceptions
    recs = _records(out)
    assert all(r["outputs"].get("scan") for r in recs.values()), recs
    r3 = recs[f"{X3}@demo_client_3"]
    assert r3["outputs"]["scan"] == "demo_client_3/orders/Demo_Orders_20260201.scan.json"
    assert r3["scan"]["by_status"] == {"fixed": 80, "info": 0, "needs review": 2}
    stored = json.loads((out / r3["outputs"]["scan"]).read_text())
    assert stored["run_id"] == "r1" and stored["source_sha256"] == r3["sha256"]
    alone = scan_file(demo / "landing" / "demo-client-3" / "raw" / X3,
                      specs=load_all(demo / "config" / "specs", tolerate_edl_mismatch=True), client="demo_client_3")
    assert {k: v for k, v in stored.items() if k not in ("run_id", "source_sha256")} == alone   # same scan
    text = json.dumps(stored)
    assert "C-099" not in text and "Ana Ross" not in text and "$10.00" not in text            # shape-only on disk
    # a later run of a changed layout supersedes the CSV: the old scan moves with it (kept per run)
    assert _cli_run(demo, out, "r2", "--force") in (0, 4)
    assert (out / "demo_client_3/orders/superseded/r2/Demo_Orders_20260201.scan.json").exists()
    assert json.loads((out / r3["outputs"]["scan"]).read_text())["run_id"] == "r2"


def test_a_dry_run_and_a_failed_file_store_the_scan_too(tmp_path):
    from tests.test_engine_synthetic import F3, F3Book
    b = F3Book()
    b.section()
    b.agent(101, "Doe, Jane")
    b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    x = b.save(tmp_path / "Centene_Schedules_20260101.xlsx")
    from src.converter.engine import convert_file
    res = convert_file(x, spec=F3, dry_run=True, out_root=tmp_path / "out", run_id="d1", client="centene")
    sc = res.report["issue_scan"]
    assert (res.report_path.parent / sc["file"]).exists() and sc["by_status"]["needs review"] == 0
    b = F3Book()                                     # an agent header with nothing under it: the file fails
    b.section()
    b.agent(101, "Doe, Jane")
    b.agent(202, "Roe, Rick")
    b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    bad = convert_file(b.save(tmp_path / "Centene_Schedules_20260102.xlsx"), spec=F3, dry_run=True,
                       out_root=tmp_path / "out", run_id="d1", client="centene")
    assert bad.status == "error" and "failed" in bad.report_path.parts
    stored = json.loads((bad.report_path.parent / bad.report["issue_scan"]["file"]).read_text())
    assert stored["conversion"] == "error" and stored["conversion_errors"] >= 1 and stored["data_rows"] == 1


def test_pages_show_the_stored_scan_without_scanning_again(env, monkeypatch):
    demo, out = env
    assert _cli_run(demo, out, "r1") == 4
    sys.path.insert(0, str(ROOT / "src" / "dashboard"))
    import transform_data

    def no_scan(*a, **k):
        raise AssertionError("the page ran the scan again")
    monkeypatch.setattr(transform_data, "scan", no_scan)
    at = _open(page("Cleansing").run())
    files = _frame(at, "Needs review")
    assert set(files["Scan"]) == {"stored (run r1)"} and "not scanned" not in set(files["To fix"])
    assert "Stored scan of run r1" in _text(at)
    table = _frame(at, "Fixed by")
    unm = next(r for _, r in table.iterrows() if r["Issue"] == "Value not in the mapping table")
    assert unm["Status"] == "needs review" and "A28: 'C-099'" in unm["Examples"]          # value read locally
    corr = _frame(at, "Will change")
    assert "'Ana Ross' → 'ANA ROSS'" in next(r for _, r in corr.iterrows()
                                             if r["Step"] == "3:upper")["Examples (before → after)"]
    ba = _frame(at, "In the CSV")
    ok = ba[ba["Change"] != "exception (row)"]
    assert len(ok) and (ok["After"] == ok["In the CSV"]).all()
    res = page("Results").run()
    assert not res.exception, res.exception
    assert any("Issue scan (stored by run r1)" in e.label for e in res.expander)
