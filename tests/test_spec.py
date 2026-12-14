"""
Step 2: spec schema, cross-checks and status gate.

- The three specs load and validate.
- One bad example per rule type / cross-check is rejected with a clear message.
- draft and blocked specs are refused for publishing, allowed in a dry run.
- Rule names are unique per spec.
- (Real data, skipped without Raw/) every row of every raw file matches a rule, with the
  per-rule counts from the profiler census, and every capturing rule's regexes match.
"""

import copy
from pathlib import Path

import pytest
import yaml

from tests.spec_util import draft_doc

from src.converter.reader import iter_rows
from src.converter.spec import SPECS_DIR, SpecError, SpecNotRunnable, build_spec, load_all, load_spec

ROOT = Path(__file__).resolve().parent.parent
F1 = SPECS_DIR / "verint_activity_rollup.yaml"
F2 = SPECS_DIR / "verint_schedule_by_agent.yaml"
F3 = SPECS_DIR / "nice_agent_schedules.yaml"


def doc(path: Path) -> dict:
    return draft_doc(path)            # draft copy, whatever the real file's status


def rule(d: dict, name: str) -> dict:
    return next(r for r in d["rows"] if r["name"] == name)


def check(d: dict, name: str) -> dict:
    return next(c for c in d["checks"] if c["name"] == name)


# --------------------------------------------------------------------------- good specs

def test_all_three_specs_load():
    all_ = load_all()
    specs = {s.name: s for s in all_}
    built = {s.name for s in all_ if (s.raw.get("drafted_by") or {}).get("path") == "rules"}
    assert set(specs) - built == {"verint_activity_rollup", "verint_schedule_by_agent", "nice_agent_schedules"}
    assert all(s.status in ("draft", "approved", "retired") for s in all_ if s.name in built)   # Layout Builder
    assert specs["verint_activity_rollup"].status in ("draft", "approved")     # the person approves the real files
    assert specs["nice_agent_schedules"].status in ("draft", "approved")
    assert specs["verint_schedule_by_agent"].status == "blocked"


def test_spans_follow_header_positions():
    s = load_spec(F3)
    got = {k: (v.first_col, v.last_col) for k, v in s.spans.items()}
    assert got == {"Date#1": (3, 3), "Start#1": (4, 4), "End#1": (5, 5),
                   "Scheduled Activity#1": (6, 7), "Start#2": (8, 10), "End#2": (11, 12)}


@pytest.mark.parametrize("path", [F1, F2, F3], ids=lambda p: p.stem)
def test_rule_names_unique_per_spec(path):
    d = doc(path)
    names = [r["name"] for r in d["rows"]]
    names += [lv["name"] for lv in d["context"]["levels"]]
    names += [lv["orphan"]["name"] for lv in d["context"]["levels"] if "orphan" in lv]
    names += [c["name"] for c in d["checks"]] + [f["name"] for f in d["feeds"]]
    assert len(names) == len(set(names)), [n for n in names if names.count(n) > 1]


@pytest.mark.parametrize("path", [F1, F3], ids=lambda p: p.stem)
def test_every_output_column_declares_conversion(path):
    for col in doc(path)["output"]["columns"]:
        assert "convert" in col, col["name"]


# --------------------------------------------------------------------------- status gate

def test_draft_refused_for_publish_allowed_in_dry_run():
    s = build_spec(doc(F1), str(F1))
    with pytest.raises(SpecNotRunnable, match="DRAFT"):
        s.ensure_runnable(dry_run=False)
    s.ensure_runnable(dry_run=True)


def test_blocked_refused_for_publish_lists_open_items_allowed_in_dry_run():
    s = load_spec(F2)
    with pytest.raises(SpecNotRunnable, match=r"BLOCKED.*Q19a"):
        s.ensure_runnable(dry_run=False)
    s.ensure_runnable(dry_run=True)


def test_approved_may_publish():
    d = doc(F1)
    d["status"] = "approved"
    d["approval"] = {"approved_by": "Test Approver", "approved_on": "2026-12-02", "edl_version": 1}
    build_spec(d).ensure_runnable(dry_run=False)
    d["approval"].pop("edl_version")                     # approval that predates the EDL link: re-approval needed
    with pytest.raises(SpecNotRunnable, match="needs re-approval"):
        build_spec(d).ensure_runnable(dry_run=False)


# --------------------------------------------------------------------------- bad examples

def _drop_captures(d):
    rule(d, "report_from").pop("captures")


def _remove_data_rule(d):
    d["rows"] = [r for r in d["rows"] if r["kind"] != "data"]


BAD = {
    # rule types
    "noise without when": (F1, lambda d: rule(d, "blank").pop("when"), "'when' is a required property"),
    "noise with captures": (F1, lambda d: rule(d, "blank").update(captures=[{"col": "B", "regex": "(?P<x>.)"}]), "schema: at rows/0"),
    "report_field without captures": (F1, _drop_captures, "'captures' is a required property"),
    "block_start without level": (F1, lambda d: rule(d, "employee_header").pop("level"), "'level' is a required property"),
    "block_field unknown level": (F1, lambda d: rule(d, "supervisor_line").update(level="team"), "unknown level 'team'"),
    "column_header without repeats": (F1, lambda d: rule(d, "column_header").pop("repeats"), "'repeats' is a required property"),
    "column_header not matches_header": (F1, lambda d: rule(d, "column_header").update(when={"col": "B", "equals": "Activity"}), "must use when: {matches_header: true}"),
    "exclude without data_like": (F1, lambda d: rule(d, "records_merge_activity").pop("data_like"), "'data_like' is a required property"),
    "totals without level": (F1, lambda d: rule(d, "block_totals").pop("level"), "'level' is a required property"),
    "data rule missing": (F1, _remove_data_rule, "no rule of kind 'data'"),
    "unknown rule kind": (F1, lambda d: rule(d, "blank").update(kind="comment"), "'comment' is not one of"),
    "bad column letter": (F1, lambda d: rule(d, "report_title").update(when={"col": "b1", "equals": "x"}), "schema: at rows/1/when"),
    # regexes and names
    "condition regex does not compile": (F1, lambda d: rule(d, "report_from").update(when={"col": "C", "regex": "^From:(.*$"}), "cannot compile"),
    "capture without named group": (F1, lambda d: rule(d, "supervisor_line").update(captures=[{"col": "B", "regex": "^Supervisor:.*$"}]), "no named group"),
    "duplicate rule name": (F1, lambda d: rule(d, "supervisor_line").update(name="blank"), "'blank' is used twice"),
    "check name clashes with rule": (F1, lambda d: check(d, "employee_blocks_are_distinct").update(name="activity_row"), "is used twice"),
    # output columns
    "output span unknown": (F1, lambda d: d["output"]["columns"][3].update(source={"span": "Activities"}), "no header span 'Activities#1'"),
    "span occurrence out of range": (F1, lambda d: d["output"]["columns"][3].update(source={"span": "Activity", "occurrence": 2}), "no header span 'Activity#2'"),
    "output field not captured": (F1, lambda d: d["output"]["columns"][1].update(source={"field": "employee_fullname"}), "'employee_fullname' is not captured"),
    "unknown conversion": (F1, lambda d: d["output"]["columns"][0].update(convert="iso_date"), "schema: at output"),
    "conversion missing": (F1, lambda d: d["output"]["columns"][0].pop("convert"), "schema: at output"),
    "excel_general fail-safe disabled": (F1, lambda d: d["output"]["columns"][4]["convert"]["excel_general"].update(fail_on_unverified_branch=False), "schema: at output"),
    "fill_down unknown level": (F3, lambda d: d["output"]["columns"][0].update(fill_down="shift"), "fill_down level 'shift' unknown"),
    "bad strptime pattern": (F1, lambda d: d["output"]["columns"][0]["validate"].update(strptime="%Q"), "bad strptime pattern"),
    # csv
    "csv header differs from output": (F1, lambda d: d["csv"].update(header=["Date", "Name", "AgentID", "Activity", "Duration"]), "must equal the output column names"),
    "csv bad line ending": (F1, lambda d: d["csv"].update(line_ending="cr"), "schema: at csv"),
    "csv padding not int": (F1, lambda d: d["csv"].update(pad_to_lines="5000"), "schema: at csv"),
    # status
    "blocked without blocked_by": (F2, lambda d: d.pop("blocked_by"), "'blocked_by' is a required property"),
    "approved without approver": (F1, lambda d: d.update(status="approved"), "schema: at approval/approved_by"),
    "draft without output": (F1, lambda d: d.update(output=None), "schema: at output"),
    # context levels
    "level start_rule not block_start": (F1, lambda d: d["context"]["levels"][0].update(start_rule="supervisor_line"), "must be a block_start rule"),
    "level key not captured": (F2, lambda d: d["context"]["levels"][1].update(key=["organization", "employee_id"]), "key field 'employee_id' is not captured"),
    "ordinal mixed with fields": (F3, lambda d: d["context"]["levels"][0].update(key=["#ordinal", "section_title"]), "'#ordinal' must be the only key field"),
    "time_order bad on_equal": (F3, lambda d: check(d, "activity_time_order").update(on_equal="ignore"), "schema: at checks/0"),
    "time_order old fail_on_equal": (F3, lambda d: check(d, "activity_time_order").update(fail_on_equal=True), "schema: at checks/0"),
    "bad continuation": (F3, lambda d: d["context"]["levels"][1].update(continuation="any_same_key"), "schema: at context"),
    # checks
    "totals_rule is not a totals rule": (F1, lambda d: check(d, "block_totals_match").update(totals_rule="activity_row"), "must name a 'totals' row rule"),
    "include_excluded not an exclude rule": (F1, lambda d: check(d, "block_totals_match").update(include_excluded=["activity_row"]), "is not an 'exclude' row rule"),
    "include_excluded not data_like": (F3, lambda d: d["checks"].insert(0, {"name": "x_totals", "kind": "block_totals", "totals_rule": "agent_header", "level": "agent", "sum": ["Start#2"], "include_excluded": ["day_off"], "tolerance": 0.1}), "must be data_like"),
    "row_sum term unknown": (F1, lambda d: check(d, "paid_plus_unpaid_equals_total").update(terms=["Paid Time (Hours)", "Unpaid"]), "no header span 'Unpaid'"),
    "text_totals field unknown": (F2, lambda d: check(d, "daily_totals_match")["items"][0].update(field="paid"), "'paid' is not captured"),
    "check kind unknown": (F1, lambda d: d["checks"].append({"name": "z", "kind": "magic"}), "schema: at checks/4"),
    "check extra property": (F1, lambda d: check(d, "paid_plus_unpaid_equals_total").update(tolerence=1), "schema: at checks/1"),
    # fingerprint, feeds, references
    "header labels/cols mismatch": (F1, lambda d: d["fingerprint"].update(header_cols=["B", "D", "H"]), "4 header_labels but 3 header_cols"),
    "header cols out of order": (F1, lambda d: d["fingerprint"].update(header_cols=["B", "H", "D", "I"]), "strictly left to right"),
    "feed regex does not compile": (F1, lambda d: d["feeds"][0].update(filename_regex="^Ally (\\d{6}.xlsx$"), "cannot compile"),
    "feed template unknown placeholder": (F1, lambda d: d["feeds"][0]["output_filename"].update(template="X_{day}.csv"), "placeholder {day}"),
    "golden reference expecting diagnostic": (F3, lambda d: d["references"]["files"][0].update(expect="diagnostic"), "golden reference must expect identity"),
}


@pytest.mark.parametrize("case", sorted(BAD), ids=str)
def test_bad_spec_rejected_with_clear_message(case):
    path, mutate, expected = BAD[case]
    d = copy.deepcopy(doc(path))
    mutate(d)
    with pytest.raises(SpecError) as exc:
        build_spec(d, f"{path.name}[{case}]")
    assert expected in str(exc.value), str(exc.value)


# --------------------------------------------------------------------------- real data

from tests.data import RAW, f2_path, needs_f2, needs_raw  # noqa: E402

CENSUS = {
    "Ally Verint Files Raw/Ally Verint Activities 112326.xlsx": (F1, {
        "blank": 3, "report_title": 1, "report_from": 1, "report_to": 1, "column_header": 1,
        "employee_header": 499, "supervisor_line": 499, "block_totals": 499,
        "records_merge_activity": 136, "activity_row": 2809}),
    "Ally Verint Files Raw/Ally Verint Activities 112426.xlsx": (F1, {
        "records_merge_activity": 157, "activity_row": 2954}),
    "Ally Verint Files Raw/Ally Verint Attendance 111226-112326.xlsx": (F2, {
        "blank": 4, "report_title": 1, "report_from": 1, "report_to": 1, "day_boundaries": 1,
        "column_header": 1, "organization_header": 8, "employee_header": 615, "day_header": 4845,
        "daily_totals": 4845, "activity_row": 37187}),
    "Ally Verint Files Raw/Ally Verint Schedules 112526-120126.xlsx": (F2, {"daily_totals": 2944}),
    "Centene_Schedules_Raw_20261124/Centene_Schedules_20261123.xlsx": (F3, {
        "blank": 2666, "section_title": 4, "date_range": 4, "generation_date": 4, "section_footer": 28,
        "repeated_column_header": 1327, "agent_header": 1327, "day_off": 118, "activity_row": 7140}),
    "Centene_Schedules_Raw_20261124/Centene_Schedules_20261124.xlsx": (F3, {"day_off": 108, "activity_row": 7377}),
    "Centene_Schedules_Raw_20261124/Centene_Schedules_20261125.xlsx": (F3, {"day_off": 129, "activity_row": 6941}),
}


@pytest.mark.real_data
@needs_raw
@pytest.mark.parametrize("rel", [pytest.param(r, marks=needs_f2) if CENSUS[r][0] == F2 else r for r in sorted(CENSUS)],
                         ids=lambda r: Path(r).stem)
def test_every_real_row_matches_a_rule(rel):
    spec_path, expected = CENSUS[rel]
    src = f2_path(Path(rel).name) if spec_path == F2 else RAW / rel
    s = load_spec(spec_path)
    empty_str = s.raw.get("parsing", {}).get("empty_string_is_empty", False)
    counts: dict[str, int] = {}
    unmatched, bad_capture = [], []
    for r, cells in iter_rows(src):
        row = {c.col: c.value for c in cells if not (empty_str and c.value == "")}
        rule_ = s.match_rule(row)
        if rule_ is None:
            unmatched.append(r)
            continue
        counts[rule_["name"]] = counts.get(rule_["name"], 0) + 1
        if rule_["_captures"] and s.capture(rule_, row) is None:
            bad_capture.append((r, rule_["name"]))
    assert unmatched == [], f"{len(unmatched)} unclassified rows, first {unmatched[:5]}"
    assert bad_capture == [], f"captures failed: {bad_capture[:5]}"
    for name, n in expected.items():
        assert counts.get(name, 0) == n, (name, counts.get(name, 0), n)


def test_time_order_on_equal_defaults_to_warn():
    d = doc(F3)
    c = check(d, "activity_time_order")
    assert c["on_equal"] == "warn"
    c.pop("on_equal")
    build_spec(d)  # optional; the engine treats a missing on_equal as warn


def test_f3_section_key_is_ordinal_and_title_is_a_field():
    s = load_spec(F3)
    lv = s.raw["context"]["levels"][0]
    assert lv["key"] == ["#ordinal"] and "section_title" in s.fields
