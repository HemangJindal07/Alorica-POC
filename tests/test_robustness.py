"""
Robustness on synthetic files (Step 7): Unicode round-trip, encrypted workbooks, very wide sheets, very long
text cells, and runs killed half-way (the next run recovers; no partial CSV is ever published; the manifest
stays consistent). Nothing here needs client data.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import openpyxl
import pytest

from src.batch.manifest import Manifest
from src.batch.runner import run
from src.converter.engine import convert_file
from src.validator.checks import validate
from tests.test_batch import cfg, copy_specs, statuses
from tests.test_engine_synthetic import F3, F3Book, happy_f3

ROOT = Path(__file__).resolve().parent.parent

NAMES = ["O'Brien, Seán", "Zoë Ünal-Łukasiewicz", "李, 小龙", "Ольга, Петрова", "Ngụyễn, Thị",
         "Jose\u0301 (decomposed accent)", "Ζωή, Παπαδοπούλου", "عائشة, محمد"]
ACTS = ["Café – Pausa", "Break 😀", "Réunion d'équipe", "会议", "Обед"]


def f3_unicode(path: Path) -> Path:
    b = F3Book(); b.section()
    for i, name in enumerate(NAMES):
        b.agent(100 + i, name)
        b.shift(ACTS[i % len(ACTS)], "9:00 AM", "10:00 AM")
        b.act(ACTS[(i + 1) % len(ACTS)], "10:00 AM", "11:00 AM")
    b.footer()
    return b.save(path)


def _csv_rows(p: Path) -> list[list[str]]:
    return list(csv.reader(io.StringIO(p.read_bytes().decode("utf-8-sig"), newline="")))


# --------------------------------------------------------------------------- Unicode

def test_unicode_round_trips_byte_exactly(tmp_path):
    x = f3_unicode(tmp_path / "Centene_Schedules_20260101.xlsx")
    res = convert_file(x, spec=F3, dry_run=True, out_root=tmp_path / "out", run_id="u")
    assert res.status == "ok", res.report["errors"][:3]
    cert = validate(x, res.report_path, write=False)
    assert cert["result"] == "PASSED", [c for c in cert["checks"] if c["status"] == "fail"]
    data = res.csv_path.read_bytes()
    for s in NAMES + ACTS:                              # exact UTF-8 bytes, no normalisation (NFC/NFD kept)
        assert s.encode("utf-8") in data, s
    rows = _csv_rows(res.csv_path)
    hdr = rows[0]
    got_names = {r[hdr.index("Agent Name")] for r in rows[1:]}
    assert got_names == {" " + n for n in NAMES}           # F3 keeps the report's one leading space (as the reference)
    assert {r[hdr.index("Activity")] for r in rows[1:]} == set(ACTS)
    assert " Jose\u0301 (decomposed accent)" in got_names and " Jos\u00e9 (decomposed accent)" not in got_names


# --------------------------------------------------------------------------- very long text, very wide sheet

def test_very_long_text_cells(tmp_path):
    long_act = ("Long activity, with \"quotes\" and commas; " * 800)[:32767]        # Excel's cell limit
    b = F3Book(); b.section(); b.agent(101, "Doe, " + "J" * 5000)
    b.shift(long_act, "9:00 AM", "10:00 AM"); b.footer()
    x = b.save(tmp_path / "Centene_Schedules_20260101.xlsx")
    res = convert_file(x, spec=F3, dry_run=True, out_root=tmp_path / "out", run_id="l")
    assert res.status == "ok"
    cert = validate(x, res.report_path, write=False)
    assert cert["result"] == "PASSED"
    rows = _csv_rows(res.csv_path)
    assert rows[1][rows[0].index("Activity")] == long_act and len(long_act) == 32767


def test_very_wide_sheet_fails_cleanly(tmp_path):
    x = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    wb = openpyxl.load_workbook(x)
    ws = wb.active
    for c in range(12, 201):                            # 200 columns: values out to column GR on a data row
        ws.cell(10, c, f"v{c}")
    wb.save(x)
    t = time.perf_counter()
    res = convert_file(x, spec=F3, dry_run=True, out_root=tmp_path / "out", run_id="w")
    assert time.perf_counter() - t < 10
    assert res.status == "error" and (res.csv_path is None or not res.csv_path.exists())
    errs = " ".join(res.report["errors"])
    assert "GR" in errs or "no rule matches" in errs or "outside every column span" in errs, errs[:300]


# --------------------------------------------------------------------------- encrypted / password-protected

def test_encrypted_workbook_is_unreadable_not_a_crash(tmp_path):
    ooxml = pytest.importorskip("msoffcrypto.format.ooxml")
    root = tmp_path / "in" / "Centene_Schedules_Raw_20260101"
    root.mkdir(parents=True)
    plain = happy_f3(tmp_path / "plain.xlsx")
    with open(plain, "rb") as fi, open(root / "Centene_Schedules_20260101.xlsx", "wb") as fo:
        ooxml.OOXMLFile(fi).encrypt("secret", fo)
    specs = copy_specs(tmp_path, approved=("nice_agent_schedules",))
    out = tmp_path / "out"
    s, code = run(cfg(tmp_path / "in", out, specs))
    r = s["files"][0]
    assert r["status"] == "failed" and r["failure_kind"] == "unreadable" and "password" in r["reason"]
    assert code == 1
    md = (out / "failed/centene/_unknown_feed/Centene_Schedules_20260101/reason.md").read_text()
    assert "Workbook cannot be read" in md and "password" in md
    assert not list(out.glob("centene/**/*.csv"))


# --------------------------------------------------------------------------- interrupted runs

CRASH = textwrap.dedent('''
    import os, sys
    sys.path.insert(0, {root!r})
    from src.batch import runner
    MODE, N = {mode!r}, {n}
    calls = {{"k": 0}}
    if MODE == "after_publish":                 # killed after a CSV is published, before its manifest record
        orig = runner._publish
        def patched(*a, **kw):
            orig(*a, **kw)
            calls["k"] += 1
            if calls["k"] == N:
                os._exit(137)
        runner._publish = patched
    elif MODE == "mid_move":                    # killed half-way through moving one file's artifacts
        orig = runner._move_all
        def patched(files, dest):
            calls["k"] += 1
            if calls["k"] == N and str(dest).find("failed") < 0:
                orig(files[:2], dest)
                os._exit(137)
            orig(files, dest)
        runner._move_all = patched
    from src import cli
    if __name__ == "__main__":
        sys.exit(cli.main(sys.argv[1:]))
''')


def _tree(tmp_path: Path, n: int = 6) -> tuple[Path, Path]:
    root = tmp_path / "in"
    d = root / "Centene_Schedules_Raw_20260101"
    d.mkdir(parents=True)
    for i in range(n):
        b = F3Book(); b.section()
        for a in range(40):
            b.agent(1000 * (i + 1) + a, f"Agent{a}, Test")
            b.shift("Open", "9:00 AM", "5:00 PM")
        b.footer()
        b.save(d / f"Centene_Schedules_202601{i + 1:02d}.xlsx")
    return root, copy_specs(tmp_path, approved=("nice_agent_schedules",))


def _cli(script: Path, root: Path, specs: Path, out: Path, run_id: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(script), "run", str(root), "--specs", str(specs), "--out", str(out),
                             "--settle", "0", "--no-prompt", "--workers", "2", "--run-id", run_id],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)


def _published(out: Path) -> dict[str, bytes]:
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in (out / "centene").rglob("*.csv")
            if "superseded" not in p.parts and not p.name.endswith((".sourcemap.csv", ".rowledger.csv"))}


def _assert_consistent(out: Path, clean: dict[str, bytes]) -> None:
    pub = _published(out)
    assert pub == clean                                         # every CSV complete and byte-identical to a clean run
    m = Manifest(out / "manifest.jsonl")                        # every line valid JSON
    for rel, data in pub.items():
        rec = m.publisher_of(rel)
        assert rec is not None and rec["outputs"]["csv_sha256"] == hashlib.sha256(data).hexdigest()
        cert = json.loads((out / rec["outputs"]["certificate"]).read_text())
        assert cert["result"] == "PASSED"
    assert not (out / ".run.lock").exists()
    assert not [q for q in (out / ".staging").rglob("*") if q.is_file()]   # interrupted staging cleaned up
    assert not [p for p in out.rglob("*") if ".tmp-" in p.name]


@pytest.fixture(scope="module")
def clean_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("clean")
    root, specs = _tree(tmp)
    s, code = run(cfg(root, tmp / "out", specs, workers=2))
    assert code == 0 and set(statuses(s).values()) == {"published"}
    return _published(tmp / "out")


@pytest.mark.parametrize("mode, n", [("after_publish", 3), ("mid_move", 3), ("sigkill", 0)])
def test_interrupted_run_recovers(mode, n, tmp_path, clean_run):
    root, specs = _tree(tmp_path)
    out = tmp_path / "out"
    script = tmp_path / "crash_cli.py"
    script.write_text(CRASH.format(root=str(ROOT), mode=mode, n=n))
    p = _cli(script, root, specs, out, "r1")
    if mode == "sigkill":                                       # a real kill -9 while workers are converting
        deadline = time.time() + 60
        while time.time() < deadline and p.poll() is None and not list((out / ".staging").rglob("*.csv")):
            time.sleep(0.02)                                    # wait until conversion has started
        os.killpg(p.pid, signal.SIGKILL)                        # the runner and its worker processes
    rc = p.wait(timeout=120)
    assert rc != 0, p.stderr.read()
    assert (out / ".run.lock").exists()                         # the dead run's lock is left behind
    # whatever is visible after the crash is never a partial CSV: each published CSV equals the clean bytes
    for rel, data in _published(out).items():
        assert data == clean_run[rel], rel
    # the next run takes over the stale lock, recovers and finishes
    s, code = run(cfg(root, out, specs, workers=2, run_id="r2"))
    st = statuses(s)
    assert code == 0, s["files"]
    assert set(st.values()) <= {"published", "skipped"}
    _assert_consistent(out, clean_run)
    # and a third run has nothing left to do
    s3, code3 = run(cfg(root, out, specs, workers=2, run_id="r3"))
    assert code3 == 0 and set(statuses(s3).values()) == {"skipped"}


def test_manifest_ignores_a_crash_truncated_last_line_only(tmp_path):
    p = tmp_path / "manifest.jsonl"
    good = json.dumps({"source_rel": "a", "sha256": "x", "status": "published"})
    p.write_text(good + "\n" + '{"source_rel": "b", "sha', encoding="utf-8")
    m = Manifest(p)
    assert [r["source_rel"] for r in m.records] == ["a"] and m.truncated_tail
    m.add({"source_rel": "c", "sha256": "y", "status": "published"})
    assert [r["source_rel"] for r in Manifest(p).records] == ["a", "c"]
    p.write_text(good, encoding="utf-8")                            # complete record, newline not yet written
    Manifest(p).add({"source_rel": "d", "sha256": "z", "status": "published"})
    assert [r["source_rel"] for r in Manifest(p).records] == ["a", "d"]
    p.write_text('{"broken\n' + good + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="manifest damaged"):
        Manifest(p)
