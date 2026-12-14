"""
Centene EDL v2 / F3 layout v3: the four time columns are written 24-hour HH:mm. SYNTHETIC workbooks only.

- the conversion (engine chain and the validator's own chain) on midnight, noon and the edges;
- overnight shifts and activities: written as converted, no date inferred, the time-order checks still pass;
- reference_match with declared format changes: passes only if every other column is identical and each declared
  column equals the reference value through the declared conversion (validator's own code);
- the layout refuses a declared change on a column without a conversion chain.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
import yaml

from src.converter.chain import ConvertError, date_step
from src.converter.engine import convert_file
from src.converter.spec import SPECS_DIR, SpecError, build_spec, load_spec
from src.validator.checks import reference_compare, validate
from src.validator.conversions import VChain
from src.validator.normalise import Refused
from src.validator.spec_data import load as vload
from tests.test_engine_synthetic import F3Book

STEP = {"input": ["%I:%M %p"], "output": "%H:%M"}
CASES = [("12:00 AM", "00:00"), ("12:15 AM", "00:15"), ("12:59 AM", "00:59"), ("1:05 AM", "01:05"),
         ("11:30 AM", "11:30"), ("12:00 PM", "12:00"), ("12:30 PM", "12:30"), ("1:00 PM", "13:00"),
         ("11:59 PM", "23:59"), ("09:00 AM", "09:00")]
TIMES = ["Schedule Start", "Schedule End", "Actual Start", "Actual End"]


@pytest.mark.parametrize("src,want", CASES)
def test_12h_to_24h_engine_and_validator_agree(src, want):
    assert date_step(src, STEP) == want
    assert VChain([{"date": STEP}], SPECS_DIR / "x.yaml").apply(src)[0] == want


@pytest.mark.parametrize("bad", ["13:00 PM", "0:30 AM", "9:00", "9:00 XM", "", "12:60 AM"])
def test_not_a_12h_time_is_refused_by_both(bad):
    with pytest.raises(ConvertError):
        date_step(bad, STEP)
    with pytest.raises(Refused):
        VChain([{"date": STEP}], SPECS_DIR / "x.yaml").apply(bad)


def test_layout_v3_and_edl_v2_write_the_four_times_24h():
    s = load_spec(SPECS_DIR / "nice_agent_schedules.yaml")
    assert s.edl.version == 2 and not s.edl_problems
    assert sorted(s.chains) == sorted(TIMES)
    assert {c["name"]: c["format"] for c in s.edl.doc["columns"] if c["name"] in TIMES} == dict.fromkeys(TIMES, "%H:%M")
    assert [d["column"] for d in s.raw["references"]["declared_changes"]] == TIMES


def _csv(p: Path) -> list[list[str]]:
    return list(csv.reader(io.StringIO(p.read_bytes().decode("utf-8-sig"), newline="")))


def _config_copy(base: Path, values: bool) -> Path:
    """The layout and its EDL copied into `base` WITHOUT the git-ignored config/edl/local/ folder; with values=True a
    SYNTHETIC allowed-values file (the activities this test writes) is added. The tests never read the real one."""
    import shutil
    specs, edl = base / "config" / "specs", base / "config" / "edl"
    specs.mkdir(parents=True)
    shutil.copy(SPECS_DIR / "nice_agent_schedules.yaml", specs)
    shutil.copytree(SPECS_DIR.parent / "edl", edl, ignore=shutil.ignore_patterns("local"))
    if values:
        (edl / "local").mkdir()
        (edl / "local" / "centene_agent_schedules.values.yaml").write_text(
            yaml.safe_dump({"template": "centene_agent_schedules", "columns": {"Activity": ["Open", "Lunch"]}}),
            encoding="utf-8")
    return specs / "nice_agent_schedules.yaml"


@pytest.mark.parametrize("values", [True, False], ids=["local-values", "no-local-values"])
def test_midnight_and_overnight_shift_end_to_end(tmp_path, values):
    b = F3Book(); b.section()
    b.agent(101, "Doe, Jane")
    b.shift("Open", "10:00 PM", "12:15 AM", ss="10:00 PM", se="6:00 AM")     # overnight shift
    b.act("Lunch", "12:15 AM", "12:45 AM")                                    # just after midnight
    b.act("Open", "12:45 AM", "6:00 AM")
    b.agent(202, "Roe, Rick")
    b.shift("Open", "12:00 AM", "12:00 PM", ss="12:00 AM", se="12:00 PM")     # midnight to noon
    b.footer()
    src = b.save(tmp_path / "Centene_Schedules_20260101.xlsx")
    spec = load_spec(_config_copy(tmp_path, values))
    res = convert_file(src, spec=spec, dry_run=True, out_root=tmp_path / "out", run_id="t")
    assert res.status == "ok", res.report["errors"]
    rows = _csv(res.csv_path)
    assert rows[0][3:5] + rows[0][6:] == TIMES
    got = [(r[3], r[4], r[6], r[7]) for r in rows[1:]]
    assert got == [("22:00", "06:00", "22:00", "00:15"),       # overnight: written as converted, no date inferred
                   ("22:00", "06:00", "00:15", "00:45"),
                   ("22:00", "06:00", "00:45", "06:00"),
                   ("00:00", "12:00", "00:00", "12:00")]
    cert = validate(src, res.report_path)
    edl = next(c for c in cert["checks"] if c["name"] == "edl_conformance")
    assert cert["result"] == "PASSED", [c for c in cert["checks"] if c["status"] == "fail"]
    if values:
        assert edl["status"] == "pass" and edl["warnings"] == []
    else:                                    # documented: no local list -> that one check is skipped with a warning
        assert edl["status"] == "warn" and edl["failure_count"] == 0
        assert [(w["kind"], w["where"]["column"]) for w in edl["warnings"]] == [("values_file_missing", "Activity")]
    tord = {c["name"]: c["status"] for c in res.report["checks"]}
    assert tord["activity_time_order"] == "pass" and tord["shift_time_order"] == "pass"


REF = ("﻿Date,Agent ID,Agent Name,Schedule Start,Schedule End,Activity,Actual Start,Actual End\r\n"
       "01/01/26,101, Doe,10:00 PM,6:00 AM,Open,12:15 AM,1:00 PM\r\n")
OURS = ("﻿Date,Agent ID,Agent Name,Schedule Start,Schedule End,Activity,Actual Start,Actual End\r\n"
        "01/01/26,101, Doe,22:00,06:00,Open,00:15,13:00\r\n")


def test_reference_compare_accepts_only_the_declared_conversion():
    vs = vload(str(SPECS_DIR / "nice_agent_schedules.yaml"))
    enc = lambda s: s.encode("utf-8")                                                    # noqa: E731
    fails, changed = reference_compare(enc(OURS), enc(REF), vs, TIMES)
    assert fails == [] and changed == dict.fromkeys(TIMES, 1)
    fails, _ = reference_compare(enc(OURS.replace("00:15", "00:16")), enc(REF), vs, TIMES)
    assert [(f["column"], f["problem"]) for f in fails] == \
        [("Actual Start", "value is not the reference value converted by the declared conversion")]
    fails, _ = reference_compare(enc(OURS.replace(",Open,", ",Opened,")), enc(REF), vs, TIMES)
    assert [(f["column"], f["problem"]) for f in fails] == \
        [("Activity", "value differs from the reference (column not declared as changed)")]
    fails, _ = reference_compare(enc(OURS), enc(REF), vs, TIMES[:2])                    # only two declared
    assert {f["column"] for f in fails} == {"Actual Start", "Actual End"}
    fails, _ = reference_compare(enc(OURS.replace("\r\n", "\n")), enc(REF), vs, TIMES)
    assert fails[0]["problem"] == "line endings differ from the reference"


def test_a_declared_change_needs_the_columns_own_conversion():
    doc = yaml.safe_load((SPECS_DIR / "nice_agent_schedules.yaml").read_text(encoding="utf-8"))
    doc["references"]["declared_changes"].append({"column": "Activity", "reason": "not converted by a chain"})
    with pytest.raises(SpecError, match="column 'Activity' has no conversion chain"):
        build_spec(doc, str(SPECS_DIR / "nice_agent_schedules.yaml"))
