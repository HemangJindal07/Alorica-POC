"""
Client isolation: a layout (spec) and an EDL apply only to the clients listed in them. Recognition matches
client + fingerprint, so a file of a new client is never converted with another client's approved layout,
even when the report looks identical. A new client reusing the reading rules gets its own layout
(`inherits:`), linked to its own EDL, with its own approval.

Also: the landing slug rule agrees with the dashboard's; the validator rounds with exact arithmetic; the demo
layouts can be approved with the documented command.
"""

from __future__ import annotations

import importlib.util
import inspect
import re
import shutil
from pathlib import Path

import pytest
import yaml
from openpyxl import Workbook, load_workbook

from src.batch.runner import RunConfig, run
from src.batch.sources import landing_slug, load_input_config
from src.converter.chain import compile_chain
from src.converter.spec import SpecError, load_spec
from src.validator import conversions as vconv
from tests.data import F1_DIR, F2_FILES, approved_files, needs_raw
from tests.test_batch import copy_specs
from tests.test_engine_synthetic import f1_book
from tests.test_transform_status import _approve_in_place, _make_demo

ROOT = Path(__file__).resolve().parent.parent
X = "democlient_x"


def _runcfg(root: Path, out: Path, specs: Path, clients: list[tuple[str, str]], run_id="r1") -> RunConfig:
    return RunConfig(root=root, out_root=out, specs_dir=specs, workers=2, settle_seconds=0, timeout_s=120,
                     run_id=run_id, clients=[(re.compile(rx), name) for rx, name in clients])


def _by_name(summary) -> dict[str, dict]:
    return {Path(f["rel"]).name: f for f in summary["files"]}


# --------------------------------------------------------------------------- F1-style (synthetic) workbooks

ALLY = ("Ally Verint Files Raw", "ally")
NEWC = ("DemoClient X", X)


def _f1_tree(tmp_path: Path) -> Path:
    root = tmp_path / "in"
    rows = [("X-Open", 1.5, 0)]
    (root / "Ally Verint Files Raw").mkdir(parents=True)
    f1_book(root / "Ally Verint Files Raw" / "Ally Verint Activities 010126.xlsx", rows)
    (root / "DemoClient X").mkdir()
    shutil.copy2(root / "Ally Verint Files Raw" / "Ally Verint Activities 010126.xlsx",
                 root / "DemoClient X" / "Ally Verint Activities 010126.xlsx")
    (root / "Unregistered Folder").mkdir()
    shutil.copy2(root / "Ally Verint Files Raw" / "Ally Verint Activities 010126.xlsx",
                 root / "Unregistered Folder" / "Ally Verint Activities 010126.xlsx")
    wb = Workbook()
    wb.active.append(["Something else entirely"])
    wb.active.append(["Col A", "Col B"])
    wb.active.append(["x", 1])
    wb.save(root / "DemoClient X" / "Unknown Report.xlsx")
    return root


def test_another_clients_approved_layout_is_never_used(tmp_path):
    specs = copy_specs(tmp_path, approved=("verint_activity_rollup",))
    root = _f1_tree(tmp_path)
    summary, _ = run(_runcfg(root, tmp_path / "out", specs, [ALLY, NEWC]))
    st = {f["rel"]: f for f in summary["files"]}
    # fully set up client: published with its own approved layout
    assert st["Ally Verint Files Raw/Ally Verint Activities 010126.xlsx"]["status"] == "published"
    # same workbook, new registered client: NOT converted with Ally's layout/EDL
    x = st["DemoClient X/Ally Verint Activities 010126.xlsx"]
    assert x["status"] == "needs_layout", x
    assert "no approved layout for client democlient_x" in x["reason"]
    assert "verint_activity_rollup of client(s) ally" in x["reason"]
    assert not (tmp_path / "out" / X).exists()                       # nothing published for the new client
    md = (tmp_path / "out" / "needs_layout" / X / "Ally Verint Activities 010126.reason.md").read_text()
    assert "Another client's layout" in md and "inherits" in md
    # registered client, unknown layout
    u = st["DemoClient X/Unknown Report.xlsx"]
    assert u["status"] == "needs_layout" and "no approved layout for client democlient_x" in u["reason"]
    # unregistered folder
    n = st["Unregistered Folder/Ally Verint Activities 010126.xlsx"]
    assert n["status"] == "failed" and n["failure_kind"] == "no_client_mapping"


@needs_raw
@pytest.mark.real_data
def test_real_f1_workbook_under_a_new_client_needs_its_own_layout(tmp_path):
    src = next(p for n, p in sorted(approved_files().items()) if p.parent == F1_DIR and n not in F2_FILES)
    root = tmp_path / "in"
    (root / "DemoClient X").mkdir(parents=True)
    shutil.copy2(src, root / "DemoClient X" / src.name)              # temp copy; Raw/ is only read
    specs = copy_specs(tmp_path, approved=("verint_activity_rollup",))
    summary, code = run(_runcfg(root, tmp_path / "out", specs, [ALLY, NEWC]))
    [f] = summary["files"]
    assert f["status"] == "needs_layout" and "no approved layout for client democlient_x" in f["reason"]
    assert code == 3 and not (tmp_path / "out" / X).exists()


# --------------------------------------------------------------------------- the demo: own layout via inherits

def _register_x(demo: Path) -> None:
    """democlient_x: its own folder, its own EDL (same columns) and its own layout inheriting the reading
    rules of demo_orders_report."""
    cfg = demo / "config"
    doc = yaml.safe_load((cfg / "clients.yaml").read_text(encoding="utf-8"))
    doc["clients"].append({"name": X, "folder_regex": "^DemoClient X$", "display_name": "DemoClient X"})
    (cfg / "clients.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    shutil.copy2(demo / "input" / "Demo Client 1" / "Demo_Orders_Report_20260115.xlsx",
                 (demo / "input" / "DemoClient X").mkdir(parents=True) or
                 demo / "input" / "DemoClient X" / "Demo_Orders_Report_20260115.xlsx")


def _own_layout_for_x(demo: Path, parent_version: int = 1, clients=(X,)) -> Path:
    cfg = demo / "config"
    edl = yaml.safe_load((cfg / "edl" / "demo_orders.yaml").read_text(encoding="utf-8"))
    edl["identity"].update(name="demo_x_orders", client=X, clients=[X])
    (cfg / "edl" / "demo_x_orders.yaml").write_text(yaml.safe_dump(edl, sort_keys=False, allow_unicode=True),
                                                    encoding="utf-8")
    p = cfg / "specs" / "demo_x_orders.yaml"
    p.write_text(f"""\
schema_version: 1
name: demo_x_orders
edl: demo_x_orders
clients: {list(clients)}
inherits: {{layout: demo_orders_report, version: {parent_version}}}   # same reading rules, own approval
version: 1
status: approved
approval: {{approved_by: Test Approver, approved_on: '2026-12-10', edl_version: 1}}
references: {{dir: null, files: []}}
""", encoding="utf-8")
    return p


def _demo_cfg(demo: Path, out: Path, run_id: str) -> RunConfig:
    inp = load_input_config(demo / "config" / "clients.yaml", demo.parent)
    return RunConfig(root=inp.raw_root, out_root=out, specs_dir=demo / "config" / "specs", clients=inp.entries,
                     workers=2, settle_seconds=0, timeout_s=120, run_id=run_id, inputs=inp,
                     source_override="raw_folder")


def test_new_client_with_its_own_inherited_layout_is_published(tmp_path):
    demo = _make_demo(tmp_path)
    _approve_in_place(demo)
    _register_x(demo)
    out = tmp_path / "out"
    s1, _ = run(_demo_cfg(demo, out, "r1"))
    st = _by_name(s1)
    x = next(f for f in s1["files"] if f["client"] == X)
    assert x["status"] == "needs_layout" and "of client(s) demo_client_1" in x["reason"]
    assert st["Demo_Order_Export_20260115.xlsx"]["status"] == "published"
    # set up democlient_x: own EDL + own layout inheriting the reading rules -> published, byte-identical CSV
    _own_layout_for_x(demo)
    s2, code = run(_demo_cfg(demo, out, "r2"))
    x = next(f for f in s2["files"] if f["client"] == X)
    assert x["status"] == "published" and x["spec"] == "demo_x_orders@1" and code == 0, x
    mine = (out / X / "orders" / "Demo_Orders_20260115.csv").read_bytes()
    assert mine == (out / "demo_client_1" / "orders" / "Demo_Orders_20260115.csv").read_bytes()


def test_layout_clients_must_be_clients_of_its_edl(tmp_path):
    demo = _make_demo(tmp_path)
    p = _own_layout_for_x(demo, clients=(X, "demo_client_1"))
    with pytest.raises(SpecError, match=r"\['demo_client_1'\] are not clients of EDL demo_x_orders"):
        load_spec(p)


def test_inherited_layout_pins_the_parent_version(tmp_path):
    demo = _make_demo(tmp_path)
    p = _own_layout_for_x(demo, parent_version=2)
    with pytest.raises(SpecError, match="is now v1, this layout pins v2"):
        load_spec(p)


# --------------------------------------------------------------------------- landing slug = dashboard slug

def _dashboard_slugify():
    spec = importlib.util.spec_from_file_location("dash_database", ROOT / "src" / "dashboard" / "database.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)                                       # import only: no database is created
    return mod.slugify


def test_landing_slug_is_the_dashboards_slug():
    slugify = _dashboard_slugify()
    names = [c["name"] for c in yaml.safe_load((ROOT / "config" / "clients.yaml").read_text())["clients"]]
    names += [c.get("display_name") for c in yaml.safe_load((ROOT / "config" / "clients.yaml").read_text())["clients"]
              if c.get("display_name")]
    names += ["Demo Client 1", "Demo Client 2", "DemoClient X", "Northwind Traders", "Contoso Ltd.", "José & Co",
              "  --  ", "CON", "lpt1", "a" * 80, "Ünïcödé Ñame 2026"]
    for n in names:
        assert landing_slug(n) == slugify(n), n
    inp = load_input_config(ROOT / "config" / "clients.yaml", ROOT)
    for c in inp.clients:                                              # the real clients' landing folders
        assert c.landing_folder == slugify(c.name), c.name
        assert inp.kind_for(c.name) == "raw_folder"                    # Raw/ for now


# --------------------------------------------------------------------------- exact rounding in the validator

def test_validator_rounding_is_exact_on_float_cells(tmp_path):
    src = inspect.getsource(vconv._round) + inspect.getsource(vconv._number)
    assert not re.search(r"(?<![_.\w])round\(", src) and not re.search(r"float\((?!\"inf\")", src)  # Decimal only
    wb = Workbook()
    for v in (1.005, 2.675, 10.005, -12.345):
        wb.active.append([v])
    wb.save(tmp_path / "n.xlsx")
    cells = [r[0].value for r in load_workbook(tmp_path / "n.xlsx").active.iter_rows()]
    assert all(type(c) is float for c in cells)
    want = {"half_up": ["1.01", "2.68", "10.01", "-12.35"], "half_even": ["1.00", "2.68", "10.00", "-12.34"],
            "half_ceiling": ["1.01", "2.68", "10.01", "-12.34"]}
    assert [f"{round(c, 2):.2f}" for c in cells[:3]] == ["1.00", "2.67", "10.01"]   # float rounding would be wrong
    for mode, expect in want.items():
        step = [{"number": {"decimals": 2, "rounding": mode}}]
        v = vconv.VChain(step, Path("x/specs/s.yaml"))
        assert [v.apply(c)[0] for c in cells] == expect, mode
        assert [compile_chain(step, None, "t").run(c)[0] for c in cells] == expect, mode


# --------------------------------------------------------------------------- demo approve commands

def test_documented_demo_approve_commands_work(tmp_path, monkeypatch):
    """`python -m src.cli approve <layout> --by <name> --specs demo/config/specs --out demo/output` after a run,
    for both demo layouts (in a temporary copy of the demo)."""
    from src.cli import main
    demo = _make_demo(tmp_path)
    for s in (demo / "config" / "specs").glob("*.yaml"):     # this copy's reference CSVs (absolute path)
        s.write_text(s.read_text(encoding="utf-8").replace("dir: demo/reference", f"dir: {demo}/reference"),
                     encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "demo" / "output"
    inp = load_input_config(demo / "config" / "clients.yaml", tmp_path)
    run(RunConfig(root=inp.landing_root, out_root=out, specs_dir=demo / "config" / "specs", clients=inp.entries,
                  workers=2, settle_seconds=0, timeout_s=120, run_id="r1", inputs=inp))
    for layout in ("demo_orders_report", "demo_order_export"):
        assert main(["approve", layout, "--by", "Test Approver", "--specs", "demo/config/specs",
                     "--out", "demo/output"]) == 0
        assert load_spec(demo / "config" / "specs" / f"{layout}.yaml").status == "approved"
