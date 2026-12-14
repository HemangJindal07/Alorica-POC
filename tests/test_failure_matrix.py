"""
Failure-case matrix (Step 7, docs/testing.md): one synthetic batch run with one file per failure reason;
each file must end in the expected status and its reason.md must name the case in plain words.

EDL-level reasons (format, required, uniqueness, file rules, header) are covered value-by-value in
tests/test_edl.py::test_mutation_fails_with_exact_explanation_and_location; ledger tampering in
tests/test_validator_tamper.py; the lock in tests/test_batch.py. Set FAILURE_MATRIX_OUT=<folder> to keep the
generated reason.md files (the examples in docs/testing.md come from there; all data is synthetic).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import openpyxl
import pytest

from src.batch.runner import run
from tests.test_batch import cfg, copy_specs, f3_file, statuses
from tests.test_edl import _layout_changed_f3
from tests.test_engine_synthetic import ROWS, F3Book, f1_book, happy_f3

C, A = "Centene_Schedules_Raw_20260101", "Ally Verint Files Raw"


def _hidden_row_with_data(p):
    happy_f3(p)
    wb = openpyxl.load_workbook(p)
    wb.active.row_dimensions[10].hidden = True
    wb.save(p)


def _unknown(p):
    wb = openpyxl.Workbook()
    wb.active["A1"] = "QUARTERLY SUMMARY"
    wb.save(p)


def _unclassified(p):
    b = F3Book(); b.section(); b.agent(101, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.put(Z="Qx unexpected memo"); b.footer(); b.save(p)


def _bad_time(p):
    b = F3Book(); b.section(); b.agent(101, "Doe, Jane"); b.shift("Open", "9:00 AM", "13:00 PM"); b.footer(); b.save(p)


def _stray_footer(p):
    happy_f3(p)
    wb = openpyxl.load_workbook(p)
    ws = wb.active
    r = next(c.row for row in ws.iter_rows() for c in row if c.value == "Sort: Agent Name Asc")
    ws[f"K{r}"] = "stray"
    wb.save(p)


def _encrypted(p):
    ooxml = pytest.importorskip("msoffcrypto.format.ooxml")
    plain = p.with_name("plain.tmp.xlsx")
    happy_f3(plain)
    with open(plain, "rb") as fi, open(p, "wb") as fo:
        ooxml.OOXMLFile(fi).encrypt("secret", fo)
    plain.unlink()


def _f1_dated(p, day, rows=ROWS, **kw):
    f1_book(p, rows, **kw)
    wb = openpyxl.load_workbook(p)
    ws = wb.active
    ws["C3"], ws["C4"] = f"From:  01/{day}/2026 12:00 AM", f"To:  01/{day}/2026 11:59 PM"
    wb.save(p)


# id: (folder, file name, builder, expected status, expected failure_kind, words in reason.md)
CASES = {
    "pre-flight trap (hidden row with data)": (C, "Centene_Schedules_20260102.xlsx", _hidden_row_with_data,
                                               "failed", "conversion_error", ["hidden rows WITH data", "No CSV written"]),
    "unknown layout": (C, "Centene_Schedules_20260103.xlsx", _unknown, "needs_layout", None, ["Unknown layout"]),
    "layout changed": (C, "Centene_Schedules_20260104.xlsx", _layout_changed_f3, "needs_layout", None,
                       ["Layout changed", "missing column 'Scheduled Activity'"]),
    "unclassified row": (C, "Centene_Schedules_20260105.xlsx", _unclassified, "failed", "conversion_error",
                         ["no rule matches"]),
    "bad value (not a real time)": (C, "Centene_Schedules_20260106.xlsx", _bad_time, "failed", "conversion_error",
                                    ["K10"]),
    "leftover cell (excel_to_csv)": (C, "Centene_Schedules_20260107.xlsx", _stray_footer, "failed", "validation_failed",
                                     ["Leftover cell: neither in the CSV nor dropped by design", "value next to the noise row"]),
    "crash isolation (exception in one worker)": (C, "Centene_Schedules_20260108.xlsx", lambda p: f3_file(p, 808),
                                                  "failed", "exception", ["Unexpected program error"]),
    "unreadable file (corrupt .xlsx)": (C, "Centene_Schedules_20260109.xlsx",
                                        lambda p: p.write_bytes(b"PK\x03\x04 not really a workbook"),
                                        "failed", "unreadable", ["Workbook cannot be read"]),
    "unreadable file (password-protected)": (C, "Centene_Schedules_20260110.xlsx", _encrypted, "failed", "unreadable",
                                             ["Workbook cannot be read", "password"]),
    "unsupported file (.xls)": (C, "Centene_Schedules_20260111.xls", lambda p: p.write_bytes(b"\xd0\xcf\x11\xe0 old"),
                                "failed", "unsupported_format", ["File type not supported"]),
    "no client mapping": ("Unknown Client Folder", "Centene_Schedules_20260112.xlsx", lambda p: f3_file(p, 912),
                          "failed", "no_client_mapping", ["Folder belongs to no client"]),
    "totals mismatch": (A, "Ally Verint Activities 010226.xlsx",
                        lambda p: _f1_dated(p, "02", [("X-Rest", 0.5, 0), ("X-Meal", 0, 1.0)], total=[0.5, 1.0, 1.75]),
                        "failed", "conversion_error", ["Totals mismatch", "Excel cell I"]),
    "two values in one span": (A, "Ally Verint Activities 010326.xlsx",
                               lambda p: _f1_dated(p, "03", extra=lambda ws: ws.__setitem__("E10", 0.25)),
                               "failed", "conversion_error", ["second value in span"]),
    "excel_general fail-safe": (A, "Ally Verint Activities 010426.xlsx",
                                lambda p: _f1_dated(p, "04", [("X-Rest", 0.00005, 0)]),
                                "failed", "conversion_error", ["unverified branch"]),
    "output name collision": (A, "Ally Verint Activities 010626.xlsx",
                              lambda p: _f1_dated(p, "05", [("X-Rest", 0.25, 0)]),
                              "failed", "output_name_collision", ["Output name already used by another source"]),
}
GOOD = {(C, "Centene_Schedules_20260101.xlsx"): lambda p: f3_file(p, 101),
        (A, "Ally Verint Activities 010526.xlsx"): lambda p: _f1_dated(p, "05")}


@pytest.fixture(scope="module")
def matrix(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("matrix")
    root = tmp / "in"
    for (folder, name), build in list(GOOD.items()) + [((v[0], v[1]), v[2]) for v in CASES.values()]:
        (root / folder).mkdir(parents=True, exist_ok=True)
        build(root / folder / name)
    specs = copy_specs(tmp, approved=("nice_agent_schedules", "verint_activity_rollup"))
    os.environ["ALORICA_TEST_RAISE_ON"] = "20260108"          # injected crash in one worker (spawned children inherit)
    try:
        s, code = run(cfg(root, tmp / "out", specs, workers=4))
    finally:
        os.environ.pop("ALORICA_TEST_RAISE_ON", None)
    keep = os.environ.get("FAILURE_MATRIX_OUT")
    if keep:
        shutil.copytree(tmp / "out", keep, dirs_exist_ok=True)
    return s, code, tmp / "out"


def _reason_md(out: Path, folder: str, name: str, rec: dict) -> str:
    stem = Path(name).stem
    if rec["status"] == "needs_layout":
        return next(out.glob(f"needs_layout/*/{stem}.reason.md")).read_text(encoding="utf-8")
    return next(out.glob(f"failed/*/*/{stem}/reason.md")).read_text(encoding="utf-8")


def test_good_files_publish_alongside_failures(matrix):
    s, code, out = matrix
    st = statuses(s)
    for folder, name in GOOD:
        assert st[f"{folder}/{name}"] == "published"
    assert code == 1                                           # hard failures present


@pytest.mark.parametrize("case", list(CASES))
def test_failure_reason(case, matrix):
    s, _, out = matrix
    folder, name, _, status, kind, words = CASES[case]
    rec = next(r for r in s["files"] if r["rel"] == f"{folder}/{name}")
    assert rec["status"] == status, rec
    assert rec.get("failure_kind") == kind, rec
    md = _reason_md(out, folder, name, rec)
    assert md.startswith(f"# Why `{name}` was not published")
    for w in words:
        assert w in md, (w, md)
    assert "Suggested action:**" in md and "Where:**" in md


def test_reasons_describe_values_by_shape_only(matrix):
    """The bad cell values of the synthetic files never appear in reason.md / reason.json."""
    _, _, out = matrix
    texts = [p.read_text(encoding="utf-8") for p in out.rglob("reason.*")] + \
            [p.read_text(encoding="utf-8") for p in out.rglob("*.reason.md")]
    assert len(texts) >= len(CASES)
    for t in texts:
        for value in ("13:00 PM", "5e-05", "Qx unexpected memo", "Doe, Jane"):
            assert value not in t, value
