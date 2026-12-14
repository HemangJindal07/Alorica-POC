"""
excel_general (engine side): edge cases, the fail-safe, and every Duration value in the F1 references.
"""

import csv
import io
from pathlib import Path

import pytest

from src.converter.convert import ConvertError, UnverifiedBranch, excel_general

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("value, expected", [
    (0, "0"), (0.0, "0"), (1, "1"), (1.0, "1"), (10.5, "10.5"), (24, "24"),
    (0.000277778, "0.000277778"),          # 1 hour = 1/3600 h; smallest verified-branch magnitude seen
    (0.000277777777777778, "0.000277778"),
    (0.0001, "0.0001"),                    # lower edge of the verified branch
    (0.167777777777778, "0.167777778"),
    (2.91944444444444, "2.919444444"),
    (12.3456789012345, "12.3456789"),
    (8.9275, "8.9275"),
    (0.0525, "0.0525"),
    (0.1234567895, "0.12345679"),          # half-up on the shortest repr: ...895 -> ...90 -> trailing zero dropped
    (123456.123456789, "123456.1235"),
    (9999999999.4, "9999999999"),          # just under 1e10, rounds down: verified
])
def test_excel_general_verified_branch(value, expected):
    assert excel_general(value) == expected
    assert len(excel_general(value)) <= 11


@pytest.mark.parametrize("value", [
    -1.5, -0.25, -1,                        # negatives
    0.00005, 0.0000999, 1e-9,               # 0 < |v| < 0.0001
    1e10, 1.5e11, 12345678901.5,            # >= 1e10
    9999999999.6,                           # rounds up to 1e10
])
def test_excel_general_unverified_branches_fail_safe(value):
    with pytest.raises(UnverifiedBranch):
        excel_general(value)


@pytest.mark.parametrize("value", ["1.5", None, True, float("nan"), float("inf")])
def test_excel_general_rejects_non_numbers(value):
    with pytest.raises(ConvertError):
        excel_general(value)


from tests.data import F1_DIR as RAW  # noqa: E402
REF = ROOT / "reference" / "Ally Verint Files Final"
PAIRS = [("Ally Verint Activities 112326.xlsx", "Ally Verint Export for Activities_20261123.csv"),
         ("Ally Verint Activities 112426.xlsx", "Ally Verint Export for Activities_20261124.csv")]


@pytest.mark.real_data
@pytest.mark.skipif(not (RAW.is_dir() and REF.is_dir()), reason="client data not present")
def test_every_reference_duration_reproduced():
    """Stored Total Time values (read with calamine, not the engine's reader) vs the reference Duration column."""
    from python_calamine import CalamineWorkbook

    total = 0
    for raw_name, ref_name in PAIRS:
        rows = CalamineWorkbook.from_path(str(RAW / raw_name)).get_sheet_by_index(0).to_python(skip_empty_area=False)
        stored = []
        for i, r in enumerate(rows):
            r = list(r) + [""] * 12
            if i > 7 and isinstance(r[3], (int, float)) and r[1] not in ("Totals:", "Records Merge Activity"):
                stored.append(r[8])
        ref = [row for row in csv.reader(io.StringIO((REF / ref_name).read_bytes().decode("utf-8-sig"), newline=""))][1:]
        durations = [row[4] for row in ref if any(row)]
        assert len(stored) == len(durations)
        mismatches = [(i, d) for i, (v, d) in enumerate(zip(stored, durations)) if excel_general(v) != d]
        assert mismatches == [], f"{len(mismatches)} mismatches, first at index {mismatches[0][0]}"
        total += len(durations)
    assert total == 5763
