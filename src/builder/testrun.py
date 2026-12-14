"""
Test run of a compiled draft layout (Layout Builder LB-3; no AI). Runs the draft on ALL sample files of the family
and classifies every failure, so a reviewer sees at once whether the LAYOUT is wrong or the DATA is:

    per sample file: dry run (engine) -> independent validator (incl. EDL conformance) -> issue scan (from the
    engine's own scan) -> reference comparison (a reference CSV with the same output name in a given folder; and
    <stem>.exceptions_expected.csv for the record exceptions)

Classes (one per problem; a file's outcome is its worst class):
  layout problem  rows no rule classifies, captured fields neither mapped nor dropped (leftovers), an EDL column
                  the layout cannot fill, an EDL format error the layout causes, a reference CSV that differs
                  -> the draft is NOT proposed
  data problem    a totals row that does not add up, duplicate keys, record exceptions (within or above the EDL
                  limit), data dates that disagree with the report date
                  -> reported per file; the draft can still be proposed
  file problem    structure the detector cannot explain (e.g. empty blocks) -> the file is left out of the
                  draft's basis (to_form) and listed here
Values never leave the report: entries name cells, columns and counts, not cell contents.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from src.batch.classify import _check_kinds, _exceptions, _problem, classify, outcome_of
from src.converter.engine import convert_file
from src.converter.spec import SpecError, load_spec
from src.validator.checks import validate

def run_one(spec, sample: Path, out: Path, refs: list[Path], check_kinds: dict[str, str],
            run_id: str = "testrun", write_certificate: bool = False) -> dict:
    res = convert_file(sample, spec=spec, dry_run=True, out_root=out, run_id=run_id)
    cert = validate(sample, Path(res.report_path), spec_name=str(spec.path), write=write_certificate) \
        if res.report.get("rowledger") else None
    more, probs = classify(res.report, cert, Path(res.report_path), check_kinds)
    entry = {"file": sample.name, "engine_status": res.status, **more}
    d = Path(res.report_path).parent
    stem = Path(res.report_path).name.replace(".convert_report.json", "")
    csv_written = bool(res.csv_path)
    # reference comparison
    if csv_written:
        ref = next((r / res.csv_path.name for r in refs if (r / res.csv_path.name).is_file()), None)
        if ref is None:
            entry["reference"] = "none"
        else:
            same = ref.read_bytes() == res.csv_path.read_bytes()
            entry["reference"] = "identical" if same else "differs"
            if not same:
                probs.append(_problem("layout", "output differs from the reference CSV", reference=ref.name))
            exp = ref.with_name(ref.stem + ".exceptions_expected.csv")
            if exp.is_file():
                ours = _exceptions(d / f"{stem}.exceptions.csv")
                theirs = _exceptions(exp)
                entry["expected_exceptions"] = {"expected": len(theirs), "found": len(ours),
                                                "match": ours == theirs,
                                                "missing": sorted(theirs - ours), "extra": sorted(ours - theirs)}
                if ours != theirs:
                    probs.append(_problem("layout", "record exceptions differ from the expected list",
                                          reference=exp.name))
    entry["problems"] = probs
    entry["outcome"] = outcome_of(probs)
    return entry


def test_run(spec_path: Path, files: list[Path], out: Path, refs: list[Path] | None = None,
             left_out: list[dict] | None = None, run_id: str = "testrun", write_certificates: bool = False) -> dict:
    """Run the draft on every sample file; returns {"files": [...], "proposed": bool, "why": str}."""
    try:
        spec = load_spec(Path(spec_path))
    except SpecError as exc:
        return {"files": [], "proposed": False, "why": f"the draft does not load: {exc}"}
    kinds = _check_kinds(spec)
    out = Path(out)
    lo = {x["file"]: x["problems"] for x in left_out or []}
    entries = []
    for f in files:
        f = Path(f)
        e = run_one(spec, f, out, list(refs or []), kinds, run_id, write_certificates)
        if f.name in lo:
            e["problems"].insert(0, _problem("file", "structure the detector cannot explain; left out of the "
                                                     "draft's basis", detail=lo[f.name]))
            e["outcome"] = "file problem"
        e["class"] = {"pass": None, "data problem": "data", "layout problem": "layout",
                      "file problem": "file"}[e["outcome"]]
        entries.append(e)
    layout = [e["file"] for e in entries if e["outcome"] == "layout problem"]
    return {"files": entries, "proposed": not layout,
            "why": (f"layout problem(s) in {layout}" if layout else
                    "no layout problem on any sample file" + (
                        f"; data problems in {[e['file'] for e in entries if e['outcome'] == 'data problem']}"
                        if any(e["outcome"] == "data problem" for e in entries) else ""))}


def attach(out: Path, tr: dict) -> None:
    """Add the test run to <out>/result.json."""
    p = Path(out) / "result.json"
    res = json.loads(p.read_text(encoding="utf-8"))
    res["test_run"] = tr
    res["proposed"] = bool(tr["proposed"]) and res.get("status") == "drafted"
    p.write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
