"""
Step 4 acceptance on real data (skipped without Raw/): convert (dry run) + validate every file.
F1/F3: PASSED. F2: 3 PASSED, Schedules 112526-120126 FAILED only on daily totals at E7013/I7013.
Validation is no slower than conversion. Raw/, source/ and reference/ are unchanged.
"""

import functools
import hashlib
import re
from pathlib import Path

import pytest

from src.converter.spec import load_all
from src.publish import convert_and_validate

from tests.data import F2_FILES, RAW, ROOT, f2_path, needs_f2, needs_raw

pytestmark = [pytest.mark.real_data, needs_raw]

@functools.cache
def TOKENS():
    from tests.test_profiler_real_data import sensitive_tokens
    return frozenset(t for t in sensitive_tokens() if not (t.isdigit() and len(t) < 5))


EXPECT = {
    "Ally Verint Activities 112326.xlsx": "PASSED", "Ally Verint Activities 112426.xlsx": "PASSED",
    "Centene_Schedules_20261123.xlsx": "PASSED", "Centene_Schedules_20261124.xlsx": "PASSED",
    "Centene_Schedules_20261125.xlsx": "PASSED",
    "Ally Verint Attendance 111226-112326.xlsx": "PASSED", "Ally Verint Attendance 111326-112426.xlsx": "PASSED",
    "Ally Verint Schedules 112426-113026.xlsx": "PASSED", "Ally Verint Schedules 112526-120126.xlsx": "FAILED",
}
TIMES: dict[str, tuple[float, float]] = {}


def tree_hash() -> str:
    h = hashlib.sha256()
    for root in (RAW, ROOT / "reference", ROOT / "source"):
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    h.update(str(p).encode() + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


@pytest.fixture(scope="module")
def before():
    return tree_hash()


@pytest.mark.parametrize("name", [pytest.param(n, marks=needs_f2) if n in F2_FILES else n for n in sorted(EXPECT)])
def test_convert_and_validate(name, tmp_path, before):
    src = f2_path(name) if name in F2_FILES else next(RAW.rglob(name))
    out = convert_and_validate(src, specs=load_all(), dry_run=True, out_root=tmp_path, run_id="v")
    cert = out.certificate
    TIMES[name] = (out.conversion.report["timing"]["total_s"], cert["timing"]["total_s"])
    assert cert["result"] == EXPECT[name], [c for c in cert["checks"] if c["status"] == "fail"]
    failing = [c for c in cert["checks"] if c["status"] == "fail"]
    if EXPECT[name] == "FAILED":
        assert [c["name"] for c in failing] == ["control_totals"]
        assert [(f["cell"], f["field"], f["report_value"], f["computed"]) for f in failing[0]["failures"]] == [
            ("E7013", "paid_hours", "8.00", 7.0), ("I7013", "total_hours", "9.00", 8.0)]
    assert Path(cert["_path"]).exists()
    text = Path(cert["_path"]).read_text(encoding="utf-8")
    leaks = [t for t in TOKENS() if re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", text)]
    assert leaks == [], f"{len(leaks)} names/IDs in the certificate (not shown)"


def test_timing_and_inputs(before):
    print("\nTIMING (seconds): convert | validate | file")
    for name, (c, v) in sorted(TIMES.items()):
        print(f"  {c:6.2f} | {v:6.2f} | {name}")
        assert v <= c, f"validation slower than conversion for {name}"
    assert tree_hash() == before
