"""
Convert, then validate, then publish only if PASSED.

This is the only module that uses both the converter and the validator; neither package imports
the other.

- Dry run: convert into output/dryrun/<run>/..., then validate in place (certificate next to the report).
- Publish (approved spec): convert into output/.staging/<run>/..., then validate. If the certificate
  says PASSED, move the CSV, source map, row ledger, convert report and certificate to
  output/<client>/<feed>/. Otherwise move them to output/failed/<client>/<feed>/<stem>/.
  The publish folder never holds a file that failed validation.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from src.converter.engine import Result, convert_file
from src.validator.checks import validate


@dataclass
class Outcome:
    conversion: Result
    certificate: dict | None
    published_dir: Path | None
    failed_dir: Path | None


def _artifacts(res: Result) -> list[Path]:
    rep = res.report
    d = res.report_path.parent
    names = [res.report_path.name]
    if rep.get("rowledger", {}).get("file"):
        names.append(rep["rowledger"]["file"])
    for part in ("exceptions", "issue_scan"):           # the quarantined rows and the stored issue scan
        if (rep.get(part) or {}).get("file"):
            names.append(rep[part]["file"])
    if rep.get("output"):
        names += [rep["output"]["csv"], rep["output"]["sourcemap"]]
    stem = res.csv_path.stem if res.csv_path else res.source.stem
    names.append(f"{stem}.certificate.json")
    return [d / n for n in names if (d / n).exists()]


def _move(files: list[Path], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.move(str(f), str(dest / f.name))


def convert_and_validate(path: Path, *, specs=None, spec=None, dry_run: bool, out_root: Path, run_id: str,
                         show_values: bool = False) -> Outcome:
    paths = {(s.name, s.version): s.path for s in ([spec] if spec else (specs or []))}

    def _validate(res):
        if not res.report.get("rowledger"):
            return None
        sp = (res.report.get("spec") or {})
        return validate(path, res.report_path, spec_name=paths.get((res.spec, sp.get("version"))),
                        show_values=show_values)

    if dry_run:
        res = convert_file(path, specs=specs, spec=spec, dry_run=True, out_root=out_root, run_id=run_id)
        return Outcome(res, _validate(res), None, None)

    staging = out_root / ".staging" / run_id
    res = convert_file(path, specs=specs, spec=spec, dry_run=False, out_root=staging, run_id=run_id)
    cert = _validate(res)
    rel = res.report_path.parent.relative_to(staging)
    files = _artifacts(res)
    if res.status == "ok" and cert and cert["result"] == "PASSED":
        dest = out_root / rel
        _move(files, dest)
        return Outcome(res, cert, dest, None)
    if rel.parts and rel.parts[0] in ("failed", "needs_layout"):
        dest = out_root / rel
    else:
        dest = out_root / "failed" / rel / (res.csv_path.stem if res.csv_path else path.stem)
    _move(files, dest)
    return Outcome(res, cert, None, dest)
