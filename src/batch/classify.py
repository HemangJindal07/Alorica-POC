"""
Problem classes of one converted file (Layout Builder LB-3/LB-4), from its convert report and certificate:
layout / data / file. Used by the builder's test run (src/builder/testrun.py) and by approval by sample
(src/batch/approve.py), for builder drafts and hand-written layouts alike. Names cells, rows and counts, never values.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

DATA_CHECK_KINDS = {"block_totals", "text_totals", "row_sum", "time_order", "report_date_consistency",
                    "required_fields", "date_in_range"}
DATA_EDL_KINDS = {"uniqueness"}
COLLATERAL = ("CSV rows 0",)              # validator findings that only say no CSV was written


def _problem(cls: str, what: str, **where) -> dict:
    return {"class": cls, "what": what, **{k: v for k, v in where.items() if v not in (None, "", [])}}


def _excel_rows(sourcemap: Path) -> dict[int, int]:
    """CSV data row -> Excel row, from the sourcemap."""
    out: dict[int, int] = {}
    if not sourcemap.is_file():
        return out
    for r in csv.DictReader(io.StringIO(sourcemap.read_text(encoding="utf-8-sig"))):
        cell = r.get("excel_cell") or ""
        digits = "".join(ch for ch in cell if ch.isdigit())
        if digits and r.get("csv_row", "").isdigit():
            out.setdefault(int(r["csv_row"]), int(digits))
    return out


def _check_kinds(spec) -> dict[str, str]:
    return {c["name"]: c["kind"] for c in (spec.raw.get("checks") or [])} if hasattr(spec, "raw") else {}


def _exceptions(path: Path) -> set[tuple[int, str]]:
    if not path.is_file():
        return set()
    return {(int(r["excel_row"]), r["column"]) for r in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))
            if (r.get("excel_row") or "").isdigit()}


def classify(rep: dict, cert: dict | None, report_path: Path, check_kinds: dict[str, str]) -> tuple[dict, list[dict]]:
    """Problems of one converted file, each with its class, from its convert report and (if any) certificate.
    Also used for approval by sample (src/batch/approve.py), for builder drafts and hand-written layouts alike."""
    probs: list[dict] = []
    entry: dict = {"output": (rep.get("output") or {}).get("csv"), "data_rows": None}
    if rep.get("unclassified_rows"):
        probs.append(_problem("layout", "rows no rule classifies", rows=rep["unclassified_rows"][:20]))
    failed_checks = set()
    for c in rep.get("checks") or []:
        if c["status"] != "fail":
            continue
        failed_checks.add(c["name"])
        kind = check_kinds.get(c["name"], c["name"].rsplit("_", 1)[0])
        cls = "data" if kind in DATA_CHECK_KINDS else "layout"
        what = {"block_totals": "totals row does not add up", "text_totals": "totals text does not match",
                "report_date_consistency": "data dates disagree with the report date",
                "required_fields": "required value empty", "row_sum": "row does not add up",
                "time_order": "start after end"}.get(kind, f"check {kind} failed")
        cells = [f.get("cell") for f in (c.get("failures") or []) if f.get("cell")]
        probs.append(_problem(cls, what, check=c["name"], cells=cells[:20], count=c["failure_count"]))
    exc = rep.get("exceptions") or {}
    if exc.get("rows"):
        within = not any("max_exception_share" in e for e in rep.get("errors") or [])
        probs.append(_problem("data", "record exceptions " + ("within" if within else "above") + " the EDL limit",
                              count=exc["rows"], by_kind=exc.get("by_kind"), share=exc.get("share")))
        entry["data_rows"] = exc.get("data_rows")
    empties = []
    for e in rep.get("errors") or []:
        if e.startswith("checks failed:") or "max_exception_share" in e:
            continue
        m = re.match(r"row (\d+): column '([^']+)'.*: required value is empty$", e)
        if m:                                   # a missing value (EDL fail_file): data, never filled
            empties.append((int(m.group(1)), m.group(2)))
            continue
        probs.append(_problem("layout", "engine error", detail=e[:300]))
    if empties:
        probs.append(_problem("data", "required value empty (the EDL fails the file)", count=len(empties),
                              rows=sorted({r for r, _ in empties})[:20], columns=sorted({c for _, c in empties})))
    scan = rep.get("issue_scan") or {}
    entry["issue_scan"] = {"by_status": scan.get("by_status"), "totals": scan.get("totals")} if scan else None

    csv_written = bool((rep.get("output") or {}).get("csv")) and rep.get("status") == "ok"
    d = Path(report_path).parent
    stem = Path(report_path).name.replace(".convert_report.json", "")
    rowmap = _excel_rows(d / f"{stem}.sourcemap.csv")
    if cert is not None:
        entry["validator"] = cert["result"] if csv_written else f"{cert['result']} (no CSV written: findings that " \
                                                                 "only follow from the engine's data failure are not counted)"
        for c in cert["checks"]:
            if c["status"] != "fail":
                continue
            for f in c.get("failures") or []:
                if not csv_written:
                    continue                    # the engine already failed the file on a data check: collateral
                if c["name"] == "edl_conformance":
                    if f.get("kind") in DATA_EDL_KINDS:
                        w = f.get("where") or {}
                        rows = [rowmap.get(w.get("first_row")), rowmap.get(w.get("row"))]
                        probs.append(_problem("data", "duplicate key", column=w.get("column"),
                                              excel_rows=[r for r in rows if r]))
                    else:
                        probs.append(_problem("layout", "EDL format error caused by the layout", kind=f.get("kind"),
                                              column=(f.get("where") or {}).get("column")))
                elif c["name"] == "control_totals" and f.get("check") in failed_checks:
                    continue                    # the same totals failure the engine reported
                elif any(x in str(f.get("problem", "")) for x in COLLATERAL):
                    continue
                else:
                    probs.append(_problem("layout", f"validator {c['name']}: {f.get('problem') or f.get('what')}",
                                          cell=f.get("cell"), column=f.get("column")))
    return entry, probs



def outcome_of(probs: list[dict]) -> str:
    classes = {p["class"] for p in probs}
    return "layout problem" if "layout" in classes else "file problem" if "file" in classes else \
        "data problem" if "data" in classes else "pass"
