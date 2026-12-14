"""
Use case 5, Phase A: reusable conversion chains (text, date, number, map).

- Every case runs through BOTH implementations (engine: src/converter/chain.py, validator:
  src/validator/conversions.py) and they must agree on the output, on refusals and on the change trace.
- Spec / EDL cross-checks of chains.
- The synthetic demo (demo/make_demo.py, generated into tmp): both layouts PASS; mutations of the CSV
  (wrong case, wrong date format, wrong rounding, wrong mapped ID) and of the mapping table fail at the cell.
- Batch: a changed mapping table reprocesses the files; an unmapped code fails with a plain-English reason.
"""

from __future__ import annotations

import datetime as dt
import json
import runpy
import sys
from pathlib import Path

import pytest
import yaml

from src.converter.chain import ChainError, ConvertError, compile_chain
from src.converter.engine import convert_file
from src.converter.spec import SpecError, build_spec, load_spec
from src.validator.checks import validate
from src.validator.conversions import VChain
from src.validator.edl_check import check_edl
from src.validator.normalise import Refused

ROOT = Path(__file__).resolve().parent.parent
D = dt.datetime

# --------------------------------------------------------------------------- both implementations

DATE = {"date": {"input": ["%d-%b-%Y", "%Y/%m/%d", "%m/%d/%Y"], "excel_date": True, "output": "%Y-%m-%d"}}
DATE_DM_MD = {"date": {"input": ["%d/%m/%Y", "%m/%d/%Y"], "output": "%Y-%m-%d"}}
NUM = {"number": {"decimals": 2, "rounding": "half_up", "currency": ["$", "USD", "€"], "thousands": ",",
                  "decimal_point": ".", "parentheses_negative": True}}
NUM_EVEN = {"number": {"decimals": 2, "rounding": "half_even"}}
NUM_EU = {"number": {"decimals": 2, "rounding": "half_up", "thousands": ".", "decimal_point": ","}}
NUM_0 = {"number": {"decimals": 0, "rounding": "half_up"}}
NAME = ["trim", "collapse_spaces", "upper"]

CASES = [  # (id, steps, input, expected output or None = refused)
    ("text empty", NAME, "", ""),
    ("text whitespace only", NAME, "   \t ", ""),
    ("text accents", NAME, "  josé   Álvarez ", "JOSÉ ÁLVAREZ"),
    ("text nbsp", ["trim"], " Ana ", "Ana"),
    ("text lower", ["lower"], "MiXeD", "mixed"),
    ("text title (risky: McDonald)", ["title"], "o'neil mcdonald", "O'Neil Mcdonald"),
    ("text whole number cell", ["trim"], 1006, "1006"),
    ("text whole number float cell", ["trim"], 1006.0, "1006"),
    ("text refuses decimals", ["trim"], 1.5, None),
    ("text refuses date", ["upper"], D(2026, 1, 1), None),
    ("date text", [DATE], "15-Jan-2026", "2026-01-15"),
    ("date 29 Feb leap", [DATE], "29-Feb-2024", "2024-02-29"),
    ("date 29 Feb not leap", [DATE], "29-Feb-2025", None),
    ("date excel cell", [DATE], D(2026, 2, 28), "2026-02-28"),
    ("date excel date-only", [DATE], dt.date(2026, 3, 1), "2026-03-01"),
    ("date excel cell not allowed", [DATE_DM_MD], D(2026, 2, 28), None),
    ("date ambiguous day/month", [DATE_DM_MD], "01/02/2026", None),
    ("date only one order fits", [DATE_DM_MD], "13/02/2026", "2026-02-13"),
    ("date empty", [DATE], "", None),
    ("date garbage", [DATE], "soon", None),
    ("date number", [DATE], 46000.0, None),
    ("number thousands", [NUM], "1,250.00", "1250.00"),
    ("number currency", [NUM], "$1,250", "1250.00"),
    ("number parentheses", [NUM], "(300.50)", "-300.50"),
    ("number currency in parentheses", [NUM], "($45.10)", "-45.10"),
    ("number currency word", [NUM], "USD 300", "300.00"),
    ("number currency after", [NUM], "300 €", "300.00"),
    ("number minus after currency", [NUM], "$-5", "-5.00"),
    ("number negative zero", [NUM], "-0.004", "0.00"),
    ("number half up", [NUM], 10.005, "10.01"),
    ("number half up negative", [NUM], "-12.345", "-12.35"),
    ("number half even", [NUM_EVEN], "10.005", "10.00"),
    ("number float noise", [NUM], 0.30000000000000004, "0.30"),
    ("number int cell", [NUM], 1250, "1250.00"),
    ("number 0 decimals", [NUM_0], "2.5", "3"),
    ("number european", [NUM_EU], "1.250,00", "1250.00"),
    ("number bad grouping", [NUM], "1,25", None),
    ("number letters", [NUM], "12a", None),
    ("number two minus", [NUM], "--5", None),
    ("number parentheses and minus", [NUM], "(-5)", None),
    ("number empty", [NUM], "", None),
    ("number boolean", [NUM], True, None),
    ("number no thousands declared", [NUM_EVEN], "1,250", None),
    ("chain number then text", [NUM, "trim"], " 7 ", "7.00"),
]


def _engine(steps, v):
    out, trace = compile_chain(steps, None, "test").run(v)
    return out, [(b, a, m) for b, a, m in trace]


def _validator(steps, v):
    return VChain(steps, Path("x/specs/s.yaml")).apply(v)


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_both_implementations_agree(case):
    _, steps, v, want = case
    if want is None:
        with pytest.raises(ConvertError):
            _engine(steps, v)
        with pytest.raises(Refused):
            _validator(steps, v)
        return
    e_out, e_trace = _engine(steps, v)
    v_out, v_trace = _validator(steps, v)
    assert e_out == want and v_out == want
    assert e_trace == v_trace, "the two implementations disagree on what each step changed"


@pytest.fixture()
def mapdir(tmp_path):
    (tmp_path / "specs").mkdir()
    (tmp_path / "mappings").mkdir()
    (tmp_path / "mappings" / "ids.csv").write_text("source,target\nC-001,CUST-0001\n1006,CUST-0006\n",
                                                   encoding="utf-8")
    return tmp_path


def _map(on_unmapped="fail", key=("trim", "upper")):
    return [{"map": {"table": "ids", "version": 1, "key": list(key), "on_unmapped": on_unmapped}}]


@pytest.mark.parametrize("v,want", [(" c-001 ", "CUST-0001"), (1006, "CUST-0006"), (1006.0, "CUST-0006")])
def test_map_both_sides(mapdir, v, want):
    sp = mapdir / "specs" / "s.yaml"
    assert compile_chain(_map(), sp, "t").run(v)[0] == want
    assert VChain(_map(), sp).apply(v)[0] == want


@pytest.mark.parametrize("mode", ["fail", "warn", "keep"])
def test_unmapped(mapdir, mode):
    sp = mapdir / "specs" / "s.yaml"
    if mode == "fail":
        with pytest.raises(ConvertError, match="no mapping for 'X-9' in table ids v1"):
            compile_chain(_map(mode), sp, "t").run("X-9")
        with pytest.raises(Refused):
            VChain(_map(mode), sp).apply("X-9")
        return
    e = compile_chain(_map(mode), sp, "t").run("X-9")
    v = VChain(_map(mode), sp).apply("X-9")
    assert e == v == ("X-9", [("X-9", "X-9", True)])


def test_mapping_table_problems(mapdir):
    sp = mapdir / "specs" / "s.yaml"
    (mapdir / "mappings" / "ids.csv").write_text("source,target\nc-001,A\nC-001 ,B\n", encoding="utf-8")
    with pytest.raises(ChainError, match="key repeats after key normalisation"):
        compile_chain(_map(), sp, "t")
    (mapdir / "mappings" / "ids.csv").write_text("code,id\nC-1,A\n", encoding="utf-8")
    with pytest.raises(ChainError, match="header must be 'source,target'"):
        compile_chain(_map(), sp, "t")
    (mapdir / "mappings" / "ids.csv").unlink()
    with pytest.raises(ChainError, match="not found"):
        compile_chain(_map(), sp, "t")
    with pytest.raises(ChainError, match="key normalisation"):
        compile_chain([{"map": {"table": "ids", "version": 1, "key": ["title"], "on_unmapped": "fail"}}], sp, "t")


def test_named_chain_problems(tmp_path):
    (tmp_path / "specs").mkdir()
    sp = tmp_path / "specs" / "s.yaml"
    with pytest.raises(ChainError, match="not found"):
        compile_chain({"use": "nope"}, sp, "t")
    (tmp_path / "conversions").mkdir()
    (tmp_path / "conversions" / "bad.yaml").write_text("name: other\nchain: [trim]\n", encoding="utf-8")
    with pytest.raises(ChainError, match="must hold name: bad"):
        compile_chain({"use": "bad"}, sp, "t")
    (tmp_path / "conversions" / "bad.yaml").write_text("name: bad\nchain: [shout]\n", encoding="utf-8")
    with pytest.raises(ChainError, match="unknown text step 'shout'"):
        compile_chain({"use": "bad"}, sp, "t")
    with pytest.raises(ChainError, match="unsupported directive"):
        compile_chain([{"date": {"input": ["%Q"], "output": "%Y"}}], sp, "t")
    with pytest.raises(ChainError, match="needs input formats or excel_date"):
        compile_chain([{"date": {"output": "%Y"}}], sp, "t")


# --------------------------------------------------------------------------- the synthetic demo

@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    """demo/make_demo.py run in a temporary copy (it writes next to itself)."""
    base = tmp_path_factory.mktemp("demo")
    script = base / "demo" / "make_demo.py"
    script.parent.mkdir()
    script.write_text((ROOT / "demo" / "make_demo.py").read_text(encoding="utf-8"), encoding="utf-8")
    argv = sys.argv
    try:
        sys.argv = [str(script)]
        runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = argv
    return base / "demo"


def _convert(demo, out, client, name, spec):
    x = demo / "input" / client / name
    res = convert_file(x, spec=load_spec(demo / "config" / "specs" / f"{spec}.yaml"), dry_run=True, out_root=out,
                       run_id="t")
    assert res.status == "ok", res.report.get("errors")
    return x, res


C1 = ("Demo Client 1", "Demo_Orders_Report_20260115.xlsx", "demo_orders_report")
C2 = ("Demo Client 2", "Demo_Order_Export_20260115.xlsx", "demo_order_export")


@pytest.mark.parametrize("which", [C1, C2], ids=["report layout", "plain table"])
def test_demo_layouts_pass_with_same_chains(demo, tmp_path, which):
    x, res = _convert(demo, tmp_path, *which)
    cert = validate(x, res.report_path, write=False)
    assert cert["result"] == "PASSED", [c for c in cert["checks"] if c["status"] == "fail"]
    conv = next(c for c in cert["checks"] if c["name"] == "conversions")
    assert set(conv["details"]["columns"]) == {"CUSTOMER_NAME", "ORDER_DATE", "AMOUNT", "CUSTOMER_ID"}
    assert all(c["from"].startswith("library ") for c in conv["details"]["columns"].values())
    assert conv["details"]["mappings"]["demo_customer_ids"]["rows"] == 12
    # the expected CSV written from the generator's clean truth table (third implementation)
    assert res.csv_path.read_bytes() == (demo / "reference" / which[0] / "Demo_Orders_20260115.csv").read_bytes()
    # examples in report and certificate are shapes only
    rep = json.loads(res.report_path.read_text(encoding="utf-8"))
    ex = json.dumps(rep["conversions"]) + json.dumps(conv)
    assert "alice" not in ex.lower() and "frank" not in ex.lower()


def _mutate_and_validate(demo, tmp_path, which, old: str, new: str):
    x, res = _convert(demo, tmp_path, *which)
    b = res.csv_path.read_bytes()
    assert b.count(old.encode()) == 1
    res.csv_path.write_bytes(b.replace(old.encode(), new.encode()))
    return validate(x, res.report_path, write=False)


def _fails_at(cert, check, **where):
    c = next(c for c in cert["checks"] if c["name"] == check)
    assert c["status"] == "fail", f"{check} did not fail"
    assert any(all(f.get(k) == v for k, v in where.items()) for f in c["failures"]), c["failures"][:5]


MUTATIONS = [
    ("wrongly upper-cased name", C1, "ALICE VEXLEY", "Alice Vexley",
     dict(csv_row=1, column="CUSTOMER_NAME", cell="B6")),
    ("date in the wrong format", C1, "2026-01-14", "01/14/2026", dict(csv_row=2, column="ORDER_DATE", cell="C7")),
    ("wrong rounding", C1, "10.01", "10.00", dict(csv_row=5, column="AMOUNT", cell="D13")),
    ("wrong mapped ID", C2, "CUST-0007", "CUST-0010", dict(csv_row=2, column="CUSTOMER_ID", cell="A6")),
]


@pytest.mark.parametrize("m", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_demo_mutation_fails_at_the_cell(demo, tmp_path, m):
    _, which, old, new, where = m
    cert = _mutate_and_validate(demo, tmp_path, which, old, new)
    assert cert["result"] == "FAILED"
    _fails_at(cert, "csv_to_excel", **where, problem="CSV value differs from the converted source value")


def test_demo_edl_catches_format_mutations(demo, tmp_path):
    cert = _mutate_and_validate(demo, tmp_path, C1, "ALICE VEXLEY", "Alice Vexley")
    _fails_at(cert, "edl_conformance", kind="format")
    cert = _mutate_and_validate(demo, tmp_path / "b", C1, "1250.00", "1250.0")
    _fails_at(cert, "edl_conformance", kind="format")


def test_changed_mapping_table_fails(demo, tmp_path):
    work = tmp_path / "demo"
    import shutil
    shutil.copytree(demo, work)
    x, res = _convert(work, tmp_path / "o", *C2)
    t = work / "config" / "mappings" / "demo_customer_ids.csv"
    t.write_bytes(t.read_bytes().replace(b"1007,CUST-0007", b"1007,CUST-0099"))
    cert = validate(x, res.report_path, write=False)
    assert cert["result"] == "FAILED"
    _fails_at(cert, "conversions", table="demo_customer_ids",
              problem="mapping table changed after conversion (SHA-256 differs)")
    _fails_at(cert, "csv_to_excel", csv_row=2, column="CUSTOMER_ID", cell="A6")


def test_tampered_conversion_counts_fail(demo, tmp_path):
    x, res = _convert(demo, tmp_path, *C1)
    rep = json.loads(res.report_path.read_text(encoding="utf-8"))
    rep["conversions"]["columns"]["CUSTOMER_NAME"]["steps"][2]["changed"] -= 1
    res.report_path.write_text(json.dumps(rep), encoding="utf-8")
    cert = validate(x, res.report_path, write=False)
    _fails_at(cert, "conversions", column="CUSTOMER_NAME", step="3:upper")


def test_a_spec_without_chains_has_no_conversions_check_and_f3_has_one(tmp_path):
    """F1 (passthrough / excel_general only): no conversions check. F3 v3 converts its four time columns to
    24-hour HH:mm (EDL v2): the conversions check recounts them and passes."""
    from tests.test_engine_synthetic import F1, F3, F3Book, ROWS, f1_book
    x1 = f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS)
    r1 = convert_file(x1, spec=F1, dry_run=True, out_root=tmp_path / "o1", run_id="t")
    assert "conversions" not in r1.report
    cert = validate(x1, r1.report_path, write=False)
    assert next(c for c in cert["checks"] if c["name"] == "conversions")["status"] == "not_applicable"
    b = F3Book(); b.section(); b.agent(1001, "Doe, Jane"); b.shift("Open", "9:00 AM", "5:00 PM"); b.footer()
    x = b.save(tmp_path / "Centene_Schedules_20260101.xlsx")
    res = convert_file(x, spec=F3, dry_run=True, out_root=tmp_path / "o", run_id="t")
    assert sorted(res.report["conversions"]["columns"]) == ["Actual End", "Actual Start", "Schedule End",
                                                            "Schedule Start"]
    cert = validate(x, res.report_path, write=False)
    assert next(c for c in cert["checks"] if c["name"] == "conversions")["status"] == "pass"


# --------------------------------------------------------------------------- spec and EDL cross-checks

def _spec_doc(demo) -> dict:
    return yaml.safe_load((demo / "config" / "specs" / "demo_orders_report.yaml").read_text(encoding="utf-8"))


def test_chain_must_write_what_the_edl_says(demo):
    doc = _spec_doc(demo)
    doc["output"]["columns"][1]["convert"] = [{"date": {"input": ["%d-%b-%Y"], "excel_date": True,
                                                        "output": "%m/%d/%Y"}}]
    doc["output"]["columns"][2]["convert"] = [{"number": {"decimals": 3, "rounding": "half_up"}}]
    doc["output"]["columns"][0]["convert"] = ["trim", "lower"]
    with pytest.raises(SpecError) as e:
        build_spec(doc, str(demo / "config" / "specs" / "x.yaml"))
    msg = str(e.value)
    assert "writes dates as '%m/%d/%Y', the EDL wants '%Y-%m-%d'" in msg
    assert "writes 3 decimal(s), the EDL wants 2" in msg
    assert "writes lower case, the EDL wants upper" in msg


def test_bad_chain_in_spec_is_a_spec_problem(demo):
    doc = _spec_doc(demo)
    doc["output"]["columns"][3]["convert"] = {"use": "missing_chain"}
    with pytest.raises(SpecError, match="named chain 'missing_chain' not found"):
        build_spec(doc, str(demo / "config" / "specs" / "x.yaml"))
    doc = _spec_doc(demo)
    doc["output"]["columns"][0]["convert"] = ["trim", "shout"]
    with pytest.raises(SpecError, match="schema"):
        build_spec(doc, str(demo / "config" / "specs" / "x.yaml"))


def test_edl_decimals_and_case_rules(demo):
    from src.edl.template import load_edl
    from src.validator.checks import Chk
    edl = load_edl("demo_orders", demo / "config" / "edl")
    good = "﻿CUSTOMER_NAME,ORDER_DATE,AMOUNT,CUSTOMER_ID\r\nANA,2026-01-01,1.00,CUST-0001\r\n"
    bad = "﻿CUSTOMER_NAME,ORDER_DATE,AMOUNT,CUSTOMER_ID\r\nAna,2026-01-01,1,CUST-0001\r\n"
    for text, n in ((good, 0), (bad, 2)):
        c = Chk("edl_conformance")
        check_edl(c, text.encode("utf-8"), "Demo_Orders_20260101.csv", edl)
        assert c.failure_count == n, c.failures


# --------------------------------------------------------------------------- batch: reprocess and failure reason

def _batch_cfg(demo, out, run_id):
    from src.batch.discover import load_clients
    from src.batch.runner import RunConfig
    clients, _ = load_clients(demo / "config" / "clients.yaml")
    return RunConfig(root=demo / "input", out_root=out, specs_dir=demo / "config" / "specs", clients=clients,
                     workers=2, settle_seconds=0, timeout_s=120, run_id=run_id, lock_max_age_s=3600)


def test_mapping_change_reprocesses_and_unmapped_code_fails_with_reason(demo, tmp_path):
    import shutil
    from src.batch.runner import run
    work = tmp_path / "demo"
    shutil.copytree(demo, work)
    out = tmp_path / "out"
    s1, _ = run(_batch_cfg(work, out, "r1"))
    assert sorted(r["status"] for r in s1["files"]) == ["awaiting_approval"] * 2
    s2, _ = run(_batch_cfg(work, out, "r2"))
    assert sorted(r["status"] for r in s2["files"]) == ["skipped"] * 2
    # a later file with an unknown customer code: fails at the cell, reason in plain words, no value shown
    argv = sys.argv
    try:
        sys.argv = [str(work / "make_demo.py"), "--unmapped"]
        runpy.run_path(str(work / "make_demo.py"), run_name="__main__")
    finally:
        sys.argv = argv
    s3, code = run(_batch_cfg(work, out, "r3"))
    new = next(r for r in s3["files"] if r["rel"].endswith("20260116.xlsx"))
    assert new["status"] == "failed" and code == 3      # draft layout: a failed dry run needs attention
    md = next(out.rglob("Demo_Orders_Report_20260116/reason.md")).read_text(encoding="utf-8")
    assert "Value has no mapping" in md and "C-011" not in md and "value shaped 'A-999'" in md
    assert "Where:** cell E6" in md or "cell E6" in md
    # the analyst adds the code (table version 2): every demo file is processed again, the new one now passes
    try:
        sys.argv = [str(work / "make_demo.py"), "--add-mapping"]
        runpy.run_path(str(work / "make_demo.py"), run_name="__main__")
    finally:
        sys.argv = argv
    s4, _ = run(_batch_cfg(work, out, "r4"))
    st = {r["rel"].split("/")[-1]: r["status"] for r in s4["files"]}
    assert st == {"Demo_Orders_Report_20260115.xlsx": "awaiting_approval",
                  "Demo_Orders_Report_20260116.xlsx": "awaiting_approval",
                  "Demo_Order_Export_20260115.xlsx": "awaiting_approval"}, st


# --------------------------------------------------------------------------- Phase A fixes: rounding, examples

def _num(mode):
    return {"number": {"decimals": 2, "rounding": mode}}


ROUNDING_CASES = [  # value as written (float = Excel number cell, str = text cell), half_up, half_even, half_ceiling
    (10.005, "10.01", "10.00", "10.01"),     # binary 10.0049999... would give 10.00 half_up
    (2.675, "2.68", "2.68", "2.68"),         # binary 2.67499999... would give 2.67
    (1.005, "1.01", "1.00", "1.01"),         # binary 1.00499999... would give 1.00
    (-12.345, "-12.35", "-12.34", "-12.34"),  # half_up = away from zero; half_ceiling = toward +infinity
    ("10.005", "10.01", "10.00", "10.01"),
    ("2.675", "2.68", "2.68", "2.68"),
    ("1.005", "1.01", "1.00", "1.01"),
    ("-12.345", "-12.35", "-12.34", "-12.34"),
    ("-0.005", "-0.01", "0.00", "0.00"),     # never "-0.00"
]


@pytest.mark.parametrize("v,up,even,ceil", ROUNDING_CASES, ids=[repr(c[0]) for c in ROUNDING_CASES])
def test_rounding_on_the_decimal_as_written(v, up, even, ceil):
    assert round(2.675, 2) == 2.67            # what float rounding would do: never used
    for mode, want in (("half_up", up), ("half_even", even), ("half_ceiling", ceil)):
        assert _engine([_num(mode)], v)[0] == want, (mode, v)
        assert _validator([_num(mode)], v)[0] == want, (mode, v)


def test_number_step_without_a_mode_is_refused_at_run_time():
    with pytest.raises(ConvertError, match="no rounding mode"):
        _engine([{"number": {"decimals": 2}}], "1.5")
    with pytest.raises(Refused):
        _validator([{"number": {"decimals": 2}}], "1.5")


def _demo_copy(demo, tmp_path, edl_edit):
    import shutil
    cfg = tmp_path / "config"
    shutil.copytree(demo / "config", cfg)
    p = cfg / "edl" / "demo_orders.yaml"
    doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    amount = next(c for c in doc["columns"] if c["name"] == "AMOUNT")
    edl_edit(amount)
    p.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return cfg / "specs" / "demo_orders_report.yaml"


def test_rounding_mode_must_be_declared_in_the_edl(demo, tmp_path):
    from src.validator.spec_data import VSpec
    spec = _demo_copy(demo, tmp_path, lambda c: c.pop("rounding"))
    with pytest.raises(SpecError, match="no rounding mode is declared in its EDL column"):
        load_spec(spec)
    assert "AMOUNT" in VSpec(spec).chain_errors


def test_chain_rounding_must_agree_with_the_edl(demo, tmp_path):
    spec = _demo_copy(demo, tmp_path, lambda c: c.update(rounding="half_even"))
    doc = yaml.safe_load(spec.read_text(encoding="utf-8"))
    load_spec(spec)                                       # the library chain names no mode: the EDL's applies
    doc["output"]["columns"][2]["convert"] = [{"number": {"decimals": 2, "rounding": "half_up"}}]
    with pytest.raises(SpecError, match=r"the chain says \['half_up'\], the EDL column says 'half_even'"):
        build_spec(doc, str(spec))


def test_edl_rounding_mode_is_used_and_stated_in_the_certificate(demo, tmp_path):
    spec = _demo_copy(demo, tmp_path, lambda c: c.update(rounding="half_even"))
    x = demo / "input" / C1[0] / C1[1]
    res = convert_file(x, spec=load_spec(spec), dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "ok"
    assert "10.00" in res.csv_path.read_text(encoding="utf-8")     # 10.005 half_even (the reference has 10.01)
    cert = validate(x, res.report_path, write=False)
    conv = next(c for c in cert["checks"] if c["name"] == "conversions")
    assert conv["status"] == "pass"
    assert conv["details"]["columns"]["AMOUNT"]["steps"][0]["rounding"] == "half_even"
    rep = json.loads(res.report_path.read_text(encoding="utf-8"))
    assert rep["conversions"]["columns"]["AMOUNT"]["steps"][0]["rounding"] == "half_even"
    rep["conversions"]["columns"]["AMOUNT"]["steps"][0]["rounding"] = "half_up"     # report lies about the mode
    res.report_path.write_text(json.dumps(rep), encoding="utf-8")
    _fails_at(validate(x, res.report_path, write=False), "conversions", column="AMOUNT", step="1:number")


def test_examples_show_the_source_cell_and_the_final_csv_value(demo, tmp_path):
    x, res = _convert(demo, tmp_path, *C1)
    rep = json.loads(res.report_path.read_text(encoding="utf-8"))
    conv = next(c for c in validate(x, res.report_path, write=False)["checks"] if c["name"] == "conversions")
    for where in (rep["conversions"]["columns"], conv["details"]["columns"]):
        name = where["CUSTOMER_NAME"]
        # B6 is '  alice   VEXLEY ' in Excel and 'ALICE VEXLEY' in the CSV: both ends of the whole chain,
        # with letter case kept by the shape so the upper-casing is visible
        assert name["examples"][0] == {"cell": "B6", "before": "  aaaaa   AAAAAA ", "after": "AAAAA AAAAAA"}
        assert all(ex["after"] == ex["after"].upper() for ex in name["examples"])
        assert all("examples" not in st for st in name["steps"])          # no misleading per-step examples
        assert where["AMOUNT"]["examples"][0] == {"cell": "D6", "before": "$9,999.99", "after": "9999.99"}
