"""
Large-file lane (Step 7 follow-up): files above batch.large_file_rows / large_file_bytes run one at a time, after
the normal files, each in a fresh process; above batch.hard_limit_rows they fail with reason too_large.
Synthetic files; the thresholds are lowered so small files exercise the lane.
"""

from __future__ import annotations

import json
import zipfile

import openpyxl

from src.batch.runner import run
from src.batch.size import classify, sheet_rows
from tests.test_batch import cfg, copy_specs, f3_file, statuses
from tests.test_engine_synthetic import F3Book

C = "Centene_Schedules_Raw_20260101"


def big_f3(path, agents=60):
    b = F3Book(); b.section()
    for a in range(agents):
        b.agent(1000 + a, f"Agent{a}, Test")
        b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    return b.save(path)


def _tree(tmp_path):
    d = tmp_path / "in" / C
    d.mkdir(parents=True)
    for i in range(1, 5):
        f3_file(d / f"Centene_Schedules_2026010{i}.xlsx", 100 + i)
    big_f3(d / "Centene_Schedules_20260109.xlsx")
    return tmp_path / "in", copy_specs(tmp_path, approved=("nice_agent_schedules",))


def test_large_file_runs_alone_after_the_others(tmp_path):
    root, specs = _tree(tmp_path)
    out = tmp_path / "out"
    s, code = run(cfg(root, out, specs, workers=4, large_file_rows=100, hard_limit_rows=10_000))
    assert code == 0 and set(statuses(s).values()) == {"published"}
    files = {r["rel"].split("/")[-1]: r for r in s["files"]}
    big = files.pop("Centene_Schedules_20260109.xlsx")
    assert big["lane"] == "large" and big["rows_estimate"] > 100
    assert all(r["lane"] == "normal" for r in files.values())
    # alone: it starts after every normal file ended, and nothing else runs meanwhile
    assert big["started"] >= max(r["ended"] for r in files.values())
    assert big["worker_pid"] not in {r["worker_pid"] for r in files.values()}          # fresh process
    lane = s["large_lane"]
    assert [x["rel"] for x in lane] == [f"{C}/Centene_Schedules_20260109.xlsx"] and lane[0]["peak_rss_mb"] > 0
    md = (out / "runs" / s["run_id"] / "summary.md").read_text()
    assert "## Large-file lane (1)" in md and "Centene_Schedules_20260109.xlsx" in md


def test_above_the_hard_limit_fails_too_large_with_reason(tmp_path):
    root, specs = _tree(tmp_path)
    out = tmp_path / "out"
    n = sheet_rows(root / C / "Centene_Schedules_20260109.xlsx")
    s, code = run(cfg(root, out, specs, workers=2, large_file_rows=100, hard_limit_rows=200))
    r = next(x for x in s["files"] if x["rel"].endswith("20260109.xlsx"))
    assert r["status"] == "failed" and r["failure_kind"] == "too_large" and code == 1
    assert r["reason"] == f"too_large: the workbook has about {n:,} rows " \
                          f"({(root / C / 'Centene_Schedules_20260109.xlsx').stat().st_size / 1e6:.1f} MB); " \
                          f"the limit is 200 rows (batch.hard_limit_rows)"
    folder = out / "failed/centene/_unknown_feed/Centene_Schedules_20260109"
    md = (folder / "reason.md").read_text()
    assert "## 1. File too large:" in md and f"about {n:,} rows" in md and "the limit is 200 rows" in md
    assert "Ask the client to split the export" in md and "batch.hard_limit_rows" in md
    assert json.loads((folder / "reason.json").read_text())["failure_kind"] == "too_large"
    assert not list(out.glob("centene/**/Centene_Schedules_20260109.csv"))         # never converted
    assert sum(v == "published" for v in statuses(s).values()) == 4                 # the others still publish


def test_size_probe(tmp_path):
    p = big_f3(tmp_path / "a.xlsx", agents=10)
    n = sheet_rows(p)
    assert n == openpyxl.load_workbook(p).active.max_row
    assert classify(p, p.stat().st_size, 10_000, 20_000_000, 50_000) == ("normal", n)
    assert classify(p, p.stat().st_size, 10, 20_000_000, 50_000) == ("large", n)
    assert classify(p, p.stat().st_size, 10_000, 100, 50_000) == ("large", n)          # by bytes
    assert classify(p, p.stat().st_size, 10, 100, 20) == ("too_large", n)
    # no <dimension> element: rows unknown, only the byte limit applies
    q = tmp_path / "nodim.xlsx"
    with zipfile.ZipFile(p) as zi, zipfile.ZipFile(q, "w") as zo:
        for it in zi.infolist():
            data = zi.read(it)
            if it.filename.startswith("xl/worksheets/"):
                import re
                data = re.sub(rb"<dimension[^>]*/>", b"", data)
            zo.writestr(it, data)
    assert sheet_rows(q) == n                                   # counted from the <row r=".."> tags instead
    from openpyxl import Workbook
    w = Workbook(write_only=True); ws = w.create_sheet()        # write-only writers omit <dimension>
    for i in range(3000):
        ws.append(["x", i])
    w.save(tmp_path / "wo.xlsx")
    assert sheet_rows(tmp_path / "wo.xlsx") == 3000
    empty = tmp_path / "empty.xlsx"; Workbook().save(empty)
    assert sheet_rows(empty) in (None, 1)
    bad = tmp_path / "bad.xlsx"; bad.write_bytes(b"PK\x03\x04 nope")
    assert sheet_rows(bad) is None
