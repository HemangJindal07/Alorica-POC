"""
Step 3 acceptance on the real client data (skipped when Raw/ is absent).

Outputs go to pytest's tmp_path, never to the repo. Asserts:
1. F3: 3 files byte-identical to the references.
2. F1: 2 files identical to the references after their trailing empty rows (2,190 / 2,045).
3. F2 (blocked spec): dry-run parses all 4 files, counts equal the census, Daily Totals pass on 3
   and fail on Schedules 112526-120126 at row 7013 with the exact numbers; no CSV written.
4. Source map covers every CSV cell; every mapped Excel cell is non-empty (read with calamine).
5. Determinism: two runs give identical CSV and source map bytes.
7. Timing targets: F1 < 1 s, F3 < 2 s, largest F2 < 15 s.
8. Raw/, source/ and reference/ unchanged.
"""

import csv
import hashlib
import os
import io
import re
from pathlib import Path

import pytest

from src.converter.compare import compare_bytes
from src.converter.engine import convert_file
from src.converter.spec import SPECS_DIR, load_spec

from tests.data import RAW, REF, ROOT, f2_path, has_f2, needs_f2, needs_ref

pytestmark = [pytest.mark.real_data, needs_ref]

F1 = SPECS_DIR / "verint_activity_rollup.yaml"
F2 = SPECS_DIR / "verint_schedule_by_agent.yaml"
F3 = SPECS_DIR / "nice_agent_schedules.yaml"
TIMINGS: dict[str, float] = {}


def tree_hash() -> str:
    h = hashlib.sha256()
    for root in (RAW, REF, ROOT / "source"):
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    h.update(os.path.relpath(p, ROOT).encode() + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


@pytest.fixture(scope="module")
def before_hash():
    return tree_hash()


def run(spec_path, raw_rel, out, run_id="r1"):
    spec = load_spec(spec_path)
    src = f2_path(Path(raw_rel).name) if spec_path == F2 else RAW / raw_rel
    res = convert_file(src, spec=spec, dry_run=True, out_root=out, run_id=run_id)
    TIMINGS[Path(raw_rel).name] = res.report["timing"]["total_s"]
    return res


def cell_values(xlsx: Path) -> dict[str, object]:
    from python_calamine import CalamineWorkbook
    from openpyxl.utils import get_column_letter
    rows = CalamineWorkbook.from_path(str(xlsx)).get_sheet_by_index(0).to_python(skip_empty_area=False)
    return {f"{get_column_letter(c + 1)}{r + 1}": v for r, row in enumerate(rows) for c, v in enumerate(row)
            if v not in (None, "")}


def check_sourcemap(res, xlsx: Path):
    rows = list(csv.reader(io.StringIO(res.csv_path.read_bytes().decode("utf-8-sig"), newline="")))
    sm = list(csv.DictReader(io.StringIO(res.sourcemap_path.read_text(encoding="utf-8"), newline="")))
    non_empty = sum(1 for r in rows[1:] for v in r if v != "")
    assert len(sm) == non_empty, "source map does not cover every non-empty CSV cell"
    keys = {(int(m["csv_row"]), m["csv_col"]) for m in sm}
    assert len(keys) == len(sm), "duplicate source map entries"
    cells = cell_values(xlsx)
    missing = [m["excel_cell"] for m in sm if m["excel_cell"] not in cells]
    assert missing == [], f"{len(missing)} mapped cells are empty in the source, e.g. {missing[:3]}"
    assert {m["origin"] for m in sm} <= {"span", "field", "fill_down", "continuation_fill"}


F3_FILES = ["Centene_Schedules_20261123", "Centene_Schedules_20261124", "Centene_Schedules_20261125"]


@pytest.mark.parametrize("stem", F3_FILES)
def test_f3_byte_identical(stem, tmp_path, before_hash):
    res = run(F3, f"Centene_Schedules_Raw_20261124/{stem}.xlsx", tmp_path)
    assert res.status == "ok", res.report["errors"][:5]
    ref = (REF / "Centene_Schedules_Final_20261124" / f"{stem}.csv").read_bytes()
    cmp = compare_bytes(res.csv_path.read_bytes(), ref)
    declared = [d["column"] for d in load_spec(F3).raw["references"].get("declared_changes", [])]
    if declared:            # F3 v3 / EDL v2: the four time columns are 24-hour; everything else byte-identical
        assert {d["column"] for d in cmp["differences"] if "column" in d} <= set(declared), cmp
        from src.validator.checks import reference_compare
        from src.validator.spec_data import load as vload
        fails, changed = reference_compare(res.csv_path.read_bytes(), ref, vload(str(F3)), declared)
        assert fails == [] and set(changed) == set(declared), fails[:3]
    else:
        assert cmp["summary"] == "IDENTICAL", cmp
    a = res.report["levels"]["agent"]
    assert a["reconciles"] and a["keys_in_more_than_one_block"] == 0
    check_sourcemap(res, RAW / "Centene_Schedules_Raw_20261124" / f"{stem}.xlsx")


@pytest.mark.parametrize("raw_name, ref_name, pad", [
    ("Ally Verint Activities 112326.xlsx", "Ally Verint Export for Activities_20261123.csv", 2190),
    ("Ally Verint Activities 112426.xlsx", "Ally Verint Export for Activities_20261124.csv", 2045),
])
def test_f1_identical_after_reference_padding(raw_name, ref_name, pad, tmp_path):
    res = run(F1, f"Ally Verint Files Raw/{raw_name}", tmp_path)
    assert res.status == "ok", res.report["errors"][:5]
    assert res.csv_path.name == ref_name
    cmp = compare_bytes(res.csv_path.read_bytes(), (REF / "Ally Verint Files Final" / ref_name).read_bytes())
    assert cmp["identical"] and cmp["trailing_empty_rows_in_reference"] == pad, cmp
    check_sourcemap(res, RAW / "Ally Verint Files Raw" / raw_name)


F2_CENSUS = {
    "Ally Verint Attendance 111226-112326.xlsx": ("parsed", 37187, 4845, 615),
    "Ally Verint Attendance 111326-112426.xlsx": ("parsed", 37673, 4893, 615),
    "Ally Verint Schedules 112426-113026.xlsx": ("parsed", 21997, 2976, 579),
    "Ally Verint Schedules 112526-120126.xlsx": ("error", 21685, 2944, 579),
}


@needs_f2
@pytest.mark.parametrize("name", sorted(F2_CENSUS))
def test_f2_blocked_dry_run_parses_fully(name, tmp_path):
    status, activities, days, employees = F2_CENSUS[name]
    res = run(F2, f"Ally Verint Files Raw/{name}", tmp_path)
    rep = res.report
    assert res.status == status
    assert rep["rows_read"] == rep["rows_accounted_by_rules"] and rep["unclassified_rows"] == []
    assert rep["rule_counts"]["activity_row"] == activities
    assert rep["rule_counts"]["daily_totals"] == days == rep["rule_counts"]["day_header"]
    assert rep["levels"]["employee"]["new_blocks"] == employees
    assert rep["levels"]["organization"]["new_blocks"] == 8
    assert not [p for p in tmp_path.rglob("*.csv") if not p.name.endswith((".rowledger.csv", ".sourcemap.csv"))], \
        "a blocked spec must not write a data CSV"
    dt_check = next(c for c in rep["checks"] if c["name"] == "daily_totals_match")
    if status == "parsed":
        assert dt_check["status"] == "pass" and dt_check["evaluated"] == days
    else:
        assert dt_check["failures"] == [
            {"cell": "E7013", "field": "paid_hours", "report_value": "8.00", "computed": 7.0, "block_start_row": 7005},
            {"cell": "I7013", "field": "total_hours", "report_value": "9.00", "computed": 8.0, "block_start_row": 7005},
        ]
        assert rep["errors"] == ["checks failed: ['daily_totals_match']"]


def test_determinism_real(tmp_path):
    for spec, rel in ((F3, "Centene_Schedules_Raw_20261124/Centene_Schedules_20261123.xlsx"),
                      (F1, "Ally Verint Files Raw/Ally Verint Activities 112326.xlsx")):
        a = run(spec, rel, tmp_path / "a", "a")
        b = run(spec, rel, tmp_path / "b", "b")
        assert a.csv_path.read_bytes() == b.csv_path.read_bytes()
        assert a.sourcemap_path.read_bytes() == b.sourcemap_path.read_bytes()


def test_timing_targets_and_inputs_unchanged(tmp_path, before_hash):
    run(F1, "Ally Verint Files Raw/Ally Verint Activities 112426.xlsx", tmp_path, "t")
    run(F3, "Centene_Schedules_Raw_20261124/Centene_Schedules_20261124.xlsx", tmp_path, "t")
    if has_f2():
        run(F2, "Ally Verint Files Raw/Ally Verint Attendance 111326-112426.xlsx", tmp_path, "t")
    print("\nTIMING (convert, seconds):")
    for k, v in sorted(TIMINGS.items()):
        print(f"  {v:6.2f}  {k}")
    assert TIMINGS["Ally Verint Activities 112426.xlsx"] < 1.0
    assert TIMINGS["Centene_Schedules_20261124.xlsx"] < 2.0
    if has_f2():
        assert TIMINGS["Ally Verint Attendance 111326-112426.xlsx"] < 15.0
    assert tree_hash() == before_hash
