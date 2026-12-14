"""
Step 6b: EDL templates. Schema + loader, derivation from data, spec <-> EDL link, approval tied to the EDL
version, validator edl_conformance (mutations fail with the exact explanation and location), plain-English
reason files, export. Synthetic CSVs only, except the real-data tests (skipped without Raw/).
"""

import copy
import csv
import io
import re
import shutil
from pathlib import Path

import openpyxl
import pytest
import yaml

from src.batch import explain
from src.batch.approve import ApprovalRefused, approve
from src.batch.runner import run
from src.converter.spec import SpecError, build_spec, load_spec
from src.edl.derive import derive_column, name_pattern, structure_pattern, uniqueness
from src.edl.export import export, to_markdown
from src.edl.template import EdlError, approval_state, build_edl, link_problems, load_edl
from src.validator.checks import Chk
from src.validator.edl_check import check_edl
from tests.spec_util import draft_doc
from tests.data import approved_tree
from tests.test_batch import RAW, cfg, copy_specs, f3_file, statuses, tree_hash
from tests.test_engine_synthetic import f1_book

ROOT = Path(__file__).resolve().parent.parent
SPECS = ROOT / "config" / "specs"
F1E, F3E = load_edl("ally_activities"), load_edl("centene_agent_schedules")       # the real templates
HDR1 = ["Date", "Name", "Agent ID", "Activity", "Duration"]
HDR3 = ["Date", "Agent ID", "Agent Name", "Schedule Start", "Schedule End", "Activity", "Actual Start", "Actual End"]
ACT = ["X-Rest", "X-Meal", "Open"]                  # synthetic allowed values for the test copies


def edl_copies(base: Path, status="inferred", on_violation=None, values=True) -> tuple:
    """Copies of the real templates in `base`, with SYNTHETIC local allowed-value lists (unless values=False);
    status/on_violation applied to every observed rule (confirmed needs confirmed_by/on)."""
    (base / "local").mkdir(parents=True, exist_ok=True)
    out = []
    for e in (F1E, F3E):
        d = copy.deepcopy(e.doc)
        d["identity"]["status"] = status
        if status == "confirmed":
            d["identity"].update(confirmed_by="Client Person", confirmed_on="2026-12-10")
        for c in d["columns"]:
            for r in c.get("observed", {}).values():
                r["on_violation"] = on_violation
        p = base / f"{e.name}.yaml"
        p.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
        if values:
            (base / "local" / f"{e.name}.values.yaml").write_text(
                yaml.safe_dump({"template": e.name, "columns": {"Activity": ACT}}), encoding="utf-8")
        out.append(load_edl(p))
    return tuple(out)


import tempfile  # noqa: E402

F1T, F3T = edl_copies(Path(tempfile.mkdtemp(prefix="edl_t_")))


def csv_bytes(rows, header=HDR1, bom=True, eol="\r\n", pad=0) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator=eol)
    w.writerow(header)
    w.writerows(rows)
    buf.write(("," * (len(header) - 1) + eol) * pad)
    return (b"\xef\xbb\xbf" if bom else b"") + buf.getvalue().encode("utf-8")


GOOD1 = [["01/15/2026", "Doe, Jane", "JDOE01", ACT[0], "1.25"],
         ["01/15/2026", "Doe, Jane", "JDOE01", ACT[1], "0.5"],
         ["01/15/2026", "Roe, Rick", "RROE02", ACT[0], "2"]]
NAME1 = "Ally Verint Export for Activities_20260115.csv"
GOOD3 = [["01/15/26", "101", " Doe, Jane", "09:00", "17:00", "Open", "13:00", "13:00"],    # zero-length (24-hour,
         ["01/15/26", "101", " Doe, Jane", "09:00", "17:00", "Open", "13:00", "17:00"],    # same minute  EDL v2)
         ["01/15/26", "202", " Roe, Rick", "22:00", "06:00", "X-Rest", "22:00", "06:00"]]
NAME3 = "Centene_Schedules_20260115.csv"


def conform(data: bytes, name=NAME1, edl=None):
    c = Chk("edl_conformance")
    check_edl(c, data, name, edl or F1T)
    return c


# --------------------------------------------------------------------------- templates and schema

def test_both_templates_validate_and_link_to_their_specs():
    for e, spec, v in ((F1E, "verint_activity_rollup", 1), (F3E, "nice_agent_schedules", 2)):   # F3 v2: 24-hour
        assert e.version == v and e.doc["identity"]["status"] == "inferred"
        assert e.doc["identity"]["confirmed_by"] is None
        s = load_spec(SPECS / f"{spec}.yaml")                     # strict: link problems would raise
        assert s.edl.name == e.name and s.edl_problems == []
        assert [c["name"] for c in s.raw["output"]["columns"]] == e.column_names
    f2 = load_spec(SPECS / "verint_schedule_by_agent.yaml")
    assert f2.status == "blocked" and f2.edl is None               # F2 unchanged


def _obs(d, i):
    return d["columns"][i]["observed"]


BAD_EDL = {
    "date without format": (lambda d: d["columns"][0].pop("format"), "needs 'format'"),
    "bad pattern": (lambda d: _obs(d, 2)["pattern"].update(rule="^[A-Z"), "bad observed pattern"),
    "unknown uniqueness column": (lambda d: d["checks"]["uniqueness_key"].update(columns=["Agent", "Activity"]),
                                  "unknown columns ['Agent']"),
    "example does not match": (lambda d: d["columns"][2].update(example="toolong123"), "does not match the observed pattern"),
    "confirmed without who": (lambda d: d["identity"].update(status="confirmed"), "needs confirmed_by"),
    "confirmed without on_violation": (lambda d: d["identity"].update(status="confirmed", confirmed_by="C",
                                                                     confirmed_on="2026-12-10"),
                                       "observed rule 'pattern' needs on_violation warn or fail"),
    "extra property": (lambda d: d["file"].update(sep=";"), "schema: at /file"),
    "allowed values on a date": (lambda d: _obs(d, 0).update(allowed_values={"values_file": "x", "count": 1,
                                                                             "on_violation": None}),
                                 "allowed_values only"),
    "values listed in the template": (lambda d: _obs(d, 3)["allowed_values"].update(values=["A"]), "schema: at /columns/3"),
}


@pytest.mark.parametrize("case", sorted(BAD_EDL))
def test_bad_template_rejected_with_clear_message(case):
    d = copy.deepcopy(F1E.doc)
    mutate, msg = BAD_EDL[case]
    mutate(d)
    with pytest.raises(EdlError) as exc:
        build_edl(d, case)
    assert msg in str(exc.value), str(exc.value)


# --------------------------------------------------------------------------- derivation

def test_derivation_rules_on_synthetic_values():
    col, ev = derive_column("Date", ["01/15/2026", "12/01/2026"])
    assert (col["type"], col["format"]) == ("date", "%m/%d/%Y")                         # structural
    assert col["observed"]["pattern"]["rule"] == r"^\d{2}/\d{2}/\d{4}$"                  # observed (zero padding)
    assert col["observed"]["pattern"]["on_violation"] is None
    col, _ = derive_column("Start", ["9:00 AM"] * 10 + ["12:30 PM"] * 10)
    assert (col["type"], col["format_human"]) == ("time", "h:mm AM/PM")
    assert col["observed"]["pattern"]["rule"] == r"^\d{1,2}:\d{2} (AM|PM)$"
    col, _ = derive_column("Agent ID", ["AB12CD", "9XYZZZ"])              # different structures: classes + length
    assert col["type"] == "id" and col["observed"]["pattern"]["rule"] == "^[0-9A-Z]{6}$"
    assert col["observed"]["pattern"]["words"] == "6 characters: digits and capital letters"
    assert structure_pattern(["AB12", "XY9"]) == r"^[A-Z]{2}\d{1,2}$"      # few samples: no over-fitted alternatives
    col, ev = derive_column("Duration", ["1.25", "0.498333333", "2"])
    assert col["type"] == "number" and col["observed"]["number"]["rule"] == {"min": 0, "max_chars": 11, "max_decimals": 9}
    col, _ = derive_column("Agent Name", [" Doe, Jane", " Roe, Rick"])
    assert col["type"] == "text" and col["observed"]["pattern"]["rule"] == r"^ \S(.*\S)?$"
    col, ev = derive_column("Activity", ["Rest"] * 30 + ["Meal"] * 30)
    assert col["_values"] == ["Meal", "Rest"] and col["observed"]["allowed_values"]["count"] == 2
    assert "values" not in col["observed"]["allowed_values"]               # the list never goes into the template
    col, _ = derive_column("Note", ["a", ""])
    assert col["required"] is False
    assert structure_pattern(["123", "45678"]) == r"^\d{3,5}$"
    pat, date, _ = name_pattern(["X_20260101.csv", "X_20260102.csv"])
    assert pat == r"^X_(?P<date>\d{8})\.csv$" and date["format"] == "%Y%m%d"
    rows = {"name": "f", "rows": [["1", "a"], ["1", "a"], ["2", "a"]]}
    u = uniqueness([rows], ["ID", "X"], ["ID", "X"])
    assert not u["holds"] and u["broken"][0]["duplicate_rows"] == 1


@pytest.mark.real_data
@pytest.mark.skipif(not (ROOT / "output" / "ally" / "activities").is_dir() or not RAW.is_dir(),
                    reason="certified outputs not present")
def test_committed_templates_equal_a_fresh_derivation(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("derive_edl", ROOT / "scripts" / "derive_edl.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    from src.edl.derive import derive
    for name, c in m.TEMPLATES.items():
        sdoc = yaml.safe_load((SPECS / f"{c['spec']}.yaml").read_text())
        refdir = ROOT / sdoc["references"]["dir"]
        doc, rep = derive({**c, "name": name}, sdoc, m._csvs(ROOT / c["ours"]),
                          [refdir / f["reference"] for f in sdoc["references"]["files"]])
        assert rep["problems"] == []
        committed = load_edl(name).doc
        assert doc["columns"] == committed["columns"] and doc["file"] == committed["file"]
        assert doc["checks"] == committed["checks"] and doc["rows"] == committed["rows"]
        local = ROOT / "config" / "edl" / "local" / f"{name}.values.yaml"
        if local.exists():
            assert yaml.safe_load(local.read_text())["columns"] == rep["local_values"]


# --------------------------------------------------------------------------- spec <-> EDL link

def _f1_doc():
    return draft_doc(SPECS / "verint_activity_rollup.yaml")


def test_spec_output_must_equal_edl_columns_and_file_rules():
    d = _f1_doc()
    d["output"]["columns"][4]["name"] = "Hours"
    d["csv"]["header"][4] = "Hours"
    d["checks"][3]["fields"][4] = "Hours"
    with pytest.raises(SpecError) as exc:
        build_spec(d, str(SPECS / "verint_activity_rollup.yaml"))
    assert "EDL column 'Duration' cannot be filled" in str(exc.value)
    assert "spec output column 'Hours' is not in EDL ally_activities v1" in str(exc.value)
    d = _f1_doc()
    d["output"]["columns"][3], d["output"]["columns"][4] = d["output"]["columns"][4], d["output"]["columns"][3]
    d["csv"]["header"] = [c["name"] for c in d["output"]["columns"]]
    with pytest.raises(SpecError, match="order"):
        build_spec(d, str(SPECS / "verint_activity_rollup.yaml"))
    d = _f1_doc()
    d["csv"]["bom"] = False
    with pytest.raises(SpecError, match=r"csv.bom: spec says False, EDL ally_activities says True"):
        build_spec(d, str(SPECS / "verint_activity_rollup.yaml"))
    d = _f1_doc()
    d["checks"] = [c for c in d["checks"] if c["kind"] != "row_sum"]
    with pytest.raises(SpecError, match="needs a spec check of kind 'row_sum'"):
        build_spec(d, str(SPECS / "verint_activity_rollup.yaml"))
    d = _f1_doc()
    d["edl"] = "no_such_template"
    with pytest.raises(SpecError, match="not found"):
        build_spec(d, str(SPECS / "verint_activity_rollup.yaml"))
    # batch mode keeps the problems on the spec instead of raising
    d = _f1_doc()
    d["output"]["columns"][4]["name"] = "Hours"
    d["csv"]["header"][4] = "Hours"
    d["checks"][3]["fields"][4] = "Hours"
    s = build_spec(d, str(SPECS / "verint_activity_rollup.yaml"), tolerate_edl_mismatch=True)
    assert any("cannot be filled" in p for p in s.edl_problems)


def test_approval_follows_the_edl_version():
    d = _f1_doc()
    d["status"], d["approval"] = "approved", {"approved_by": "A", "approved_on": "2026-01-01", "edl_version": 1}
    assert approval_state(d, F1E) == ("approved", "")
    d["approval"]["edl_version"] = None
    st, note = approval_state(d, F1E)
    assert st == "draft" and "approved before it was linked" in note
    e2 = copy.deepcopy(F1E.doc)
    e2["identity"]["version"] = 2
    d["approval"]["edl_version"] = 1
    st, note = approval_state(d, build_edl(e2))
    assert st == "draft" and "approved for EDL ally_activities v1, the EDL is now v2" in note


# --------------------------------------------------------------------------- edl_conformance mutations

def test_good_synthetic_csv_conforms():
    c = conform(csv_bytes(GOOD1), NAME1, F1T)
    r = c.result()
    assert r["status"] == "pass", r["failures"]
    assert r["details"]["uniqueness_key"]["duplicates"] == 0


def _swap(rows, i, j, v):
    rows = copy.deepcopy(rows)
    rows[i][j] = v
    return rows


MUTATIONS = {
    # case: (csv bytes, file name, (kind, what), where subset, words that must be in reason.md)
    "rename a column": (lambda: csv_bytes(GOOD1, header=HDR1[:4] + ["Hours"]), NAME1,
                        ("header", "column renamed"), {"column": "Duration", "col_letter": "E", "line": 1},
                        ["Expected:** Duration", "Found:** Hours", "CSV line 1, column Duration (E)"]),
    "reorder columns": (lambda: csv_bytes([r[:3] + [r[4], r[3]] for r in GOOD1], header=HDR1[:3] + ["Duration", "Activity"]),
                        NAME1, ("header", "columns reordered"), {"line": 1, "col_letter": "D, E"},
                        ["order Date, Name, Agent ID, Activity, Duration", "order Date, Name, Agent ID, Duration, Activity"]),
    "wrong date format in one cell": (lambda: csv_bytes(_swap(GOOD1, 1, 0, "2026-01-15")), NAME1,
                                      ("format", "Date not in the EDL format"),
                                      {"line": 3, "row": 2, "column": "Date", "col_letter": "A"},
                                      ["MM/DD/YYYY", "shaped '9999-99-99'", "CSV line 3, data row 2, column Date (A)"]),
    "empty required value": (lambda: csv_bytes(_swap(GOOD1, 2, 2, "")), NAME1,
                             ("required", "required value empty"), {"line": 4, "row": 3, "column": "Agent ID", "col_letter": "C"},
                             ["Required value empty", "Found:** empty", "column Agent ID (C)"]),
    "Duration not a number": (lambda: csv_bytes(_swap(GOOD1, 0, 4, "1h15")), NAME1,
                              ("format", "Duration not in the EDL format"), {"line": 2, "row": 1, "column": "Duration", "col_letter": "E"},
                              ["shaped '9x99'", "column Duration (E)"]),
    "duplicate uniqueness key": (lambda: csv_bytes(GOOD1 + [GOOD1[0]]), NAME1,
                                 ("uniqueness", "uniqueness key repeated"), {"line": 5, "row": 4, "first_row": 1, "first_line": 2},
                                 ["Uniqueness broken", "rows 1 and 4 (lines 2 and 5)", "Agent ID + Activity"]),
    "BOM removed": (lambda: csv_bytes(GOOD1, bom=False), NAME1, ("file_rule", "BOM"), {"file": NAME1, "byte": 0},
                    ["File rule mismatch", "UTF-8 BOM (EF BB BF)", "Found:** no BOM"]),
    "wrong file name": (lambda: csv_bytes(GOOD1), "Ally Activities 2026-01-15.csv", ("file_rule", "file name"),
                        {"file": "Ally Activities 2026-01-15.csv"},
                        ["Found:** Ally Activities 2026-01-15.csv", "Ally Verint Export for Activities_20260115.csv"]),
    "LF line endings": (lambda: csv_bytes(GOOD1, eol="\n"), NAME1, ("file_rule", "line endings"), {"line": 1},
                        ["CRLF"]),
    "padding rows": (lambda: csv_bytes(GOOD1, pad=3), NAME1, ("file_rule", "padding"), {"line": 5},
                     ["3 empty rows at the end"]),
    "excluded row present": (lambda: csv_bytes(GOOD1 + [["01/15/2026", "Doe, Jane", "JDOE01", "Records Merge Activity", "0.1"]]),
                             NAME1, ("excluded_row", "excluded row type records_merge_activity present"),
                             {"line": 5, "row": 4, "column": "Activity"}, ["Excluded row type present"]),
}


@pytest.mark.parametrize("case", list(MUTATIONS))
def test_mutation_fails_with_exact_explanation_and_location(case):
    make, name, (kind, what), where, words = MUTATIONS[case]
    c = conform(make(), name)
    r = c.result()
    assert r["status"] == "fail"
    hit = [f for f in r["failures"] if f["kind"] == kind and f["what"] == what]
    assert hit, r["failures"]
    assert where.items() <= hit[0]["where"].items(), hit[0]["where"]
    cert = {"checks": [r]}
    md = explain.render_md({"source_name": "x.xlsx", "status": "failed", "failure_kind": "validation_failed"},
                           explain.from_certificate(cert))
    for w in words:
        assert w in md, (w, md)
    assert "Suggested action:**" in md
    # no client values in a redacted explanation: the bad value is described by its shape only
    if case == "wrong date format in one cell":
        assert "2026-01-15" not in md


def _row1(**kw):
    r = dict(zip(HDR1, GOOD1[0]))
    r.update(kw)
    return [r[h] for h in HDR1]


def _row3(**kw):
    r = dict(zip(HDR3, GOOD3[0]))
    r.update({"Actual Start": "14:00", "Actual End": "15:00"}, **kw)
    return [r[h] for h in HDR3]


def test_good_synthetic_f3_conforms_including_zero_length_then_same_minute():
    r = conform(csv_bytes(GOOD3, header=HDR3), NAME3, F3T).result()
    assert r["status"] == "pass", r["failures"] + r["warnings"]


def test_truly_duplicated_f3_row_still_fails():
    r = conform(csv_bytes(GOOD3 + [GOOD3[1]], header=HDR3), NAME3, F3T).result()
    hit = [f for f in r["failures"] if f["kind"] == "uniqueness"]
    assert r["status"] == "fail" and hit[0]["where"]["first_row"] == 2 and hit[0]["where"]["row"] == 4
    assert hit[0]["where"]["column"] == "Agent ID + Activity + Actual Start + Actual End"


OBSERVED = {
    # case: (edl index, rows builder, header, file name, rule kind, column)
    "7-character F1 Agent ID": (0, lambda: GOOD1 + [_row1(**{"Agent ID": "JDOE012", "Activity": ACT[1]})], HDR1, NAME1,
                                "observed_pattern", "Agent ID"),
    "F3 Agent Name without the leading space": (1, lambda: GOOD3 + [_row3(**{"Agent Name": "Poe, Pat"})], HDR3, NAME3,
                                                "observed_pattern", "Agent Name"),
    "new Activity value": (0, lambda: GOOD1 + [_row1(Activity="X-Brand New Thing")], HDR1, NAME1,
                           "observed_allowed_values", "Activity"),
}


@pytest.mark.parametrize("case", list(OBSERVED))
def test_observed_rule_warns_while_inferred_and_fails_once_confirmed(case, tmp_path):
    k, rows, hdr, name, kind, col = OBSERVED[case]
    data = csv_bytes(rows(), header=hdr)
    # inferred: PASS with ONE warning per column and rule, with count and first location
    r = conform(data, name, (F1T, F3T)[k]).result()
    assert r["status"] == "warn" and r["failure_count"] == 0, r["failures"]
    w = [x for x in r["warnings"] if x["kind"] == kind]
    assert len(w) == 1 and w[0]["count"] == 1 and w[0]["where"]["column"] == col and w[0]["where"]["line"] == len(rows()) + 1
    assert "warning while the EDL is inferred" in w[0]["action"]
    # confirmed with on_violation: warn -> still a warning
    r = conform(data, name, edl_copies(tmp_path / "w", "confirmed", "warn")[k]).result()
    assert r["status"] == "warn"
    # confirmed with on_violation: fail -> FAIL, with location
    r = conform(data, name, edl_copies(tmp_path / "f", "confirmed", "fail")[k]).result()
    hit = [f for f in r["failures"] if f["kind"] == kind]
    assert r["status"] == "fail" and hit[0]["where"]["column"] == col and hit[0]["where"]["row"] == len(rows())
    if case == "new Activity value":
        assert "X-Brand New Thing" in hit[0]["found"]


def test_many_observed_violations_are_one_warning_with_a_count():
    rows = GOOD1 + [_row1(**{"Agent ID": f"JDOE0{i}X", "Activity": ACT[i % 2]}) for i in range(10, 17)]
    r = conform(csv_bytes(rows)).result()
    w = [x for x in r["warnings"] if x["kind"] == "observed_pattern"]
    assert len(w) == 1 and w[0]["count"] == 7 and w[0]["where"]["row"] == 4 and "7 value(s) differ" in w[0]["found"]
    assert r["details"]["observed_warnings"] == {"Agent ID:pattern": 7}


def test_missing_local_values_file_skips_the_check_with_a_warning(tmp_path):
    f1, _ = edl_copies(tmp_path, values=False)
    r = conform(csv_bytes(GOOD1 + [_row1(Activity="Anything At All")]), NAME1, f1).result()
    assert r["status"] == "warn" and r["failure_count"] == 0
    assert [x["kind"] for x in r["warnings"]] == ["values_file_missing"]
    assert "not found (local, git-ignored); check skipped" in r["warnings"][0]["found"]


def test_no_client_activity_names_in_tracked_files():
    """Allowed-value lists are client vocabulary: only in config/edl/local/ (git-ignored). Distinctive names
    (with a hyphen, digit, several words or 12+ characters) must not appear in any file git would track.
    Plain single English words (e.g. Lunch, Open) cannot be banned from code and are skipped (reported)."""
    import subprocess
    local = ROOT / "config" / "edl" / "local"
    vals = set()
    for p in local.glob("*.values.yaml"):
        for v in yaml.safe_load(p.read_text(encoding="utf-8"))["columns"].values():
            vals.update(v)
    if not vals:
        pytest.skip("no local values files on this machine")
    ignored = subprocess.run(["git", "check-ignore", "-q", str(local / "x.values.yaml")], cwd=ROOT).returncode == 0
    assert ignored, "config/edl/local/ must be git-ignored"
    distinctive = {v for v in vals if re.search(r"[^A-Za-z]", v) or len(v) >= 12}
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True,
                           text=True).stdout.split("\n")
    hits = []
    for f in files:
        p = ROOT / f
        if not f or not p.is_file() or p.suffix in (".xlsx", ".png", ".jpg", ".pdf"):
            continue
        try:
            t = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        n = sum(1 for v in distinctive if re.search(r"(?<![\w-])" + re.escape(v) + r"(?![\w-])", t))
        if n:
            hits.append(f"{f}: {n} name(s)")
    print(f"\nactivity-name grep: {len(distinctive)} distinctive names checked, {len(vals) - len(distinctive)} plain "
          f"words skipped, {len(files)} files")
    assert hits == []
    # the exported docs and the templates hold counts, never the lists
    for p in list((ROOT / "docs" / "edl").glob("*.md")) + list((ROOT / "config" / "edl").glob("*.yaml")):
        t = p.read_text(encoding="utf-8")
        assert not [v for v in vals if len(v) > 4 and re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", t)
                    and v != "Records Merge Activity"], p.name


# --------------------------------------------------------------------------- real data

def _real_files():
    return [(RAW / "Ally Verint Files Raw" / f"Ally Verint Activities {d}.xlsx", "verint_activity_rollup")
            for d in ("112326", "112426")] + \
           [(RAW / "Centene_Schedules_Raw_20261124" / f"Centene_Schedules_202611{d}.xlsx", "nice_agent_schedules")
            for d in ("23", "24", "25")]


@pytest.mark.real_data
@pytest.mark.skipif(not RAW.is_dir(), reason="client data not present")
def test_real_files_pass_with_edl_conformance_and_identical_outputs(tmp_path):
    from src.converter.engine import convert_file
    from src.validator.checks import validate
    from tests.spec_util import draft_copies
    before = tree_hash()
    for x, s in _real_files():
        spec = load_spec(draft_copies() / f"{s}.yaml")
        res = convert_file(x, spec=spec, dry_run=True, out_root=tmp_path, run_id="t")
        cert = validate(x, res.report_path, write=False)
        st = {c["name"]: c["status"] for c in cert["checks"]}
        assert cert["result"] == "PASSED" and st["edl_conformance"] == "pass", (x.name, st)
        assert st["reference_match"] == "pass"     # byte-identical to the analysts' reference (F3: apart from the
        rm = next(c for c in cert["checks"] if c["name"] == "reference_match")   # declared 24-hour time columns)
        assert rm["details"]["summary"].startswith("IDENTICAL")
        assert cert["spec"]["edl_version"] == spec.edl.version
    assert tree_hash() == before


@pytest.mark.real_data
@pytest.mark.skipif(not RAW.is_dir(), reason="client data not present")
def test_real_edl_version_bump_needs_reapproval_and_reprocesses_that_family(tmp_path):
    before = tree_hash()
    raw = approved_tree(tmp_path / "raw")              # the approved samples only (name + SHA-256); later files in
    specs = copy_specs(tmp_path, approved=("nice_agent_schedules", "verint_activity_rollup"))   # Raw/ are ignored
    out = tmp_path / "out"
    s1, _ = run(cfg(raw, out, specs, workers=4, run_id="r1"))
    assert sum(v == "published" for v in statuses(s1).values()) == 5
    # bump the F1 EDL version (in the temp copy)
    p = tmp_path / "edl" / "ally_activities.yaml"
    p.write_text(re.sub(r"(?m)^  version: 1$", "  version: 2", p.read_text(), count=1))
    sp = load_spec(specs / "verint_activity_rollup.yaml")
    assert sp.status == "draft" and "the EDL is now v2" in sp.status_note
    s2, _ = run(cfg(raw, out, specs, workers=4, run_id="r2"))
    st = statuses(s2)
    assert {k for k, v in st.items() if v == "awaiting_approval"} == {k for k in st if "Activities" in k}
    assert all(v == "skipped" for k, v in st.items() if "Activities" not in k)   # F3 and F2 not reprocessed
    assert (out / "ally/activities/Ally Verint Export for Activities_20261123.csv").exists()   # old output kept
    info = approve("verint_activity_rollup", "Test Approver", specs, out, today="2026-12-03")
    assert info["edl_version"] == 2 and info["golden_dir"] == "golden/verint_activity_rollup/v1-edl2"
    assert "edl_version: 2" in (specs / "verint_activity_rollup.yaml").read_text()
    s3, _ = run(cfg(raw, out, specs, workers=4, run_id="r3"))
    st = statuses(s3)
    assert {k for k, v in st.items() if v == "published"} == {k for k in st if "Activities" in k}
    with pytest.raises(ApprovalRefused, match="only a draft spec"):
        approve("verint_activity_rollup", "Test Approver", specs, out)
    assert tree_hash() == before


def test_approve_refuses_a_spec_without_edl(tmp_path):
    specs = copy_specs(tmp_path)
    p = specs / "nice_agent_schedules.yaml"
    p.write_text(re.sub(r"(?m)^edl: .*\n", "", p.read_text()))
    with pytest.raises(ApprovalRefused, match="not linked to an EDL"):
        approve("nice_agent_schedules", "Someone", specs, tmp_path / "out")


# --------------------------------------------------------------------------- reason files from the runner

def _layout_changed_f3(path: Path) -> Path:
    f3_file(path, 101)
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    for row in ws.iter_rows():
        for c in row:
            if c.value == "Scheduled Activity":
                c.value = "Activity Code"
    wb.save(path)
    return path


def test_runner_writes_plain_english_reasons(tmp_path):
    specs = copy_specs(tmp_path, approved=("nice_agent_schedules", "verint_activity_rollup"))
    root = tmp_path / "in"
    cen = root / "Centene_Schedules_Raw_20260101"
    ally = root / "Ally Verint Files Raw"
    cen.mkdir(parents=True)
    ally.mkdir(parents=True)
    # 1 layout changed (F3 title, header label renamed); 2 unknown layout; 3 totals mismatch (F1)
    _layout_changed_f3(cen / "Centene_Schedules_20260101.xlsx")
    wb = openpyxl.Workbook()
    wb.active["A1"] = "QUARTERLY SUMMARY"
    wb.save(cen / "Centene_Schedules_20260102.xlsx")
    f1_book(ally / "Ally Verint Activities 010126.xlsx", [("X-Rest", 0.5, 0), ("X-Meal", 0, 1.0)], total=[0.5, 1.0, 1.75])
    # 4 the client CONFIRMED the template (temp copy) with 7-digit agent IDs, on_violation: fail
    f3_file(cen / "Centene_Schedules_20260103.xlsx", 303)
    p = tmp_path / "edl" / "centene_agent_schedules.yaml"
    d = yaml.safe_load(p.read_text())
    d["identity"].update(status="confirmed", confirmed_by="Client Person", confirmed_on="2026-12-10")
    for c in d["columns"]:
        for r in c.get("observed", {}).values():
            r["on_violation"] = "warn"
    aid = next(c for c in d["columns"] if c["name"] == "Agent ID")
    aid["observed"]["pattern"].update(rule=r"^\d{7}$", words="7 digits", on_violation="fail")
    aid["example"] = "1234567"
    p.write_text(yaml.safe_dump(d, sort_keys=False))
    sp = specs / "nice_agent_schedules.yaml"           # same EDL version: keep the approval valid
    out = tmp_path / "out"
    s, _ = run(cfg(root, out, specs, workers=2))
    st = statuses(s)
    assert st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260101.xlsx"] == "needs_layout"
    assert st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260102.xlsx"] == "needs_layout"
    assert st["Ally Verint Files Raw/Ally Verint Activities 010126.xlsx"] == "failed"
    assert st["Centene_Schedules_Raw_20260101/Centene_Schedules_20260103.xlsx"] == "failed"
    md1 = (out / "needs_layout/centene/Centene_Schedules_20260101.reason.md").read_text()
    assert "Layout changed" in md1 and "missing column 'Scheduled Activity'" in md1 and "new column 'Activity Code'" in md1
    md2 = (out / "needs_layout/centene/Centene_Schedules_20260102.reason.md").read_text()
    assert "Unknown layout" in md2
    md3 = (out / "failed/ally/activities/Ally Verint Activities 010126/reason.md").read_text()
    assert "Totals mismatch" in md3 and "Excel cell I" in md3
    md4 = (out / "failed/centene/schedules/Centene_Schedules_20260103/reason.md").read_text()
    assert "Value breaks an observed rule" in md4 and "column Agent ID (B)" in md4 and "CSV line 2" in md4
    assert "7 digits (pattern ^\\d{7}$; confirmed)" in md4
    rj = yaml.safe_load((out / "failed/centene/schedules/Centene_Schedules_20260103/reason.json").read_text())
    assert rj["explanations"][0]["where"]["col_letter"] == "B"
    assert sp.exists()


def test_runner_explains_edl_column_cannot_be_filled(tmp_path):
    specs = copy_specs(tmp_path, approved=("nice_agent_schedules",))
    p = tmp_path / "edl" / "centene_agent_schedules.yaml"
    d = yaml.safe_load(p.read_text())
    d["columns"].append({"name": "Site", "type": "text", "required": True, "description": "Site code.",
                         "source": "not in the report"})
    p.write_text(yaml.safe_dump(d, sort_keys=False))
    root = tmp_path / "in"
    cen = root / "Centene_Schedules_Raw_20260101"
    cen.mkdir(parents=True)
    f3_file(cen / "Centene_Schedules_20260101.xlsx", 101)
    s, code = run(cfg(root, tmp_path / "out", specs, workers=1))
    assert statuses(s)["Centene_Schedules_Raw_20260101/Centene_Schedules_20260101.xlsx"] == "failed" and code == 1
    md = (tmp_path / "out/failed/centene/schedules/Centene_Schedules_20260101/reason.md").read_text()
    assert "EDL column cannot be filled" in md and "EDL column 'Site' cannot be filled" in md


# --------------------------------------------------------------------------- export

def test_export_md_and_xlsx_hold_no_client_values(tmp_path):
    for e in (F1E, F3E):
        md, xl = export(e, tmp_path)
        text = md.read_text()
        assert "please confirm" in text and "Examples are synthetic" in text and "How to read this" in text
        assert "— observed, please confirm" in text and "known values (list kept locally)" in text
        vals, _ = e.values_for("Activity")
        for v in vals or []:
            if re.search(r"[^A-Za-z]", v) or len(v) >= 12:                    # distinctive names (see grep test)
                assert v not in text                                          # list summarised by count
        wb = openpyxl.load_workbook(xl)                                      # the canonical client EDL workbook
        assert wb.sheetnames == ["About", "Columns", "File rules", "Row rules", "Checks", "Record handling"]
        cells = [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value]
        assert "EDL column" in cells and "Observed pattern" in cells and "client EDL workbook v1" in cells
        for c in e.columns:
            assert c["name"] in cells and c["example"] in cells
        for v in vals or []:
            if re.search(r"[^A-Za-z]", v) or len(v) >= 12:
                assert v not in cells                                         # lists stay local (file + count)
    assert "Ally Verint Export for Activities_YYYYMMDD.csv" in to_markdown(F1E)
