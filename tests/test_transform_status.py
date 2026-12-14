"""
Use case 5, Phase B: input sources, ready files, live run status (transform.db), _ready.json hand-off.
Synthetic only: the demo (demo/make_demo.py) generated into a temporary folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from src.batch.discover import ConfigError
from src.batch.ready import file_states
from src.batch.runner import RunConfig, RunLocked, run
from src.batch.sources import collect, load_input_config
from src.batch.status_db import STAGES, latest_run, open_readonly, run_files
from src.converter.spec import load_all

pytestmark = pytest.mark.synthetic
ROOT = Path(__file__).resolve().parent.parent


def _make_demo(base: Path, *args: str) -> Path:
    script = base / "demo" / "make_demo.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text((ROOT / "demo" / "make_demo.py").read_text(encoding="utf-8"), encoding="utf-8")
    argv = sys.argv
    try:
        sys.argv = [str(script), *args]
        runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = argv
    return base / "demo"


@pytest.fixture()
def demo(tmp_path):
    return _make_demo(tmp_path)


def _inputs(demo: Path):
    return load_input_config(demo / "config" / "clients.yaml", demo.parent)


def _specs(demo: Path) -> dict:
    return {s.name: s for s in load_all(demo / "config" / "specs", tolerate_edl_mismatch=True)}


def _approve_in_place(demo: Path, edl_version: int = 1) -> None:
    """Edit the two lines as `cli approve` would (synthetic demo in tmp only)."""
    for p in (demo / "config" / "specs").glob("*.yaml"):
        t = re.sub(r"(?m)^status: \w+", "status: approved", p.read_text(encoding="utf-8"), count=1)
        t = re.sub(r"(?m)^approval: \{.*\}$", "approval: {approved_by: Test Approver, approved_on: '2026-12-10', "
                   f"edl_version: {edl_version}}}", t, count=1)
        p.write_text(t, encoding="utf-8")


def _cfg(demo: Path, out: Path, run_id: str, **kw) -> RunConfig:
    inp = _inputs(demo)
    return RunConfig(root=inp.landing_root, out_root=out, specs_dir=demo / "config" / "specs", clients=inp.entries,
                     workers=kw.pop("workers", 2), settle_seconds=0, timeout_s=120, run_id=run_id, inputs=inp, **kw)


def _states(demo: Path, out: Path, **kw) -> dict[str, tuple[str, str]]:
    st, _ = file_states(_inputs(demo), out, _specs(demo), 0, **kw)
    return {s.name: (s.state, s.why) for s in st}


# --------------------------------------------------------------------------- sources

def test_raw_folder_and_landing_raw_sources(demo):
    inp = _inputs(demo)
    assert inp.source == "landing_raw"
    land, notes = collect(inp, 0)
    assert sorted(f.rel for f in land) == ["demo-client-1/raw/Demo_Orders_Report_20260115.xlsx",
                                           "demo-client-2/raw/Demo_Order_Export_20260115.xlsx"]
    assert {f.client for f in land} == {"demo_client_1", "demo_client_2"} and notes == []
    raw, _ = collect(inp, 0, override="raw_folder")
    assert sorted(f.rel for f in raw) == ["Demo Client 1/Demo_Orders_Report_20260115.xlsx",
                                          "Demo Client 2/Demo_Order_Export_20260115.xlsx"]
    assert {f.sha256 for f in raw} == {f.sha256 for f in land}          # same workbooks, two sources


def test_landing_raw_never_reads_ingestion_failed_or_processed(demo):
    inp = _inputs(demo)
    junk = demo / "landing" / "demo-client-1"
    (junk / "failed" / "bad.xlsx").write_bytes(b"not a workbook")
    shutil.copy2(next((junk / "raw").glob("*.xlsx")), junk / "processed" / "copy.xlsx")
    found, _ = collect(inp, 0)
    assert all("/raw/" in f.rel for f in found) and len(found) == 2


def test_per_client_override_and_missing_landing_folder(demo):
    p = demo / "config" / "clients.yaml"
    doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    doc["clients"][1]["source"] = "raw_folder"
    doc["clients"][0]["landing_folder"] = "not_onboarded"
    p.write_text(yaml.safe_dump(doc), encoding="utf-8")
    found, notes = collect(_inputs(demo), 0)
    assert [f.rel for f in found] == ["Demo Client 2/Demo_Order_Export_20260115.xlsx"]
    assert len(notes) == 1 and "demo_client_1" in notes[0] and "does not exist" in notes[0]


def test_ingestion_processed_is_a_placeholder_until_enabled(demo):
    inp = _inputs(demo)
    with pytest.raises(ConfigError, match="placeholder"):
        collect(inp, 0, override="ingestion_processed")


def test_ingestion_processed_with_a_fake_folder_marker(demo):
    inp = _inputs(demo)
    inp.processed["enabled"] = True
    src = demo / "landing" / "demo-client-2" / "raw" / "Demo_Order_Export_20260115.xlsx"
    shutil.copy2(src, demo / "landing" / "demo-client-2" / "processed" / src.name)   # what ingestion might do
    found, notes = collect(inp, 0, override="ingestion_processed")
    assert [f.rel for f in found] == ["demo-client-2/processed/Demo_Order_Export_20260115.xlsx"]
    assert [f.client for f in found] == ["demo_client_2"] and notes == []      # client 1: empty processed/


def test_ingestion_processed_with_a_fake_sqlite_marker(demo, tmp_path):
    inp = _inputs(demo)
    db = tmp_path / "ingestion.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE acquired (client TEXT, path TEXT, state TEXT)")
    con.executemany("INSERT INTO acquired VALUES (?, ?, ?)", [
        ("demo-client-1", "demo-client-1/raw/Demo_Orders_Report_20260115.xlsx", "processed"),
        ("demo-client-2", "demo-client-2/raw/Demo_Order_Export_20260115.xlsx", "copying")])
    con.commit()
    con.close()
    inp.processed.update(enabled=True, marker="sqlite", db=str(db), table="acquired", path_column="path",
                         status_column="state", client_column="client", processed_value="processed")
    found, _ = collect(inp, 0, override="ingestion_processed")
    assert [(f.client, f.path.name) for f in found] == [("demo_client_1", "Demo_Orders_Report_20260115.xlsx")]
    inp.processed["table"] = "acquired; DROP TABLE acquired"
    with pytest.raises(ConfigError, match="plain identifiers"):
        collect(inp, 0, override="ingestion_processed")


def test_unknown_source_is_refused(demo):
    with pytest.raises(ConfigError, match="unknown input source"):
        collect(_inputs(demo), 0, override="sharepoint")


# --------------------------------------------------------------------------- ready / done / failed / held

def test_ready_transitions(demo, tmp_path):
    out = tmp_path / "out"
    assert {s for s, _ in _states(demo, out).values()} == {"ready"}
    # draft layouts: dry run PASSED, awaiting approval -> held
    summary, code = run(_cfg(demo, out, "r1"))
    assert summary["totals"] == {"awaiting_approval": 2} and code == 3
    assert {v for v in _states(demo, out).values()} == {("held", "awaiting_approval (demo_orders_report v1)"),
                                                        ("held", "awaiting_approval (demo_order_export v1)")}
    # approved -> ready again (status changed), then published -> done
    _approve_in_place(demo)
    assert {v[1] for v in _states(demo, out).values()} == {"changed: layout status draft→approved"}
    run(_cfg(demo, out, "r2"))
    assert {v[0] for v in _states(demo, out).values()} == {"done"}
    # a new file that fails (unmapped customer code) -> failed, and stays failed (not ready) when nothing changed
    _make_demo(demo.parent, "--unmapped")
    _approve_in_place(demo)
    st = _states(demo, out)
    assert st["Demo_Orders_Report_20260116.xlsx"] == ("ready", "new")
    summary, code = run(_cfg(demo, out, "r3"))
    assert code == 1
    assert _states(demo, out)["Demo_Orders_Report_20260116.xlsx"][0] == "failed"
    # the mapping table changes -> the conversion chains changed -> every file of that chain is ready again
    _make_demo(demo.parent, "--add-mapping")
    st = _states(demo, out)
    assert {v for v in st.values()} == {("ready", "changed: conversion chains")}
    run(_cfg(demo, out, "r4"))
    assert {v[0] for v in _states(demo, out).values()} == {"done"}


def test_changed_edl_version_makes_a_done_file_ready_again(demo, tmp_path):
    out = tmp_path / "out"
    _approve_in_place(demo)
    run(_cfg(demo, out, "r1"))
    assert {v[0] for v in _states(demo, out).values()} == {"done"}
    p = demo / "config" / "edl" / "demo_orders.yaml"
    p.write_text(p.read_text(encoding="utf-8").replace("  version: 1", "  version: 2", 1), encoding="utf-8")
    st = _states(demo, out)
    assert {v[0] for v in st.values()} == {"ready"}
    assert all("EDL version 1→2" in why for _, why in st.values())
    # the approval was for EDL v1: the layouts need re-approval (held), they are not published blindly
    summary, _ = run(_cfg(demo, out, "r2"))
    assert summary["totals"] == {"awaiting_approval": 2}
    assert {v[0] for v in _states(demo, out).values()} == {"held"}


def test_still_copying_is_not_ready(demo, tmp_path):
    f = next((demo / "landing" / "demo-client-1" / "raw").glob("*.xlsx"))
    os.utime(f, None)                                                     # modified just now
    st, _ = file_states(_inputs(demo), tmp_path / "out", _specs(demo), 30)
    assert {(s.name, s.state) for s in st} >= {(f.name, "copying")}


def test_ready_falls_back_to_the_manifest_when_transform_db_is_deleted(demo, tmp_path):
    out = tmp_path / "out"
    _approve_in_place(demo)
    run(_cfg(demo, out, "r1"))
    (out / "transform.db").unlink()
    for extra in ("transform.db-wal", "transform.db-shm"):
        (out / extra).unlink(missing_ok=True)
    assert {v[0] for v in _states(demo, out).values()} == {"done"}


def test_status_filter_by_client(demo, tmp_path):
    assert set(_states(demo, tmp_path / "out", client="demo_client_2")) == {"Demo_Order_Export_20260115.xlsx"}


# --------------------------------------------------------------------------- transform.db during a run

def _cli_clients(demo: Path) -> Path:
    """clients.yaml with absolute roots (the CLI resolves relative ones against the project root)."""
    doc = yaml.safe_load((demo / "config" / "clients.yaml").read_text(encoding="utf-8"))
    for k in ("raw_folder", "landing_raw", "ingestion_processed"):
        doc["input"][k]["root"] = str(demo.parent / doc["input"][k]["root"])
    p = demo / "config" / "clients_abs.yaml"
    p.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return p


def _start_cli_run(demo: Path, out: Path, run_id: str, delay: float) -> subprocess.Popen:
    env = {**os.environ, "ALORICA_STAGE_DELAY_S": str(delay), "PYTHONPATH": str(ROOT)}
    return subprocess.Popen([sys.executable, "-m", "src.cli", "run", "--clients", str(_cli_clients(demo)),
                             "--specs", str(demo / "config" / "specs"), "--out", str(out), "--settle", "0",
                             "--no-prompt", "--workers", "2", "--run-id", run_id],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_live_stages_during_a_parallel_run(demo, tmp_path):
    out = tmp_path / "out"
    _approve_in_place(demo)
    proc = _start_cli_run(demo, out, "live1", delay=0.6)
    seen: dict[str, list[str]] = {}
    pids: set[int] = set()
    concurrent = False
    last = False
    while not last:
        last = proc.poll() is not None                 # one more read after the run ended
        con = open_readonly(out)
        if con is not None:
            try:
                files = run_files(con, "live1")
                run_row = latest_run(con)
            except sqlite3.Error:
                files, run_row = [], None
            finally:
                con.close()
            busy = [f for f in files if f["stage"] in ("recognising", "converting", "validating")]
            concurrent = concurrent or len(busy) == 2
            for f in files:
                if not seen.get(f["file_name"]) or seen[f["file_name"]][-1] != f["stage"]:
                    seen.setdefault(f["file_name"], []).append(f["stage"])
                if f["worker_pid"]:
                    pids.add(f["worker_pid"])
            if run_row:
                assert run_row["run_id"] == "live1"
        time.sleep(0.05)
    assert proc.returncode == 0, proc.stdout.read()
    order = {s: i for i, s in enumerate(STAGES)}
    for name, stages in seen.items():
        assert stages == sorted(stages, key=order.get), (name, stages)          # never goes backwards
        assert {"converting", "validating"} <= set(stages), (name, stages)      # watched live, not only the end
        assert stages[-1] == "published"
    assert len(seen) == 2 and concurrent and len(pids) == 2                     # two workers at the same time
    con = open_readonly(out)
    try:
        r = latest_run(con)
        assert r["state"] == "finished" and r["exit_code"] == 0 and json.loads(r["totals"]) == {"published": 2}
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        con.close()


def test_run_lock_still_prevents_two_runs(demo, tmp_path):
    out = tmp_path / "out"
    proc = _start_cli_run(demo, out, "first", delay=1.0)
    try:
        deadline = time.time() + 30
        while time.time() < deadline:                  # the first run holds the lock and has recorded itself
            con = open_readonly(out)
            if con is not None:
                try:
                    if latest_run(con):
                        break
                except sqlite3.Error:
                    pass
                finally:
                    con.close()
            time.sleep(0.05)
        with pytest.raises(RunLocked):
            run(_cfg(demo, out, "second"))
        con = open_readonly(out)
        try:
            assert latest_run(con)["state"] == "running"
        finally:
            con.close()
    finally:
        proc.wait(timeout=120)
    con = open_readonly(out)
    try:
        assert [r[0] for r in con.execute("SELECT run_id FROM runs")] == ["first"]
    finally:
        con.close()


# --------------------------------------------------------------------------- _ready.json

def test_ready_json_hand_off(demo, tmp_path):
    out = tmp_path / "out"
    _approve_in_place(demo)
    run(_cfg(demo, out, "r1"))
    idx = json.loads((out / "demo_client_1" / "orders" / "_ready.json").read_text(encoding="utf-8"))
    assert idx["client"] == "demo_client_1" and idx["report"] == "orders" and idx["run_id"] == "r1"
    [f] = idx["files"]
    csv = out / "demo_client_1" / "orders" / f["csv"]
    assert f["csv_sha256"] == hashlib.sha256(csv.read_bytes()).hexdigest()
    assert f["certificate"] == "PASSED" and (csv.parent / f["certificate_file"]).exists()
    assert (f["spec"], f["spec_version"], f["edl"], f["edl_version"]) == ("demo_orders_report", 1, "demo_orders", 1)
    assert f["source_file"] == "Demo_Orders_Report_20260115.xlsx" and f["rows"] == 6
    # a second file in the same report folder is added; nothing published -> index untouched
    _make_demo(demo.parent, "--unmapped")
    _make_demo(demo.parent, "--add-mapping")
    _approve_in_place(demo)
    run(_cfg(demo, out, "r2"))
    idx = json.loads((out / "demo_client_1" / "orders" / "_ready.json").read_text(encoding="utf-8"))
    assert [f["csv"] for f in idx["files"]] == ["Demo_Orders_20260115.csv", "Demo_Orders_20260116.csv"]
    assert idx["run_id"] == "r2"
    before = (out / "demo_client_1" / "orders" / "_ready.json").read_bytes()
    run(_cfg(demo, out, "r3"))                                            # everything skipped
    assert (out / "demo_client_1" / "orders" / "_ready.json").read_bytes() == before


def test_cli_status_prints_ready_files_and_the_last_run(demo, tmp_path, capsys):
    from src.cli import main
    out = tmp_path / "out"
    args = ["status", "--clients", str(_cli_clients(demo)), "--specs", str(demo / "config" / "specs"),
            "--out", str(out), "--settle", "0"]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "ready 1" in text and "RUN: none recorded yet" in text
    run(_cfg(demo, out, "r1"))
    assert main(args + ["--watch", "--count", "2", "--interval", "0.01"]) == 0
    text = capsys.readouterr().out
    assert text.count("READY FILES") == 2 and "RUN r1: FINISHED" in text and "held" in text
    assert "awaiting_approval (certificate PASSED)" in text


def test_a_dry_run_does_not_replace_the_real_outcome(demo, tmp_path):
    out = tmp_path / "out"
    _approve_in_place(demo)
    run(_cfg(demo, out, "r1"))
    summary, _ = run(_cfg(demo, out, "r2", dry_run=True, force=True))
    assert summary["totals"] == {"dry_run_passed": 2}
    assert {v[0] for v in _states(demo, out).values()} == {"done"}
    (out / "transform.db").unlink()                                   # manifest fallback: same answer
    assert {v[0] for v in _states(demo, out).values()} == {"done"}


def test_a_real_run_after_a_dry_run_still_publishes(demo, tmp_path):
    out = tmp_path / "out"
    _approve_in_place(demo)
    summary, _ = run(_cfg(demo, out, "r1", dry_run=True))
    assert summary["totals"] == {"dry_run_passed": 2}
    summary, _ = run(_cfg(demo, out, "r2"))                           # unchanged files, no --force
    assert summary["totals"] == {"published": 2}
    summary, _ = run(_cfg(demo, out, "r3", dry_run=True))             # a published file is not dry-run again
    assert summary["totals"] == {"skipped": 2}
