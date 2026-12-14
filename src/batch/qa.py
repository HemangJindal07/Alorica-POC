"""
QA summary of processed files (use case 7, UC7-1). Read-only.

Reads only what a run already wrote: the manifest, each file's certificate and convert report, and the EDL template
YAML. It never converts or validates; it re-shapes the certificate into the use case's QA summary:

  Expected record count   data rows in the source
  Actual record count     CSV rows + quarantined rows
  Required fields         layout required-field checks, EDL required columns
  Uniqueness key          EDL uniqueness key: duplicates found
  Numeric fields          EDL number columns: values that are not valid numbers in the EDL format
  Business rules          every layout check (and EDL business rule) by name
  Overall                 PASSED / FAILED and the failing checks

Everything here is shape-only: counts, check names, row/column/cell positions and problem texts. Certificates are
redacted by default; a `found` value is kept only from a redacted certificate (it is then a shape such as Aa9).
The convert report's `errors` strings can hold source values and are never used.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
from pathlib import Path

import yaml

QA_STATUSES = ("published", "published_with_exceptions", "failed", "awaiting_cleansing_approval", "awaiting_release")
RELEASE = {"published": "released", "published_with_exceptions": "released with exceptions",
           "failed": "blocked (not released)", "awaiting_cleansing_approval": "awaiting release",
           "awaiting_release": "awaiting release"}
MAX_CELLS = 200                     # failing cells listed per check (the count is always complete)


# --------------------------------------------------------------------------- reading

def _json(p: Path | None) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p else None
    except (OSError, ValueError):
        return None


def manifest(out_root: Path) -> list[dict]:
    out = []
    try:
        for line in (out_root / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                if line.strip():
                    out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def latest(out_root: Path) -> list[dict]:
    """The latest outcome of every source file that was processed (published, with exceptions, failed, waiting)."""
    last: dict[str, dict] = {}
    for r in manifest(out_root):
        if r.get("status") in ("skipped", "skipped_duplicate") or not r.get("source_rel"):
            continue
        last[r["source_rel"]] = r
    return [r for _, r in sorted(last.items()) if r.get("status") in QA_STATUSES]


def record(out_root: Path, source_rel: str) -> dict | None:
    return next((r for r in latest(out_root) if r["source_rel"] == source_rel), None)


def paths(out_root: Path, rec: dict) -> dict[str, Path | None]:
    """Certificate, convert report and exceptions file of a record, wherever its outputs are (published folder,
    failed/, awaiting_cleansing/)."""
    o = rec.get("outputs") or {}
    cert = out_root / o["certificate"] if o.get("certificate") else None
    folder = out_root / (o.get("failed_dir") or o.get("held_dir") or "") if (o.get("failed_dir") or o.get("held_dir")) \
        else None
    if (cert is None or not cert.is_file()) and folder and folder.is_dir():
        cert = next(iter(sorted(folder.glob("*.certificate.json"))), None)
    report = None
    if cert is not None:
        report = cert.with_name(cert.name.replace(".certificate.json", ".convert_report.json"))
    if (report is None or not report.is_file()) and folder and folder.is_dir():
        report = next(iter(sorted(folder.glob("*.convert_report.json"))), None)
    exc = out_root / o["exceptions"] if o.get("exceptions") else None
    if exc is None and cert is not None:
        cand = cert.with_name(cert.name.replace(".certificate.json", ".exceptions.csv"))
        exc = cand if cand.is_file() else None
    return {"certificate": cert if cert and cert.is_file() else None,
            "report": report if report and report.is_file() else None,
            "exceptions": exc if exc and exc.is_file() else None}


def edl_doc(edl_dir: Path | None, name: str | None, version: int | None) -> dict | None:
    """The EDL template the file was checked against (its version if kept in history/, else the current one)."""
    if not edl_dir or not name:
        return None
    found = None
    for p in sorted(edl_dir.glob("*.yaml")) + sorted((edl_dir / "history").glob("*.yaml")):
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        ident = doc.get("identity") or {}
        if ident.get("name") != name:
            continue
        if version is None or ident.get("version") == version:
            return doc
        found = found or doc
    return found


def cert_versions(cert: Path) -> list[Path]:
    stem = cert.name[: -len(".certificate.json")]
    pat = re.compile(rf"^{re.escape(stem)}\.certificate\.v(\d+)\.json$")
    found = [(int(m.group(1)), p) for p in cert.parent.glob(f"{stem}.certificate.v*.json") if (m := pat.match(p.name))]
    return [p for _, p in sorted(found)]


def versions(out_root: Path, rec: dict) -> list[dict]:
    """The certificate versions of a record (v1 = as the run wrote it), oldest first; [] before any re-run."""
    cert = paths(out_root, rec)["certificate"]
    out = []
    for p in cert_versions(cert) if cert else []:
        c = _json(p) or {}
        out.append({"version": int(p.name.rsplit(".v", 1)[1].split(".")[0]), "result": c.get("result"),
                    "file": str(p.relative_to(out_root)),
                    "at": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")})
    return out


# --------------------------------------------------------------------------- summary

def _check(cert: dict | None, name: str) -> dict:
    return next((c for c in (cert or {}).get("checks", []) if c["name"] == name), {})


def _where(f: dict) -> dict:
    """row / column / cell / problem of one failure, from the several shapes the checks use."""
    w = f.get("where") or {}
    row = f.get("row", f.get("csv_row", w.get("row", w.get("line"))))
    return {"row": row, "column": f.get("column", f.get("field", w.get("column"))),
            "cell": f.get("cell") or (f"{w['col_letter']}{w['line']}" if w.get("col_letter") and w.get("line") else ""),
            "problem": f.get("problem") or f.get("what") or f.get("kind") or "",
            "expected": f.get("expected", "")}


def _st(ok: bool | None) -> str:
    return "not checked" if ok is None else ("pass" if ok else "fail")


def summary(out_root: Path, rec: dict, edl_dir: Path | None = None) -> dict:
    p = paths(out_root, rec)
    cert, rep = _json(p["certificate"]), _json(p["report"]) or {}
    redacted = (cert or {}).get("redacted", True)
    ct, ex, edl_c = _check(cert, "control_totals"), _check(cert, "exceptions"), _check(cert, "edl_conformance")
    c2e = _check(cert, "csv_to_excel")
    ctd, exd, edd = ct.get("details") or {}, ex.get("details") or {}, edl_c.get("details") or {}
    edl = edl_doc(edl_dir, rec.get("edl") or edd.get("edl"), rec.get("edl_version") or edd.get("edl_version"))
    edl_cols = (edl or {}).get("columns") or []
    has_csv = bool(cert) and _check(cert, "csv_format").get("status") not in (None, "not_applicable")
    rows: list[dict] = []

    # record counts
    quarantined = int(exd.get("rows") or 0)
    expected = exd.get("data_rows") if exd.get("data_rows") is not None else ctd.get("data_rule_rows")
    csv_rows = ctd.get("csv_rows", ((cert or {}).get("counts") or {}).get("csv_rows"))
    actual = None if csv_rows is None else int(csv_rows) + quarantined
    count_ok = None if expected is None or actual is None else (actual == expected and ct.get("status") != "fail")
    rows.append({"rule": "Expected record count", "result": "unknown" if expected is None else
                 f"{expected:,} data rows in the source", "status": "info" if expected is not None else "not checked"})
    rows.append({"rule": "Actual record count", "result": "unknown" if actual is None else
                 f"{actual:,} = {int(csv_rows):,} CSV rows + {quarantined:,} quarantined rows"
                 + ("" if expected is None or actual == expected else f" ({actual - expected:+,} vs expected)"),
                 "status": _st(count_ok)})

    # required fields
    req_cols = [c["name"] for c in edl_cols if c.get("required")]
    spec_checks = rep.get("checks") or []
    missing: list[dict] = []
    for c in spec_checks:
        if c.get("kind") == "required_fields":
            missing += [{**_where(f), "source": f"layout check {c['name']}"} for f in c.get("failures") or []]
    v_missing = [{**_where(f), "source": "csv_to_excel"} for f in c2e.get("failures") or []
                 if "required" in str(f.get("problem", ""))]
    v_missing += [{**_where(f), "source": "edl_conformance"} for f in edl_c.get("failures") or []
                  if f.get("kind") == "required"]
    missing = max((missing, v_missing), key=len)
    q_req = int((exd.get("by_kind") or {}).get("required_empty") or 0)
    checked = bool(spec_checks) or has_csv
    rows.append({"rule": "Required fields", "result":
                 ("All present" if not missing else f"{len(missing)} missing value(s)") +
                 (f"; {q_req} row(s) quarantined for an empty required value" if q_req else "") +
                 (f" (required: {', '.join(req_cols)})" if req_cols else ""),
                 "status": _st(None if not checked else not missing)})

    # uniqueness key
    uk = edd.get("uniqueness_key")
    edl_key = ((edl or {}).get("checks") or {}).get("uniqueness_key")
    if uk:
        d = int(uk.get("duplicates") or 0)
        rows.append({"rule": f"Uniqueness ({' + '.join(uk['columns'])})",
                     "result": "No duplicates" if not d else f"{d} duplicate row(s)", "status": _st(d == 0)})
    elif edl is not None and not edl_key:
        rows.append({"rule": "Uniqueness", "result": "No uniqueness key defined in the EDL", "status": "n/a"})
    else:
        rows.append({"rule": "Uniqueness" + (f" ({' + '.join(edl_key['columns'])})" if edl_key else ""),
                     "result": "Not checked: no CSV was written", "status": "not checked"})

    # numeric fields
    num_cols = [c["name"] for c in edl_cols if c.get("type") == "number"]
    if num_cols:
        bad = [f for f in edl_c.get("failures") or [] if f.get("kind") == "format"
               and (f.get("where") or {}).get("column") in num_cols]
        bad += [f for f in ct.get("failures") or [] if f.get("column") in num_cols]
        q_num = int((exd.get("by_kind") or {}).get("unparseable_value") or 0)
        rows.append({"rule": f"Numeric fields ({', '.join(num_cols)})",
                     "result": ("Not checked: no CSV was written" if not has_csv else
                                "Valid numeric values" if not bad else f"{len(bad)} invalid value(s) or sum mismatch")
                     + (f"; {q_num} row(s) quarantined for an unreadable value" if q_num else ""),
                     "status": "not checked" if not has_csv else _st(not bad)})
    else:
        rows.append({"rule": "Numeric fields", "result": "No number columns in the EDL", "status": "n/a"})

    # business rules: every layout check by name (engine result, re-done by the validator in control_totals)
    v_fail: dict[str, int] = {}
    for f in ct.get("failures") or []:
        if f.get("check"):
            v_fail[f["check"]] = v_fail.get(f["check"], 0) + 1
    biz = []
    for c in spec_checks:
        n = max(int(c.get("failure_count") or 0), v_fail.get(c["name"], 0))
        ok = None if c.get("status") == "not_applicable" else (n == 0 and c.get("status") != "fail")
        biz.append({"rule": f"Business rule: {c['name']} ({c.get('kind')})",
                    "result": "Passed" if ok else ("Not applicable" if ok is None else f"{n} failure(s)"),
                    "status": _st(ok) if ok is not None else "n/a"})
    for b in ((edl or {}).get("checks") or {}).get("business") or []:
        mine = [x for x in spec_checks if x.get("kind") == b.get("spec_check_kind")]
        ok = bool(mine) and all(x.get("status") != "fail" for x in mine)
        biz.append({"rule": f"EDL business rule: {b['name']}",
                    "result": ("checked by " + ", ".join(x["name"] for x in mine)) if mine else
                    "no layout check of this kind", "status": _st(ok)})
    rows += biz or [{"rule": "Business rules", "result": "None defined for this layout", "status": "n/a"}]

    if rep.get("status") == "error":
        n = int(rep.get("error_count") or 0)
        rows.append({"rule": "Conversion", "result": f"Stopped with {n} error(s): no CSV was published (see the "
                     "reason)", "status": "fail"})
    failing = [c["name"] for c in (cert or {}).get("checks", []) if c.get("status") == "fail"]
    result = (cert or {}).get("result") or "NO CERTIFICATE"
    rows.append({"rule": "Overall", "result": result + (f": failed checks {', '.join(failing)}" if failing else
                                                        ": all checks passed" if result == "PASSED" else ""),
                 "status": "pass" if result == "PASSED" else "fail"})

    checks = [{"check": c["name"], "status": c["status"], "failures": c.get("failure_count", 0),
               "warnings": c.get("warning_count", 0)} for c in (cert or {}).get("checks", [])]
    cells = []
    for c in (cert or {}).get("checks", []):
        for f in (c.get("failures") or [])[:MAX_CELLS]:
            w = _where(f)
            if redacted and f.get("found") not in (None, ""):
                w["found"] = f["found"]
            cells.append({"check": c["name"], **w})
    for c in spec_checks:                                 # the layout's own checks, as the converter ran them
        if c.get("status") == "fail" and not any(x["check"] == c["name"] for x in cells):
            cells += [{"check": f"layout: {c['name']}", **_where(f)} for f in (c.get("failures") or [])[:MAX_CELLS]]
    warnings = sum(int(c.get("warning_count") or 0) for c in (cert or {}).get("checks", [])) + \
        len((cert or {}).get("warnings") or [])
    rel = lambda q: str(q.relative_to(out_root)) if q else None          # noqa: E731
    return {"source_rel": rec["source_rel"], "source_name": rec.get("source_name"), "client": rec.get("client"),
            "run_id": rec.get("run_id"), "at": rec.get("at"), "status": rec.get("status"),
            "release": RELEASE.get(rec.get("status"), rec.get("status")), "result": result,
            "spec": rec.get("spec"), "spec_version": rec.get("spec_version"), "edl": rec.get("edl"),
            "edl_version": rec.get("edl_version"), "failed_checks": failing, "warnings": warnings,
            "exceptions": quarantined, "engine_status": rep.get("status"),
            "engine_errors": int(rep.get("error_count") or 0), "summary": rows, "checks": checks, "cells": cells,
            "files": {k: rel(v) for k, v in p.items()}, "reason": rec.get("reason"),
            "certificate_versions": versions(out_root, rec)}


def listing(out_root: Path, edl_dir: Path | None = None) -> list[dict]:
    keep = ("source_rel", "source_name", "client", "run_id", "at", "status", "release", "result", "failed_checks",
            "warnings", "exceptions", "files")
    return [{k: s[k] for k in keep} for s in (summary(out_root, r, edl_dir) for r in latest(out_root))]


# --------------------------------------------------------------------------- exports (shape-only)

def _cell(v) -> str:
    return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ")


def to_md(s: dict) -> str:
    lines = [f"# QA summary: {s['source_name']}", "",
             f"- Client: {s['client']}", f"- Run: {s['run_id']} ({s['at']})",
             f"- Layout: {s['spec']} v{s['spec_version']} · EDL: {s['edl']} v{s['edl_version']}",
             f"- Validation status: **{s['result']}** · Release: {s['release']}",
             f"- Warnings: {s['warnings']} · Exceptions (quarantined rows): {s['exceptions']}"]
    if s.get("certificate_versions"):
        v = s["certificate_versions"][-1]
        lines.append(f"- Certificate version: v{v['version']} of {len(s['certificate_versions'])} (QA re-run "
                     f"{v['at'].replace('T', ' ')})")
    lines += ["",
             "## QA summary", "", "| Validation rule | Result | Status |", "| --- | --- | --- |"]
    lines += [f"| {_cell(r['rule'])} | {_cell(r['result'])} | {r['status']} |" for r in s["summary"]]
    lines += ["", "## Certificate checks", "", "| Check | Status | Failures | Warnings |", "| --- | --- | --- | --- |"]
    lines += [f"| {c['check']} | {c['status']} | {c['failures']} | {c['warnings']} |" for c in s["checks"]]
    if s["cells"]:
        cols = list(dict.fromkeys(k for c in s["cells"] for k in c))
        lines += ["", "## Failing cells (positions and problems, no values)", "",
                  "| " + " | ".join(cols) + " |", "|" + " --- |" * len(cols)]
        lines += ["| " + " | ".join(_cell(c.get(k)) for k in cols) + " |" for c in s["cells"]]
    lines += ["", "_Shape-only: counts, check names and positions. Source values are not included._", ""]
    return "\n".join(lines)


def to_xlsx(s: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    wb.remove(wb.active)
    bold, fill = Font(bold=True), PatternFill("solid", fgColor="DDEBF7")
    head = [["File", s["source_name"]], ["Client", s["client"]], ["Run", f"{s['run_id']} ({s['at']})"],
            ["Layout", f"{s['spec']} v{s['spec_version']}"], ["EDL", f"{s['edl']} v{s['edl_version']}"],
            ["Validation status", s["result"]], ["Release", s["release"]], ["Warnings", s["warnings"]],
            ["Exceptions", s["exceptions"]], []]
    sheets = {"QA summary": head + [["Validation rule", "Result", "Status"]] +
              [[r["rule"], r["result"], r["status"]] for r in s["summary"]],
              "Checks": [["Check", "Status", "Failures", "Warnings"]] +
              [[c["check"], c["status"], c["failures"], c["warnings"]] for c in s["checks"]]}
    if s["cells"]:
        cols = list(dict.fromkeys(k for c in s["cells"] for k in c))
        sheets["Failing cells"] = [cols] + [[_cell(c.get(k)) for k in cols] for c in s["cells"]]
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for i, row in enumerate(rows, 1):
            for j, v in enumerate(row, 1):
                c = ws.cell(i, j, v)
                c.alignment = Alignment(wrap_text=True, vertical="top")
                if row and row[0] in ("Validation rule", "Check", "check") or (name != "QA summary" and i == 1):
                    c.font, c.fill = bold, fill
        for col, w in zip("ABCDEFG", (34, 60, 14, 14, 14, 30, 20)):
            ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
