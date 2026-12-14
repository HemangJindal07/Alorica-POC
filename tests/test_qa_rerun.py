"""
Re-run QA (use case 7, UC7-2), on the SYNTHETIC demo: the validator runs again on a processed file's existing outputs
(no conversion), writes a new certificate version and an audit row. Refused when an output is missing, the source
changed, the layout changed or a run holds the lock.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.batch.qa import record, summary
from src.batch.qa_rerun import QaRerunRefused, rerun
from src.converter.spec import load_all
from tests.test_dashboard_transform import _text, page
from tests.test_qa import EXC, FAILED, HELD, OK, _run
from tests.test_transform_status import ROOT, _approve_in_place, _cli_clients, _make_demo


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("qa_rerun")
    demo = _make_demo(base)
    _make_demo(base, "--exceptions-demo")
    _make_demo(base, "--formats-demo")
    _approve_in_place(demo)
    out = base / "out"
    assert _run(demo, out, "r1") == 3
    _make_demo(base, "--unmapped")
    assert _run(demo, out, "r2") == 1
    return base


@pytest.fixture()
def tree(built, tmp_path, monkeypatch):
    """A private copy of the built tree (each test may change it), with its own clients file."""
    base = tmp_path / "t"
    shutil.copytree(built, base)
    demo, out = base / "demo", base / "out"
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()
    return demo, out


def src_of(demo: Path, rel: str) -> Path:
    return demo / "landing" / rel


def specs(demo: Path) -> dict:
    return {s.name: s for s in load_all(demo / "config" / "specs", tolerate_edl_mismatch=True)}


def audit(out: Path) -> list[tuple]:
    con = sqlite3.connect(out / "transform.db")
    try:
        return con.execute("SELECT who, action, target, result, details FROM audit WHERE action = 'qa_rerun' "
                           "ORDER BY id").fetchall()
    finally:
        con.close()


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.mark.parametrize("rel, want", [(OK, "PASSED"), (FAILED, "FAILED"), (EXC, "PASSED"), (HELD, "PASSED")],
                         ids=["published", "failed", "exceptions", "awaiting-release"])
def test_rerun_validates_the_existing_outputs_and_writes_a_new_version(tree, rel, want):
    demo, out = tree
    assert src_of(demo, rel).is_file()
    manifest = (out / "manifest.jsonl").read_bytes()
    rec = record(out, rel)
    outputs = {p: sha(p) for p in (out / Path(rec["outputs"].get("csv") or rec["outputs"].get("failed_dir"))).parent
               .rglob("*") if p.is_file() and ".certificate" not in p.name}
    res = rerun(out, rel, "Test Analyst", src_of(demo, rel), specs(demo), workspace="demo")
    assert res["result"] == want and res["previous"] == want and res["version"] == 2
    cert = out / res["certificate"]
    v1, v2 = cert.with_name(cert.name.replace(".json", ".v1.json")), out / res["version_file"]
    assert v1.is_file() and v2.read_bytes() == cert.read_bytes()
    assert {p: sha(p) for p in outputs} == outputs                     # no output changed: nothing converted again
    assert (out / "manifest.jsonl").read_bytes() == manifest           # runs only; a QA re-run is not a run
    assert [v["version"] for v in summary(out, rec, demo / "config" / "edl")["certificate_versions"]] == [1, 2]
    (who, _, target, result, details), = audit(out)
    assert (who, target, result) == ("Test Analyst", rel, want)
    assert json.loads(details)["version"] == 2 and json.loads(details)["previous"] == want
    res = rerun(out, rel, "Test Analyst", src_of(demo, rel), specs(demo))
    assert res["version"] == 3 and len(audit(out)) == 2


def test_a_tampered_csv_fails_the_rerun(tree):
    demo, out = tree
    csv = out / record(out, OK)["outputs"]["csv"]
    csv.write_bytes(csv.read_bytes().replace(b"2026-01-15", b"2026-01-16", 1))
    res = rerun(out, OK, "Test Analyst", src_of(demo, OK), specs(demo))
    assert res["result"] == "FAILED" and res["previous"] == "PASSED"
    assert "artifacts" in res["failed_checks"] and "csv_to_excel" in res["failed_checks"]
    assert record(out, OK)["status"] == "published"                    # the outcome stays; the QA page shows FAILED
    assert summary(out, record(out, OK), demo / "config" / "edl")["result"] == "FAILED"


def _refused(demo, out, rel, match):
    before = sorted(p.name for p in out.rglob("*.certificate*.json"))
    with pytest.raises(QaRerunRefused, match=match):
        rerun(out, rel, "Test Analyst", src_of(demo, rel), specs(demo))
    assert sorted(p.name for p in out.rglob("*.certificate*.json")) == before     # nothing validated
    assert audit(out)[-1][3] == "refused" and re.search(match, json.loads(audit(out)[-1][4])["reason"])


def test_refused_when_the_source_changed(tree):
    demo, out = tree
    with open(src_of(demo, OK), "ab") as fh:
        fh.write(b"\0")
    _refused(demo, out, OK, "source file changed")


def test_refused_when_the_source_is_gone(tree):
    demo, out = tree
    src_of(demo, OK).unlink()
    _refused(demo, out, OK, "source file is no longer")


def test_refused_when_an_output_is_missing(tree):
    demo, out = tree
    (out / record(out, OK)["outputs"]["csv"]).with_suffix("").with_suffix(".sourcemap.csv").unlink()
    _refused(demo, out, OK, r"output\(s\) missing: Demo_Orders_20260115\.sourcemap\.csv")


def test_refused_when_the_layout_changed(tree):
    demo, out = tree
    p = demo / "config" / "specs" / "demo_orders_report.yaml"
    p.write_text(p.read_text(encoding="utf-8").replace("\nversion: 1", "\nversion: 2", 1), encoding="utf-8")
    _refused(demo, out, OK, "layout demo_orders_report")


def test_refused_while_a_run_holds_the_lock(tree):
    demo, out = tree
    (out / ".run.lock").write_text(json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "run_id": "busy",
                                               "started": time.time()}))
    _refused(demo, out, OK, "a run is active")


def test_cli_qa_rerun_check_and_run(tree):
    demo, out = tree
    args = [sys.executable, "-m", "src.cli", "qa-rerun", EXC, "--clients", str(_cli_clients(demo)), "--specs",
            str(demo / "config" / "specs"), "--out", str(out), "--json"]
    p = subprocess.run(args + ["--check"], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0 and json.loads(p.stdout.splitlines()[-1]) == {"ok": True, "reasons": []}
    p = subprocess.run(args + ["--by", "Cli Analyst"], cwd=ROOT, capture_output=True, text=True)
    got = json.loads(p.stdout.splitlines()[-1])
    assert p.returncode == 0 and got["ok"] and got["result"] == "PASSED" and got["version"] == 2
    assert audit(out)[-1][:4] == ("Cli Analyst", "qa_rerun", EXC, "PASSED")
    src_of(demo, EXC).write_bytes(src_of(demo, EXC).read_bytes() + b"\0")
    p = subprocess.run(args + ["--check"], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 1 and "source file changed" in json.loads(p.stdout.splitlines()[-1])["reasons"][0]


def test_qa_page_rerun_button(tree):
    demo, out = tree
    at = page("QA").run()
    at.selectbox(key="qa_pick").select(FAILED).run()
    assert not at.exception, at.exception
    assert not at.button(key="qa_rerun").disabled
    at.text_input(key="_who").input("Page Analyst").run()
    at.button(key="qa_rerun").click().run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "QA re-run by Page Analyst: FAILED (was FAILED). Certificate version v2 written" in text
    vers = next(d.value for d in at.dataframe if "Version" in d.value.columns)
    assert list(vers["Version"]) == ["v2", "v1"]
    assert audit(out)[-1][:4] == ("Page Analyst", "qa_rerun", FAILED, "FAILED")


def test_qa_page_rerun_is_disabled_with_the_reason(tree):
    demo, out = tree
    src_of(demo, OK).write_bytes(src_of(demo, OK).read_bytes() + b"\0")
    at = page("QA").run()
    at.selectbox(key="qa_pick").select(OK).run()
    assert not at.exception, at.exception
    assert at.button(key="qa_rerun").disabled
    assert "Re-run QA is not available: the source file changed" in _text(at)
