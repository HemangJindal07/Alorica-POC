"""
Dashboard, Transformation section (Streamlit AppTest) on the synthetic demo, generated into tmp.

Each page runs headless against the demo's clients/layouts/output (TRANSFORM_* environment variables). The
Run and Retry buttons start the real CLI as a separate process; the tests wait for it through the lock.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.test_transform_status import _approve_in_place, _cli_clients, _make_demo

pytestmark = pytest.mark.synthetic
PAGES = Path(__file__).resolve().parent.parent / "src" / "dashboard" / "views"


def page(name: str) -> AppTest:
    return AppTest.from_file(str(next(PAGES.glob(f"*_Transformation_{name}.py"))), default_timeout=120)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    demo = _make_demo(tmp_path)
    out = tmp_path / "out"
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()                       # status is cached a few seconds; tests change the files at once
    return demo, out


def _text(at: AppTest) -> str:
    parts = [e.value for kind in ("markdown", "success", "warning", "info", "error", "caption", "subheader")
             for e in getattr(at, kind)]
    return "\n".join(str(p) for p in parts)


def _frames(at: AppTest) -> list:
    return [d.value for d in at.dataframe]


def _wait_for_run(out: Path, run_id: str, timeout: float = 120) -> dict:
    """Until the run started from the UI has finished (recorded in transform.db, lock released)."""
    import sqlite3
    deadline = time.time() + timeout
    while time.time() < deadline:
        db = out / "transform.db"
        if db.exists() and not (out / ".run.lock").exists():
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                r = con.execute("SELECT state, exit_code FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            finally:
                con.close()
            if r and r[0] == "finished":
                return {"state": r[0], "exit_code": r[1]}
        time.sleep(0.2)
    log = (out / ".ui" / f"{run_id}.log")
    raise AssertionError(f"run {run_id} did not finish: {log.read_text() if log.exists() else 'no log'}")


def _ui_run(env, **session) -> str:
    """Press 'Run transformation' on the Run page; returns the run id after it finished."""
    demo, out = env
    at = page("Run").run()
    for k, v in session.items():
        at.session_state[k] = v
    at.button(key="run_go").click().run()
    assert not at.exception, at.exception
    run_id = at.session_state["last_run"]
    assert f"Run {run_id} started." in _text(at)
    _wait_for_run(out, run_id)
    return run_id


def test_ready_page_lists_files_with_layout_status(env):
    at = page("Ready").run()
    assert not at.exception, at.exception
    rows = [r for df in _frames(at) for r in df.to_dict("records")]
    assert {(r["File"], r["Report type (layout)"], r["Layout status"]) for r in rows} == {
        ("Demo_Orders_Report_20260115.xlsx", "demo_orders_report", "awaiting approval"),
        ("Demo_Order_Export_20260115.xlsx", "demo_order_export", "awaiting approval")}
    assert all(r["State"] == "ready" for r in rows)
    at.selectbox(key="ready_client").select("demo_client_2").run()
    assert [r["File"] for df in _frames(at) for r in df.to_dict("records")] == ["Demo_Order_Export_20260115.xlsx"]


def test_ready_page_shows_another_clients_layout(env, tmp_path):
    demo, _ = env
    import shutil
    import yaml
    p = Path(os.environ["TRANSFORM_CLIENTS"])
    doc = yaml.safe_load(p.read_text())
    doc["clients"].append({"name": "democlient_x", "display_name": "DemoClient X"})
    p.write_text(yaml.safe_dump(doc))
    from streamlit import cache_data
    cache_data.clear()
    (demo / "landing" / "democlient-x" / "raw").mkdir(parents=True)
    shutil.copy2(next((demo / "landing" / "demo-client-1" / "raw").glob("*.xlsx")),
                 demo / "landing" / "democlient-x" / "raw" / "Demo_Orders_Report_20260115.xlsx")
    at = page("Ready").run()
    at.selectbox(key="ready_client").select("democlient_x").run()
    [row] = [r for df in _frames(at) for r in df.to_dict("records")]
    assert row["Layout status"] == "another client's layout (demo_client_1)"


def test_run_starts_a_run_and_progress_shows_the_outcome(env):
    """Progress is shown on the Run page itself (there is no separate Progress page)."""
    demo, out = env
    assert not list(PAGES.glob("*_Transformation_Progress.py"))
    run_id = _ui_run(env)
    at = page("Run")
    at.session_state["last_run"] = run_id
    at.run()
    assert not at.exception, at.exception
    text = _text(at)
    assert f"Run {run_id}" in text and "finished" in text
    assert "exit code 3: Attention needed" in text                     # draft layouts: awaiting approval
    [df] = _frames(at)
    assert set(df["Stage"]) == {"held"} and set(df["Certificate"]) == {"PASSED"}


def test_run_page_respects_the_lock(env):
    demo, out = env
    out.mkdir(parents=True, exist_ok=True)
    (out / ".run.lock").write_text(json.dumps({"host": os.uname().nodename, "pid": os.getpid(),
                                               "run_id": "other-run", "started": time.time()}))
    at = page("Run").run()
    assert "A run is already active (run other-run)" in _text(at)
    assert at.button(key="run_go").disabled
    import transform_data as td            # the action itself also refuses (e.g. a click racing the lock)
    res = td.start_run()
    assert res == {"started": False, "reason": f"a run is already active (run other-run, pid {os.getpid()})"}
    import sqlite3                         # no run started; the refusal is audited, under the OS user name
    con = sqlite3.connect(out / "transform.db")
    try:
        assert con.execute("SELECT COUNT(*) FROM runs").fetchone() == (0,)
        assert con.execute("SELECT who, action, result FROM audit").fetchall() == [
            (td.os_user(), "run", "refused: a run is active")]
    finally:
        con.close()


def test_results_and_completed_pages_after_publishing(env):
    demo, out = env
    _approve_in_place(demo)                # synthetic demo in tmp: the two lines approve() writes
    _ui_run(env)
    at = page("Results").run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Certificate: PASSED" in text and "Conversions" in text
    table, preview, *rest = _frames(at)
    scan = next(d for d in rest if "Fixed by" in d.columns)               # the stored issue scan (values: local)
    par = next(r for _, r in scan.iterrows() if r["Issue"] == "Negatives in parentheses")
    assert par["Fixed by"] == "1:number (1)" and "(300.50)" in par["Examples"]    # value read back locally
    checks = next(d for d in rest if "Check" in d.columns)
    conv = [d for d in rest if d is not checks and d is not scan]
    assert len(table) == 2 and set(table["Certificate"]) == {"PASSED"}
    assert list(preview.columns) == ["CUSTOMER_NAME", "ORDER_DATE", "AMOUNT", "CUSTOMER_ID"] and len(preview) == 6
    assert "conversions" in set(checks["Check"]) and set(checks["Status"]) <= {"pass", "— n/a"}
    examples = [df for df in conv if "Before (Excel)" in df.columns]
    assert examples and examples[0].iloc[0].to_dict() == {"Cell": "B6", "Before (Excel)": "  aaaaa   AAAAAA ",
                                                         "After (CSV)": "AAAAA AAAAAA"}
    assert [b.label for b in at.get("download_button")] == ["Download CSV", "Download certificate"]
    at = page("Completed").run()
    assert not at.exception, at.exception
    rows = [r for df in _frames(at) for r in df.to_dict("records")]
    assert {(r["CSV"], r["Certificate"], r["Layout"], r["EDL"]) for r in rows} == {
        ("Demo_Orders_20260115.csv", "PASSED", "demo_orders_report v1", "demo_orders v1"),
        ("Demo_Orders_20260115.csv", "PASSED", "demo_order_export v1", "demo_orders v1")}
    assert len(_frames(at)) == 2                                        # one index per client report folder


def test_failures_page_reason_and_retry(env):
    demo, out = env
    _approve_in_place(demo)
    _make_demo(demo.parent, "--unmapped")
    _approve_in_place(demo)
    _ui_run(env)
    at = page("Failures").run()
    assert not at.exception, at.exception
    [df] = _frames(at)
    row = df.to_dict("records")[0]
    assert row["File"] == "Demo_Orders_Report_20260116.xlsx" and row["Outcome"] == "failed"
    text = _text(at)
    assert "Value has no mapping" in text and "Suggested action" in text and "A-999" in text
    # nothing changed: retry only when forced
    assert "Nothing changed since" in text and at.button(key="fail_retry").disabled
    # the mapping table gets the code: something changed -> retry runs that one file -> published
    _make_demo(demo.parent, "--add-mapping")
    from streamlit import cache_data
    cache_data.clear()
    at = page("Failures").run()
    assert "Something changed (changed: conversion chains)" in _text(at)
    assert not at.button(key="fail_retry").disabled
    at.button(key="fail_retry").click().run()
    run_id = at.session_state["last_run"]
    assert f"Retry started: run {run_id}" in _text(at)
    _wait_for_run(out, run_id)
    recs = [json.loads(x) for x in (out / "manifest.jsonl").read_text().splitlines()]
    mine = [r for r in recs if r["run_id"] == run_id]
    assert [(r["source_name"], r["status"]) for r in mine] == [("Demo_Orders_Report_20260116.xlsx", "published")]
    cache_data.clear()
    at = page("Failures").run()
    assert "Nothing needs attention." in _text(at)


def test_layouts_and_edl_page(env):
    at = page("Layouts_and_EDL").run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "demo_client_1" in text and "demo_client_2" in text
    frames = _frames(at)
    lay = frames[0].to_dict("records")[0]
    assert (lay["Layout"], lay["Version"], lay["Status"], lay["EDL"]) == (
        "demo_orders_report", 1, "awaiting approval", "demo_orders v1")
    cols = next(df for df in frames if "conversion" in df.columns)
    assert dict(zip(cols["column"], cols["conversion"]))["CUSTOMER_ID"] == "chain customer_id_std"
    edl = next(df for df in frames if "Rounding" in df.columns)
    assert dict(zip(edl["Column"], edl["Rounding"]))["AMOUNT"] == "half_up"
