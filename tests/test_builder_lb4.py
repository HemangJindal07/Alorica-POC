"""
Layout Builder LB-4 (synthetic, tmp folders only; nothing under config/):

- the fill-down rule: the block pattern -> fill_down; isolated blanks in a filled column -> missing values (record
  exceptions with quarantine, a failed file with fail_file); the engine never fills a block's missing first value
  from the block above;
- default time-order checks for every start/end column pair;
- a proposed draft is written into a specs folder as <client>_<feed>.yaml, status draft, drafted_by rules; the
  builder can never write an approved layout;
- approval by sample (no golden reference): refused without "reviewed", allowed with it, data problems listed, an
  inferred EDL warned about;
- a layout change is written as v2 of the same layout; both versions match their own files; a person retires v1.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from src.batch.approve import ApprovalRefused, RetireRefused, approve, retire
from src.builder.edl_map import time_pairs
from src.builder.testrun import attach, test_run as run_test
from src.builder.to_form import draft
from src.builder.write_draft import WriteRefused, ensure_never_approved, write_draft
from src.converter.engine import _fingerprint_matches, convert_file, match_spec
from src.converter.fingerprint import detect
from src.converter.spec import SpecIndex, load_all, load_spec
from src.converter.reader import iter_rows
from tests.test_builder_lb3 import _book, _edl, _family


def _proposed(files, out, edl, specs=None):
    r = draft(files, out, edl_path=edl, compare_with=[specs] if specs else None)
    assert r.status == "drafted", r.result.get("unresolved")
    attach(r.out, run_test(r.spec_path, files, r.out / "tr", [], r.result.get("files_left_out")))
    r.result = json.loads((r.out / "result.json").read_text())
    return r


def _fp(path: Path):
    return detect([x for _, x in zip(range(40), iter_rows(path, 0, data_only=True))])


# --------------------------------------------------------------------------- fill-down rule

@pytest.mark.synthetic
def test_block_pattern_is_fill_down_and_never_crosses_blocks(tmp_path):
    edl = _edl(tmp_path / "cfg")
    d = tmp_path / "in"
    d.mkdir()
    files = [_book(d / f"Acme_Unit_2027011{i}.xlsx", dt.date(2027, 1, 10 + i), date_first_only=True) for i in range(2)]
    r = draft(files, tmp_path / "out", edl_path=edl)
    assert r.status == "drafted", r.result.get("unresolved")
    m = {x["column"]: x for x in r.result["mapping"]}
    assert m["REPORT_DATE"]["fill_down"] == "Unit:"                      # value only on each block's first row
    # a block whose first row has no date: the engine does not take the date of the block above
    bad = _book(d / "Acme_Unit_20270115.xlsx", dt.date(2027, 1, 15), date_first_only=True, no_first_date_in_unit=1)
    res = convert_file(bad, spec=load_spec(r.spec_path), dry_run=True, out_root=tmp_path / "x", run_id="r")
    assert res.status != "ok" or not res.csv_path
    assert res.report["exceptions"]["by_kind"].get("required_empty", 0) >= 1    # quarantined, never filled


@pytest.mark.synthetic
def test_isolated_blanks_are_missing_values(tmp_path):
    files = _family(tmp_path / "in")[:2]                    # file 2: one empty Emp No (and one unknown code)
    r = draft(files, tmp_path / "out", edl_path=_edl(tmp_path / "cfg"))
    m = {x["column"]: x for x in r.result["mapping"]}
    assert m["EMPLOYEE_ID"]["fill_down"] == ""
    assert any(n.startswith("EMPLOYEE_ID") and "missing values" in n and "record exceptions" in n
               for n in r.result["mapping_notes"])
    # fail_file: the blank fails the file (a data problem), it is never filled
    d = tmp_path / "in2"
    d.mkdir()
    f2 = [_book(d / "Acme_Unit_20270110.xlsx", dt.date(2027, 1, 10)),
          _book(d / "Acme_Unit_20270111.xlsx", dt.date(2027, 1, 11), empty_id=True)]
    edl = _edl(tmp_path / "cfg2", policy="fail_file")
    r = draft(f2, tmp_path / "out2", edl_path=edl)
    assert r.status == "drafted", r.result.get("unresolved")
    assert {x["column"]: x for x in r.result["mapping"]}["EMPLOYEE_ID"]["fill_down"] == ""
    tr = run_test(r.spec_path, f2, tmp_path / "tr", [])
    e = {x["file"]: x for x in tr["files"]}["Acme_Unit_20270111.xlsx"]
    assert e["outcome"] == "data problem"
    assert e["problems"][0]["what"].startswith("required value empty")     # the file fails; never filled
    assert tr["proposed"]


# --------------------------------------------------------------------------- default time-order pairs

@pytest.mark.unit
def test_time_pairs():
    edl = {"columns": [{"name": n, "type": "time"} for n in
                       ("Schedule Start", "Schedule End", "Actual Start", "Actual End", "START_TIME", "END_TIME",
                        "Lunch Start")]}
    mp = SimpleNamespace(columns={c["name"]: SimpleNamespace(kind="span", item=c["name"]) for c in edl["columns"]})
    assert sorted(time_pairs(edl, mp)) == [("Actual Start", "Actual End"), ("START_TIME", "END_TIME"),
                                           ("Schedule Start", "Schedule End")]


# --------------------------------------------------------------------------- write, approve, change, retire

@pytest.fixture()
def written(tmp_path):
    cfg = tmp_path / "cfg"
    edl = _edl(cfg)
    (cfg / "specs").mkdir()
    files = _family(tmp_path / "in")
    r = _proposed(files, tmp_path / "scratch", edl)
    w = write_draft(r, files, specs_dir=cfg / "specs", out_root=tmp_path / "out", by="tester")
    return tmp_path, cfg, edl, files, r, w


@pytest.mark.synthetic
def test_proposed_draft_is_written_as_draft(written):
    tmp, cfg, edl, files, r, w = written
    assert w["spec"] == cfg / "specs" / "acme_main.yaml" and w["version"] == 1
    text = w["spec"].read_text()
    assert "\nstatus: draft\n" in text and "\napproval: {approved_by: null, approved_on: null}\n" in text
    doc = yaml.safe_load(text)
    db = doc["drafted_by"]
    assert db["path"] == "rules" and db["by"] == "tester" and db["edl"] == "acme_unit_daily"
    assert db["test_run"]["Acme_Unit_20270110.xlsx"] == "pass"
    assert Path(db["result"]).name == "result.json" and (w["builder_dir"] / "result.json").is_file()
    assert set(w["dry_run"]["outcomes"].values()) == {"pass", "data problem"}
    sp = load_spec(w["spec"])
    assert sp.status == "draft"
    with pytest.raises(WriteRefused):                          # the same family again: never overwritten
        write_draft(r, files, specs_dir=cfg / "specs", out_root=tmp / "out")


@pytest.mark.unit
def test_builder_can_never_write_approved():
    for doc in ({"status": "approved", "approval": {"approved_by": None, "approved_on": None}},
                {"status": "draft", "approval": {"approved_by": "x", "approved_on": None}},
                {"status": "draft", "approval": {"approved_by": None, "approved_on": "2027-01-01"}},
                {"status": "draft", "approval": {"approved_by": None, "approved_on": None, "role": "sample"}},
                {"status": "blocked", "approval": {"approved_by": None, "approved_on": None}}):
        with pytest.raises(WriteRefused):
            ensure_never_approved(doc)
    ensure_never_approved({"status": "draft", "approval": {"approved_by": None, "approved_on": None}})
    src = (Path(__file__).resolve().parents[1] / "src" / "builder" / "write_draft.py").read_text()
    assert "status=\"draft\"" in src and "\"approved\"" not in src.replace('"approved_by"', "").replace(
        '"approved_on"', "")


@pytest.mark.synthetic
def test_approval_by_sample(written):
    tmp, cfg, edl, files, r, w = written
    with pytest.raises(ApprovalRefused, match="reviewed"):
        approve("acme_main", "Ann", cfg / "specs", tmp / "out")
    info = approve("acme_main", "Ann", cfg / "specs", tmp / "out", reviewed=True, via="test")
    assert info["role"] == "sample" and info["reviewed"] is True
    assert [g["source"] for g in info["golden"]] == ["Acme_Unit_20270110.xlsx"]
    by = {x["source"]: x["outcome"] for x in info["samples"]}
    assert by == {"Acme_Unit_20270110.xlsx": "pass", "Acme_Unit_20270111.xlsx": "data problem",
                  "Acme_Unit_20270112.xlsx": "data problem", "Acme_Unit_20270113.xlsx": "data problem"}
    assert any("inferred" in x for x in info["warnings"])
    sp = load_spec(w["spec"])
    assert sp.status == "approved" and sp.raw["approval"]["role"] == "sample"
    assert (tmp / "out" / info["golden_dir"] / "approval.json").is_file()


@pytest.mark.synthetic
def test_sample_approval_needs_a_passing_file(tmp_path):
    cfg = tmp_path / "cfg"
    edl = _edl(cfg)
    (cfg / "specs").mkdir()
    fam = _family(tmp_path / "in")
    files = [fam[1], fam[3]]                                 # record exceptions and a duplicate key: no clean file
    r = _proposed(files, tmp_path / "scratch", edl)
    write_draft(r, files, specs_dir=cfg / "specs", out_root=tmp_path / "out")
    with pytest.raises(ApprovalRefused, match="no sample file fully PASSED"):
        approve("acme_main", "Ann", cfg / "specs", tmp_path / "out", reviewed=True)


@pytest.mark.synthetic
def test_layout_change_is_a_new_version_until_retired(written):
    tmp, cfg, edl, files, r, w = written
    d = tmp / "in3"
    d.mkdir()
    new = _book(d / "Acme_Unit_20270120.xlsx", dt.date(2027, 1, 20), extra_col=True)
    r2 = _proposed([new], tmp / "scratch2", edl, specs=cfg / "specs")
    assert r2.result["layout_change"]["label"] == "layout change vs acme_main v1"
    w2 = write_draft(r2, [new], specs_dir=cfg / "specs", out_root=tmp / "out")
    assert w2["spec"].name == "acme_main.v2.yaml" and w2["version"] == 2
    doc = yaml.safe_load(w2["spec"].read_text())
    assert doc["drafted_by"]["layout_change"] == "layout change vs acme_main v1"
    specs = load_all(cfg / "specs")
    assert sorted((s.name, s.version) for s in specs) == [("acme_main", 1), ("acme_main", 2)]
    assert match_spec(specs, _fp(files[0])).version == 1 and match_spec(specs, _fp(new)).version == 2
    idx = SpecIndex(specs)
    assert idx["acme_main"].version == 2 and idx.of("acme_main", 1).version == 1
    with pytest.raises(RetireRefused, match="no newer version"):
        retire("acme_main.v2", "Ann", cfg / "specs")
    info = retire("acme_main", "Ann", cfg / "specs", reason="replaced")
    assert info["replaced_by_version"] == 2
    specs = load_all(cfg / "specs")
    v1 = next(s for s in specs if s.version == 1)
    assert v1.status == "retired" and v1.raw["retired"]["by"] == "Ann"
    assert match_spec(specs, _fp(files[0])) is None and _fingerprint_matches(v1, _fp(files[0]))
    assert match_spec(specs, _fp(new)).version == 2
