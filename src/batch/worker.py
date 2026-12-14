"""
One file, in a worker process: fingerprint, pick the spec, convert, validate.

Never raises. Every outcome comes back as a dict:
- approved spec (and not a dry run): converted into a private staging folder, then validated; the
  parent decides whether to publish.
- draft or blocked spec (or a dry run): converted into output/dryrun/<run>/..., then validated.
- no spec: needs_layout with the fingerprint and a redacted preview.
- unreadable workbook, timeout or any exception: failed, with the reason (and the traceback).
"""

from __future__ import annotations

import os
import re
import signal
import time
import traceback
import zipfile
from pathlib import Path

from openpyxl.utils.exceptions import InvalidFileException

from src.batch.status_db import StatusDB
from src.converter.engine import convert_file, match_spec, other_clients_layouts
from src.converter.fingerprint import SCAN_ROWS, detect
from src.converter.reader import iter_rows
from src.converter.spec import load_all
from src.profiler.profile import kind
from src.validator.checks import validate

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"     # Compound File Binary header (encrypted OOXML, legacy .xls)
TEST_SLOW_ENV = "ALORICA_TEST_SLOW_ON"       # test hook: sleep inside the worker for files whose name contains this
TEST_RAISE_ENV = "ALORICA_TEST_RAISE_ON"     # test hook: raise inside the worker for files whose name contains this
TEST_STAGE_DELAY_ENV = "ALORICA_STAGE_DELAY_S"   # demo/test hook: pause N s at each stage (to watch live status)
_SPECS: dict[str, list] = {}
_DBS: dict[str, StatusDB] = {}


class _Timeout(Exception):
    pass


def _on_alarm(signum, frame):
    raise _Timeout()


def _specs(specs_dir: str):
    if specs_dir not in _SPECS:
        _SPECS[specs_dir] = load_all(Path(specs_dir), tolerate_edl_mismatch=True)
    return _SPECS[specs_dir]


def peak_rss_mb() -> float:
    """This process's peak resident memory so far (MB). macOS reports bytes, Linux kilobytes."""
    import resource
    import sys
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def _stage(task: dict, stage: str, **kw) -> None:
    """Live stage in transform.db (this process's own connection; best-effort)."""
    p = task.get("status_db")
    if not p:
        return
    if p not in _DBS:
        _DBS[p] = StatusDB(Path(p))
    _DBS[p].stage(task["run_id"], task["rel"], stage, **kw)
    delay = float(os.environ.get(TEST_STAGE_DELAY_ENV) or 0)
    if delay:
        time.sleep(delay)


def process(task: dict) -> dict:
    """One file, isolated: _process plus the worker's pid and peak memory (for performance reports)."""
    started = time.time()
    out = _process(task)
    out.update(pid=os.getpid(), peak_rss_mb=peak_rss_mb(), started=started, ended=time.time())
    return out


def _process(task: dict) -> dict:
    out = {"idx": task["idx"], "rel": task["rel"]}
    t0 = time.perf_counter()
    use_alarm = task["timeout_s"] and hasattr(signal, "SIGALRM")
    if use_alarm:
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(int(task["timeout_s"]))
    try:
        path = Path(task["path"])
        _stage(task, "recognising", worker_pid=os.getpid())
        hook = os.environ.get(TEST_RAISE_ENV)
        if hook and hook in path.name:
            raise RuntimeError("injected test failure")
        slow = os.environ.get(TEST_SLOW_ENV)
        if slow and slow in path.name:
            time.sleep(30)                          # test hook: a file that takes too long (timeout path)
        with open(path, "rb") as fh:
            magic = fh.read(8)
        if magic == OLE_MAGIC:              # an .xlsx inside an OLE container = Office encryption (password)
            return {**out, "status": "failed", "failure_kind": "unreadable",
                    "reason": "unreadable: password-protected or encrypted workbook (Office encryption container); "
                              "an unprotected copy is needed"}
        try:
            first = []
            for item in iter_rows(path, 0, data_only=True):
                first.append(item)
                if len(first) >= SCAN_ROWS:
                    break
        except (zipfile.BadZipFile, InvalidFileException, KeyError, EOFError, OSError) as exc:
            return {**out, "status": "failed", "failure_kind": "unreadable",
                    "reason": f"unreadable: {type(exc).__name__}: {exc}"}
        fp = detect(first)
        specs = _specs(task["specs_dir"])
        spec = match_spec(specs, fp, task["client"])
        if spec is None:
            others = other_clients_layouts(specs, fp, task["client"])
            preview = [f"{r:3d} | " + " | ".join(f"{c.col}={kind(c.value)}" for c in cells) for r, cells in first[:15]]
            return {**out, "status": "needs_layout", "other_layouts": others,
                    "reason": f"no approved layout for client {task['client']}"
                              + (f"; the report matches layout {others[0][0]} of client(s) {', '.join(others[0][1])}"
                                 if others else ""),
                    "fingerprint": {"id": fp.id, "title": fp.title, "header_row": fp.header_row,
                                    "header_labels": fp.header_labels, "header_cols": fp.header_cols},
                    "preview": preview}
        out.update(spec=spec.name, spec_version=spec.version, spec_status=spec.status,
                   edl=spec.edl.name if spec.edl else None, edl_version=spec.edl.version if spec.edl else None,
                   conversions_sha=spec.conversion_fingerprint)
        if spec.edl_problems:
            feed = next((f["name"] for f in spec.raw["feeds"] if re.fullmatch(f["filename_regex"], path.name)), None)
            return {**out, "status": "failed", "failure_kind": "edl_mismatch", "feed": feed,
                    "reason": f"spec {spec.name} does not produce what EDL {spec.raw.get('edl')} says: "
                              + "; ".join(spec.edl_problems), "edl_problems": spec.edl_problems}
        _stage(task, "converting", spec=spec.name, spec_version=spec.version, spec_status=spec.status,
               edl=out["edl"], edl_version=out["edl_version"], conversions_sha=out["conversions_sha"])
        publish = spec.status == "approved" and not task["dry_run"]
        if publish:
            staging = Path(task["out_root"]) / ".staging" / task["run_id"] / str(task["idx"])
            res = convert_file(path, spec=spec, dry_run=False, out_root=staging, run_id=task["run_id"],
                               client=task["client"])
            out["staging"] = str(staging)
        else:
            res = convert_file(path, spec=spec, dry_run=True, out_root=Path(task["out_root"]), run_id=task["run_id"],
                               client=task["client"])
        rep = res.report
        out.update(mode="publish" if publish else "dry_run", conversion=res.status, feed=rep.get("feed"),
                   report_path=str(res.report_path), csv_name=(rep.get("output") or {}).get("csv"),
                   rows=rep.get("output_rows"), convert_s=rep.get("timing", {}).get("total_s"),
                   engine_version=rep.get("engine_version"), errors=rep.get("errors", [])[:5])
        if rep.get("issue_scan"):
            out["issue_scan"] = rep["issue_scan"]
        if rep.get("exceptions"):
            x = rep["exceptions"]
            out["exceptions"] = {k: x.get(k) for k in ("rows", "issues", "by_kind", "share", "max_share", "file")}
        if rep.get("rowledger"):
            _stage(task, "validating")
        cert = validate(path, res.report_path, spec_name=spec.path) if rep.get("rowledger") else None
        if cert:
            failing = [c["name"] for c in cert["checks"] if c["status"] == "fail"]
            out.update(certificate=cert["result"], certificate_path=cert.get("_path"), failing_checks=failing,
                       validate_s=cert["timing"]["total_s"], validator_version=cert["validator_version"])
        if not publish:
            if spec.status == "blocked":
                out["status"] = "blocked"
                out["reason"] = "spec blocked: " + "; ".join(f"{b['question']}" for b in spec.raw.get("blocked_by", []))
                if cert and cert["result"] == "FAILED":
                    out["reason"] += " | dry-run certificate FAILED: " + ", ".join(out["failing_checks"])
            elif cert and cert["result"] == "PASSED":
                out["status"] = "awaiting_approval" if spec.status == "draft" else "dry_run_passed"
                if spec.status_note:
                    out["reason"] = spec.status_note
                if (out.get("exceptions") or {}).get("rows"):
                    out["reason"] = ((out.get("reason") or "") + " | " if out.get("reason") else "") + \
                        f"{out['exceptions']['rows']} row(s) would be quarantined (exceptions)"
            else:
                out["status"] = "failed"
                out["reason"] = "dry run failed: " + (", ".join(out.get("failing_checks") or []) or
                                                       "; ".join(out["errors"]))
        else:
            out["status"] = "staged"      # the parent publishes or fails it
        return out
    except _Timeout:
        return {**out, "status": "failed", "failure_kind": "timeout", "reason": f"timeout after {task['timeout_s']} s"}
    except Exception as exc:     # never crash the run
        return {**out, "status": "failed", "failure_kind": "exception", "reason": f"exception: {type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc()}
    finally:
        if use_alarm:
            signal.alarm(0)
        out["seconds"] = round(time.perf_counter() - t0, 3)
