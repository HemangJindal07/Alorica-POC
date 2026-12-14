"""
Per-file cleansing approval (use case 6, step UC6-4).

When a file's EDL (or its layout) says `cleansing: {approval: per_file}`, a run that converts and validates the file
successfully does not publish it: the outputs wait in awaiting_cleansing/<client>/<feed>/<stem>/ with the status
awaiting_cleansing_approval. An analyst reviews the proposed corrections (Cleansing page) and approves; this module
then publishes exactly the held files (no new conversion):

- the held CSV must still have the SHA-256 recorded when it was held, and its certificate must have PASSED;
- the layout must be as it was (version, status, EDL version, conversion chains); otherwise the file must be
  run again, so that the approval covers what would be published;
- publishing goes through the runner's own placement (supersede earlier outputs, CSV last, collision check);
- the result is recorded like a run: a manifest record (status published / published_with_exceptions, with
  cleansing_approval: by, at, held_run), a status-DB run with its file row, the _ready.json hand-off index and an
  audit row (action approve_cleansing).

It takes the run lock, so it never overlaps a run.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

from src.batch.manifest import Manifest
from src.batch.runner import RunLocked, acquire_lock, place, write_ready_index
from src.batch.status_db import StatusDB, record_audit


class CleansingRefused(Exception):
    pass


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def held(out_root: Path) -> list[dict]:
    """The latest record of every source file that waits for cleansing approval."""
    p = Path(out_root) / "manifest.jsonl"
    if not p.exists():
        return []
    latest: dict[str, dict] = {}
    for r in Manifest(p).records:
        if r.get("status") not in ("skipped", "skipped_duplicate"):
            latest[r["source_rel"]] = r
    return [r for r in latest.values() if r.get("status") == "awaiting_cleansing_approval"]


def approve_cleansing(out_root: Path, source_rel: str, by: str, specs: dict | None = None,
                      workspace: str | None = None, run_id: str | None = None) -> dict:
    """Publish the held outputs of one source file, approved by `by`. Returns the new manifest record."""
    out = Path(out_root)
    by = (by or "").strip()
    if not by:
        raise CleansingRefused("a name is required to approve a cleansing")
    run_id = run_id or dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-cleansing"
    try:
        lock = acquire_lock(out, run_id)
    except RunLocked as exc:
        raise CleansingRefused(f"a run is active ({exc}); approve when it has finished") from exc
    try:
        return _approve(out, source_rel, by, specs, workspace, run_id)
    finally:
        lock.unlink(missing_ok=True)


def _approve(out: Path, source_rel: str, by: str, specs: dict | None, workspace: str | None, run_id: str) -> dict:
    manifest = Manifest(out / "manifest.jsonl")
    rec = next((r for r in held(out) if r["source_rel"] == source_rel), None)
    if rec is None:
        raise CleansingRefused(f"{source_rel} does not wait for cleansing approval")
    o = rec["outputs"]
    hdir = out / o["held_dir"]
    csv = out / o["csv"]
    if not csv.is_file() or _sha(csv) != o["csv_sha256"]:
        raise CleansingRefused("the held CSV is missing or was changed since it was held; run the file again")
    try:
        cert = json.loads((out / o["certificate"]).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CleansingRefused("the held certificate is missing; run the file again") from exc
    if cert.get("result") != "PASSED":
        raise CleansingRefused("the held certificate did not pass; run the file again")
    if specs is not None:
        cur = specs.of(rec.get("spec"), rec.get("spec_version")) if hasattr(specs, "of") else specs.get(rec.get("spec"))
        now = (cur.version, cur.status, cur.edl.version if cur and cur.edl else None,
               cur.conversion_fingerprint) if cur else None
        then = (rec.get("spec_version"), rec.get("spec_status"), rec.get("edl_version"), rec.get("conversions_sha"))
        if now != then:
            raise CleansingRefused(f"layout {rec.get('spec')} changed since the file was held; run the file again "
                                   "so that the approval covers what will be published")
    at = dt.datetime.now().isoformat(timespec="seconds")
    new = {k: v for k, v in rec.items() if k not in ("outputs", "reason", "scan")}
    new.update(run_id=run_id, at=at, cleansing_approval={"by": by, "at": at, "held_run": rec["run_id"]})
    staged = sorted(p for p in hdir.iterdir() if p.is_file() and p.name != o["csv_name"]) + [csv]   # CSV last
    f = SimpleNamespace(rel=rec["source_rel"], sha256=rec["sha256"], client=rec["client"],
                        path=Path(rec["source_name"]))
    ex = {"rows": (rec.get("exceptions") or {}).get("rows"),
          "file": Path(o["exceptions"]).name if o.get("exceptions") else None}
    if not place(out, manifest, run_id, f, o["feed"], staged, o["csv_name"], ex, new):
        raise CleansingRefused(new.get("reason") or "could not publish")
    scan = csv.with_name(f"{csv.stem}.scan.json").name
    dest = (out / new["outputs"]["csv"]).parent
    if (dest / scan).exists():
        new["outputs"]["scan"] = (dest / scan).relative_to(out).as_posix()
        new["scan"] = rec.get("scan")
    shutil.rmtree(hdir, ignore_errors=True)
    manifest.add(new)
    write_ready_index(out, rec["client"], o["feed"], manifest, run_id)
    db = StatusDB(out / "transform.db")
    try:
        db.start_run(run_id, "cleansing approval", 0, "")
        db.finish(run_id, new, "published")
        db.end_run(run_id, 1, 0, {new["status"]: 1})
    finally:
        db.close()
    record_audit(out, by, "approve_cleansing", workspace, source_rel,
                 {"run_id": run_id, "held_run": rec["run_id"], "csv": new["outputs"]["csv"],
                  "sha256": rec["sha256"], "exceptions": ex.get("rows") or 0, "pid": os.getpid()}, "approved")
    return new
