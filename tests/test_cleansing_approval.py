"""
Per-file cleansing approval (UC6-4) and the audit-name rule, on the SYNTHETIC demo with Demo Client 4.

Demo Client 4's EDL wants whole amounts and MM/DD/YYYY dates and asks for per-file cleansing approval; the other
demo clients keep 2 decimals and YYYY-MM-DD (the format follows each client's EDL). A run holds Client 4's file in
awaiting_cleansing/; `cli approve-cleansing` (or the Cleansing page) publishes exactly the held outputs.
Every action carries a name; the default is the OS user name.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from src.batch.cleansing import CleansingRefused, approve_cleansing, held
from src.batch.status_db import os_user
from src.converter.spec import load_all
from tests.test_dashboard_transform import _text, _wait_for_run, page
from tests.test_transform_status import ROOT, _approve_in_place, _cli_clients, _make_demo

X4 = "Demo_Order_Export_20261125.xlsx"
REL4 = f"demo-client-4/raw/{X4}"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])     # AppTest leaves __main__ changed
    demo = _make_demo(tmp_path)
    _make_demo(tmp_path, "--formats-demo")                     # Demo Client 4: own formats, per-file approval
    _approve_in_place(demo)
    out = tmp_path / "out"
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()
    return demo, out


def cli(demo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "src.cli", *args], cwd=ROOT, capture_output=True, text=True)


def run(demo: Path, out: Path, run_id: str, *extra: str) -> int:
    return cli(demo, "run", "--clients", str(_cli_clients(demo)), "--specs", str(demo / "config" / "specs"),
               "--out", str(out), "--settle", "0", "--no-prompt", "--run-id", run_id, *extra).returncode


def records(out: Path) -> list[dict]:
    return [json.loads(x) for x in (out / "manifest.jsonl").read_text().splitlines()]


def audit(out: Path) -> list[tuple]:
    con = sqlite3.connect(out / "transform.db")
    try:
        return con.execute("SELECT who, action, target, result FROM audit ORDER BY id").fetchall()
    finally:
        con.close()


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def specs(demo: Path) -> dict:
    return {s.name: s for s in load_all(demo / "config" / "specs", tolerate_edl_mismatch=True)}


def test_per_file_holds_then_approval_publishes_exactly_the_held_outputs(env):
    demo, out = env
    assert run(demo, out, "r1") == 3                          # attention: a file waits for cleansing approval
    rec = next(r for r in records(out) if r["client"] == "demo_client_4")
    assert rec["status"] == "awaiting_cleansing_approval" and "Cleansing page" in rec["reason"]
    hdir = out / rec["outputs"]["held_dir"]
    assert hdir == out / "awaiting_cleansing/demo_client_4/orders/Demo_Order_Export_20261125"
    assert {p.name for p in hdir.iterdir()} >= {"Demo_Orders_20261125.csv", "Demo_Orders_20261125.scan.json",
                                                 "Demo_Orders_20261125.certificate.json"}
    assert not (out / "demo_client_4").exists()               # nothing published before the approval
    assert rec["outputs"]["scan"].startswith("awaiting_cleansing/") and rec["scan"]["by_status"]["fixed"] > 0
    summary = json.loads((out / "runs/r1/summary.json").read_text())
    assert summary["awaiting_cleansing_approval"] == [REL4]
    assert [h["source_rel"] for h in held(out)] == [REL4]
    held_sha = sha(hdir / "Demo_Orders_20261125.csv")
    assert run(demo, out, "r2") == 3                          # unchanged and still waiting: skipped, not published
    assert not (out / "demo_client_4").exists()

    new = approve_cleansing(out, REL4, "Test Analyst", specs(demo), workspace="demo", run_id="a1")
    csv = out / "demo_client_4/orders/Demo_Orders_20261125.csv"
    assert new["status"] == "published" and new["outputs"]["csv"] == "demo_client_4/orders/Demo_Orders_20261125.csv"
    assert sha(csv) == held_sha == new["outputs"]["csv_sha256"]                 # the held bytes, not a new run
    assert csv.read_bytes() == (demo / "reference/Demo Client 4/Demo_Orders_20261125.csv").read_bytes()
    assert new["cleansing_approval"]["by"] == "Test Analyst" and new["cleansing_approval"]["held_run"] == "r1"
    assert not hdir.exists() and held(out) == []
    assert (out / "demo_client_4/orders/Demo_Orders_20261125.scan.json").exists()
    ready = json.loads((out / "demo_client_4/orders/_ready.json").read_text())
    assert [f["csv"] for f in ready["files"]] == ["Demo_Orders_20261125.csv"]
    assert ("Test Analyst", "approve_cleansing", REL4, "approved") in audit(out)
    assert run(demo, out, "r3") == 0                          # published now: every file skipped
    assert {r["status"] for r in records(out) if r["run_id"] == "r3"} <= {"skipped"}


def test_the_format_follows_each_clients_edl(env):
    """Client 4: $1,250.00 -> 1250 and 11/25/2026 stays 11/25/2026; Client 2 keeps 2 decimals and YYYY-MM-DD."""
    demo, out = env
    run(demo, out, "r1")
    approve_cleansing(out, REL4, "Test Analyst", specs(demo))
    c4 = (out / "demo_client_4/orders/Demo_Orders_20261125.csv").read_bytes().decode("utf-8-sig").splitlines()
    assert c4[1] == "MIRA VELBROOK,11/25/2026,1250,CUST-0001"        # source: $1,250.00 and text 11/25/2026
    assert c4[2] == "OTTO QUARNLEY,11/25/2026,980,CUST-0002"         # 980.40 and 25-Nov-2026
    assert c4[3] == "LENA OSTRANE,11/25/2026,-301,CUST-0003"         # (300.50), half up (away from zero)
    c2 = (out / "demo_client_2/orders/Demo_Orders_20260115.csv").read_bytes().decode("utf-8-sig").splitlines()
    assert c2[1] == "FRANK LIU,2026-01-15,-45.10,CUST-0006" and c2[2] == "GRACE HOPPER,2026-01-16,1234.50,CUST-0007"
    edl4 = (demo / "config/edl/demo_orders_f.yaml").read_text()
    assert "approval: per_file" in edl4 and "decimals: 0" in edl4 and "%m/%d/%Y" in edl4


def test_approval_is_refused_unless_it_covers_what_would_be_published(env):
    demo, out = env
    run(demo, out, "r1")
    with pytest.raises(CleansingRefused, match="does not wait"):
        approve_cleansing(out, "demo-client-2/raw/Demo_Order_Export_20260115.xlsx", "Test Analyst", specs(demo))
    with pytest.raises(CleansingRefused, match="name is required"):
        approve_cleansing(out, REL4, "  ", specs(demo))
    (out / ".run.lock").write_text(json.dumps({"host": __import__("socket").gethostname(),
                                               "pid": __import__("os").getpid(), "run_id": "busy", "started": 0}))
    with pytest.raises(CleansingRefused, match="a run is active"):
        approve_cleansing(out, REL4, "Test Analyst", specs(demo))
    (out / ".run.lock").unlink()
    p = demo / "config/specs/demo_order_export_f.yaml"            # the layout changed since the file was held
    t = p.read_text()
    p.write_text(__import__("re").sub(r"(?m)^version: 1$", "version: 2", t, count=1))
    with pytest.raises(CleansingRefused, match="changed since the file was held"):
        approve_cleansing(out, REL4, "Test Analyst", specs(demo))
    p.write_text(t)
    csv = out / next(h for h in held(out))["outputs"]["csv"]
    csv.write_bytes(csv.read_bytes() + b"X,01/01/2026,1,CUST-0001\r\n")   # edited while waiting
    with pytest.raises(CleansingRefused, match="changed since it was held"):
        approve_cleansing(out, REL4, "Test Analyst", specs(demo))
    assert not (out / "demo_client_4").exists() and len(held(out)) == 1


def test_every_action_has_a_name_default_the_os_user(env):
    demo, out = env
    assert run(demo, out, "r1") == 3                                  # no --by
    p = cli(demo, "approve-cleansing", REL4, "--out", str(out), "--specs", str(demo / "config" / "specs"))
    assert p.returncode == 0 and f"by {os_user()}" in p.stdout     # no --by
    acts = audit(out)
    assert (os_user(), "run", "all clients", "started") in acts
    assert (os_user(), "approve_cleansing", REL4, "approved") in acts
    assert all(who.strip() for who, *_ in acts)
    p = cli(demo, "audit-record", "--out", str(out), "--who", "", "--action", "note")
    assert p.returncode == 0 and audit(out)[-1][:2] == (os_user(), "note")


def test_cleansing_page_approve_cleansing(env):
    demo, out = env
    at = page("Cleansing").run()
    assert at.session_state["who"] == os_user()                       # the sidebar name defaults to the OS user
    at.selectbox(key="cl_client").select("demo_client_4").run()
    assert "Per-file cleansing approval is configured" in _text(at)
    at.button(key="cl_apply").click().run()
    assert not at.exception, at.exception
    _wait_for_run(out, at.session_state["last_run"])
    at.run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "awaiting cleansing approval" in text and "Approve the cleansing first (step 4)" in text
    tabs = [d.value for d in at.dataframe if "In the CSV" in d.value.columns]     # the held CSV, for review
    assert len(tabs) == 4 and all((d["After"] == d["In the CSV"]).all() for d in tabs)
    amount = next(d for d in tabs if "1250" in set(d["In the CSV"]))
    assert "$1,250.00" in set(amount["Before"])
    assert at.button(key="cl_approve").disabled
    at.text_input(key="cl_approve_name").input("Page Analyst").run()
    at.checkbox(key="cl_approve_tick").check().run()
    at.button(key="cl_approve").click().run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Cleansing approved by Page Analyst" in text and "published" in text
    assert (out / "demo_client_4/orders/Demo_Orders_20261125.csv").exists()
    acts = audit(out)
    assert ("Page Analyst", "approve_cleansing", REL4, "approved") in acts
    assert (os_user(), "cleansing_apply", "demo_client_4", "started") in acts       # Apply: the sidebar default


def test_reset_of_a_client_removes_its_held_outputs(env):
    demo, out = env
    run(demo, out, "r1")
    assert (out / "awaiting_cleansing/demo_client_4").is_dir()
    p = cli(demo, "reset", "--clients", str(_cli_clients(demo)), "--out", str(out), "--client", "demo_client_4",
            "--yes")
    assert p.returncode == 0, p.stdout + p.stderr
    assert not (out / "awaiting_cleansing/demo_client_4").exists() and held(out) == []
    assert (out / "demo_client_2/orders/Demo_Orders_20260115.csv").exists()          # other clients untouched
    assert audit(out)[-1][:2] == (os_user(), "reset")                                 # no --by: the OS user
