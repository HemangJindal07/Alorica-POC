"""
Layout Builder step LB-1 (docs/PLAN.md): client feeds, the EDL resolver and the client EDL workbook (export/import).

- Feeds of the real and demo clients are valid, and every layout feed's file names resolve to that layout's EDL
  (nothing changes for the existing clients).
- real_data: every Centene file in Raw/ (approved and newer) resolves to client centene, feed schedules, EDL
  centene_agent_schedules (current version); Ally activities files to ally_activities. Only counts and outcomes
  are asserted; no file name is written anywhere.
- Synthetic: no matching feed, ambiguous feeds, EDL by elimination, unknown client, an EDL that does not load;
  feeds validation errors.
- Round trip: edl-export then edl-import (to a temporary folder) gives back an equivalent template, for EVERY EDL in
  the project (Centene first, then Ally, the history version and the demo).
- Broken workbooks: clear errors, nothing written. Open items: written, the EDL does not load. --replace, mapping
  tables. The Bluepeak workbook (project root, when present) is imported to a temporary folder (informational).
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import openpyxl
import pytest
import yaml

from src import cli
from src.builder import feeds
from src.builder.edl_import import equivalent, import_workbook
from src.builder.edl_resolve import AMBIGUOUS, NO_EDL, RESOLVED, UNKNOWN_CLIENT, UNLOADABLE, resolve
from src.edl import workbook
from src.edl.export import export
from src.edl.template import EdlError, build_edl, link_problems, load_edl
from tests.data import RAW, ROOT, needs_raw

CLIENTS = ROOT / "config" / "clients.yaml"
DEMO_CLIENTS = ROOT / "demo" / "config" / "clients.yaml"
DEMO_EDL = ROOT / "demo" / "config" / "edl" / "demo_orders.yaml"


# --------------------------------------------------------------------------- real configuration

@pytest.mark.parametrize("path", [CLIENTS, DEMO_CLIENTS], ids=["real", "demo"])
def test_feeds_of_existing_clients_are_valid(path):
    assert feeds.validate(path) == []


def _spec_feeds():
    for specs in (ROOT / "config" / "specs", ROOT / "demo" / "config" / "specs"):
        for p in sorted(specs.glob("*.yaml")):
            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
            if doc.get("edl"):
                for f in doc.get("feeds") or []:
                    yield p, doc, f


def test_every_layout_feed_resolves_to_its_layouts_edl():
    """Filled from the current layouts: each layout feed's file names give the layout's EDL, for its clients."""
    seen = 0
    for p, doc, f in _spec_feeds():
        cpath = DEMO_CLIENTS if "demo" in p.parts else CLIENTS
        names = feeds.examples(f["filename_regex"])
        assert names, f"{p.name}: no example name for {f['filename_regex']!r}"
        for client in doc["clients"]:
            for n in names:
                r = resolve(Path("somewhere") / n, cpath, client)
                assert (r.outcome, r.client, r.edl) == (RESOLVED, client, doc["edl"]), (p.name, r)
                seen += 1
    assert seen >= 3


def test_demo_files_resolve():
    """The demo workbooks are generated (git-ignored); the resolver reads only the name and folder, so the paths
    are built here as demo/make_demo.py lays them out (input/<folder>/ and landing/<slug>/raw/)."""
    files = [ROOT / "demo" / where / name for where, name in (
        ("input/Demo Client 1", "Demo_Orders_Report_20260115.xlsx"), ("input/Demo Client 2", "Demo_Order_Export_20260115.xlsx"),
        ("landing/demo-client-1/raw", "Demo_Orders_Report_20260115.xlsx"),
        ("landing/demo-client-2/raw", "Demo_Order_Export_20260115.xlsx"))]
    for f in files:
        r = resolve(f, DEMO_CLIENTS)
        assert r.ok and r.edl == "demo_orders" and r.edl_status == "confirmed" and r.client in (
            "demo_client_1", "demo_client_2") and r.client_by in ("folder", "landing_folder"), r


@pytest.mark.real_data
@needs_raw
def test_every_centene_file_in_raw_resolves_to_the_schedules_edl():
    current = load_edl("centene_agent_schedules").version
    files = sorted(RAW.glob("Centene_Schedules_Raw_*/*.xlsx"))
    assert len(files) >= 3                                  # the three approved samples, and any newer ones
    for f in files:
        r = resolve(f)
        assert (r.outcome, r.client, r.feed, r.edl, r.edl_version) == (
            RESOLVED, "centene", "schedules", "centene_agent_schedules", current), r.outcome
        assert r.client_by == "folder" and not r.warnings


@pytest.mark.real_data
@needs_raw
def test_ally_activities_file_resolves():
    files = sorted((RAW / "Ally Verint Files Raw").glob("Ally Verint Activities *.xlsx"))
    assert files
    r = resolve(files[0])
    assert (r.outcome, r.client, r.feed, r.edl, r.edl_status) == (RESOLVED, "ally", "activities", "ally_activities",
                                                                  "inferred")


def test_cli_edl_resolve(capsys):
    assert cli.main(["edl-resolve", "demo/input/Demo Client 1/Demo_Orders_Report_20260115.xlsx",
                     "--clients", str(DEMO_CLIENTS), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["edl"] == "demo_orders" and out["feed"] == "orders" and out["edl_version"] == 1
    assert cli.main(["edl-resolve", "nowhere/Unknown_Report.xlsx", "--clients", str(DEMO_CLIENTS)]) == 1
    assert "no_edl_for_feed" in capsys.readouterr().out
    assert cli.main(["edl-resolve", "x.xlsx", "--clients", str(DEMO_CLIENTS), "--client", "nobody"]) == 1


# --------------------------------------------------------------------------- synthetic configurations

def _edl_doc(name: str, client: str, clients=None) -> dict:
    d = copy.deepcopy(yaml.safe_load(DEMO_EDL.read_text(encoding="utf-8")))
    d["identity"].update(name=name, client=client, status="inferred", confirmed_by=None, confirmed_on=None)
    d["identity"].pop("clients", None)
    if clients:
        d["identity"]["clients"] = clients
    return d


def _setup(tmp: Path, clients: list[dict], edls: list[dict], broken: tuple[str, ...] = ()) -> Path:
    (tmp / "edl").mkdir(parents=True, exist_ok=True)
    for d in edls:
        (tmp / "edl" / f"{d['identity']['name']}.yaml").write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    for b in broken:
        (tmp / "edl" / f"{b}.yaml").write_text("client: someone\ncolumns: []\n", encoding="utf-8")
    p = tmp / "clients.yaml"
    p.write_text(yaml.safe_dump({"clients": clients}, sort_keys=False), encoding="utf-8")
    return p


def test_no_feed_matches(tmp_path):
    p = _setup(tmp_path, [{"name": "acme", "folder_regex": "Acme", "feeds": [
        {"name": "sales", "file_regex": r"^Sales_\d{8}\.xlsx$", "edl": "acme_sales"}]}], [_edl_doc("acme_sales", "acme")])
    r = resolve(tmp_path / "Acme" / "Returns_20260101.xlsx", p)
    assert (r.outcome, r.client, r.edl) == (NO_EDL, "acme", None) and "sales" in r.reason
    r = resolve(tmp_path / "Elsewhere" / "Returns_20260101.xlsx", p)
    assert r.outcome == NO_EDL and r.client is None and r.client_by == "feeds"
    r = resolve(tmp_path / "Elsewhere" / "Sales_20260101.xlsx", p)      # folder unknown: the feeds decide
    assert (r.outcome, r.client, r.edl, r.client_by) == (RESOLVED, "acme", "acme_sales", "feeds")


def test_two_overlapping_feeds_are_ambiguous(tmp_path):
    p = _setup(tmp_path, [{"name": "acme", "folder_regex": "Acme", "feeds": [
        {"name": "sales", "file_regex": r"^Sales_\d{8}\.xlsx$", "edl": "acme_sales"},
        {"name": "any_sales", "file_regex": r"^Sales_.*\.xlsx$", "edl": "acme_sales_v2"}]}],
        [_edl_doc("acme_sales", "acme"), _edl_doc("acme_sales_v2", "acme")])
    r = resolve(tmp_path / "Acme" / "Sales_20260101.xlsx", p)
    assert r.outcome == AMBIGUOUS and {c["edl"] for c in r.candidates} == {"acme_sales", "acme_sales_v2"}
    assert resolve(tmp_path / "Acme" / "Sales_final.xlsx", p).edl == "acme_sales_v2"
    probs = feeds.validate(p)
    assert len(probs) == 1 and "'sales' and 'any_sales' both match the same file names" in probs[0]


def test_ambiguous_across_clients_when_the_folder_says_nothing(tmp_path):
    p = _setup(tmp_path, [
        {"name": "acme", "folder_regex": "Acme", "feeds": [{"name": "s", "file_regex": r"^Sales\.xlsx$", "edl": "e1"}]},
        {"name": "zeta", "folder_regex": "Zeta", "feeds": [{"name": "s", "file_regex": r"^Sales\.xlsx$", "edl": "e2"}]}],
        [_edl_doc("e1", "acme"), _edl_doc("e2", "zeta")])
    assert resolve(tmp_path / "x" / "Sales.xlsx", p).outcome == AMBIGUOUS
    assert resolve(tmp_path / "Zeta" / "Sales.xlsx", p).edl == "e2"
    assert resolve(tmp_path / "x" / "Sales.xlsx", p, client="acme").edl == "e1"
    assert feeds.validate(p) == []                           # overlap is checked within one client only


def test_client_with_one_edl_and_no_feeds_resolves_by_elimination(tmp_path):
    p = _setup(tmp_path, [{"name": "acme", "folder_regex": "Acme"},
                          {"name": "zeta", "folder_regex": "Zeta"}],
               [_edl_doc("acme_only", "acme"), _edl_doc("zeta_a", "zeta"), _edl_doc("zeta_b", "zeta")])
    r = resolve(tmp_path / "Acme" / "Anything.xlsx", p)
    assert (r.outcome, r.edl, r.edl_version) == (RESOLVED, "acme_only", 1)
    assert len(r.warnings) == 1 and r.warnings[0].startswith("edl_by_elimination")
    r = resolve(tmp_path / "Zeta" / "Anything.xlsx", p)                 # two EDLs: no elimination
    assert r.outcome == NO_EDL and "2 EDL(s)" in r.reason
    r = resolve(tmp_path / "Other" / "Anything.xlsx", p)                # client unknown: no elimination
    assert r.outcome == NO_EDL


def test_elimination_needs_no_feeds_and_unknown_client_and_unloadable_edl(tmp_path):
    p = _setup(tmp_path, [{"name": "acme", "folder_regex": "Acme",
                           "feeds": [{"name": "s", "file_regex": r"^S\.xlsx$", "edl": "broken_one"}]}],
               [_edl_doc("acme_only", "acme")], broken=("broken_one",))
    assert resolve(tmp_path / "Acme" / "Other.xlsx", p).outcome == NO_EDL     # has feeds: no elimination
    r = resolve(tmp_path / "Acme" / "S.xlsx", p)
    assert r.outcome == UNLOADABLE and "does not load" in r.reason
    assert resolve(tmp_path / "Acme" / "S.xlsx", p, client="nobody").outcome == UNKNOWN_CLIENT
    assert any("does not load" in x for x in feeds.validate(p))


def test_landing_folder_names_the_client(tmp_path):
    p = _setup(tmp_path, [{"name": "acme", "folder_regex": "^Acme$", "display_name": "Acme Trading Co",
                           "feeds": [{"name": "s", "file_regex": r"^S_\d\.xlsx$", "edl": "e1"}]}],
               [_edl_doc("e1", "acme")])
    r = resolve(tmp_path / "landing" / "acme-trading-co" / "raw" / "S_1.xlsx", p)
    assert (r.outcome, r.client_by) == (RESOLVED, "landing_folder")


def test_feeds_validation_errors(tmp_path):
    p = _setup(tmp_path, [
        {"name": "acme", "folder_regex": "Acme", "feeds": [
            {"name": "bad_rx", "file_regex": "^Sales_(\\d{8}\\.xlsx$", "edl": "acme_sales"},
            {"name": "other_client", "file_regex": r"^Other\.xlsx$", "edl": "zeta_sales"},
            {"name": "missing", "file_regex": r"^Missing\.xlsx$", "edl": "no_such_edl"},
            {"name": "a", "file_regex": r"^Report_\d{4}\.xlsx$", "edl": "acme_sales"},
            {"name": "b", "file_regex": r"^Report_[0-9]+\.xlsx$", "edl": "acme_sales"}]},
        {"name": "zeta", "folder_regex": "Zeta"}],
        [_edl_doc("acme_sales", "acme"), _edl_doc("zeta_sales", "zeta")])
    probs = "\n".join(feeds.validate(p))
    assert "acme/bad_rx: file_regex" in probs and "does not compile" in probs
    assert "acme/other_client: EDL 'zeta_sales' does not list client 'acme'" in probs
    assert "acme/missing: EDL 'no_such_edl' not found" in probs
    assert "feeds 'a' and 'b' both match the same file names" in probs
    assert len(feeds.validate(p)) == 4
    q = tmp_path / "bad_schema.yaml"
    q.write_text(yaml.safe_dump({"clients": [{"name": "acme", "folder_regex": "A", "feeds": [{"name": "x"}]}]}))
    assert any("schema" in x and "'file_regex' is a required property" in x for x in feeds.validate(q))
    with pytest.raises(feeds.FeedsError):
        resolve("x.xlsx", q)


def test_examples_cover_branches_and_optional_parts():
    ex = feeds.examples(r"^(Alpha|Beta)_\d{2}(_v\d)?\.xlsx$")
    assert {"Alpha_77.xlsx", "Beta_77.xlsx", "Alpha_77_v7.xlsx"} <= set(ex)
    assert feeds.examples("(") == []


# --------------------------------------------------------------------------- workbook round trip

def _all_edls() -> list[Path]:
    edl = ROOT / "config" / "edl"
    names = sorted(edl.glob("*.yaml"), key=lambda p: (not p.name.startswith("centene"), p.name))
    out = []
    for p in names + sorted((edl / "history").glob("*.yaml")) + [DEMO_EDL]:
        try:
            load_edl(p)
        except EdlError:
            continue                    # not an EDL template (e.g. a hand-written draft); see test_non_templates
        out.append(p)
    return out


def _sha(paths) -> dict[str, str]:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


@pytest.mark.parametrize("path", _all_edls(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_round_trip_export_import_is_equivalent(path, tmp_path):
    before = _sha(sorted((ROOT / "config" / "edl").rglob("*.yaml")))
    e = load_edl(path)
    _, xl = export(e, tmp_path / "export")
    wb = openpyxl.load_workbook(xl)
    assert wb.sheetnames == list(workbook.SHEETS)
    i = e.doc["identity"]
    kw = {"confirmed_by": i["confirmed_by"], "confirmed_on": i["confirmed_on"]} if i["status"] == "confirmed" else {}
    out = tmp_path / "import" / "edl" / f"{e.name}.yaml"
    for c in e.doc["columns"]:                                  # its mapping tables go next to the workbook
        if c.get("mapping_table"):
            shutil.copy2(ROOT / "config" / "mappings" / f"{c['mapping_table']}.csv", Path(xl).parent)
    r = import_workbook(xl, client=i["client"], name=e.name, out=out, **kw)
    assert r.errors == [] and r.open_items == [] and r.written, (r.errors, r.open_items)
    got = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert equivalent(yaml.safe_load(path.read_text(encoding="utf-8")), got) == []
    assert [c["name"] for c in got["columns"]] == e.column_names
    assert load_edl(out).version == e.version                    # the imported template loads
    assert _sha(sorted((ROOT / "config" / "edl").rglob("*.yaml"))) == before      # config/edl untouched


def test_round_trip_keeps_every_optional_field(tmp_path):
    """Fields no project EDL uses yet survive too: records, cleansing, uniqueness note, name_date null, mapping
    table, number rules, file_name_rule, derivation, a formula-looking example."""
    d = _edl_doc("synthetic_all", "acme", ["acme", "zeta"])
    d["file"].update(file_name_rule="strict", name_date=None, name_pattern=r"^All\.csv$", name_example="All.csv")
    d["records"] = {"on_invalid_record": "quarantine", "max_exception_share": 0.05}
    d["cleansing"] = {"approval": "per_file"}
    d["derivation"] = {"rows": 12, "files": 2}
    d["checks"]["uniqueness_key"] = None
    d["checks"]["uniqueness_note"] = "a customer may order twice a day"
    d["checks"]["business"] = [{"name": "t", "description": "times in order", "spec_check_kind": "time_order"}]
    d["rows"]["excluded"] = [{"name": "void", "reason": "void orders", "detect": {"column": "AMOUNT", "equals": "0"}},
                             {"name": "subtotal", "reason": "not data", "detect": None}]
    c = d["columns"]
    c[3]["mapping_table"] = "acme_ids"
    c[0]["example"] = "=NOT A FORMULA"
    c[0]["observed"] = {"pattern": {"rule": r"^=.*$", "words": "starts with =", "on_violation": None}}
    c[2]["observed"] = {"number": {"rule": {"min": -5, "max": 99.5, "max_chars": 8, "max_decimals": 2},
                                   "on_violation": None}}
    build_edl(copy.deepcopy(d))
    xl = workbook.write(d, tmp_path / "w.xlsx")
    (tmp_path / "acme_ids.csv").write_text("source,target\nA1,ACME-1\n", encoding="utf-8")
    r = import_workbook(xl, client="acme", name="synthetic_all", out=tmp_path / "cfg" / "edl" / "synthetic_all.yaml")
    assert r.errors == [] and r.open_items == [], (r.errors, r.open_items)
    assert equivalent(d, yaml.safe_load(r.out.read_text(encoding="utf-8"))) == []
    assert r.mappings["imported"] == ["acme_ids"]
    assert (tmp_path / "cfg" / "mappings" / "acme_ids.csv").read_bytes() == (tmp_path / "acme_ids.csv").read_bytes()


def test_cli_export_then_import(tmp_path, capsys):
    assert cli.main(["edl-export", str(DEMO_EDL), "--out", str(tmp_path)]) == 0
    out = tmp_path / "edl" / "demo_orders.yaml"
    args = ["edl-import", str(tmp_path / "demo_orders.xlsx"), "--client", "demo", "--name", "demo_orders",
            "--out", str(out)]
    assert cli.main(args) == 0
    assert "WARNING the workbook says confirmed; imported as inferred" in capsys.readouterr().out
    assert yaml.safe_load(out.read_text())["identity"]["status"] == "inferred"
    assert cli.main(args) == 1                                           # exists: refused without --replace
    assert "nothing written (give --replace" in capsys.readouterr().out
    assert cli.main(args + ["--replace", "--confirmed-by", "Client Person", "--confirmed-on", "2026-12-01"]) == 0
    got = yaml.safe_load(out.read_text())
    assert got["identity"]["version"] == 2 and got["identity"]["confirmed_by"] == "Client Person"
    assert got["identity"]["confirmed_on"] == "2026-12-01" and got["identity"]["status"] == "confirmed"
    assert yaml.safe_load((out.parent / "history" / "demo_orders.v1.yaml").read_text())["identity"]["version"] == 1


def test_default_output_is_a_temporary_folder(tmp_path):
    _, xl = export(load_edl(DEMO_EDL), tmp_path)
    r = import_workbook(xl, client="demo", name="demo_orders")
    assert r.written and ROOT not in r.out.parents and r.out.name == "demo_orders.yaml"


# --------------------------------------------------------------------------- broken workbooks, open items

def _wb(tmp: Path) -> Path:
    _, xl = export(load_edl(DEMO_EDL), tmp)
    return xl


def _edit(xl: Path, fn) -> Path:
    wb = openpyxl.load_workbook(xl)
    fn(wb)
    wb.save(xl)
    return xl


def _nothing_written(r, out: Path):
    assert not r.written and not out.exists() and not out.parent.exists()


@pytest.mark.parametrize("break_it, message", [
    (lambda wb: wb.remove(wb["Checks"]), "missing sheet(s) ['Checks']"),
    (lambda wb: wb["Columns"].cell(2, 3, "currency"), "unknown type 'currency'"),
    (lambda wb: wb["Columns"].cell(3, 2, "CUSTOMER_NAME"), "duplicate column 'CUSTOMER_NAME'"),
    (lambda wb: wb["Columns"].cell(1, 2, "Name of column"), "missing header column(s) ['EDL column']"),
    (lambda wb: setattr(wb["Columns"].cell(2, 2), "value", None), "a column without a name"),
], ids=["missing_sheet", "unknown_type", "duplicate_column", "missing_header", "empty_name"])
def test_broken_workbook_gives_clear_errors_and_writes_nothing(tmp_path, break_it, message):
    xl = _edit(_wb(tmp_path), break_it)
    out = tmp_path / "out" / "edl" / "demo_orders.yaml"
    r = import_workbook(xl, client="demo", name="demo_orders", out=out)
    assert any(message in e for e in r.errors), r.errors
    _nothing_written(r, out)


def test_not_a_workbook_and_bad_arguments(tmp_path):
    bad = tmp_path / "x.xlsx"
    bad.write_text("not a workbook")
    assert "cannot open x.xlsx" in import_workbook(bad, client="c", name="n").errors[0]
    assert import_workbook(bad, client="c", name="Bad Name").errors[0].startswith("--name")
    assert import_workbook(tmp_path / "none.xlsx", client="c", name="n").errors == [
        f"workbook {tmp_path / 'none.xlsx'} not found"]


def test_open_items_are_written_and_block_loading_and_linking(tmp_path):
    def edit(wb):
        ws = wb["Checks"]
        ws.append(["Team totals", "each team adds up to its total row", None, None, None])  # free text: no kind
        wb["Columns"].cell(2, 8).value = None                                               # a missing description
        wb["File rules"].cell(8, 2, "UTF-16")                                             # not an allowed word
        wb["Columns"].cell(1, 30, "Rule")                                                 # a column not in the format
        wb["Columns"].cell(3, 30, "trim and upper case")
    xl = _edit(_wb(tmp_path), edit)
    out = tmp_path / "edl" / "demo_orders.yaml"
    r = import_workbook(xl, client="demo", name="demo_orders", out=out)
    assert r.errors == [] and r.written
    items = {x["where"]: x for x in r.open_items}
    assert "no check kind" in items["Checks!Team totals"]["item"]
    assert items["File rules!Encoding"]["field"] == "file/encoding"
    assert any(x.get("field") == "columns/0/description" for x in r.open_items)
    assert any("Rule: 'trim and upper case' is not part of the format" in x["item"] for x in r.open_items)
    doc = yaml.safe_load(out.read_text())
    assert len(doc["open_items"]) == len(r.open_items) == 4
    assert "OPEN ITEM(S)" in out.read_text().splitlines()[2]
    with pytest.raises(EdlError, match="open item"):
        load_edl(out)
    spec = {"output": {"columns": [{"name": c["name"]} for c in doc["columns"]]}}
    with pytest.raises(EdlError):                    # a layout cannot link to it: the EDL does not even load
        link_problems(spec, load_edl(out))
    assert cli.main(["edl-import", str(xl), "--client", "demo", "--name", "demo_orders",
                     "--out", str(tmp_path / "again.yaml")]) == 3


def test_confirmed_import_needs_a_decision_per_observed_rule(tmp_path):
    _, xl = export(load_edl(ROOT / "config" / "edl" / "centene_agent_schedules.yaml"), tmp_path)
    r = import_workbook(xl, client="centene", name="centene_agent_schedules", out=tmp_path / "e.yaml",
                        confirmed_by="Client Person")
    assert r.written and r.open_items
    assert all("needs on violation warn or fail" in x["item"] for x in r.open_items)
    assert yaml.safe_load((tmp_path / "e.yaml").read_text())["identity"]["status"] == "confirmed"


def test_mapping_tables_versioned_or_missing(tmp_path):
    d = _edl_doc("acme_orders", "acme")
    d["columns"][3]["mapping_table"] = "acme_ids"
    xl = workbook.write(d, tmp_path / "src" / "acme.xlsx")
    out = tmp_path / "cfg" / "edl" / "acme_orders.yaml"
    r = import_workbook(xl, client="acme", name="acme_orders", out=out)
    assert r.mappings["missing"] == ["acme_ids"] and r.written and "not next to the workbook" in r.open_items[0]["item"]
    (tmp_path / "src" / "acme_ids.csv").write_text("source,target\nA,1\n", encoding="utf-8")
    r = import_workbook(xl, client="acme", name="acme_orders", out=out, replace=True)
    assert r.mappings["imported"] == ["acme_ids"] and r.open_items == [] and r.version == 2
    assert import_workbook(xl, client="acme", name="acme_orders", out=out, replace=True).mappings["unchanged"] == [
        "acme_ids"]
    (tmp_path / "src" / "acme_ids.csv").write_text("source,target\nA,1\nB,2\n", encoding="utf-8")
    import_workbook(xl, client="acme", name="acme_orders", out=out, replace=True)
    m = tmp_path / "cfg" / "mappings"
    assert (m / "history" / "acme_ids.v1.csv").read_text().count("\n") == 2 and "B,2" in (m / "acme_ids.csv").read_text()
    (tmp_path / "src" / "acme_ids.csv").write_text("code;value\n", encoding="utf-8")
    r = import_workbook(xl, client="acme", name="acme_orders", out=tmp_path / "other.yaml")
    assert "two columns (source, target)" in r.open_items[0]["item"]
    # a two-column client table with its own header is read positionally, noted, and stored as source,target
    (tmp_path / "src" / "acme_ids.csv").write_text("code,value\nA,1\n", encoding="utf-8")
    r = import_workbook(xl, client="acme", name="acme_orders", out=tmp_path / "o2" / "edl" / "x.yaml")
    assert r.open_items == [] and any("read as source,target" in w for w in r.warnings)
    assert (tmp_path / "o2" / "mappings" / "acme_ids.csv").read_text() == "source,target\nA,1\n"


BLUEPEAK = ROOT / "Bluepeak_EDL_Agent_Daily_Performance.xlsx"


@pytest.mark.skipif(not BLUEPEAK.is_file(), reason="Bluepeak workbook not in the project root")
def test_bluepeak_workbook_import_is_reported(tmp_path, capsys):
    """Informational: the workbook is imported to a temporary folder only; Bluepeak is not registered and nothing
    is written to config/. It is not in the canonical format yet, so it is refused with errors and open items."""
    before = _sha(sorted((ROOT / "config").rglob("*.yaml")) + sorted((ROOT / "config").rglob("*.csv")))
    out = tmp_path / "edl" / "bluepeak.yaml"
    r = import_workbook(BLUEPEAK, client="bluepeak", name="bluepeak_agent_daily_performance", out=out)
    print(f"Bluepeak workbook: {len(r.errors)} error(s), {len(r.open_items)} open item(s), "
          f"mapping tables missing: {r.mappings['missing']}")
    assert r.errors or r.open_items
    assert _sha(sorted((ROOT / "config").rglob("*.yaml")) + sorted((ROOT / "config").rglob("*.csv"))) == before
