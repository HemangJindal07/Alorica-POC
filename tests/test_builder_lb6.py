"""
Layout Builder LB-6 + the LB-5 decisions (synthetic, tmp folders only; nothing under config/):

- generated names are namespaced (rules r_*, levels lvl_*, fields fld_*, dropped drop_*, checks chk_*): a feed named
  "unit" with a report grouped by "Unit:" drafts and loads;
- files held for a builder draft are trial-run against it and join its review; a passing held file never changes the
  draft; a held file with values the chains cannot convert makes a new revision (reason recorded, the review tick
  reset); a held file the rules path cannot handle leaves the draft unchanged and the family needs an engineer;
- the registered client name (not the folder name) is used for every output path, record and audit row;
- `cli layout-build --list/--show` (JSON) and the read-only Layout Builder page for every state; a forced rebuild is
  named and audited.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from openpyxl import load_workbook

from src.batch.approve import approve
from src.builder import background as bg
from src.converter.spec import load_spec
from tests.test_builder_lb3 import _book
from tests.test_builder_lb5 import ROOT, _acme, _audit, _bravo, _build, _fams, _run, _sha, _world

pytestmark = pytest.mark.synthetic


def _dates(path: Path, value: str) -> Path:
    """Every 'Shift Date' cell of a synthetic book rewritten as `value` (a date shape the draft has not seen)."""
    wb = load_workbook(path)
    ws = wb.active
    for (c,) in ws.iter_rows(min_col=3, max_col=3):
        if c.row > 6 and c.value not in (None, "Shift Date"):
            c.value = value
    wb.save(path)
    return path


def _carol(w, day: int) -> Path:
    """Same report, a heading renamed: the EDL source 'Calls Handled' is not found (needs an engineer)."""
    p = _book(w["raw"] / "Carol_Raw" / f"Carol_Unit_202701{day:02d}.xlsx", dt.date(2027, 1, day))
    wb = load_workbook(p)
    ws = wb.active
    for row in ws.iter_rows():
        for c in row:
            if c.value == "Calls Handled":
                c.value = "Handled Qty"
    wb.save(p)
    return p


def _proposed(w) -> Path:
    _acme(w, 10)
    _run(w, builder=False)
    s = _build(w)
    assert [b["state"] for b in s["built"]] == ["proposed"], s
    return w["specs"] / "acme_daily.yaml"


def _cli(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "src.cli", *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=300)


# --------------------------------------------------------------------------- decision 1: namespaced names

def test_feed_named_like_a_group_drafts_and_loads(tmp_path):
    w = _world(tmp_path, feed="unit")                     # the report is grouped by 'Unit:' lines
    _acme(w, 10)
    _run(w, builder=False)
    s = _build(w)
    assert [b["state"] for b in s["built"]] == ["proposed"], s
    sp = load_spec(w["specs"] / "acme_unit.yaml")
    doc = sp.raw
    assert doc["feeds"][0]["name"] == "unit"
    assert all(r["name"].startswith("r_") for r in doc["rows"]), [r["name"] for r in doc["rows"]]
    assert [lv["name"] for lv in doc["context"]["levels"]] == ["lvl_unit"]
    assert all(c["name"].startswith("chk_") for c in doc["checks"])
    assert all(d["name"].startswith("drop_") for d in doc.get("dropped") or [])
    fields = {g for r in doc["rows"] for c in r.get("captures") or [] for g in
              __import__("re").findall(r"\(\?P<(\w+)>", c["regex"])}
    assert fields and all(f.startswith("fld_") for f in fields)
    # visible labels unchanged: the 'Unit:' line is still matched by its label
    assert any("Unit:" in json.dumps(r["when"]) for r in doc["rows"] if r["kind"] == "block_start")


# --------------------------------------------------------------------------- decision 2: held files

def test_a_passing_held_file_joins_the_review_and_never_changes_the_draft(tmp_path):
    w = _world(tmp_path)
    sp = _proposed(w)
    before = _sha(sp)
    _acme(w, 11)                                         # same shape: it matches the draft -> held
    _run(w, builder=False)
    held = w["out"] / "held" / "acme" / "Acme_Unit_20270111.json"
    assert json.loads(held.read_text())["status"] == "awaiting_approval"
    s = _build(w)
    assert s["built"] == [] and s["held"] == [{"family": s["held"][0]["family"], "layout": "acme_daily v1",
                                               "files": {"Acme_Unit_20270111.xlsx": "pass"},
                                               "revision_needed": []}], s
    assert _sha(sp) == before                            # never changed
    res = json.loads((w["cfg"] / "builder" / "acme_daily" / "v1" / "result.json").read_text())
    assert [(h["file"], h["outcome"], h["asks_for_revision"]) for h in res["held_files"]] == [
        ("Acme_Unit_20270111.xlsx", "pass", None)]
    assert ("layout_build_held", "acme_daily v1", "no change") in _audit(w["out"])
    assert _build(w).get("held") is None                 # tried once per draft revision
    # the held file's certificate is in the approver's review (latest dry run per file)
    from src.batch.approve import sample_review
    files = {f["source"]: f["outcome"] for f in sample_review(load_spec(sp), w["out"])["files"]}
    assert files == {"Acme_Unit_20270110.xlsx": "pass", "Acme_Unit_20270111.xlsx": "pass"}


def test_a_held_file_with_values_the_chains_cannot_convert_makes_a_revision(tmp_path, monkeypatch):
    w = _world(tmp_path)
    sp = _proposed(w)
    _dates(_acme(w, 11), "2027-01-11")                   # ISO dates: the draft's date rule does not read them
    _run(w, builder=False)
    s = _build(w)
    h = s["held"][0]
    assert h["files"] == {"Acme_Unit_20270111.xlsx": "layout problem"} and h["revised"] == 2, s
    doc = yaml.safe_load(sp.read_text())
    assert (doc["status"], doc["version"], doc["drafted_by"]["revision"]) == ("draft", 1, 2)
    assert doc["drafted_by"]["revision_reason"] == ("held file Acme_Unit_20270111.xlsx: 7 value(s) the chains cannot "
                                                    "convert (column REPORT_DATE)")
    rd = next(c for c in doc["output"]["columns"] if c["name"] == "REPORT_DATE")
    assert "%Y-%m-%d" in json.dumps(rd["convert"])
    f = _fams(w["out"])["acme"]
    assert f["state"] == "proposed" and f["revision"] == 2 and "Acme_Unit_20270111.xlsx" in [
        x["file"] for x in f["samples"]]
    assert ("layout_build_write", "acme_daily v1", "revised") in _audit(w["out"])
    assert _build(w).get("held") is None                 # the held file is a sample of the revision now
    # a later rebuild keeps the held file as a sample (the draft does not regress)
    e = w["cfg"] / "edl" / "acme_unit_daily.yaml"
    d = yaml.safe_load(e.read_text())
    d["identity"]["version"] = 2
    e.write_text(yaml.safe_dump(d, sort_keys=False))
    s = _build(w)
    assert s["built"][0]["revision"] == 3 and "Acme_Unit_20270111.xlsx" in s["built"][0]["samples"], s
    # the Approve page: revision shown, the review tick is a new one (an earlier tick does not count)
    _page_env(w, monkeypatch)
    from tests.test_dashboard_transform import _text, page
    at = page("Approve").run()
    assert not at.exception, at.exception
    assert "Revision 3" in _text(at)
    assert [c.key for c in at.checkbox if c.key.startswith("appr_tick_")] == ["appr_tick_acme_daily_r3"]


def test_a_held_file_the_rules_cannot_handle_leaves_the_draft_unchanged(tmp_path):
    w = _world(tmp_path)
    sp = _proposed(w)
    before = _sha(sp)
    _dates(_acme(w, 11), "11.01.2027")                   # a date shape no rule reads
    _run(w, builder=False)
    s = _build(w)
    assert "revised" not in s["held"][0] and "cannot revise" in s["held"][0]["unchanged"], s
    assert _sha(sp) == before
    f = _fams(w["out"])["acme"]
    assert f["state"] == "needs_engineer" and "cannot revise the draft" in f["reasons"][0]
    assert f["layout"] == "acme_daily"                   # the draft stays on the Approve page, unchanged


# --------------------------------------------------------------------------- decision 3: client name

def test_the_registered_client_name_is_used_everywhere(tmp_path):
    w = _world(tmp_path)                                 # folders Acme_Raw / Bravo_Raw, clients acme / bravo
    sp = _proposed(w)
    _bravo(w, 10)
    _acme(w, 11)
    _run(w, builder=False)
    _build(w)                                            # held-file trial run: dry run with certificate
    approve("acme_daily", by="Ana Approver", specs_dir=w["specs"], out_root=w["out"], reviewed=True)
    _acme(w, 12)
    _dates(_acme(w, 13), "11.01.2027")                   # fails: failed/ folder
    _run(w, builder=False)
    assert (w["out"] / "acme" / "daily" / "_ready.json").is_file()
    assert any((w["out"] / "failed" / "acme" / "daily").iterdir())
    trial = [p for p in (w["out"] / "dryrun").glob("builder-*/*") if p.is_dir()]
    assert trial and {p.name for p in trial} == {"acme"}, trial
    paths = [p.relative_to(w["out"]).as_posix().lower() for p in w["out"].rglob("*")]
    assert not [p for p in paths if "acme-raw" in p or "bravo-raw" in p or "acme_raw" in p]
    text = (w["out"] / "manifest.jsonl").read_text().lower()
    assert '"client": "acme"' in text and "acme-raw" not in text and "bravo-raw" not in text
    con = sqlite3.connect(w["out"] / "transform.db")
    blob = json.dumps([list(r) for r in con.execute("SELECT * FROM audit")] +
                      [list(r) for r in con.execute("SELECT client FROM file_status")]).lower()
    assert "acme-raw" not in blob and "bravo-raw" not in blob
    assert yaml.safe_load(sp.read_text())["clients"] == ["acme"]


# --------------------------------------------------------------------------- CLI JSON, forced rebuild

def test_cli_list_show_and_forced_rebuild(tmp_path):
    w = _world(tmp_path)
    _proposed(w)
    fid = _fams(w["out"])["acme"]["family"]
    lst = json.loads(_cli("layout-build", "--list", "--out", str(w["out"])).stdout)
    assert [(f["client"], f["state"], f["feed"], f["edl_status"]) for f in lst["families"]] == [
        ("acme", "proposed", "daily", "inferred")]
    d = json.loads(_cli("layout-build", "--show", fid, "--out", str(w["out"]), "--specs", str(w["specs"])).stdout)
    m = {x["column"]: x for x in d["mapping"]}
    assert m["REPORT_DATE"]["source"] == "column 'Shift Date'"
    assert m["REPORT_DATE"]["rule"].startswith("date: ") and "→ YYYY-MM-DD" in m["REPORT_DATE"]["rule"]
    assert m["SITE"]["source"] == "line 'Site:' field 1"
    assert {c["source"] for c in d["checks"]} >= {"EDL", "default safety check"}
    assert d["trial"][0]["outcome"] == "pass" and d["trial"][0]["certificate"].endswith(".certificate.json")
    assert d["preview"]["file"] == "Acme_Unit_20270110.xlsx"
    types = {r["type"] for r in d["preview"]["rows"]}
    assert {"title", "header", "block_start", "data", "totals"} <= types
    assert [h["event"] for h in d["history"]] == ["build"]
    # forced rebuild: one family, a named person, audited
    p = _cli("layout-build", "--pending", "--family", fid, "--force", "--out", str(w["out"]))
    assert p.returncode == 2 and "--requested-by" in p.stdout
    p = _cli("layout-build", "--pending", "--family", fid, "--force", "--requested-by", "Eve Engineer",
             "--reason", "check", "--out", str(w["out"]), "--specs", str(w["specs"]), "--clients", str(w["clients"]))
    assert p.returncode == 0 and "proposed" in p.stdout, p.stdout + p.stderr
    d = json.loads(_cli("layout-build", "--show", fid, "--out", str(w["out"]), "--specs", str(w["specs"])).stdout)
    assert [h["event"] for h in d["history"]] == ["build", "forced_rebuild"]
    assert d["history"][-1]["who"] == "Eve Engineer" and d["layout"]["revision"] == 2
    con = sqlite3.connect(w["out"] / "transform.db")
    assert ("Eve Engineer", "layout_build_write", "replaced") in [tuple(r) for r in con.execute(
        "SELECT who, action, result FROM audit WHERE action = 'layout_build_write'")]
    # an approved family is never rebuilt
    approve("acme_daily", by="Ana Approver", specs_dir=w["specs"], out_root=w["out"], reviewed=True)
    s = bg.build_pending(w["out"], w["specs"], w["clients"], family=fid, force=True, requested_by="Eve")
    assert "never rebuilt" in s["refused"] and s["built"] == []


# --------------------------------------------------------------------------- the page, every state

def _page_env(w, monkeypatch):
    from streamlit import cache_data
    sys.path.insert(0, str(ROOT / "src" / "dashboard"))
    for k, v in {"TRANSFORM_CLIENTS": w["clients"], "TRANSFORM_SPECS": w["specs"], "TRANSFORM_OUT": w["out"],
                 "TRANSFORM_SETTLE": "0"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    cache_data.clear()


def every_state(tmp: Path) -> dict:
    """acme: v1 approved, a layout change drafted as v2 and revised by a held file; bravo: no EDL; carol: a heading
    the EDL does not name (needs an engineer)."""
    w = _world(tmp)
    _proposed(w)
    approve("acme_daily", by="Ana Approver", specs_dir=w["specs"], out_root=w["out"], reviewed=True)
    _acme(w, 12, extra_col=True)
    _bravo(w, 10)
    _carol(w, 10)
    _run(w, builder=False)
    _build(w)
    _dates(_acme(w, 13, extra_col=True), "2027-01-13")
    _run(w, builder=False)
    _build(w)
    return w


def test_layout_builder_page_shows_every_state(tmp_path, monkeypatch):
    w = every_state(tmp_path)
    f = {(x["client"], x["state"]) for x in bg.status(w["out"])["families"]}
    assert f == {("acme", "approved"), ("acme", "proposed"), ("bravo", "no_edl"), ("carol", "needs_engineer")}, f
    _page_env(w, monkeypatch)
    from tests.test_dashboard_transform import _frames, _text, page
    at = page("Layout_Builder").run()
    assert not at.exception, at.exception
    fams = _frames(at)[0].to_dict("records")
    assert sorted((r["Client"], r["State"]) for r in fams) == [
        ("acme", "approved"), ("acme", "proposed (awaiting approval)"), ("bravo", "no EDL"),
        ("carol", "needs an engineer")]
    v2 = next(r for r in fams if r["State"].startswith("proposed"))
    assert v2["Layout / version"] == "acme_daily v2 · revision 2 · layout change vs acme_daily v1"
    assert v2["Path"] == "rules" and v2["Feed"] == "daily" and v2["EDL"] == "acme_unit_daily v1 (inferred)"
    seen = {}
    for opt in at.selectbox(key="lb_family").options:
        at.selectbox(key="lb_family").select(opt).run()
        assert not at.exception, (opt, at.exception)
        seen[opt.split(" · ")[0] + " " + opt.split(" · ")[-1]] = _text(at)
        if opt.endswith("proposed (awaiting approval)"):
            assert at.button(key="lb_open") is not None              # "Open in Approve" for a draft
    t = seen["acme proposed (awaiting approval)"]
    assert "Revision 2:" in t and "layout change vs acme_daily v1" in t and "Build history" in t
    assert "unresolved" in seen["carol needs an engineer"].lower() and "AI repair (LB-7) is not active" in \
        seen["carol needs an engineer"]
    assert "no_edl_for_feed" in seen["bravo no EDL"]
    # the revised family: preview coloured by type, mapping in words, trial run with held file and certificate
    at.selectbox(key="lb_family").select(next(o for o in at.selectbox(key="lb_family").options
                                              if o.endswith("proposed (awaiting approval)"))).run()
    frames = _frames(at)
    preview = frames[1]
    assert {"Row", "Type"} <= set(preview.columns)
    mapping = next(fr for fr in frames if "EDL column" in fr.columns).to_dict("records")
    assert next(m for m in mapping if m["EDL column"] == "REPORT_DATE")["Rule"].startswith("date: ")
    trial = next(fr for fr in frames if "Sample file" in fr.columns).to_dict("records")
    assert all(r["Certificate"].endswith(".certificate.json") for r in trial)
    assert {r["Sample file"] for r in trial} >= {"Acme_Unit_20270112.xlsx", "Acme_Unit_20270113.xlsx"}
    hist = next(fr for fr in frames if "Event" in fr.columns).to_dict("records")
    assert [h["Event"] for h in hist][:2] == ["revision", "held_trial"]


def test_page_rebuild_is_named_and_audited(tmp_path, monkeypatch):
    w = _world(tmp_path)
    _proposed(w)
    _page_env(w, monkeypatch)
    from tests.test_dashboard_transform import _text, page
    at = page("Layout_Builder").run()
    at.text_input(key="lb_rb_who").input("").run()
    assert at.button(key="lb_rb_go").disabled
    at.text_input(key="lb_rb_who").input("Eve Engineer").run()
    at.text_input(key="lb_rb_why").input("check").run()
    at.button(key="lb_rb_go").click().run()
    assert not at.exception, at.exception
    assert "Rebuild started" in _text(at)
    import time
    end = time.monotonic() + 240
    while _fams(w["out"])["acme"]["builds"] < 2 or bg.status(w["out"])["working"]:
        assert time.monotonic() < end, bg.status(w["out"])
        time.sleep(0.5)
    con = sqlite3.connect(w["out"] / "transform.db")
    assert ("Eve Engineer", "layout_build_rebuild", "started") in [tuple(r) for r in con.execute(
        "SELECT who, action, result FROM audit")]


# --------------------------------------------------------------------------- redraft as a recorded revision (CLI)

def _cli_draft(tmp: Path, cfg: Path, edl: Path, files: list[Path], scratch: str, *extra: str):
    return subprocess.run([sys.executable, "-m", "src.cli", "layout-draft", "--rules", *map(str, files),
                           "--out", str(tmp / scratch), "--edl", str(edl), "--write", "--specs", str(cfg / "specs"),
                           "--output", str(tmp / "out"), "--by", "tester", *extra],
                          cwd=ROOT, capture_output=True, text=True, timeout=300)


def test_layout_draft_replace_is_a_recorded_revision(tmp_path):
    """`layout-draft --write --replace SPEC --reason R`: redraft v1 and v2 in place (v1 is not a change of its own
    v2), revision 2 with the reason, audited; refused without a reason and for an approved layout."""
    from tests.test_builder_lb3 import _edl, _family
    cfg = tmp_path / "cfg"
    edl = _edl(cfg)
    (cfg / "specs").mkdir()
    files = _family(tmp_path / "in")
    p = _cli_draft(tmp_path, cfg, edl, files, "s1")
    assert p.returncode == 0, p.stdout + p.stderr
    (tmp_path / "in2").mkdir()
    new = _book(tmp_path / "in2" / "Acme_Unit_20270120.xlsx", dt.date(2027, 1, 20), extra_col=True)
    p = _cli_draft(tmp_path, cfg, edl, [new], "s2")
    assert p.returncode == 0 and "acme_main v2" in p.stdout, p.stdout + p.stderr
    v1, v2 = cfg / "specs" / "acme_main.yaml", cfg / "specs" / "acme_main.v2.yaml"
    v2_before = v2.read_bytes()

    p = _cli_draft(tmp_path, cfg, edl, files, "s3", "--replace", str(v1))
    assert p.returncode == 2 and "needs --write and --reason" in p.stdout

    p = _cli_draft(tmp_path, cfg, edl, files, "s4", "--replace", str(v1), "--reason", "prefixed names")
    assert p.returncode == 0 and "REVISED" in p.stdout and "revision 2" in p.stdout, p.stdout + p.stderr
    d1 = yaml.safe_load(v1.read_text())
    assert (d1["name"], d1["version"], d1["status"]) == ("acme_main", 1, "draft")
    assert d1["drafted_by"]["revision"] == 2 and d1["drafted_by"]["revision_reason"] == "prefixed names"
    assert d1["drafted_by"]["layout_change"] is None and v2.read_bytes() == v2_before
    assert any(x.name.startswith("v1.replaced-") for x in (cfg / "builder" / "acme_main").iterdir())

    p = _cli_draft(tmp_path, cfg, edl, [new], "s5", "--replace", str(v2), "--reason", "prefixed names")
    assert p.returncode == 0 and "REVISED" in p.stdout, p.stdout + p.stderr
    d2 = yaml.safe_load(v2.read_text())
    assert d2["version"] == 2 and d2["drafted_by"]["revision"] == 2
    assert d2["drafted_by"]["layout_change"] == "layout change vs acme_main v1"

    con = sqlite3.connect(tmp_path / "out" / "transform.db")
    rows = list(con.execute("SELECT who, target, result FROM audit WHERE action='layout_draft_revise' ORDER BY id"))
    con.close()
    assert rows == [("tester", "acme_main v1", "revised"), ("tester", "acme_main v2", "revised")]

    doc = yaml.safe_load(v1.read_text())
    doc["status"], doc["approval"] = "approved", {"approved_by": "Ann", "approved_on": "2027-01-21"}
    v1.write_text(yaml.safe_dump(doc, sort_keys=False))
    before = v1.read_bytes()
    p = _cli_draft(tmp_path, cfg, edl, files, "s6", "--replace", str(v1), "--reason", "again")
    assert p.returncode == 2 and "REFUSED" in p.stdout and v1.read_bytes() == before
