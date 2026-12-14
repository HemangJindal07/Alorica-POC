"""
Layout Builder LB-2: the rules path (detector -> EDL mapper -> chains -> draft form -> compiled draft layout).

- unit: field shapes, tokens, name matching, value conformance, chain choice, output guard.
- synthetic: demo client 1 workbook (generated in tmp) drafts into a layout whose dry-run CSV is byte-identical to the
  approved demo layout's; demo client 2 (renamed headings) leaves the unmatched columns unresolved (never a wrong
  mapping); an empty block, a second sheet with data and dates across columns stop the draft.
- real_data: the approved Centene and Ally samples draft into layouts whose CSVs, row ledgers and source maps equal
  the approved layouts'; an edited Centene file with empty agent headers is not drafted.
Nothing is written under config/: every output goes to tmp_path.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
import yaml
from openpyxl import Workbook

import shutil

from demo.make_demo import CLIENT1, CLIENT2, MAPPING, client1_book, client2_book, csv_mapping
from src.builder import chains as CH
from src.builder.detect import analyse, field_shapes, tokenize
from src.builder.edl_map import _abbrev_match, words
from src.builder.to_form import DraftError, check_out, draft
from src.converter.engine import convert_file
from src.converter.spec import load_spec
from src.validator.checks import validate
from tests.data import RAW, ROOT, approved_files, needs_raw



def demo_config(tmp_path: Path) -> Path:
    """A copy of demo/config with its generated (git-ignored) mapping table written as demo/make_demo.py writes it."""
    cfg = tmp_path / "democfg"
    shutil.copytree(ROOT / "demo" / "config", cfg, ignore=shutil.ignore_patterns("mappings"))
    (cfg / "mappings").mkdir()
    (cfg / "mappings" / "demo_customer_ids.csv").write_bytes(csv_mapping(MAPPING))
    return cfg


# --------------------------------------------------------------------------- unit

@pytest.mark.unit
def test_tokens_and_field_shapes():
    assert tokenize("01/02/26 - 01/08/26") == [("date", ""), ("date", "-")]
    assert tokenize("01/02/2026 12:00 AM") == [("date", ""), ("time", "")]
    assert tokenize("some text") is None
    assert [f["type"] for f in field_shapes([" 123 Doe, Jane", " 45 Roe, Ann"])] == ["id_token", "rest_of_text"]
    assert [f["type"] for f in field_shapes([" ABC123", " XYZ999"])] == ["id_token"]
    assert [f["type"] for f in field_shapes([" Doe, Jane", " Roe, Ann"])] == ["rest_of_text"]


@pytest.mark.unit
def test_name_matching_is_strict():
    assert words("CUSTOMER_ID") == ["customer", "id"]
    assert _abbrev_match(["customer", "id"], ["cust", "id"])
    assert not _abbrev_match(["customer", "name"], ["client"])            # a synonym is not an abbreviation
    assert not _abbrev_match(["amount"], ["order", "total"])
    assert not _abbrev_match(["customer", "id"], ["cu", "id"])            # too short to be sure


@pytest.mark.unit
def test_conform_and_chain_choice(tmp_path):
    t = {"name": "T", "type": "time", "format": "%H:%M", "required": True}
    assert CH.conform(t, "09:30") is None and CH.conform(t, "9:30 AM")
    c = CH.choose(t, ["9:30 AM", "12:00 PM"], None)
    assert c.how == "derived" and c.convert == [{"date": {"input": ["%I:%M %p"], "output": "%H:%M"}}]
    assert CH.choose(t, ["09:30", "17:00"], None).convert == "passthrough"
    bad = CH.choose(t, ["9:30 AM", "soon"], None)
    assert bad.convert is None and bad.how == "unresolved"
    n = {"name": "N", "type": "number", "decimals": 2, "rounding": "half_up", "required": True}
    assert CH.choose(n, ["$1,250.5", "(3.00)"], None).convert == [
        {"number": {"decimals": 2, "currency": ["$"], "thousands": ",", "decimal_point": ".",
                    "parentheses_negative": True}}]
    m = {"name": "ID", "type": "id", "required": True, "source": "mapped with the x_codes table"}
    assert CH.choose(m, ["A1"], None).how == "unresolved"                  # a mapped id needs a named chain


@pytest.mark.unit
def test_out_must_be_scratch(tmp_path):
    for bad in (ROOT / "config" / "x", ROOT / "Raw" / "x", ROOT / "demo" / "config" / "y"):
        with pytest.raises(DraftError):
            check_out(bad)
    assert check_out(tmp_path / "ok") == (tmp_path / "ok").resolve()


# --------------------------------------------------------------------------- synthetic (demo)

def _dry(spec_path: Path, sample: Path, out: Path):
    res = convert_file(sample, spec=load_spec(spec_path), dry_run=True, out_root=out, run_id="t")
    d = Path(res.report_path).parent
    csvs = [p for p in d.glob("*.csv") if not p.name.endswith((".rowledger.csv", ".sourcemap.csv", ".exceptions.csv"))]
    led = {r["excel_row"]: r["rule_kind"] for r in csv.DictReader(io.StringIO(
        next(d.glob("*.rowledger.csv")).read_text(encoding="utf-8-sig")))}
    return res, csvs, led


@pytest.mark.synthetic
def test_demo1_draft_reproduces_the_approved_layout(tmp_path):
    sample = tmp_path / "input" / "Demo Client 1" / "Demo_Orders_Report_20260115.xlsx"
    client1_book(sample, "01/15/2026", CLIENT1)
    cfg = demo_config(tmp_path)
    r = draft([sample], tmp_path / "out", clients_path=cfg / "clients.yaml")
    assert r.status == "drafted", r.result.get("unresolved")
    m = {x["column"]: (x["item"], x["chain"]) for x in r.result["mapping"]}
    assert m["CUSTOMER_ID"] == ("Customer ID", {"use": "customer_id_std"})
    assert m["ORDER_DATE"] == ("Order Date", {"use": "order_date_std"})
    assert yaml.safe_load(r.spec_path.read_text())["status"] == "draft"
    a_res, a_csv, a_led = _dry(cfg / "specs" / "demo_orders_report.yaml", sample, tmp_path / "a")
    d_res, d_csv, d_led = _dry(r.spec_path, sample, tmp_path / "d")
    assert [p.name for p in a_csv] == [p.name for p in d_csv]
    assert a_csv[0].read_bytes() == d_csv[0].read_bytes()
    assert {k: v for k, v in a_led.items()} == d_led
    assert validate(sample, Path(d_res.report_path), spec_name=str(r.spec_path), write=False)["result"] == "PASSED"
    assert not any(p.is_relative_to(ROOT / "config") for p in r.out.rglob("*"))
    # LB-3: the row-count totals line ('3 orders') is a default safety check; the test run proposes the draft
    bt = next(c for c in r.spec["checks"] if c["kind"] == "block_totals")
    assert bt["origin"] == "default_safety_check" and bt["count"]["span"] and not bt["sum"]
    from src.builder.testrun import test_run
    tr = test_run(r.spec_path, [sample], tmp_path / "tr", [a_csv[0].parent])
    assert tr["proposed"] and tr["files"][0]["outcome"] == "pass" and tr["files"][0]["reference"] == "identical"


@pytest.mark.synthetic
def test_demo2_renamed_headings_stay_unresolved(tmp_path):
    sample = tmp_path / "input" / "Demo Client 2" / "Demo_Order_Export_20260115.xlsx"
    client2_book(sample, "01/15/2026", CLIENT2)
    r = draft([sample], tmp_path / "out", clients_path=demo_config(tmp_path) / "clients.yaml")
    assert r.status == "unresolved" and r.spec_path is None
    m = {x["column"]: x["item"] for x in r.result["mapping"]}
    assert m["CUSTOMER_NAME"] is None and m["AMOUNT"] is None             # never a wrong mapping
    assert m["CUSTOMER_ID"] == "Cust ID" and m["ORDER_DATE"] == "Date of Order"
    assert {u["column"] for u in r.result["unresolved"] if u["what"] == "column"} == {"CUSTOMER_NAME", "AMOUNT"}
    assert not (r.out / "specs").exists()


def _book(path: Path, rows: list[tuple], extra_sheet: bool = False) -> Path:
    wb = Workbook()
    ws = wb.active
    for r, row in enumerate(rows, 1):
        for c, v in enumerate(row, 1):
            if v is not None:
                ws.cell(r, c).value = v
    if extra_sheet:
        wb.create_sheet("Other")["A1"] = "more data"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _blocks(empty_key: str | None):
    rows = [(None, "TEAM REPORT"), (None, "Run date: 01/15/2026"), (), (None, "Item", "Qty", "When")]
    for k in ("A1", "B2", "C3"):
        rows.append((None, f"Group: {k} Somebody"))
        rows += [(None, f"thing {i}", i, "09:00 AM") for i in range(1, 4)]
    if empty_key:
        rows.insert(8, (None, f"Group: {empty_key} Nobody"))
    return rows


@pytest.mark.synthetic
def test_empty_block_is_reported_not_hidden(tmp_path):
    st = analyse([_book(tmp_path / "ok.xlsx", _blocks(None))])
    assert st.levels and st.levels[0].empty_blocks == 0 and not st.anomalies
    st = analyse([_book(tmp_path / "bad.xlsx", _blocks("Z9"))])
    assert st.levels[0].empty_blocks == 1
    assert any("empty block" in a for a in st.file_problems["bad.xlsx"])      # LB-3: a file problem, listed


@pytest.mark.synthetic
def test_unsupported_shapes_are_reported(tmp_path):
    st = analyse([_book(tmp_path / "two.xlsx", _blocks(None), extra_sheet=True)])
    assert any("several sheets" in u for u in st.unsupported)
    across = [(None, "ROSTER"), (), ("Name", "01/05/2026", "01/06/2026", "01/07/2026"), ("a", 1, 2, 3)]
    st = analyse([_book(tmp_path / "across.xlsx", across)])
    assert any("dates across columns" in u for u in st.unsupported)


# --------------------------------------------------------------------------- real data

def _family(prefix: str) -> list[Path]:
    af = approved_files()
    return [af[n] for n in sorted(af) if n.startswith(prefix)]


@pytest.mark.real_data
@pytest.mark.slow
@needs_raw
@pytest.mark.parametrize("prefix,approved", [("Centene", "nice_agent_schedules"), ("Ally", "verint_activity_rollup")])
def test_answer_key_layouts_are_reproduced(tmp_path, prefix, approved):
    files = _family(prefix)
    assert files
    r = draft(files, tmp_path / "out")
    assert r.status == "drafted", r.result.get("unresolved")
    for sample in files:
        a_res, a_csv, a_led = _dry(ROOT / "config" / "specs" / f"{approved}.yaml", sample, tmp_path / "a")
        d_res, d_csv, d_led = _dry(r.spec_path, sample, tmp_path / "d")
        assert [p.name for p in a_csv] == [p.name for p in d_csv]
        assert a_csv[0].read_bytes() == d_csv[0].read_bytes(), sample.name
        assert a_led == d_led, sample.name
        v = validate(sample, Path(d_res.report_path), spec_name=str(r.spec_path), write=False)
        assert v["result"] == "PASSED", sample.name


@pytest.mark.real_data
@needs_raw
def test_edited_centene_file_is_not_drafted(tmp_path):
    hits = sorted(RAW.rglob("Centene_Schedules_20261206.xlsx"))
    if not hits:
        pytest.skip("edited Centene file not present")
    r = draft(hits[:1], tmp_path / "out")
    assert r.status == "unsupported" and r.spec_path is None
    assert any("empty block" in p for x in r.result["files_left_out"] for p in x["problems"])
    # LB-3: with the approved samples, the edited file is left out of the basis and the test run lists it
    from src.builder.testrun import test_run
    fam = _family("Centene") + hits[:1]
    r = draft(fam, tmp_path / "out2")
    assert r.status == "drafted" and r.result["basis_files"] == [p.name for p in _family("Centene")]
    tr = test_run(r.spec_path, fam, tmp_path / "tr", [], r.result["files_left_out"])
    assert [e["outcome"] for e in tr["files"]][-1] == "file problem"
