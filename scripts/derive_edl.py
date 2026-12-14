"""
Derive the EDL templates for F1 and F3 FROM THE DATA (Step 6b).

Inputs (read-only): our published, certified CSVs under output/<client>/<feed>/ and the analysts'
reference CSVs listed in the linked spec. Formats, patterns, file rules, allowed values and the
uniqueness key are measured on all values; only the words below (descriptions, what a row is, business
checks, synthetic examples) are written by people.

Writes config/edl/<name>.yaml (refuses to overwrite without --force: EDL versions change on purpose),
config/edl/local/<name>.values.yaml (allowed-value lists = client vocabulary; git-ignored) and
docs/edl/derivation_report.md (counts and patterns only, no client values).

Usage: python scripts/derive_edl.py [--force] [--only ally_activities]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from src.edl.derive import derive, report_md  # noqa: E402
from src.edl.template import build_edl, link_problems  # noqa: E402

TEMPLATES = {
    "ally_activities": {
        "spec": "verint_activity_rollup", "ours": "output/ally/activities",
        "client": "ally", "report": "Verint Employee Activity Roll Up (daily activities)",
        "represents": "One activity of one employee on the report day (one activity line of the report). "
                      "Rows are in report order: employee by employee, activities in report order.",
        "name_date_meaning": "the report day (the report's From: date), as YYYYMMDD",
        "name_example": "Ally Verint Export for Activities_20260115.csv",
        "descriptions": {
            "Date": "Report day.",
            "Name": "Employee name as written in the report (Last, First).",
            "Agent ID": "Employee login ID.",
            "Activity": "Activity name as written in the report.",
            "Duration": "Total time on the activity in hours, as Excel displays it (General format, up to 11 characters).",
        },
        "examples": {"Date": "01/15/2026", "Name": "Doe, Jane", "Agent ID": "JDOE01", "Activity": "Example Activity",
                     "Duration": "1.25"},
        "business": [
            {"name": "durations_add_up_to_report_totals",
             "description": "Per employee, the activity hours (including the excluded Records Merge Activity rows) "
                            "add up to the report's Totals: line for Paid, Unpaid and Total time.",
             "spec_check_kind": "block_totals"},
            {"name": "paid_plus_unpaid_equals_total",
             "description": "On every activity line of the report, Paid + Unpaid = Total time.",
             "spec_check_kind": "row_sum"},
        ],
        "uniqueness_candidate": ["Agent ID", "Activity"],
    },
    "centene_agent_schedules": {
        "spec": "nice_agent_schedules", "ours": "output/centene/schedules",
        "client": "centene", "report": "NICE Agent Schedules (daily)",
        "represents": "One scheduled activity of one agent (one activity line under the agent's shift). "
                      "Days off are not rows.",
        "name_date_meaning": "the date in the source file's name (Centene_Schedules_YYYYMMDD.xlsx), as YYYYMMDD",
        "name_example": "Centene_Schedules_20260115.csv",
        "descriptions": {
            "Date": "Date of the shift.",
            "Agent ID": "Agent ID (digits).",
            "Agent Name": "Agent name as written after the ID in the report; keeps its one leading space.",
            "Schedule Start": "Shift start time.",
            "Schedule End": "Shift end time (earlier than the start = ends the next day).",
            "Activity": "Scheduled activity.",
            "Actual Start": "Activity start time.",
            "Actual End": "Activity end time (earlier than the start = overnight).",
        },
        "examples": {"Date": "01/15/26", "Agent ID": "12345", "Agent Name": " Doe, Jane", "Schedule Start": "09:00",
                     "Schedule End": "17:30", "Activity": "Example Activity", "Actual Start": "09:00",
                     "Actual End": "10:15"},                  # 24-hour since EDL v2
        "business": [
            {"name": "activity_times_in_order",
             "description": "Actual End is after Actual Start, or earlier only when the activity runs overnight "
                            "(checked on the report; equal times are reported as warnings).",
             "spec_check_kind": "time_order"},
        ],
        "uniqueness_candidate": ["Agent ID", "Activity", "Actual Start", "Actual End"],
    },
}


def _csvs(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("*.csv") if not p.name.endswith((".sourcemap.csv", ".rowledger.csv")))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only")
    a = ap.parse_args()
    md = ["# EDL derivation report", "",
          "Derived from the data by `scripts/derive_edl.py` (src/edl/derive.py). Counts, formats and patterns only; "
          "no client values.", ""]
    for name, cfg in TEMPLATES.items():
        if a.only and name != a.only:
            continue
        spec = yaml.safe_load((ROOT / "config" / "specs" / f"{cfg['spec']}.yaml").read_text(encoding="utf-8"))
        ours = _csvs(ROOT / cfg["ours"])
        refdir = ROOT / spec["references"]["dir"]
        refs = [refdir / f["reference"] for f in spec["references"]["files"] if f["role"] == "golden"]
        if not ours or not all(p.exists() for p in refs):
            print(f"{name}: missing inputs (ours {len(ours)}, references {sum(p.exists() for p in refs)}/{len(refs)})")
            return 1
        doc, rep = derive({**cfg, "name": name}, spec, ours, refs)
        edl = build_edl(doc, f"<derived {name}>")
        lp = link_problems(spec, edl)
        rep["link_to_spec"] = lp
        out = ROOT / "config" / "edl" / f"{name}.yaml"
        if out.exists() and not a.force:
            print(f"{name}: {out} exists; not overwritten (use --force)")
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            head = (f"# EDL template {name}: the client's target CSV for {cfg['report']}.\n"
                    f"# Derived from the data by scripts/derive_edl.py; see docs/edl/derivation_report.md.\n"
                    f"# status inferred until the client confirms (confirmed_by / confirmed_on).\n")
            out.write_text(head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
            print(f"{name}: wrote {out.relative_to(ROOT)}")
        if rep["local_values"]:                       # client vocabulary: local, git-ignored (config/edl/local/)
            lv = ROOT / "config" / "edl" / "local" / f"{name}.values.yaml"
            lv.parent.mkdir(parents=True, exist_ok=True)
            lv.write_text("# Allowed values observed in the data (client vocabulary). LOCAL ONLY: git-ignored.\n"
                          + yaml.safe_dump({"template": name, "columns": rep["local_values"]}, sort_keys=False,
                                           allow_unicode=True), encoding="utf-8")
            print(f"{name}: wrote {lv.relative_to(ROOT)} (git-ignored)")
        md.append(report_md(rep))
        md.append(f"Link to spec `{cfg['spec']}`: " + ("OK (columns, order and file rules match)." if not lp else
                                                       "; ".join(lp)) + "\n")
    if not a.only:
        p = ROOT / "docs" / "edl" / "derivation_report.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(md), encoding="utf-8")
        print(f"report: {p.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
