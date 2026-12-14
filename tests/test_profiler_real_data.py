"""
Profiler acceptance on the real client data (Step 1).

Skipped automatically when Raw/ is absent (for example in CI). These tests
read client data locally and write only to pytest's tmp_path. They assert:

- the layout families and the trap counts recorded in docs/PLAN.md section 2
- that the redacted report contains no names or IDs
- that nothing under Raw/, source/ or reference/ changes (SHA-256 before/after)
"""

import hashlib
import os
import json
import re
from pathlib import Path

import pytest
from python_calamine import CalamineWorkbook  # independent reader for the PII token list

from src.profiler.profile import run

from tests.data import F2_FILES, RAW, REF, ROOT, SRC, approved_files, f2_in_raw, needs_raw

pytestmark = [pytest.mark.real_data, needs_raw]


def tree_hashes(*roots: Path) -> dict[str, str]:
    out = {}
    for root in roots:
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    out[os.path.relpath(p, ROOT)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def sensitive_tokens(org_parts: bool = True) -> set[str]:
    """Names, IDs and organisation names, read with calamine (not the profiler's reader).

    org_parts=False keeps full organisation names but not their single words: activity codes
    legitimately share words with organisation names (for example "Deposits").
    """
    toks: set[str] = set()

    def add_name(s: str, parts: bool = True) -> None:
        s = s.strip(" ()")
        if len(s) >= 3:
            toks.add(s)
        if parts:
            toks.update(w for w in re.split(r"[\s,.()]+", s) if len(w) >= 5 and w.isalpha())

    for f in RAW.rglob("*.xlsx"):
        for row in CalamineWorkbook.from_path(str(f)).get_sheet_by_index(0).to_python():
            for v in row:
                if not isinstance(v, str):
                    continue
                v = v.strip()
                if m := re.match(r"Employee:\s*(\S+)\s*\((.*)\)$", v):     # F2
                    toks.add(m.group(1)); add_name(m.group(2))
                elif m := re.match(r"(Employee|Supervisor|Manager|Organization):\s*(.+)$", v):
                    add_name(m.group(2), parts=org_parts or m.group(1) != "Organization")
                elif m := re.match(r"ID:\s*(\S+)", v):
                    toks.add(m.group(1))
                elif m := re.match(r"Agent:\s*(\S+)\s+(.+)$", v):          # F3
                    if len(m.group(1)) >= 3:
                        toks.add(m.group(1))
                    add_name(m.group(2))
    return toks


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    before = tree_hashes(RAW, SRC, REF)
    out = tmp_path_factory.mktemp("profile")
    roots = [r for r in (RAW, REF) if r.is_dir()]
    rep = run(roots, out, workers=4, show_values=False, rel_to=ROOT)
    after = tree_hashes(RAW, SRC, REF)
    return rep, out, before, after


def by_name(rep, fragment):
    return next(f for f in rep["files"] if fragment in f["path"])


def test_inputs_unchanged(report):
    _, _, before, after = report
    assert before and before == after


def test_three_families(report):
    rep = report[0]
    # the approved samples (name + SHA-256, tests/data.approved_files) and the F2 files; extra files in Raw/ ignored
    known = set(approved_files()) | set(F2_FILES)
    titles = {f["title"]: n for f in rep["families"]
              if (n := sum(1 for x in f["files"] if Path(x if isinstance(x, str) else x["path"]).name in known))}
    want = {"EMPLOYEE ACTIVITY ROLL UP": 2, "EMPLOYEE SCHEDULE BY AGENT ID": 4, "Agent Schedules": 3}
    if not f2_in_raw():
        want.pop("EMPLOYEE SCHEDULE BY AGENT ID")
    assert titles == want


def test_trap_counts_match_plan(report):
    rep = report[0]
    a = by_name(rep, "Activities 112326")
    s = a["sheets"][0]
    assert (s["fingerprint"]["header_row"], s["merged_count"], s["freeze_top_left"]) == (7, 11838, "A7")
    assert s["traps"]["precision_beyond_display"] == 6985
    assert s["traps"]["padded_strings"] == 942 and s["traps"]["empty_string_cells"] == 1
    shapes = {x["shape"]: x["count"] for x in s["row_shapes"]}
    assert shapes["B:'Employee:' H:'ID:'"] == 499 and shapes["B:'Totals:' D:NUM H:NUM I:NUM"] == 499
    assert shapes["B:TXT D:NUM H:NUM I:NUM"] == 2945

    if f2_in_raw():
        att = by_name(rep, "Attendance 111226")["sheets"][0]
        assert att["hidden_rows_empty"] == [47509] and att["hidden_rows_with_data"] == []
        assert att["merged_count"] == 137647 and att["traps"]["datetime_hidden_seconds"] == 642
        expected_seconds = {"Attendance 111326": 780, "Schedules 112426": 108, "Schedules 112526": 42}
        for frag, n in expected_seconds.items():
            assert by_name(rep, frag)["sheets"][0]["traps"]["datetime_hidden_seconds"] == n

    c = by_name(rep, "Centene_Schedules_20261123.xlsx")
    cs = c["sheets"][0]
    shapes = {x["shape"]: x["count"] for x in cs["row_shapes"]}
    assert shapes["B:'Agent:'"] == 1327 and shapes["HEADER(C D E F H K)"] == 1327
    assert shapes["C:DATE_TXT D:TXT"] == 118 and cs["traps"]["blank_rows"] == 2666
    assert [d["name"] for d in c["defined_names"] if d["broken_ref"]] == ["JR_PAGE_ANCHOR_0_1"]

    for f in rep["files"]:
        if f["kind"] == "workbook":
            assert f["date_system"] == "1900"
            for sh in f["sheets"]:
                assert sh["formula_count"] == 0 and sh["error_cells"] == []
                assert sh["hidden_rows_with_data"] == [] and sh["hidden_cols_with_data"] == []


def test_reference_csvs_profiled(report):
    rep = report[0]
    csvs = {Path(f["path"]).name: f for f in rep["files"] if f["kind"] == "csv"}
    if not csvs:
        pytest.skip("reference/ not present")
    for f in csvs.values():
        assert f["bom"] and f["encoding"].startswith("utf-8") and f["line_endings"]["lf_only"] == 0
        assert f["quoting"]["style"] == "minimal"
    act = csvs["Ally Verint Export for Activities_20261123.csv"]
    assert (act["data_rows"], act["trailing_empty_rows"], act["lines_total"]) == (2809, 2190, 5000)
    cen = csvs["Centene_Schedules_20261123.csv"]
    assert (cen["data_rows"], cen["trailing_empty_rows"]) == (7140, 0)


def test_redacted_report_has_no_names_or_ids(report):
    _, out, _, _ = report
    text = (out / "profile.md").read_text(encoding="utf-8") + (out / "profile.json").read_text(encoding="utf-8")
    # Purely numeric IDs shorter than 5 digits (some F3 agent IDs are 3-4 digits) cannot be told
    # apart from counts such as "210" or "1900" in the report, so they are skipped. Longer numeric
    # IDs, all alphanumeric IDs and all names/organisations are checked.
    toks = {t for t in sensitive_tokens() if not (t.isdigit() and len(t) < 5)}
    assert len(toks) > 1000  # sanity: the token list really was built
    leaks = sorted(t for t in toks if re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", text))
    assert leaks == [], f"{len(leaks)} sensitive tokens leaked, e.g. {leaks[:5]}"


def _leaks(text: str, toks: set[str]) -> list[str]:
    return sorted(t for t in toks if re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", text))


def test_client_findings_doc_has_no_names_or_ids():
    doc = ROOT / "docs" / "findings_reference_comparison.md"
    text = doc.read_text(encoding="utf-8")
    toks = {t for t in sensitive_tokens(org_parts=False) if not (t.isdigit() and len(t) < 5)}
    assert len(toks) > 1000
    leaks = _leaks(text, toks)
    assert leaks == [], f"{len(leaks)} sensitive tokens in the findings doc (not shown here)"
