"""
EDL conformance: the remaining file-rule and header failures (Step 7 coverage), on synthetic CSVs.
Complements the MUTATIONS table in test_edl.py.
"""

from __future__ import annotations

import pytest

from tests.test_edl import GOOD1, HDR1, NAME1, conform, csv_bytes

BOM = b"\xef\xbb\xbf"

CASES = {
    "impossible date in the file name": (lambda: csv_bytes(GOOD1), "Ally Verint Export for Activities_20261345.csv",
                                         "file_rule", "date in file name"),
    "bytes that are not UTF-8": (lambda: csv_bytes(GOOD1) + b"\xff\xfe", NAME1, "file_rule", "encoding"),
    "not valid CSV": (lambda: BOM + b'Date,"Name\r\n', NAME1, "file_rule", "CSV syntax"),
    "no final newline": (lambda: csv_bytes(GOOD1)[:-2], NAME1, "file_rule", "final newline"),
    "blank row inside the data": (lambda: csv_bytes(GOOD1[:1] + [[""] * 5] + GOOD1[1:]), NAME1, "file_rule", "blank row"),
    "empty file": (lambda: BOM, NAME1, "file_rule", "header row"),
    "column missing": (lambda: csv_bytes([r[:4] for r in GOOD1], header=HDR1[:4]), NAME1, "header", "column missing"),
    "unexpected column": (lambda: csv_bytes([r + ["x"] for r in GOOD1], header=HDR1 + ["Extra"]), NAME1,
                          "header", "unexpected column"),
}


@pytest.mark.parametrize("case", list(CASES))
def test_file_rule_and_header_failures(case):
    make, name, kind, what = CASES[case]
    r = conform(make(), name).result()
    assert r["status"] == "fail"
    assert any(f["kind"] == kind and f["what"] == what for f in r["failures"]), r["failures"][:5]
    for f in r["failures"]:
        assert f["expected"] and f["found"] and f["action"]          # every failure says expected / found / action
