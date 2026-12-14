"""
Step 5: batch runner. Synthetic fixtures in a temp input tree (approved spec copies), plus real-data runs
(skipped without Raw/) using temp copies of the specs, a temp output root, and approvals simulated with approve().
"""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import openpyxl
import pytest
import yaml

from src.batch.approve import ApprovalRefused, approve
from src.batch.discover import load_clients
from src.batch.runner import RunConfig, RunLocked, run
from src.converter.spec import SPECS_DIR
from tests.spec_util import draft_text
from tests.test_engine_synthetic import F3Book, f1_book

ROOT = Path(__file__).resolve().parent.parent
from tests.data import RAW, approved_tree, f2_in_raw, needs_raw  # noqa: E402
TABLE: list[tuple] = []


def copy_specs(tmp: Path, approved=()) -> Path:
    """Spec copies in tmp/specs (+ the EDL templates in tmp/edl): every approved real spec becomes a draft
    (tests do not depend on what the person approved), then `approved` ones are approved for their EDL."""
    d = tmp / "specs"
    d.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SPECS_DIR.parent / "edl", tmp / "edl", dirs_exist_ok=True)
    if (SPECS_DIR.parent / "mappings").is_dir():         # mapping tables the layouts' chains use (local only)
        shutil.copytree(SPECS_DIR.parent / "mappings", tmp / "mappings", dirs_exist_ok=True)
    for p in SPECS_DIR.glob("*.yaml"):
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        if doc["name"] in approved:                     # edit the two lines, as approve() does
            ev = ""
            if doc.get("edl"):
                edl = yaml.safe_load((tmp / "edl" / f"{doc['edl']}.yaml").read_text(encoding="utf-8"))
                ev = f", edl_version: {edl['identity']['version']}"
            text = re.sub(r"(?m)^status: \w+", "status: approved", p.read_text(encoding="utf-8"), count=1)
            text = re.sub(r"(?m)^approval: \{.*\}$",
                          f"approval: {{approved_by: Test Approver, approved_on: '2026-12-02'{ev}}}", text, count=1)
        elif doc["status"] == "approved":
            text = draft_text(p.read_text(encoding="utf-8"))
        else:
            text = p.read_text(encoding="utf-8")
        (d / p.name).write_text(text, encoding="utf-8")
    return d


def cfg(root, out, specs, workers=2, **kw) -> RunConfig:
    clients, _ = load_clients(ROOT / "config" / "clients.yaml")
    return RunConfig(root=root, out_root=out, specs_dir=specs, clients=clients, workers=workers,
                     settle_seconds=kw.pop("settle_seconds", 0), timeout_s=kw.pop("timeout_s", 120),
                     run_id=kw.pop("run_id", "r1"), lock_max_age_s=kw.pop("lock_max_age_s", 3600), **kw)


def statuses(summary) -> dict[str, str]:
    return {r["rel"]: r["status"] for r in summary["files"]}


def f3_file(path: Path, aid: int, act="Open") -> Path:
    b = F3Book(); b.section()
    b.agent(aid, "Doe, Jane"); b.shift(act, "9:00 AM", "5:00 PM")
    b.footer()
    return b.save(path)


# --------------------------------------------------------------------------- synthetic fixtures

@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "in"
    cen = root / "Centene_Schedules_Raw_20260101"
    ally = root / "Ally Verint Files Raw"
    cen.mkdir(parents=True); ally.mkdir(parents=True)
    f3_file(cen / "Centene_Schedules_20260101.xlsx", 101)
    f3_file(cen / "Centene_Schedules_20260102.xlsx", 202)
    specs = copy_specs(tmp_path, approved=("nice_agent_schedules", "verint_activity_rollup"))
    return root, cen, ally, specs, tmp_path / "out"


def record(case, expected, got):
    TABLE.append((case, expected, got))
    assert got == expected, (case, got)


def test_fixtures_unknown_layout_and_junk_files(tree):
    root, cen, ally, specs, out = tree
    b = F3Book(); b.blank(); b.put(B="Some Other Report"); b.save(cen / "Centene_Schedules_20260103.xlsx")
    (cen / "~$Centene_Schedules_20260101.xlsx").write_bytes(b"lock")
    (cen / "Centene_Schedules_20260104.xlsx").write_bytes(b"")
    (cen / "Centene_Schedules_20260105.xls").write_bytes(b"\xd0\xcf\x11\xe0 old binary")
    (cen / "Centene_Schedules_20260106.xlsx").write_bytes(b"PK\x03\x04 this is not really a workbook")
    (root / "Unknown Client Folder").mkdir()
    f3_file(root / "Unknown Client Folder" / "Centene_Schedules_20260107.xlsx", 707)
    summary, code = run(cfg(root, out, specs))
    st = statuses(summary)
    c = "Centene_Schedules_Raw_20260101/"
    record("unknown layout", "needs_layout", st[c + "Centene_Schedules_20260103.xlsx"])
    nl = json.loads((out / "needs_layout" / "centene" / "Centene_Schedules_20260103.json").read_text())
    assert nl["fingerprint"]["title"] == "Some Other Report" and nl["pointer"].endswith("20260103.xlsx")
    record("Excel lock file ~$", "ignored", st[c + "~$Centene_Schedules_20260101.xlsx"])
    record("zero-byte file", "ignored", st[c + "Centene_Schedules_20260104.xlsx"])
    record(".xls file", "failed", st[c + "Centene_Schedules_20260105.xls"])
    assert "unsupported_format" in json.loads(
        (out / "failed/centene/_unknown_feed/Centene_Schedules_20260105/reason.json").read_text())["reason"]
    record("corrupt .xlsx", "failed", st[c + "Centene_Schedules_20260106.xlsx"])
    assert "unreadable" in next(r for r in summary["files"] if r["rel"].endswith("20260106.xlsx"))["reason"]
    record("folder not in clients.yaml", "failed", st["Unknown Client Folder/Centene_Schedules_20260107.xlsx"])
    record("good files alongside junk", ["published", "published"],
           [st[c + "Centene_Schedules_20260101.xlsx"], st[c + "Centene_Schedules_20260102.xlsx"]])
    assert code == 1


def test_fixture_duplicate_under_new_name(tree):
    root, cen, ally, specs, out = tree
    shutil.copy2(cen / "Centene_Schedules_20260101.xlsx", cen / "Centene_Schedules_20260109.xlsx")
    summary, code = run(cfg(root, out, specs))
    r = next(x for x in summary["files"] if x["rel"].endswith("20260109.xlsx"))
    record("duplicate under a new name", "skipped_duplicate", r["status"])
    assert "Centene_Schedules_20260101.xlsx" in r["reason"] and code == 0


def test_fixture_corrected_resend_supersedes(tree):
    root, cen, ally, specs, out = tree
    run(cfg(root, out, specs, run_id="r1"))
    f3_file(cen / "Centene_Schedules_20260101.xlsx", 101, act="Mentoring")      # corrected resend, new hash
    summary, code = run(cfg(root, out, specs, run_id="r2"))
    st = statuses(summary)
    record("corrected resend", "published", st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260101.xlsx"])
    record("unchanged sibling on re-run", "skipped", st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260102.xlsx"])
    sup = out / "centene" / "schedules" / "superseded" / "r2"
    assert (sup / "Centene_Schedules_20260101.csv").exists() and (sup / "Centene_Schedules_20260101.certificate.json").exists()
    assert b"Mentoring" in (out / "centene" / "schedules" / "Centene_Schedules_20260101.csv").read_bytes()
    last = [json.loads(l) for l in (out / "manifest.jsonl").read_text().splitlines()][-1]
    assert last["supersedes"][0]["moved_to"] == "centene/schedules/superseded/r2"


def test_fixture_output_name_collision(tree):
    root, cen, ally, specs, out = tree
    rows_a = [("X-Rest", 0.5, 0)]
    rows_b = [("X-Calls", 2.25, 0)]
    f1_book(ally / "Ally Verint Activities 010126.xlsx", rows_a)      # both report From 01/01/2026
    f1_book(ally / "Ally Verint Activities 010226.xlsx", rows_b)      # -> same output file name
    summary, code = run(cfg(root, out, specs))
    st = statuses(summary)
    record("output-name collision (first)", "published", st["Ally Verint Files Raw/Ally Verint Activities 010126.xlsx"])
    record("output-name collision (second)", "failed", st["Ally Verint Files Raw/Ally Verint Activities 010226.xlsx"])
    reason = next(r for r in summary["files"] if r["rel"].endswith("010226.xlsx"))["reason"]
    assert reason.startswith("output_name_collision")
    assert b"X-Rest" in (out / "ally/activities/Ally Verint Export for Activities_20260101.csv").read_bytes()
    assert code == 1


def test_fixture_injected_exception_others_continue(tree, monkeypatch):
    root, cen, ally, specs, out = tree
    monkeypatch.setenv("ALORICA_TEST_RAISE_ON", "20260102")
    summary, code = run(cfg(root, out, specs))
    st = statuses(summary)
    record("injected exception", "failed", st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260102.xlsx"])
    record("other file in the same run", "published", st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260101.xlsx"])
    reason = json.loads((out / "failed/centene/_unknown_feed/Centene_Schedules_20260102/reason.json").read_text())
    assert "RuntimeError: injected test failure" in reason["traceback"]
    monkeypatch.delenv("ALORICA_TEST_RAISE_ON")
    summary2, _ = run(cfg(root, out, specs, run_id="r2"))           # exceptions are retried
    record("retry after exception", "published", statuses(summary2)["Centene_Schedules_Raw_20260101/Centene_Schedules_20260102.xlsx"])


def _lock(out, **info):
    import socket, time as _t
    out.mkdir(parents=True, exist_ok=True)
    data = {"host": socket.gethostname(), "pid": os.getpid(), "run_id": "other", "started": _t.time()}
    data.update(info)
    (out / ".run.lock").write_text(json.dumps(data))


def test_fixture_timeout_is_a_retried_failure(tree, monkeypatch):
    root, cen, ally, specs, out = tree
    monkeypatch.setenv("ALORICA_TEST_SLOW_ON", "20260102")
    summary, code = run(cfg(root, out, specs, timeout_s=1))
    r = next(x for x in summary["files"] if x["rel"].endswith("20260102.xlsx"))
    assert r["status"] == "failed" and r["failure_kind"] == "timeout" and code == 1
    md = (out / "failed/centene/_unknown_feed/Centene_Schedules_20260102/reason.md").read_text()
    assert "Conversion took too long" in md and "timeout after 1 s" in md
    monkeypatch.delenv("ALORICA_TEST_SLOW_ON")
    summary, code = run(cfg(root, out, specs, run_id="r2"))           # timeouts are retried on the next run
    assert statuses(summary)["Centene_Schedules_Raw_20260101/Centene_Schedules_20260102.xlsx"] == "published"


def test_fixture_concurrent_run_refused(tree):
    root, cen, ally, specs, out = tree
    _lock(out)                                              # same host, live pid
    with pytest.raises(RunLocked):
        run(cfg(root, out, specs))
    TABLE.append(("second concurrent run (same host, live pid)", "refused", "refused"))
    _lock(out, pid=999999)                                  # same host, dead pid -> stale
    summary, _ = run(cfg(root, out, specs))
    record("lock: same host, dead pid", "published", summary["files"][0]["status"])


def test_lock_from_another_host(tree):
    import time as _t
    root, cen, ally, specs, out = tree
    _lock(out, host="other-machine", pid=1)                 # fresh lock from another host
    with pytest.raises(RunLocked, match="other-machine"):
        run(cfg(root, out, specs, lock_max_age_s=3600))
    TABLE.append(("lock: other host, younger than max age", "refused", "refused"))
    _lock(out, host="other-machine", pid=1, started=_t.time() - 7200)
    summary, _ = run(cfg(root, out, specs, lock_max_age_s=3600))
    record("lock: other host, older than max age", "published", summary["files"][0]["status"])


def test_exit_codes(tree):
    from src.batch.runner import exit_code
    ok = {"status": "published", "spec_status": "approved"}
    assert exit_code([ok, {"status": "skipped"}]) == 0
    assert exit_code([ok, {"status": "blocked", "spec_status": "blocked"}]) == 3
    assert exit_code([{"status": "awaiting_approval"}]) == 3
    assert exit_code([{"status": "needs_layout"}]) == 3
    assert exit_code([{"status": "failed", "spec_status": "draft"}]) == 3            # draft dry run failed
    assert exit_code([{"status": "failed", "spec_status": "approved", "failure_kind": "validation_failed"}]) == 1
    assert exit_code([{"status": "blocked"}, {"status": "failed", "failure_kind": "unreadable"}]) == 1
    TABLE.append(("exit codes 0 / 1 / 3", "0,3,3,3,3,1,1", "0,3,3,3,3,1,1"))


def test_fixture_file_still_being_copied_is_deferred(tree):
    root, cen, ally, specs, out = tree
    summary, _ = run(cfg(root, out, specs, settle_seconds=3600))
    record("file modified seconds ago", {"deferred"}, {r["status"] for r in summary["files"]})


def test_fixture_dry_run_never_publishes(tree):
    root, cen, ally, specs, out = tree
    summary, _ = run(cfg(root, out, specs, dry_run=True))
    record("--dry-run with approved spec", {"dry_run_passed"}, {r["status"] for r in summary["files"]})
    assert not (out / "centene").exists()


def test_approve_refuses_without_reproduced_references(tmp_path):
    specs = copy_specs(tmp_path)
    with pytest.raises(ApprovalRefused, match="no dry-run certificate"):
        approve("nice_agent_schedules", "Someone", specs, tmp_path / "out")
    with pytest.raises(ApprovalRefused, match="blocked"):
        approve("verint_schedule_by_agent", "Someone", specs, tmp_path / "out")
    TABLE.append(("approve without reproduced references / blocked spec", "refused", "refused"))


# --------------------------------------------------------------------------- real data

def tree_hash() -> str:
    h = hashlib.sha256()
    for r in (RAW, ROOT / "reference", ROOT / "source"):
        if r.is_dir():
            for p in sorted(r.rglob("*")):
                if p.is_file():
                    h.update(str(p).encode() + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


@pytest.mark.real_data
@needs_raw
def test_real_lifecycle(tmp_path):
    before = tree_hash()
    specs = copy_specs(tmp_path)
    out = tmp_path / "out"
    raw = approved_tree(tmp_path / "raw")              # the approved samples only; later files in Raw/ are ignored
    # 1. before approval
    s1, code1 = run(cfg(raw, out, specs, workers=4, run_id="r1"))
    t = s1["totals"]
    f2 = 4 if f2_in_raw() else 0                      # F2 (blocked spec) is optional: F2_DATA_DIR / tests.data
    assert t == {"awaiting_approval": 5, **({"blocked": f2} if f2 else {})} and code1 == 3
    certs = {r["rel"].split("/")[-1]: r["certificate"] for r in s1["files"]}
    if f2:
        assert certs["Ally Verint Schedules 112526-120126.xlsx"] == "FAILED"
    assert sum(1 for k, v in certs.items() if v == "PASSED") == 5 + (3 if f2 else 0)
    print(f"\nREAL RUN r1 (default 4 workers): {s1['seconds']} s, totals {t}")
    # 2. approvals (simulated on spec copies) -> publish
    for name in ("verint_activity_rollup", "nice_agent_schedules"):
        info = approve(name, "Test Approver", specs, out, today="2026-12-02")
        assert (out / "golden" / name / _gold(specs, name) / "approval.json").exists() and info["golden"]
    s2, code2 = run(cfg(raw, out, specs, workers=4, run_id="r2"))
    st = statuses(s2)
    assert sum(1 for v in st.values() if v == "published") == 5
    assert sum(1 for k, v in st.items() if v == "skipped" and ("Attendance" in k or "Schedules 11" in k)) == f2
    assert (out / "centene/schedules/Centene_Schedules_20261123.csv").exists()
    assert (out / "ally/activities/Ally Verint Export for Activities_20261123.csv").read_bytes() == \
        (out / "golden/verint_activity_rollup" / _gold(specs, "verint_activity_rollup") / "Ally Verint Export for Activities_20261123.csv").read_bytes()
    print(f"REAL RUN r2 after approval: {s2['seconds']} s, totals {s2['totals']}")
    # 3. re-run -> all skipped, fast
    s3, code3 = run(cfg(raw, out, specs, workers=4, run_id="r3"))
    assert s3["totals"] == {"skipped": 5 + f2} and code3 == 0
    print(f"REAL RUN r3 re-run: {s3['seconds']} s, totals {s3['totals']}")
    # bump F3 version in the spec copy -> only F3 reprocessed
    p = specs / "nice_agent_schedules.yaml"
    v = yaml.safe_load(p.read_text())["version"]
    p.write_text(re.sub(rf"(?m)^version: {v}\b", f"version: {v + 1}", p.read_text(), count=1))
    s4, _ = run(cfg(raw, out, specs, workers=4, run_id="r4"))
    st4 = statuses(s4)
    assert {k for k, v in st4.items() if v != "skipped"} == {k for k in st4 if "Centene" in k}
    assert all(v == "published" for k, v in st4.items() if "Centene" in k)
    assert (out / "centene/schedules/superseded/r4/Centene_Schedules_20261123.csv").exists()
    print(f"REAL RUN r4 after F3 version bump: {s4['seconds']} s, totals {s4['totals']}")
    assert tree_hash() == before


@pytest.mark.real_data
@needs_raw
def test_real_parallel_equals_serial(tmp_path):
    specs = copy_specs(tmp_path)
    raw = approved_tree(tmp_path / "raw")
    outs = {}
    for w in (4, 1):
        out = tmp_path / f"out{w}"
        s, _ = run(cfg(raw, out, specs, workers=w, run_id="same", dry_run=True))
        outs[w] = {p.relative_to(out).as_posix(): p.read_bytes() for p in (out / "dryrun").rglob("*")
                   if p.is_file() and p.suffix == ".csv"}
        print(f"\nREAL dry run with {w} worker(s): {s['seconds']} s")
    assert outs[4].keys() == outs[1].keys() and len(outs[4]) == 5 * 3 + (4 if f2_in_raw() else 0)
    assert all(outs[4][k] == outs[1][k] for k in outs[4])


def test_zz_print_table():
    print("\nFIXTURE TABLE (case | expected | got)")
    for row in TABLE:
        print("  " + " | ".join(map(str, row)))


# --------------------------------------------------------------------------- interactive approval in `cli run`

def _cli_run(monkeypatch, tmp_path, specs, out, answers, tty=True, extra=()):
    raw = tmp_path / "raw"
    if not raw.is_dir():
        approved_tree(raw)                             # the approved samples only
    import builtins
    import io
    import sys
    from src import cli
    feed = iter(answers)
    asked = []

    def fake_input(prompt=""):
        asked.append(prompt)
        try:
            return next(feed)
        except StopIteration:
            raise EOFError
    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    code = cli.main(["run", str(raw), "--specs", str(specs), "--out", str(out), "--settle", "0", *extra])
    return code, asked


def _gold(specs, name) -> str:
    """The golden folder of a layout's current version, e.g. v2-edl1 (the layouts change version over time)."""
    d = yaml.safe_load((specs / f"{name}.yaml").read_text())
    edl = yaml.safe_load((specs.parent / "edl" / f"{d['edl']}.yaml").read_text())
    return f"v{d['version']}-edl{edl['identity']['version']}"


def _status(specs, name):
    return yaml.safe_load((specs / f"{name}.yaml").read_text())["status"]


@pytest.mark.real_data
@needs_raw
def test_run_asks_for_approval_then_publishes(tmp_path, monkeypatch):
    before = tree_hash()
    specs, out = copy_specs(tmp_path), tmp_path / "out"
    # specs are asked in name order: nice_agent_schedules (F3) yes + name, verint_activity_rollup (F1) no
    code, asked = _cli_run(monkeypatch, tmp_path, specs, out, ["y", "Test Approver", "n"])
    assert sum("Approve" in a for a in asked) == 2 and sum("name" in a for a in asked) == 1
    assert _status(specs, "nice_agent_schedules") == "approved"
    assert _status(specs, "verint_activity_rollup") == "draft"
    assert (out / "centene/schedules/Centene_Schedules_20261123.csv").exists()
    assert not (out / "ally").exists()
    assert (out / "golden/nice_agent_schedules" / _gold(specs, "nice_agent_schedules") / "approval.json").exists()
    assert code == 0                                   # publish run: F3 published, F1 skipped (unchanged)
    # next run: F1 files are unchanged (skipped) but still awaiting approval -> asked again
    code, asked = _cli_run(monkeypatch, tmp_path, specs, out, ["y", "Test Approver"])
    assert sum("Approve verint_activity_rollup" in a for a in asked) == 1
    assert _status(specs, "verint_activity_rollup") == "approved"
    assert (out / "ally/activities/Ally Verint Export for Activities_20261123.csv").exists()
    assert tree_hash() == before


@pytest.mark.real_data
@needs_raw
def test_run_without_terminal_or_with_no_prompt_never_asks(tmp_path, monkeypatch):
    specs, out = copy_specs(tmp_path), tmp_path / "out"
    _, asked = _cli_run(monkeypatch, tmp_path, specs, out, ["y", "X"], tty=False)
    assert asked == []
    _, asked = _cli_run(monkeypatch, tmp_path, specs, out, ["y", "X"], extra=("--no-prompt", "--force"))
    assert asked == []
    _, asked = _cli_run(monkeypatch, tmp_path, specs, out, ["y", "X"], extra=("--dry-run", "--force"))
    assert asked == []
    assert _status(specs, "verint_activity_rollup") == "draft" and not (out / "ally").exists()


@pytest.mark.real_data
@needs_raw
def test_run_prompt_no_answer_approves_nothing(tmp_path, monkeypatch):
    specs, out = copy_specs(tmp_path), tmp_path / "out"
    _, asked = _cli_run(monkeypatch, tmp_path, specs, out, [])           # EOF at the first question
    assert len(asked) == 1
    _, asked = _cli_run(monkeypatch, tmp_path, specs, out, ["", "no"], extra=("--force",))   # Enter = No
    assert len(asked) == 2
    assert {_status(specs, n) for n in ("verint_activity_rollup", "nice_agent_schedules")} == {"draft"}
    assert not (out / "golden").exists()
