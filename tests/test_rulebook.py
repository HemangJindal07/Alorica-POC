"""
`cli rulebook <layout>`: a readable rule book per layout and client (recognition, row rules, Excel → EDL columns,
conversions, dropped columns and rows with reasons, checks, EDL link and versions), exported as .md and .xlsx
without client values; and its view on the Layouts & EDL page. F1/F3 use the committed layouts (no data is read);
the chain examples use the SYNTHETIC demo.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

from tests.test_dashboard_transform import _frames, _text, page
from tests.test_transform_status import ROOT, _cli_clients, _make_demo

SECTIONS = ["Overview", "Recognition", "Column spans", "Rows", "Columns (Excel → EDL)", "Conversions",
            "Dropped by design", "Checks", "Output file", "Layout notes"]


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "src.cli", *args], cwd=ROOT, capture_output=True, text=True)


def _export(tmp: Path, layout: str, *extra: str) -> tuple[str, openpyxl.Workbook]:
    p = cli("rulebook", layout, "--out", str(tmp), *extra)
    assert p.returncode == 0, p.stdout + p.stderr
    md = next(tmp.glob(f"{layout}.*.rulebook.md"))
    return md.read_text(encoding="utf-8"), openpyxl.load_workbook(md.with_suffix(".xlsx"))


def _no_client_values(text: str, spec_path: Path) -> None:
    """Reference file names, EDL examples / source-of-truth notes and local value lists stay out. A value that the
    layout itself names (e.g. an excluded row's label) may appear: it describes the layout."""
    spec = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    layout_text = spec_path.read_text(encoding="utf-8")
    for f in spec["references"]["files"]:
        assert f["source"] not in text and f["reference"] not in text
    edl_p = ROOT / "config" / "edl" / f"{spec['edl']}.yaml"
    edl = yaml.safe_load(edl_p.read_text(encoding="utf-8"))
    assert edl["identity"]["source_of_truth"].split("(")[0].strip() not in text
    for c in edl["columns"]:
        ex = str(c.get("example", ""))
        if len(ex) >= 5 and ex not in layout_text:
            assert ex not in text, (c["name"], "example")
    local = ROOT / "config" / "edl" / "local" / f"{spec['edl']}.values.yaml"
    if local.exists():                                       # local only (git-ignored); checked when present
        vals = [str(v) for vs in (yaml.safe_load(local.read_text()) or {}).get("columns", {}).values() for v in vs]
        leaked = [v for v in vals if len(v) >= 4 and v in text and v not in layout_text]
        assert not leaked, f"{len(leaked)} allowed value(s) in the rule book"


def test_f1_rule_book(tmp_path):
    md, wb = _export(tmp_path, "verint_activity_rollup")
    assert md.startswith("# Rule book: verint_activity_rollup v1 for client ally")
    assert [f"## {s}" in md for s in SECTIONS] == [True] * len(SECTIONS)
    assert "| Report title | EMPLOYEE ACTIVITY ROLL UP |" in md
    assert "Activity (B), Paid Time (Hours) (D), Unpaid Time (Hours) (H), Total Time (Hours) (I)" in md
    assert "| Paid Time (Hours) | 1 | D..G | dropped by design (paid_time) |" in md
    assert "| Total Time (Hours) | 1 | I..J | CSV column Duration |" in md
    assert "| 5 | Duration | heading 'Total Time (Hours)', columns I..J, on data rows |" in md
    assert "number as Excel shows it in General format" in md
    assert "| paid_time | heading(s) ['Paid Time (Hours)'] on rule(s) ['activity_row'] | Paid Time (Hours) is not in " \
           "the reference output" in md
    assert "dropped by design (records_merge_activity_rows); still summed by the totals check" in md
    assert "ally_activities v1 (inferred)" in md and "| EDL version the approval covers | 1 |" in md
    assert "| block_totals_match | block_totals | per employee block" in md
    assert "known values (list kept locally, not shown)" in md
    assert "nothing is dropped silently" in md
    assert wb.sheetnames == ["Overview", "Recognition", "Column spans", "Rows", "Columns (Excel to EDL)",
                             "Conversions", "Dropped by design", "Checks", "Output file", "Layout notes"]
    assert wb["Dropped by design"]["A4"].value == "paid_time"
    _no_client_values(md, ROOT / "config/specs/verint_activity_rollup.yaml")
    _no_client_values("\n".join(str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value),
                      ROOT / "config/specs/verint_activity_rollup.yaml")


def test_f3_rule_book(tmp_path):
    md, wb = _export(tmp_path, "nice_agent_schedules", "--client", "centene")
    v = yaml.safe_load((ROOT / "config/specs/nice_agent_schedules.yaml").read_text())["version"]
    assert md.startswith(f"# Rule book: nice_agent_schedules v{v} for client centene")
    assert "Date (C), Start (D), End (E), Scheduled Activity (F), Start (H), End (K)" in md
    assert "| Start | 2 | H..J | CSV column Actual Start |" in md
    assert "| 7 | Actual Start | heading 'Start' (#2), columns H..J, on data rows | no |" in md
    assert "| 1 | Date | heading 'Date', column C, on data rows | within the agent block |" in md
    assert "dropped by design (day_off_rows)" in md and "| orphan_headers | row rule(s) ['orphan_agent_header'] |" in md
    assert "orphan headers (orphan_agent_header): exclude and count" in md
    assert "| report_dates_consistent | report_date_consistency |" in md
    _no_client_values(md, ROOT / "config/specs/nice_agent_schedules.yaml")
    assert "Columns (Excel to EDL)" in wb.sheetnames


def test_refusals():
    p = cli("rulebook", "verint_activity_rollup", "--client", "centene", "--json")
    assert p.returncode == 1 and "is not a layout of client centene" in p.stdout
    p = cli("rulebook", "no_such_layout", "--json")
    assert p.returncode == 1 and p.stdout.startswith("REFUSED")


def test_chains_and_per_file_cleansing_in_words(tmp_path):
    demo = _make_demo(tmp_path)
    _make_demo(tmp_path, "--formats-demo")
    p = cli("rulebook", "demo_order_export_f", "--specs", str(demo / "config/specs"), "--json")
    assert p.returncode == 0, p.stdout + p.stderr
    book = json.loads(p.stdout)[0]
    conv = book["sections"]["Conversions"]
    steps = {c: [s for col, s in conv[1:] if col == c] for c in {r[0] for r in conv[1:]}}
    assert any("write MM/DD/YYYY" in s for s in steps["ORDER_DATE"])
    assert any("number: plain decimal, 0 decimal(s), rounding half up" in s for s in steps["AMOUNT"])
    over = dict(book["sections"]["Overview"][1:])
    assert over["Cleansing approval"].startswith("per_file")
    assert len(over["Conversion chains fingerprint"]) == 12
    p = cli("rulebook", "demo_orders_report", "--specs", str(demo / "config/specs"), "--json")
    conv = json.loads(p.stdout)[0]["sections"]["Conversions"]
    assert ("CUSTOMER_ID", "1. map through table demo_customer_ids v1, 12 rows (contents kept in the mappings "
            "folder); key compared after trim, upper; a value not in the table: fail (library customer_id_std)") \
        in [tuple(r) for r in conv[1:]]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    demo = _make_demo(tmp_path)
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(tmp_path / "out"))
    from streamlit import cache_data
    cache_data.clear()
    return demo


def test_layouts_page_shows_the_rule_book_and_exports_it(env):
    at = page("Layouts_and_EDL").run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Rule book: demo_orders_report v1 for client demo_client_1" in text
    assert "Dropped by design" in text or "Checks" in text
    frames = _frames(at)
    cols = next(f for f in frames if "Excel source" in f.columns)
    assert "CUSTOMER_ID" in set(cols["CSV column"])
    btn = next(b for b in at.button if b.key.startswith("rb_demo_orders_report_demo_client_1"))
    btn.click().run()
    assert not at.exception, at.exception
    labels = [b.label for b in at.get("download_button")]
    assert "Download demo_orders_report.demo_client_1.rulebook.md" in labels
    assert "Download demo_orders_report.demo_client_1.rulebook.xlsx" in labels
