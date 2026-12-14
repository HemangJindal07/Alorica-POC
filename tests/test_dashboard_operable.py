"""
Dashboard operable from the UI (synthetic demo in tmp, Streamlit AppTest): workspaces, Approve, Mappings, Demo
controls, Audit. Every action goes through the CLI (or make_demo.py) as a separate process.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

from tests.test_dashboard_transform import _frames, _text, _ui_run, _wait_for_run, page
from tests.test_transform_status import _approve_in_place, _cli_clients, _make_demo

pytestmark = pytest.mark.synthetic
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src" / "dashboard"))


def _abs_references(demo: Path) -> None:
    """The validator resolves references.dir against the project root: point the tmp layouts at tmp."""
    for p in (demo / "config" / "specs").glob("*.yaml"):
        t = p.read_text(encoding="utf-8")
        p.write_text(re.sub(r"(?m)^(  dir: )demo/(.*)$", lambda m: f"{m.group(1)}{demo}/{m.group(2)}", t),
                     encoding="utf-8")


def _clear():
    from streamlit import cache_data
    cache_data.clear()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    demo = _make_demo(tmp_path)
    _abs_references(demo)
    out = tmp_path / "out"
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    _clear()
    return demo, out


@pytest.fixture()
def workspaces(tmp_path, monkeypatch):
    """Two workspaces in tmp (no TRANSFORM_CLIENTS/SPECS/OUT): 'real' and 'demo' with their own paths."""
    for k in ("TRANSFORM_CLIENTS", "TRANSFORM_SPECS", "TRANSFORM_OUT", "TRANSFORM_SETTLE", "TRANSFORM_SOURCE"):
        monkeypatch.delenv(k, raising=False)
    demo = _make_demo(tmp_path)
    ws = {"default": "real", "workspaces": {
        "real": {"label": "Real", "clients": str(_cli_clients(demo)), "specs": str(demo / "config" / "specs"),
                 "output": str(tmp_path / "real_out"), "source": "landing_raw", "settle": 0, "demo": False},
        "demo": {"label": "Demo (synthetic)", "clients": str(_cli_clients(demo)),
                 "specs": str(demo / "config" / "specs"), "output": str(tmp_path / "demo_out"),
                 "source": "landing_raw", "settle": 0, "demo": True,
                 "demo_script": str(demo / "make_demo.py")}}}
    f = tmp_path / "workspaces.yaml"
    f.write_text(yaml.safe_dump(ws), encoding="utf-8")
    monkeypatch.setenv("TRANSFORM_WORKSPACES", str(f))
    _clear()
    return demo, tmp_path


def _audit(out: Path) -> list[dict]:
    con = sqlite3.connect(f"file:{out / 'transform.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM audit ORDER BY id")]
    finally:
        con.close()


# --------------------------------------------------------------------------- Approve

def test_approve_disabled_until_passed_name_and_tick(env):
    demo, out = env
    at = page("Approve").run()
    assert not at.exception, at.exception
    at.selectbox(key="appr_pick").select("demo_orders_report").run()
    assert "no dry run yet" in _text(at) and at.button(key="appr_go").disabled
    _ui_run(env, who="Ana Analyst")                     # draft layouts: dry run, PASSED, held
    _clear()
    at = page("Approve").run()
    at.selectbox(key="appr_pick").select("demo_orders_report").run()
    text = _text(at)
    assert "PASSED and reference comparison IDENTICAL" in text and "Reference comparison with" in text
    assert "report_context" in str([df.to_dict("records") for df in _frames(at)])        # dropped, with reason
    assert at.button(key="appr_go").disabled                                         # no name, no tick
    at.text_input(key="appr_name_demo_orders_report").input("Ana Analyst").run()
    assert at.button(key="appr_go").disabled                                         # no tick
    at.checkbox(key="appr_tick_demo_orders_report_r1").check().run()
    assert not at.button(key="appr_go").disabled
    at.button(key="appr_go").click().run()
    assert not at.exception, at.exception
    assert "demo_orders_report approved by Ana Analyst (via dashboard)" in _text(at)
    spec = (demo / "config" / "specs" / "demo_orders_report.yaml").read_text(encoding="utf-8")
    assert re.search(r'(?m)^approval: \{approved_by: "Ana Analyst", .*via: "dashboard"\}$', spec)
    assert "status: approved" in spec
    info = json.loads(next((out / "golden" / "demo_orders_report").glob("*/approval.json")).read_text())
    assert info["via"] == "dashboard"
    acts = [(a["who"], a["action"], a["target"], a["result"]) for a in _audit(out)]
    assert ("Ana Analyst", "approve", "demo_orders_report", "approved") in acts
    assert ("Ana Analyst", "run", "all clients", "started") in acts
    # the approved layout is no longer offered; the other one still is
    at = page("Approve").run()
    assert [o for o in at.selectbox(key="appr_pick").options] == ["demo_order_export v1 · demo_client_2 · draft"]


def test_approve_disabled_when_reference_differs(env):
    demo, out = env
    ref = next((demo / "reference" / "Demo Client 1").glob("*.csv"))
    ref.write_bytes(ref.read_bytes().replace(b"ALICE", b"ALICX"))      # synthetic reference no longer matches
    _ui_run(env)
    _clear()
    at = page("Approve").run()
    at.selectbox(key="appr_pick").select("demo_orders_report").run()
    at.text_input(key="appr_name_demo_orders_report").input("Ana Analyst").run()
    at.checkbox(key="appr_tick_demo_orders_report_r1").check().run()
    assert "Approval is not possible yet" in _text(at) and at.button(key="appr_go").disabled


def test_blocked_layout_cannot_be_approved(env):
    demo, out = env
    p = demo / "config" / "specs" / "demo_order_export.yaml"
    t = p.read_text(encoding="utf-8").replace("status: draft", "status: blocked\nblocked_by:\n"
                                              "  - {question: Q1, item: synthetic open question}", 1)
    p.write_text(t, encoding="utf-8")
    _ui_run(env)
    _clear()
    at = page("Approve").run()
    assert not at.exception, at.exception
    opts = at.selectbox(key="appr_pick").options
    assert opts and not any("demo_order_export" in o for o in opts)
    import transform_data as td
    pack = td.review_pack("demo_order_export")
    assert not pack["approvable"] and any("blocked" in x for x in pack["problems"])
    # the CLI refuses as well (the UI is not the only gate)
    res = td.approve("demo_order_export", "Ana Analyst")
    assert not res["approved"] and "blocked" in res["out"]
    assert "status: blocked" in p.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- Mappings

def test_mapping_version_created_and_files_ready(env):
    demo, out = env
    _approve_in_place(demo)
    _ui_run(env)
    _make_demo(demo.parent, "--unmapped")               # an existing demo keeps its approvals
    assert "status: approved" in (demo / "config" / "specs" / "demo_orders_report.yaml").read_text()
    _clear()
    _ui_run(env)
    _clear()
    at = page("Mappings").run()
    assert not at.exception, at.exception
    [df] = _frames(at)[:1]
    [row] = df.to_dict("records")
    assert (row["Table"], row["Client"], row["Value"], row["Table version"]) == \
        ("demo_customer_ids", "demo_client_1", "C-011", 1)
    assert at.button(key="map_save").disabled                          # nothing filled, no name
    at.text_input(key="map_v_0").input("CUST-0011").run()
    at.text_input(key="map_by").input("Ana Analyst").run()
    # a key that is already in the table (after trim + upper) is refused by the CLI; nothing is written
    at.text_input(key="map_xk").input(" c-001").run()
    at.text_input(key="map_xv").input("CUST-9999").run()
    at.button(key="map_save").click().run()
    assert "Refused by `cli mapping-add`" in _text(at) and "already in the table" in _text(at)
    assert not (demo / "config" / "mappings" / "history").exists()
    at.text_input(key="map_xk").input("").run()
    at.text_input(key="map_xv").input("").run()
    at.button(key="map_save").click().run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Saved demo_customer_ids v2" in text and "mappings/history/demo_customer_ids.v1.csv" in text
    hist = demo / "config" / "mappings" / "history"
    assert b"C-011" not in (hist / "demo_customer_ids.v1.csv").read_bytes()        # the old version is kept
    assert b"C-011,CUST-0011" in (demo / "config" / "mappings" / "demo_customer_ids.csv").read_bytes()
    assert "version: 2" in (demo / "config" / "conversions" / "customer_id_std.yaml").read_text()
    rows = [r for df in _frames(at) for r in df.to_dict("records") if "Why" in r]
    assert {r["File"] for r in rows} >= {"Demo_Orders_Report_20260116.xlsx"}
    assert all(r["Why"] == "changed: conversion chains" for r in rows)
    at.button(key="map_retry").click().run()
    run_id = at.session_state["last_run"]
    _wait_for_run(out, run_id)
    _clear()
    import transform_data as td
    states = {f["name"]: f["state"] for f in td.status().get("files", [])}
    assert states["Demo_Orders_Report_20260116.xlsx"] == "done", states
    acts = [(a["action"], a["result"]) for a in _audit(out)]
    assert ("mapping_add", "refused") in acts and ("mapping_add", "saved") in acts and ("retry", "started") in acts


# --------------------------------------------------------------------------- workspaces, demo controls, audit

def test_demo_controls_hidden_in_real(workspaces):
    at = page("Demo_controls").run()
    assert not at.exception, at.exception
    assert "Workspace: Real" in _text(at)
    assert "only in the Demo workspace" in _text(at) and len(at.button) == 0
    at.selectbox(key="_ws_pick").select("demo").run()
    assert "Workspace: Demo (synthetic)" in _text(at)
    assert {b.key for b in at.button} == {"demo_generate", "demo_unmapped", "demo_new_file", "demo_exceptions",
                                         "demo_formats"}


def test_demo_controls_add_file_shows_as_ready(workspaces):
    demo, tmp = workspaces
    at = page("Demo_controls")
    at.query_params["ws"] = "demo"
    at.run()
    at.text_input(key="_who").input("Dee Demo").run()
    at.button(key="demo_new_file").click().run()
    assert not at.exception, at.exception
    assert "added Demo Client 2 file" in _text(at)
    assert (demo / "landing" / "demo-client-2" / "raw" / "Demo_Order_Export_20260121.xlsx").exists()
    _clear()
    ready = page("Ready")
    ready.query_params["ws"] = "demo"
    ready.run()
    assert not ready.exception, ready.exception
    rows = [r for df in _frames(ready) for r in df.to_dict("records")]
    assert any("20260121" in str(r.values()) for r in rows)
    [a] = _audit(tmp / "demo_out")
    assert (a["who"], a["action"], a["workspace"], a["result"]) == ("Dee Demo", "demo_new_file", "demo", "done")
    audit = page("Audit")
    audit.query_params["ws"] = "demo"
    audit.run()
    [df] = _frames(audit)
    assert df.to_dict("records")[0]["Action"] == "demo_new_file"


def test_workspace_switch_changes_paths(workspaces):
    demo, tmp = workspaces
    import transform_data as td
    at = page("Ready").run()
    assert not at.exception, at.exception
    side = " ".join(str(c.value) for c in at.sidebar.caption)
    assert "real_out" in side and "demo_out" not in side and "Workspace: Real" in _text(at)
    assert at.query_params["ws"] == ["real"] or at.query_params["ws"] == "real"
    at.selectbox(key="_ws_pick").select("demo").run()
    side = " ".join(str(c.value) for c in at.sidebar.caption)
    assert "demo_out" in side and "real_out" not in side and "Workspace: Demo (synthetic)" in _text(at)
    # outside Streamlit the module follows use_workspace(); every CLI call gets the workspace's paths
    td.use_workspace("demo")
    try:
        assert td.out_root() == tmp / "demo_out" and td._common()[-2:] == ["--source", "landing_raw"]
        td.use_workspace("real")
        assert td.out_root() == tmp / "real_out" and not td.is_demo()
    finally:
        td.use_workspace(None)


# --------------------------------------------------------------------------- mapping-add (CLI module)

def test_mapping_add_refusals_and_flow_style_bump(tmp_path):
    from src.batch.mappings import MappingRefused, add_rows
    demo = _make_demo(tmp_path)
    specs = demo / "config" / "specs"
    table = demo / "config" / "mappings" / "demo_customer_ids.csv"
    before = table.read_bytes()
    for rows, msg in [([("", "X")], "source value is empty"), ([("Z-1", " ")], "mapped value is empty"),
                      ([("z-1", "A"), (" Z-1 ", "B")], "repeats another row"), ([("c-001 ", "A")], "already in")]:
        with pytest.raises(MappingRefused, match=msg):
            add_rows(specs, "demo_customer_ids", rows, "Ana")
    with pytest.raises(MappingRefused, match="not found"):
        add_rows(specs, "no_such_table", [("A", "B")], "Ana")
    with pytest.raises(MappingRefused, match="name who"):
        add_rows(specs, "demo_customer_ids", [("A", "B")], " ")
    assert table.read_bytes() == before and not (table.parent / "history").exists()
    # a layout using the table inline (flow style) is bumped too; a disagreeing version is refused
    lay = specs / "demo_order_export.yaml"
    t = lay.read_text(encoding="utf-8")
    lay.write_text(t.replace("convert: {use: customer_id_std}",
                             "convert: [{map: {table: demo_customer_ids, version: 1, key: [trim, upper], on_unmapped: fail}}]"),
                   encoding="utf-8")
    info = add_rows(specs, "demo_customer_ids", [("Z-1", "CUST-0099")], "Ana", now="2026-12-10T10:00:00")
    assert (info["from_version"], info["to_version"], sorted(info["updated"])) == \
        (1, 2, ["conversions/customer_id_std.yaml", "specs/demo_order_export.yaml"])
    assert "{table: demo_customer_ids, version: 2," in lay.read_text(encoding="utf-8")
    from src.converter.spec import load_all
    assert {s.name for s in load_all(specs, tolerate_edl_mismatch=True)} == {"demo_orders_report",
                                                                             "demo_order_export"}
    log = (table.parent / "history" / "demo_customer_ids.log.jsonl").read_text().splitlines()
    assert json.loads(log[0])["by"] == "Ana"
    lay.write_text(lay.read_text(encoding="utf-8").replace("version: 2,", "version: 1,"), encoding="utf-8")
    with pytest.raises(MappingRefused, match="disagree"):
        add_rows(specs, "demo_customer_ids", [("Z-2", "CUST-0098")], "Ana")


def test_make_demo_reset_and_new_file(tmp_path):
    demo = _make_demo(tmp_path)
    (demo / "output").mkdir()
    (demo / "output" / "x").write_text("x")
    (demo / "config" / "mappings" / "history").mkdir()
    _make_demo(tmp_path, "--new-file")
    assert (demo / "landing" / "demo-client-2" / "raw" / "Demo_Order_Export_20260121.xlsx").exists()
    assert (demo / "output" / "x").exists()                  # --new-file adds only
    _make_demo(tmp_path, "--reset")
    assert not (demo / "output").exists() and not (demo / "config" / "mappings" / "history").exists()
    assert not (demo / "landing" / "demo-client-2" / "raw" / "Demo_Order_Export_20260121.xlsx").exists()


# --------------------------------------------------------------------------- reset outputs

def test_reset_module_whole_and_per_client(tmp_path):
    from src.batch.reset import ResetRefused, reset
    from src.batch.runner import run
    from src.batch.status_db import record_audit
    from tests.test_transform_status import _cfg, _states
    demo = _make_demo(tmp_path)
    _approve_in_place(demo)
    out = tmp_path / "out"
    run(_cfg(demo, out, "r1"))
    (out / "golden" / "x").mkdir(parents=True)
    (out / "keep_me.txt").write_text("not ours")
    record_audit(out, "Ana", "run", "demo", "all clients", {}, "started")
    assert {v[0] for v in _states(demo, out).values()} == {"done"}
    names = ["demo_client_1", "demo_client_2"]
    with pytest.raises(ResetRefused, match="unknown client"):
        reset(out, names, "Ana", client="nobody")
    with pytest.raises(ResetRefused, match="input/configuration folder"):
        reset(Path(__file__).resolve().parent.parent / "config", names, "Ana")
    (out / ".run.lock").write_text(json.dumps({"pid": __import__("os").getpid(), "run_id": "rX"}))
    with pytest.raises(ResetRefused, match="a run is active"):
        reset(out, names, "Ana")
    (out / ".run.lock").unlink()
    # one client: only its outputs, manifest lines and status rows go
    info = reset(out, names, "Ana", client="demo_client_1")
    assert info["paths"] == ["demo_client_1"] or "demo_client_1" in info["paths"]
    st = {k: v[0] for k, v in _states(demo, out).items()}
    assert st == {"Demo_Orders_Report_20260115.xlsx": "ready", "Demo_Order_Export_20260115.xlsx": "done"}, st
    assert (out / "demo_client_2").is_dir() and not (out / "demo_client_1").exists()
    # everything: all ready again; golden/, unknown files, inputs and the audit history are kept
    reset(out, names, "Ana")
    assert {v[0] for v in _states(demo, out).values()} == {"ready"}
    assert (out / "golden" / "x").is_dir() and (out / "keep_me.txt").exists()
    assert not (out / "manifest.jsonl").exists() and not (out / "dryrun").exists()
    assert (demo / "landing" / "demo-client-1" / "raw" / "Demo_Orders_Report_20260115.xlsx").exists()
    assert [a["action"] for a in _audit(out)] == ["run", "reset", "reset"]
    run(_cfg(demo, out, "r2"))
    assert {v[0] for v in _states(demo, out).values()} == {"done"}


def test_reset_page_needs_name_and_confirmation(env):
    demo, out = env
    _approve_in_place(demo)
    _ui_run(env)
    _clear()
    at = page("Reset").run()
    assert not at.exception, at.exception
    assert "demo_client_1" in _text(at) and "golden/" in _text(at)
    assert at.button(key="reset_go").disabled
    at.text_input(key="reset_by").input("Ana Analyst").run()
    at.text_input(key="reset_confirm_0").input("reset").run()
    assert at.button(key="reset_go").disabled                             # exact word only
    at.text_input(key="reset_confirm_0").input("RESET").run()
    at.button(key="reset_go").click().run()
    assert not at.exception, at.exception
    assert "Reset done (All clients)" in _text(at)
    assert not (out / "manifest.jsonl").exists() and not (out / "demo_client_1").exists()
    assert at.button(key="reset_go").disabled                             # new confirm box, nothing left
    import transform_data as td
    assert {f["state"] for f in td.status().get("files", [])} == {"ready"}
    assert ("Ana Analyst", "reset", "done") in [(a["who"], a["action"], a["result"]) for a in _audit(out)]
