"""
Layout Builder LB-5: the background builder (synthetic, tmp folders only; nothing under config/).

- after a run with two new families, the detached builder drafts one (proposed, written as a draft) and records the
  other (no EDL) with its reason, without slowing the run (the run returns before the builder ends);
- the same samples are never built twice; a new sample file or a new EDL version builds the family again (a
  rebuild replaces the builder's own unapproved draft in place);
- one builder at a time (own lock); a builder started during a run waits for the run to end;
- a family with the same client + feed as an approved layout is drafted as a layout change (a new version);
- approved layouts and published outputs are never touched by the builder.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from src.batch.approve import approve
from src.builder import background as bg
from src.builder.write_draft import WriteRefused, replaceable
from tests.test_builder_lb3 import _book, _edl

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.synthetic


def _world(tmp: Path, feed: str = "daily") -> dict:
    cfg = tmp / "cfg"
    e = _edl(cfg)
    d = yaml.safe_load(e.read_text())
    d["identity"]["clients"] = ["acme", "carol"]
    e.write_text(yaml.safe_dump(d, sort_keys=False))
    (cfg / "specs").mkdir()
    (cfg / "clients.yaml").write_text(yaml.safe_dump({"output_root": "out", "clients": [
        {"name": "acme", "folder_regex": "Acme_Raw",
         "feeds": [{"name": feed, "file_regex": r"^Acme_Unit_\d{8}\.xlsx$", "edl": "acme_unit_daily"}]},
        {"name": "bravo", "folder_regex": "Bravo_Raw"},
        {"name": "carol", "folder_regex": "Carol_Raw",
         "feeds": [{"name": "daily", "file_regex": r"^Carol_Unit_\d{8}\.xlsx$", "edl": "acme_unit_daily"}]}]},
        sort_keys=False), encoding="utf-8")
    raw = tmp / "raw"
    (raw / "Acme_Raw").mkdir(parents=True)
    (raw / "Bravo_Raw").mkdir()
    (raw / "Carol_Raw").mkdir()
    return {"cfg": cfg, "specs": cfg / "specs", "clients": cfg / "clients.yaml", "raw": raw, "out": tmp / "out"}


def _acme(w, day: int, **kw) -> Path:
    return _book(w["raw"] / "Acme_Raw" / f"Acme_Unit_202701{day:02d}.xlsx", dt.date(2027, 1, day), **kw)


def _bravo(w, day: int) -> Path:
    return _book(w["raw"] / "Bravo_Raw" / f"Bravo_Unit_202701{day:02d}.xlsx", dt.date(2027, 1, day))


def _run(w, builder: bool, extra: tuple = ()) -> tuple[subprocess.CompletedProcess, float]:
    env = {**os.environ, "LAYOUT_BUILDER_AFTER_RUN": "1" if builder else "0"}
    t0 = time.monotonic()
    p = subprocess.run([sys.executable, "-m", "src.cli", "run", str(w["raw"]), "--clients", str(w["clients"]),
                        "--specs", str(w["specs"]), "--out", str(w["out"]), "--settle", "0", "--workers", "1",
                        "--no-prompt", *extra], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    return p, time.monotonic() - t0


def _build(w, **kw) -> dict:
    return bg.build_pending(w["out"], w["specs"], w["clients"], **kw)


def _wait_builder(out: Path, timeout: float = 240) -> None:
    end = time.monotonic() + timeout
    time.sleep(0.5)
    while time.monotonic() < end:
        s = bg.status(out)
        if not s["working"] and s["families"] and all(f["state"] not in ("queued", "building")
                                                      for f in s["families"]):
            return
        time.sleep(0.5)
    raise AssertionError(f"the builder did not finish: {bg.status(out)}; log:\n"
                         f"{(out / 'builder' / 'builder.log').read_text(errors='replace')[-3000:]}")


def _fams(out: Path) -> dict:
    return {f["client"]: f for f in bg.status(out)["families"]}


def _audit(out: Path) -> list[tuple]:
    con = sqlite3.connect(out / "transform.db")
    try:
        return [(a, t, r) for a, t, r in con.execute(
            "SELECT action, target, result FROM audit WHERE action LIKE 'layout_build%' ORDER BY id")]
    finally:
        con.close()


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tree(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): _sha(p) for p in sorted(d.rglob("*")) if p.is_file()}


# --------------------------------------------------------------------------- after a run

def test_run_with_two_new_families_builds_both_in_the_background(tmp_path):
    w = _world(tmp_path)
    _acme(w, 10), _acme(w, 12, bad_code=True), _bravo(w, 10)
    p, secs = _run(w, builder=True)
    t_end = dt.datetime.now().isoformat(timespec="seconds")
    assert p.returncode != 2, p.stdout + p.stderr
    assert "Layout Builder started in the background" in p.stdout
    _wait_builder(w["out"])
    f = _fams(w["out"])
    # family 1 (acme, EDL by feed): proposed, written as a draft, never approved
    a = f["acme"]
    assert a["state"] == "proposed", a["reasons"]
    assert (a["layout"], a["layout_version"], a["builds"]) == ("acme_daily", 1, 1)
    assert sorted(s["file"] for s in a["samples"]) == ["Acme_Unit_20270110.xlsx", "Acme_Unit_20270112.xlsx"]
    doc = yaml.safe_load((w["specs"] / "acme_daily.yaml").read_text())
    assert doc["status"] == "draft" and doc["approval"] == {"approved_by": None, "approved_on": None}
    assert doc["drafted_by"]["by"] == "layout-builder" and doc["drafted_by"]["path"] == "rules"
    assert doc["drafted_by"]["test_run"] == {"Acme_Unit_20270110.xlsx": "pass",
                                             "Acme_Unit_20270112.xlsx": "data problem"}
    assert (w["out"] / a["result"]).is_file()
    # family 2 (bravo, no feed, no EDL): no_edl with the reason, nothing written
    b = f["bravo"]
    assert b["state"] == "no_edl" and b["reasons"] and "no_edl" in b["reasons"][0], b
    assert b["layout"] is None and sorted(x.name for x in w["specs"].glob("*.yaml")) == ["acme_daily.yaml"]
    # the run did not wait: the builder finished after the run had returned
    assert a["started_at"] >= t_end[:16] and a["finished_at"] >= a["started_at"]
    acts = _audit(w["out"])
    assert ("layout_build", "acme:" + a["fingerprint"], "started") in acts
    assert ("layout_build", "acme:" + a["fingerprint"], "proposed") in acts
    assert ("layout_build_write", "acme_daily v1", "written") in acts
    assert ("layout_build", "bravo:" + b["fingerprint"], "no_edl") in acts
    # the run itself is no slower with the builder on than off (same files, fresh output)
    w2 = _world(tmp_path / "again")
    _acme(w2, 10), _acme(w2, 12, bad_code=True), _bravo(w2, 10)
    _p2, secs_off = _run(w2, builder=False)
    assert secs < secs_off + 3, (secs, secs_off)
    assert not (w2["out"] / "builder").exists()


# --------------------------------------------------------------------------- idempotency

def test_same_key_never_built_twice_new_sample_or_edl_version_rebuilds(tmp_path):
    w = _world(tmp_path)
    _acme(w, 10), _bravo(w, 10)
    _run(w, builder=False)
    s1 = _build(w)
    assert {b["family"].split(":")[0]: b["state"] for b in s1["built"]} == {"acme": "proposed", "bravo": "no_edl"}
    draft_v1 = (w["specs"] / "acme_daily.yaml").read_bytes()
    # second run (nothing new) -> no rebuild
    _run(w, builder=False, extra=("--force",))
    s2 = _build(w)
    assert s2["built"] == [] and all("already built" in k["why"] for k in s2["skipped"]), s2
    assert (w["specs"] / "acme_daily.yaml").read_bytes() == draft_v1
    # a new sample file of the bravo family -> that family is built again (the other one is not)
    _bravo(w, 11)
    _run(w, builder=False)
    s3 = _build(w)
    assert [b["family"].split(":")[0] for b in s3["built"]] == ["bravo"]
    assert _fams(w["out"])["bravo"]["builds"] == 2 and len(_fams(w["out"])["bravo"]["samples"]) == 2
    # a new EDL version -> the acme family is built again; its unapproved draft is replaced in place
    e = w["cfg"] / "edl" / "acme_unit_daily.yaml"
    d = yaml.safe_load(e.read_text())
    d["identity"]["version"] = 2
    e.write_text(yaml.safe_dump(d, sort_keys=False))
    s4 = _build(w)
    assert [(b["family"].split(":")[0], b["state"]) for b in s4["built"]] == [("acme", "proposed")], s4
    doc = yaml.safe_load((w["specs"] / "acme_daily.yaml").read_text())
    assert (doc["version"], doc["drafted_by"]["edl_version"], doc["status"]) == (1, 2, "draft")
    assert sorted(x.name for x in w["specs"].glob("*.yaml")) == ["acme_daily.yaml"]
    assert any(x.name.startswith("v1.replaced-") for x in (w["cfg"] / "builder" / "acme_daily").iterdir())
    assert ("layout_build_write", "acme_daily v1", "replaced") in _audit(w["out"])
    assert _build(w)["built"] == []                                  # and then again nothing


# --------------------------------------------------------------------------- locks

def test_builder_lock_one_at_a_time_and_runs_go_first(tmp_path):
    w = _world(tmp_path)
    _acme(w, 10)
    _run(w, builder=False)
    me = {"host": socket.gethostname(), "pid": os.getpid(), "run_id": "x", "started": time.time()}
    lock = w["out"] / bg.LOCK
    lock.write_text(json.dumps(me))                                   # a live builder (this process)
    s = _build(w)
    assert "another builder" in s["refused"] and s["built"] == []
    assert lock.exists()
    lock.write_text(json.dumps({**me, "pid": 999_999}))                # a dead builder: stale, taken over
    run_lock = w["out"] / ".run.lock"
    run_lock.write_text(json.dumps(me))                               # ... but a run is active: wait for it
    s = _build(w)
    assert "a run is active" in s["deferred"] and s["built"] == []
    run_lock.unlink()
    s = _build(w)
    assert [b["state"] for b in s["built"]] == ["proposed"]
    assert not lock.exists()                                          # released
    # the builder never takes the run lock: a run starts while the builder holds its own lock
    lock.write_text(json.dumps(me))
    _acme(w, 11)
    p, _ = _run(w, builder=False)
    assert p.returncode != 2 and "REFUSED" not in p.stdout, p.stdout
    lock.unlink()


def test_only_the_builders_own_draft_is_replaced(tmp_path):
    w = _world(tmp_path)
    _acme(w, 10)
    _run(w, builder=False)
    _build(w)
    sp = w["specs"] / "acme_daily.yaml"
    fp = yaml.safe_load(sp.read_text())["fingerprint"]
    assert replaceable(sp, fp)["name"] == "acme_daily"
    with pytest.raises(WriteRefused, match="another family"):
        replaceable(sp, {**fp, "title": "other"})
    d = yaml.safe_load(sp.read_text())
    d["drafted_by"] = {"path": "ai", "model": "m"}
    other = tmp_path / "x.yaml"
    other.write_text(yaml.safe_dump(d))
    with pytest.raises(WriteRefused, match="not drafted by the Layout Builder"):
        replaceable(other, fp)
    d["status"], d["approval"] = "approved", {"approved_by": "A", "approved_on": "2027-01-01"}
    other.write_text(yaml.safe_dump(d))
    with pytest.raises(WriteRefused, match="drafts only"):
        replaceable(other, fp)


# --------------------------------------------------------------------------- layout change, approved untouched

def test_layout_change_is_a_new_version_and_approved_outputs_are_unchanged(tmp_path):
    w = _world(tmp_path)
    _acme(w, 10)
    _run(w, builder=False)
    _build(w)
    approve("acme_daily", by="Ana Approver", specs_dir=w["specs"], out_root=w["out"], reviewed=True)
    v1 = w["specs"] / "acme_daily.yaml"
    assert yaml.safe_load(v1.read_text())["status"] == "approved"
    # the next pass marks the family approved and never builds it again
    _build(w)
    assert _fams(w["out"])["acme"]["state"] == "approved"
    # publish a file with the approved layout
    _acme(w, 11)
    p, _ = _run(w, builder=False)
    published = w["out"] / "acme"
    assert published.is_dir(), p.stdout
    before = {"v1": _sha(v1), "published": _tree(published), "golden": _tree(w["out"] / "golden")}
    # a new family of the same client + feed (an added column): drafted as v2 of the same layout
    _acme(w, 13, extra_col=True)
    _run(w, builder=False)
    s = _build(w)
    built = [b for b in s["built"] if b["state"] == "proposed"]
    assert len(built) == 1 and built[0]["layout_change"] == "layout change vs acme_daily v1", s
    v2 = w["specs"] / "acme_daily.v2.yaml"
    d2 = yaml.safe_load(v2.read_text())
    assert (d2["name"], d2["version"], d2["status"]) == ("acme_daily", 2, "draft")
    assert d2["drafted_by"]["layout_change"] == "layout change vs acme_daily v1"
    # approved layout, published outputs and golden references unchanged
    after = {"v1": _sha(v1), "published": _tree(published), "golden": _tree(w["out"] / "golden")}
    assert after == before
    fams = [f for f in bg.status(w["out"])["families"] if f["client"] == "acme"]
    assert sorted(f["state"] for f in fams) == ["approved", "proposed"]


def test_cli_layout_build_status_and_manual_start(tmp_path):
    w = _world(tmp_path)
    _bravo(w, 10)
    _run(w, builder=False)
    p = subprocess.run([sys.executable, "-m", "src.cli", "layout-build", "--pending", "--out", str(w["out"]),
                        "--specs", str(w["specs"]), "--clients", str(w["clients"])], cwd=ROOT, capture_output=True,
                       text=True, timeout=300)
    assert p.returncode == 0 and "no_edl" in p.stdout, p.stdout + p.stderr
    p = subprocess.run([sys.executable, "-m", "src.cli", "layout-build", "--status", "--out", str(w["out"])],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert json.loads(p.stdout)["counts"] == {"no_edl": 1}


def test_ai_repair_hook_is_a_placeholder():
    assert bg.ai_repair_hook(bg.Family("c:x", "c", {"id": "x"}, ""), {"unresolved": [{"what": "column"}]}) is None


def test_ready_page_shows_the_builder_status_line_and_starts_it(tmp_path, monkeypatch):
    from streamlit import cache_data

    from tests.test_dashboard_transform import _text, page
    sys.path.insert(0, str(ROOT / "src" / "dashboard"))
    w = _world(tmp_path)
    _acme(w, 10), _bravo(w, 10)
    _run(w, builder=False)
    for k, v in {"TRANSFORM_CLIENTS": w["clients"], "TRANSFORM_SPECS": w["specs"], "TRANSFORM_OUT": w["out"],
                 "TRANSFORM_SETTLE": "0"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    cache_data.clear()
    at = page("Ready").run()
    assert not at.exception, at.exception
    assert "Layout Builder: idle · no report family needs a layout" in _text(at)
    at.button(key="builder_start").click().run()                    # starts it detached, as after a run
    assert not at.exception, at.exception
    assert "Layout Builder started" in _text(at)
    _wait_builder(w["out"])
    cache_data.clear()
    at = page("Ready").run()
    t = _text(at)
    assert "Layout Builder: idle · 1 proposed (see Approve), 1 no EDL · last build" in t, t
    assert "Report families the builder could not draft (1)" in [e.label for e in at.expander]
    assert "bravo" in t and "no_edl_for_feed" in t
    assert ("layout_build_start", "all families", "started") in [
        (a, tg, r) for a, tg, r in sqlite3.connect(w["out"] / "transform.db").execute(
            "SELECT action, target, result FROM audit")]
