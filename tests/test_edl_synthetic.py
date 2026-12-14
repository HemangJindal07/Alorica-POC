"""
EDL derivation, templates and export on SYNTHETIC data only (Step 7 follow-up: src/edl ≥ 85 % on the CI-safe
suite). The real derivation (on the certified outputs) stays in test_edl.py as a real_data test.
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest
import yaml

from src.converter.engine import convert_file
from src.edl.derive import derive, read_csv, report_md
from src.edl.export import export, human_name, to_markdown
from src.edl.template import EdlError, build_edl, human_pattern, load_edl
from tests.spec_util import draft_copies
from tests.test_engine_synthetic import F1, F3, f1_book, F3Book

ROOT = Path(__file__).resolve().parent.parent


def _templates() -> dict:
    s = importlib.util.spec_from_file_location("derive_edl", ROOT / "scripts" / "derive_edl.py")
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m.TEMPLATES


def _cfg(name: str) -> dict:
    """The real derivation settings; the made-up examples are adjusted to the synthetic ID shapes."""
    cfg = copy.deepcopy({**_templates()[name], "name": name})
    cfg["examples"]["Agent ID"] = "1234" if name.startswith("centene") else "AB1CD2"
    return cfg


def _f3_csvs(tmp: Path, n: int = 3) -> list[Path]:
    out = []
    for k in range(n):
        b = F3Book(); b.section()
        for a in range(25):
            b.agent(1000 + a, f"Agent{a}, Test")
            b.shift(["Open", "X-Rest", "X-Meal"][a % 3], "9:00 AM", "10:00 AM")
            b.act("Open", "10:00 AM", "5:00 PM")
        b.agent(4000 + k, "Off, Day"); b.put(C="01/01/26", D="Off")
        b.footer()
        x = b.save(tmp / f"Centene_Schedules_2026010{k + 1}.xlsx")
        res = convert_file(x, spec=F3, dry_run=True, out_root=tmp / "o", run_id=str(k))
        assert res.status == "ok"
        out.append(res.csv_path)
    return out


def _f1_csvs(tmp: Path) -> list[Path]:
    out = []
    for k, d in enumerate(("01", "02")):
        rows = [(f"X-Act{i}", 0.25 * (i + 1), 0) for i in range(3)] + [("Records Merge Activity", 0, 0.5)]
        x = f1_book(tmp / f"Ally Verint Activities 01{d}26.xlsx", rows)
        res = convert_file(x, spec=F1, dry_run=True, out_root=tmp / "o1", run_id=str(k))
        out.append(res.csv_path)
    return out


@pytest.mark.parametrize("name", ["centene_agent_schedules", "ally_activities"])
def test_derivation_on_synthetic_outputs_gives_a_valid_linked_template(name, tmp_path):
    cfg = _cfg(name)
    sdoc = yaml.safe_load((draft_copies() / f"{cfg['spec']}.yaml").read_text())
    csvs = _f3_csvs(tmp_path) if name.startswith("centene") else _f1_csvs(tmp_path)
    if name.startswith("ally"):
        csvs = [p for p in csvs if p]
        assert all(p.exists() for p in csvs)
    doc, rep = derive(cfg, sdoc, csvs[:-1], csvs[-1:])
    assert rep["problems"] == []
    edl = build_edl(doc)                                            # schema + cross-checks
    assert edl.column_names == [c["name"] for c in sdoc["output"]["columns"]]
    assert doc["file"]["bom"] is True and doc["file"]["line_ending"] == "crlf"
    assert rep["uniqueness"]["holds"]
    md = report_md(rep)
    assert "| BOM | yes |" in md and "Uniqueness key candidate" in md and "**holds**" in md
    assert all(c["source"] and c["description"] for c in doc["columns"])
    if name.startswith("ally"):
        assert any(x["name"] == "records_merge_activity" for x in doc["rows"]["excluded"])


def test_derivation_reports_problems_and_broken_uniqueness(tmp_path):
    name = "centene_agent_schedules"
    cfg = _cfg(name)
    sdoc = yaml.safe_load((draft_copies() / "nice_agent_schedules.yaml").read_text())
    a, b = _f3_csvs(tmp_path, 2)
    data = b.read_bytes()
    lines = data.split(b"\r\n")
    dup = tmp_path / "Centene_Schedules_20260109.csv"
    dup.write_bytes(b"\r\n".join(lines[:2] + [lines[1]] + lines[2:]))           # a repeated row
    lf = tmp_path / "Centene_Schedules_20260110.csv"
    lf.write_bytes(data[3:].replace(b"\r\n", b"\n") + b",,,,,,,\n,,,,,,,\n")       # no BOM, LF, padded
    doc, rep = derive(cfg, sdoc, [a], [dup, lf])
    assert "BOM differs between files" in rep["problems"] and "line endings are mixed" in rep["problems"]
    assert not rep["uniqueness"]["holds"] and doc["checks"]["uniqueness_key"] is None
    assert "does not hold" in doc["checks"]["uniqueness_note"]
    md = report_md(rep)
    assert "**does not hold**" in md and "**Problems:**" in md
    r = read_csv(lf)
    assert r["trailing_empty_rows"] == 2 and r["lf_only"] > 0 and not r["bom"]


# --------------------------------------------------------------------------- template loading and checks

def _doc():
    return copy.deepcopy(load_edl("centene_agent_schedules").doc)


BAD = {
    "unsupported strptime directive": (lambda d: d["columns"][0].update(format="%Y-%Q"), "unsupported strptime"),
    "number rule on a text column": (lambda d: d["columns"][2].setdefault("observed", {}).update(
        number={"rule": {"min": 0}, "on_violation": None}), "observed number rule only for number columns"),
    "name_date group missing": (lambda d: d["file"]["name_date"].update(group="day"), "is not a named group"),
    "name example does not match": (lambda d: d["file"].update(name_example="x.csv"), "does not match name_pattern"),
    "bad name pattern": (lambda d: d["file"].update(name_pattern="^(unclosed"), "bad name_pattern"),
    "excluded row on unknown column": (lambda d: d["rows"]["excluded"].append(
        {"name": "x", "reason": "r", "detect": {"column": "Nope", "equals": "y"}}), "is not a column"),
    "duplicate column": (lambda d: d["columns"].append(copy.deepcopy(d["columns"][0])), "duplicate names"),
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_bad_template_cross_checks(case):
    d = _doc()
    fn, msg = BAD[case]
    fn(d)
    with pytest.raises(EdlError, match=msg):
        build_edl(d)


def test_load_edl_errors_and_values_file(tmp_path):
    with pytest.raises(EdlError, match="not found"):
        load_edl("no_such_template", tmp_path)
    (tmp_path / "broken.yaml").write_text("a: [unclosed\n")
    with pytest.raises(EdlError, match="yaml"):
        load_edl(tmp_path / "broken.yaml")
    d = _doc()
    p = tmp_path / "t.yaml"
    p.write_text(yaml.safe_dump(d, sort_keys=False))
    e = load_edl(p)
    assert e.values_for("Agent ID") == (None, "no allowed-values rule")
    vf = next(c for c in d["columns"] if "allowed_values" in c.get("observed", {}))["observed"]["allowed_values"]["values_file"]
    assert "not found" in e.values_for("Activity")[1]
    (tmp_path / vf).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / vf).write_text("columns: [unclosed\n")
    assert "unreadable" in e.values_for("Activity")[1]
    (tmp_path / vf).write_text(yaml.safe_dump({"columns": {"Other": ["a"]}}))
    assert "has no list" in e.values_for("Activity")[1]
    (tmp_path / vf).write_text(yaml.safe_dump({"columns": {"Activity": ["Open", 1]}}))
    assert e.values_for("Activity") == (["Open", "1"], "")


def test_plain_words_and_export(tmp_path):
    assert human_pattern(r"^\d{3,6}$") == "3 to 6 digits"
    assert human_pattern(r"^[A-Z0-9]{6}$") == "6 characters: digits and capital letters"
    assert human_pattern(r"^\d{1,2}:\d{2} (AM|PM)$").startswith("written as 9[9]:99 AM/PM")
    assert human_pattern(r"^\S(.*\S)?$") == "no leading or trailing spaces"
    assert human_pattern(r"^(x|y)+$") == "pattern ^(x|y)+$"
    e = load_edl("centene_agent_schedules")
    assert human_name(e.file).startswith("Centene_Schedules_YYYYMMDD")
    d = copy.deepcopy(e.doc)                                            # a CONFIRMED template exports its decisions
    d["identity"].update(status="confirmed", confirmed_by="Client Person", confirmed_on="2026-12-10")
    for c in d["columns"]:
        for r in c.get("observed", {}).values():
            r["on_violation"] = "warn"
    md = to_markdown(build_edl(d))
    assert "Client Person on 2026-12-10" in md and "confirmed (pattern: warn" in md
    m, x = export(build_edl(d), tmp_path)
    assert m.exists() and x.exists()
