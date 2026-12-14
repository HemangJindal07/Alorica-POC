"""
Engine behaviour on SYNTHETIC workbooks (no client data), built at test time and converted
with the real F1/F3 specs (same title and header labels, so the fingerprints match).
"""

import csv
import io
import json
from pathlib import Path

import openpyxl
import pytest

from src.converter.engine import convert_file
from src.converter.spec import SPECS_DIR, SpecNotRunnable, build_spec, load_spec
from tests.spec_util import draft_copies

DRAFTS = draft_copies()                 # draft spec FILES (the validator re-reads the same file)
F1 = load_spec(DRAFTS / "verint_activity_rollup.yaml")
F3 = load_spec(DRAFTS / "nice_agent_schedules.yaml")
HDR3 = {"C": "Date", "D": "Start", "E": "End", "F": "Scheduled Activity", "H": "Start", "K": "End"}
FOOTER = ["Report Parameters", "Report By: Agent", "Activity code description: Description",
          "Activity code icon: Standard", "New page after each agent: No", "Sort: Agent Name Asc",
          "Generation Date: 01/02/26 9:00 AM", "NICE Workforce Management"]


# --------------------------------------------------------------------------- builders

class F3Book:
    def __init__(self):
        self.wb = openpyxl.Workbook()
        self.ws = self.wb.active
        self.r = 1

    def put(self, **cells):
        for col, v in cells.items():
            self.ws[f"{col}{self.r}"] = v
        self.r += 1
        return self.r - 1

    def blank(self, n=1):
        self.r += n

    def section(self):
        self.blank()
        self.put(B="Agent Schedules")
        self.blank(2)
        self.put(B="Date Range: 01/01/26 - 01/01/26")

    def agent(self, aid, name, header=True):
        r = self.put(B=f"Agent: {aid} {name}")
        if header:
            self.blank()
            self.put(**HDR3)
            self.blank()
        return r

    def shift(self, act, s, e, date="01/01/26", ss="9:00 AM", se="5:00 PM"):
        return self.put(C=date, D=ss, E=se, G=act, H=s, K=e)

    def act(self, act, s, e):
        return self.put(G=act, H=s, K=e)

    def footer(self):
        for line in FOOTER:
            self.put(B=line)

    def save(self, path):
        self.wb.save(path)
        return path


def run(path, tmp_path, spec=F3, dry_run=True):
    return convert_file(path, spec=spec, dry_run=dry_run, out_root=tmp_path / "out", run_id="t")


def read_csv(p: Path):
    return list(csv.reader(io.StringIO(p.read_bytes().decode("utf-8-sig"), newline="")))


def read_map(p: Path):
    return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"), newline="")))


def happy_f3(path):
    b = F3Book()
    b.section()
    b.agent(101, "Doe, Jane")
    b.shift("Open", "9:00 AM", "12:00 PM")
    b.act("Train, phase 1\nroom 2", "12:00 PM", "1:00 PM")   # comma + newline -> quoted
    b.act("Open", "1:00 PM", "1:00 PM")                       # End == Start -> warning
    b.agent(101, "Doe, Jane")                                  # continuation (same key, has rows)
    b.act("Open", "1:00 PM", "5:00 PM")         # same minute as the zero-length activity above (EDL key holds)
    b.agent(101, "Doe, Jane")                                  # repeat_of_previous orphan (no rows, next differs)
    b.agent(202, "Roe, Rick")                                  # before_same_key orphan
    b.agent(202, "Roe, Rick")
    b.shift("Night", "10:00 PM", "6:00 AM", ss="10:00 PM", se="6:00 AM")  # overnight
    b.agent(303, "Poe, Pat")
    b.put(C="01/01/26", D="Off")                               # Off row -> excluded
    b.footer()
    return b.save(path)


# --------------------------------------------------------------------------- happy path

def test_f3_happy_path(tmp_path):
    res = run(happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert res.status == "ok", res.report["errors"]
    rep = res.report
    rows = read_csv(res.csv_path)
    assert rows[0] == F3.raw["csv"]["header"]
    assert rows[1:] == [
        ["01/01/26", "101", " Doe, Jane", "09:00", "17:00", "Open", "09:00", "12:00"],       # 24-hour (EDL v2)
        ["01/01/26", "101", " Doe, Jane", "09:00", "17:00", "Train, phase 1\nroom 2", "12:00", "13:00"],
        ["01/01/26", "101", " Doe, Jane", "09:00", "17:00", "Open", "13:00", "13:00"],
        ["01/01/26", "101", " Doe, Jane", "09:00", "17:00", "Open", "13:00", "17:00"],
        ["01/01/26", "202", " Roe, Rick", "22:00", "06:00", "Night", "22:00", "06:00"],
    ]
    raw = res.csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and raw.endswith(b"\r\n")
    assert b'"Train, phase 1\nroom 2"' in raw            # minimal quoting kept the newline inside quotes
    agent = rep["levels"]["agent"]
    assert (agent["headers"], agent["new_blocks"], agent["continuations"], agent["orphans"]) == (6, 3, 1, 2)
    assert agent["orphan_subtypes"] == {"repeat_of_previous": 1, "before_same_key": 1}
    assert agent["reconciles"]
    assert rep["rule_counts"]["day_off"] == 1
    checks = {c["name"]: c for c in rep["checks"]}
    assert checks["activity_time_order"]["status"] == "warn"
    w = checks["activity_time_order"]["warnings"][0]
    assert w["problem"] == "End == Start" and w["start"] == "1:00 PM" and w["cells"] == ["H12", "K12"]
    assert checks["activity_time_order"]["details"]["overnight_rows"] == 1
    assert rep["warnings"]                                   # listed in the report, not an error
    # source map: fill-down points at the ORIGINAL cell; continuation rows say so
    sm = read_map(res.sourcemap_path)
    assert len(sm) == 5 * 8
    date_cells = [(m["csv_row"], m["excel_cell"], m["origin"]) for m in sm if m["csv_col"] == "Date"]
    assert date_cells[:4] == [("1", "C10", "span"), ("2", "C10", "fill_down"), ("3", "C10", "fill_down"),
                              ("4", "C10", "continuation_fill")]
    name_map = [m for m in sm if m["csv_col"] == "Agent Name"][0]
    assert (name_map["origin"], name_map["rule"], name_map["capture_group"]) == ("field", "agent_header", "agent_name")


def test_determinism(tmp_path):
    p = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    a = convert_file(p, spec=F3, dry_run=True, out_root=tmp_path / "o1", run_id="a")
    b = convert_file(p, spec=F3, dry_run=True, out_root=tmp_path / "o2", run_id="b")
    assert a.csv_path.read_bytes() == b.csv_path.read_bytes()
    assert a.sourcemap_path.read_bytes() == b.sourcemap_path.read_bytes()


# --------------------------------------------------------------------------- failures (no CSV)

def assert_failed(res, fragment):
    assert res.status == "error", res.report.get("errors")
    assert res.csv_path is None
    assert not [p for p in res.report_path.parent.parent.parent.parent.rglob("*.csv")
                if not p.name.endswith(".rowledger.csv")], "a data CSV was written"
    assert any(fragment in e for e in res.report["errors"]) or any(
        fragment in json.dumps(c) for c in res.report["checks"] if c["status"] == "fail"), res.report["errors"]


def test_non_adjacent_same_key_is_a_new_block_and_fails_distinct(tmp_path):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.agent(202, "Roe, Rick"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.agent(101, "Doe, Jane"); b.act("Open", "5:00 PM", "6:00 PM")
    b.footer()
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, "agent_blocks_are_distinct")
    assert res.report["levels"]["agent"]["new_blocks"] == 3


def test_empty_new_agent_block_is_an_error(tmp_path):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane")
    b.agent(202, "Roe, Rick"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, "empty agent block")


def test_bad_time_text_fails_with_cell(tmp_path):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane")
    b.shift("Open", "9:00 AM", "13:00 PM")                    # matches the shape, not a real 12h time
    b.footer()
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, "K10")


def test_unclassified_row(tmp_path):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.put(Z="stray note")
    b.footer()
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, "row 11: no rule matches")
    assert res.report["unclassified_rows"] == [11]


def test_unknown_layout_goes_to_needs_layout(tmp_path):
    b = F3Book(); b.blank(); b.put(B="Agent Schedules v2"); b.agent(101, "Doe, Jane")
    b.shift("Open", "9:00 AM", "5:00 PM")
    p = b.save(tmp_path / "Centene_Schedules_20260101.xlsx")
    res = convert_file(p, specs=[F1, F3], dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "needs_layout" and res.csv_path is None
    assert res.report_path.parts[-3] == "needs_layout" and res.report_path.exists()


def test_draft_spec_cannot_publish(tmp_path):
    p = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    with pytest.raises(SpecNotRunnable):
        run(p, tmp_path, dry_run=False)
    assert not (tmp_path / "out").exists() or not [p for p in (tmp_path / "out").rglob("*.csv")
                                                   if not p.name.endswith(".rowledger.csv")]


def test_hidden_row_with_data_fails_hidden_empty_is_listed(tmp_path):
    p = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    wb = openpyxl.load_workbook(p)
    ws = wb.active
    ws.row_dimensions[200].hidden = True                      # empty
    wb.save(p)
    ok = run(p, tmp_path / "first")
    assert ok.status == "ok" and ok.report["traps"]["hidden_rows_empty"] == [200]
    ws.row_dimensions[10].hidden = True                       # a data row
    wb.save(p)
    assert_failed(run(p, tmp_path / "second"), "hidden rows WITH data")


# --------------------------------------------------------------------------- F1 synthetic

def f1_book(path, rows, total=None, extra=None):
    wb = openpyxl.Workbook(); ws = wb.active
    ws["B1"] = "EMPLOYEE ACTIVITY ROLL UP"
    ws["C3"] = "From:  01/01/2026 12:00 AM"; ws["G3"] = "Filter By:  All"
    ws["C4"] = "To:  01/01/2026 11:59 PM"; ws["G4"] = "Time Zone:  (GMT-06:00) Central Time (US & Canada)"
    for col, lab in zip("BDHI", ["Activity", "Paid Time (Hours)", "Unpaid Time (Hours)", "Total Time (Hours)"]):
        ws[f"{col}7"] = lab
    ws["B8"] = "Employee: Doe, Jane  "; ws["H8"] = "ID: QX7ZK9"
    ws["B9"] = "Supervisor: Roe, Rick  "
    r = 10
    sums = [0.0, 0.0, 0.0]
    for act, paid, unpaid in rows:
        ws[f"B{r}"], ws[f"D{r}"], ws[f"H{r}"], ws[f"I{r}"] = act, paid, unpaid, paid + unpaid
        sums = [sums[0] + paid, sums[1] + unpaid, sums[2] + paid + unpaid]
        r += 1
    if extra:
        extra(ws)
    t = total or sums
    ws[f"B{r}"], ws[f"D{r}"], ws[f"H{r}"], ws[f"I{r}"] = "Totals:", *t
    wb.save(path)
    return path


ROWS = [("X-Rest", 0.498333333333333, 0), ("X-Meal", 0, 1.00027777777778),
        ("Records Merge Activity", 0, 0.0941666666666667)]


def test_f1_happy_path_excludes_records_merge_but_totals_include_it(tmp_path):
    res = run(f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS), tmp_path, spec=F1)
    assert res.status == "ok", res.report["errors"]
    assert res.csv_path.name == "Ally Verint Export for Activities_20260101.csv"
    assert read_csv(res.csv_path)[1:] == [["01/01/2026", "Doe, Jane", "QX7ZK9", "X-Rest", "0.498333333"],
                                          ["01/01/2026", "Doe, Jane", "QX7ZK9", "X-Meal", "1.000277778"]]
    assert res.report["rule_counts"]["records_merge_activity"] == 1
    assert {c["name"]: c["status"] for c in res.report["checks"]}["block_totals_match"] == "pass"


def test_f1_totals_mismatch(tmp_path):
    res = run(f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS, total=[0.5, 1.1, 1.6]), tmp_path, spec=F1)
    assert_failed(res, "block_totals_match")
    fail = next(c for c in res.report["checks"] if c["name"] == "block_totals_match")["failures"][0]
    assert fail["cell"] == "D13"


def test_f1_two_values_in_one_span_on_a_data_row(tmp_path):
    res = run(f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS,
                      extra=lambda ws: ws.__setitem__("E10", 0.25)), tmp_path, spec=F1)
    assert_failed(res, "second value in span 'Paid Time (Hours)#1'")


def test_f1_excel_general_unverified_branch_fails_with_cell(tmp_path):
    rows = [("X-Rest", 0.00005, 0)]
    res = run(f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", rows), tmp_path, spec=F1)
    assert_failed(res, "cell I10")
    assert any("unverified branch" in e for e in res.report["errors"])


def test_engine_does_not_import_validator():
    import ast
    for p in (Path(__file__).resolve().parent.parent / "src" / "converter").glob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not any(n.startswith("src.validator") or n == "validator" for n in names), p.name


# --------------------------------------------------------------------------- orphan boundaries (Step 4 tightening)

def test_repeat_header_followed_by_section_header_is_an_error(tmp_path):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM")
    r = b.agent(101, "Doe, Jane")                     # repeat with no rows, then a NEW SECTION
    b.footer(); b.section()
    b.agent(202, "Roe, Rick"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, f"row {r}: empty agent block")


def test_repeat_header_at_end_of_file_is_an_error(tmp_path):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM")
    r = b.agent(101, "Doe, Jane", header=False)       # last row of the file
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, f"row {r}: empty agent block")


def test_repeat_needs_the_preceding_block_to_be_the_same_key(tmp_path):
    b = F3Book(); b.section()
    b.agent(202, "Roe, Rick"); b.shift("Open", "9:00 AM", "5:00 PM")
    r1 = b.agent(101, "Doe, Jane")                    # before_same_key orphan
    r2 = b.agent(101, "Doe, Jane")                    # preceding REAL block is 202 -> not a repeat -> error
    b.agent(303, "Poe, Pat"); b.shift("Open", "9:00 AM", "5:00 PM")
    b.footer()
    res = run(b.save(tmp_path / "Centene_Schedules_20260101.xlsx"), tmp_path)
    assert_failed(res, f"row {r2}: empty agent block")
    assert res.report["levels"]["agent"]["orphan_rows"] == [r1]


def test_row_ledger_has_every_non_empty_row_once(tmp_path):
    p = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    res = run(p, tmp_path)
    led = read_map(res.report_path.with_name(res.csv_path.stem + ".rowledger.csv"))
    ws = openpyxl.load_workbook(p).active
    non_empty = sorted({c.row for row in ws.iter_rows() for c in row if c.value not in (None, "")})
    assert [int(e["excel_row"]) for e in led] == non_empty
    subtypes = {int(e["excel_row"]): e["subtype"] for e in led if e["rule_kind"] == "block_start"}
    assert sorted(subtypes.values()) == sorted(["new", "new", "new", "new", "continuation",
                                                 "orphan:repeat_of_previous", "orphan:before_same_key"])
    e = next(e for e in led if e["rule_name"] == "activity_row")
    assert e["cells_consumed"] == "G10 H10 K10" and e["level"] == "agent" and e["block_key"] == "101"
    assert res.report["levels"]["agent"]["page_break_diagnostic"]["note"].startswith("the sheet has no <rowBreaks>")
