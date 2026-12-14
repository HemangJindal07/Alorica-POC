"""
Batch runner: discover -> skip/duplicate decisions -> parallel convert + validate -> publish/fail -> summary.

Publishing happens in the parent process, one file at a time and in path order, so the decisions on
supersede, collision and duplicates are deterministic whatever the number of workers.

Statuses: published | awaiting_approval (draft spec, dry run PASSED) | awaiting_cleansing_approval (EDL asks for
per-file cleansing approval; outputs held in awaiting_cleansing/) | blocked (blocked spec) |
needs_layout | failed | skipped (unchanged) | skipped_duplicate | deferred (still being copied) | ignored.
Exit codes: 0 = everything PASSED or skipped; 1 = any failure (including a FAILED dry-run certificate);
2 = configuration error or another run holds the lock.
"""

from __future__ import annotations

import collections
import datetime as dt
import hashlib
import json
import os
import shutil
import socket
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from src.batch import explain
from src.batch.discover import ConfigError, discover
from src.batch.manifest import PUBLISHED, RETRY, Manifest
from src.batch.ready import layouts_fingerprint
from src.batch.size import classify
from src.batch.sources import InputConfig, collect
from src.batch.status_db import DB_NAME, StatusDB, final_stage, record_audit
from src.batch.worker import process
from src.converter.spec import SpecIndex, load_all


class RunLocked(Exception):
    pass


@dataclass
class RunConfig:
    root: Path
    out_root: Path
    specs_dir: Path
    clients: list
    workers: int
    dry_run: bool = False
    client_filter: str | None = None
    force: bool = False
    settle_seconds: float = 30
    timeout_s: float = 600
    run_id: str = ""
    lock_max_age_s: float = 6 * 3600
    large_file_rows: int = 100_000          # above: large-file lane (one at a time, after the normal files)
    large_file_bytes: int = 20_000_000
    hard_limit_rows: int = 500_000          # above: failed (too_large), never converted
    inputs: InputConfig | None = None       # input-source layer (None: every file under `root`, raw_folder style)
    source_override: str | None = None      # one source kind for every client (cli run --source)
    status_db: bool = True                  # live stages in output_root/transform.db
    only: frozenset = frozenset()           # only these source paths (rel), e.g. a retry from the dashboard
    audit: dict | None = None               # {who, action, workspace, target, details}: one audit row, written once
                                            # the run holds the lock and has its status row


def default_workers() -> int:
    return max(1, min((os.cpu_count() or 2) - 1, 4))


# --------------------------------------------------------------------------- lock

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def acquire_lock(out_root: Path, run_id: str, max_age_s: float = 6 * 3600, name: str = ".run.lock") -> Path:
    """Take the run lock (or, with name=".builder.lock", the Layout Builder's own lock: one builder at a time,
    independent of runs). An existing lock is taken over only if it is stale:
    - same host and its PID is not running, or
    - another host (PID cannot be checked) and the lock is older than max_age_s.
    Otherwise the run is refused."""
    out_root.mkdir(parents=True, exist_ok=True)
    lock = out_root / name
    me = socket.gethostname()
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as fh:
                json.dump({"host": me, "pid": os.getpid(), "run_id": run_id, "started": time.time()}, fh)
            return lock
        except FileExistsError:
            try:
                info = json.loads(lock.read_text())
            except (OSError, ValueError):
                info = {}
            host, pid, started = info.get("host"), info.get("pid"), info.get("started")
            age = time.time() - float(started) if isinstance(started, (int, float)) else None
            if host == me:
                if pid and _alive(int(pid)):
                    raise RunLocked(f"another {'run' if name == '.run.lock' else 'process'} ({info.get('run_id')}, "
                                    f"pid {pid}) holds {lock}")
            else:
                if age is None or age < max_age_s:
                    raise RunLocked(f"{lock} is held by host {host!r} (run {info.get('run_id')}), "
                                    f"age {'unknown' if age is None else f'{age:.0f}s'} < max age {max_age_s:.0f}s")
            lock.unlink(missing_ok=True)           # stale: take over
    raise RunLocked(f"could not acquire {lock}")


def lock_holder(out_root: Path, name: str = ".run.lock") -> dict | None:
    """Who holds the lock, if it is live (same host: PID running; other host: assumed live). Read-only."""
    lock = Path(out_root) / name
    try:
        info = json.loads(lock.read_text())
    except (OSError, ValueError):
        return None
    if info.get("host") == socket.gethostname() and not (info.get("pid") and _alive(int(info["pid"]))):
        return None
    return info


# --------------------------------------------------------------------------- helpers

def _artifacts(report_path: Path, cert_path: str | None) -> list[Path]:
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    d = report_path.parent
    names = [report_path.name]
    if rep.get("rowledger", {}).get("file"):
        names.append(rep["rowledger"]["file"])
    if (rep.get("exceptions") or {}).get("file"):
        names.append(rep["exceptions"]["file"])
    if (rep.get("issue_scan") or {}).get("file"):
        names.append(rep["issue_scan"]["file"])
    if rep.get("output"):
        names += [rep["output"]["sourcemap"], rep["output"]["csv"]]          # csv last
    files = [d / n for n in names if (d / n).exists()]
    if cert_path and Path(cert_path).exists():
        files.insert(-1 if rep.get("output") else len(files), Path(cert_path))
    return files


def _record_scan(out: Path, rec: dict, res: dict) -> None:
    """The stored issue scan of this file and run: its place (beside the convert report, wherever that ended up)
    and the status counts, in the manifest record."""
    sc = res.get("issue_scan")
    if not sc:
        return
    o = rec.get("outputs") or {}
    if o.get("csv"):
        folder = (out / o["csv"]).parent
    elif o.get("failed_dir"):
        folder = out / o["failed_dir"]
    elif o.get("dryrun_report"):
        folder = (out / o["dryrun_report"]).parent
    else:
        return
    if (folder / sc["file"]).exists():
        rec.setdefault("outputs", {})["scan"] = (folder / sc["file"]).relative_to(out).as_posix()
        rec["scan"] = {"by_status": sc.get("by_status"), "totals": sc.get("totals"), "changes": sc.get("changes")}


def _move_all(files: list[Path], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:                       # the CSV is last: it appears only when its companions are in place
        os.replace(f, dest / f.name)


def _stem_files(folder: Path, csv_name: str) -> list[Path]:
    stem = Path(csv_name).stem
    return [p for p in (folder / f"{stem}.sourcemap.csv", folder / f"{stem}.rowledger.csv",
                        folder / f"{stem}.convert_report.json", folder / f"{stem}.certificate.json",
                        folder / f"{stem}.exceptions.csv", folder / f"{stem}.scan.json", folder / csv_name)
            if p.exists()]


def _write_reason(folder: Path, info: dict, cert_path: str | None = None, report_path: str | None = None) -> None:
    """reason.json (the record + plain-English explanations) and reason.md (the same, for people)."""
    def _load(p):
        try:
            return json.loads(Path(p).read_text(encoding="utf-8")) if p and Path(p).exists() else None
        except (OSError, ValueError):
            return None
    cert = _load(cert_path)
    if report_path is None and folder.is_dir():
        report_path = next(iter(sorted(folder.glob("*.convert_report.json"))), None)
    rep = _load(report_path) or {}
    explain.write(folder, info, explain.build(info, cert, converter_errors=rep.get("errors")))


def _orphan_of(dest: Path, target: Path, f) -> bool:
    """A published CSV with no manifest record, whose certificate says it came from this very source file
    (same name, same SHA-256): left by a run killed between publishing and writing its manifest record."""
    try:
        cert = json.loads((dest / f"{target.stem}.certificate.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    src = cert.get("source") or {}
    return src.get("sha256") == f.sha256 and src.get("file") == f.path.name


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# --------------------------------------------------------------------------- run

def _source_label(cfg: RunConfig) -> str:
    if cfg.inputs is None:
        return f"raw_folder ({cfg.root})"
    kinds = sorted({cfg.inputs.kind_for(c.name, cfg.source_override) for c in cfg.inputs.clients})
    return ", ".join(kinds)


def run(cfg: RunConfig) -> tuple[dict, int]:
    t0 = time.perf_counter()
    if cfg.inputs is None and not cfg.root.is_dir():
        raise ConfigError(f"input root {cfg.root} is not a folder")
    for r in ([cfg.root] if cfg.inputs is None else cfg.inputs.roots()):
        try:
            cfg.out_root.resolve().relative_to(r.resolve())
            raise ConfigError("the output root must not be inside the input root")
        except ValueError:
            pass
    lock = acquire_lock(cfg.out_root, cfg.run_id, cfg.lock_max_age_s)
    try:
        # we hold the lock, so any staging folder left here belongs to an interrupted run: never published
        shutil.rmtree(cfg.out_root / ".staging", ignore_errors=True)
        return _run(cfg, t0)
    finally:
        lock.unlink(missing_ok=True)


def _run(cfg: RunConfig, t0: float) -> tuple[dict, int]:
    out = cfg.out_root
    manifest = Manifest(out / "manifest.jsonl")
    specs = SpecIndex(load_all(cfg.specs_dir, tolerate_edl_mismatch=True))
    notes: list[str] = []
    if cfg.inputs is None:
        found = discover(cfg.root, cfg.clients, cfg.settle_seconds)
    else:
        found, notes = collect(cfg.inputs, cfg.settle_seconds, cfg.source_override, cfg.client_filter)
    db = StatusDB(out / DB_NAME) if cfg.status_db else None
    if db:
        db.start_run(cfg.run_id, _source_label(cfg), cfg.workers, layouts_fingerprint(specs))
    if cfg.audit:
        a = cfg.audit
        record_audit(out, a.get("who") or "", a.get("action") or "run", a.get("workspace"), a.get("target"),
                     {"run_id": cfg.run_id, **(a.get("details") or {})}, "started")
    rows: list[dict] = []
    tasks: list[dict] = []
    by_task: dict[int, object] = {}
    seen_sha: dict[tuple, str] = {}       # (client, content) -> first path: duplicates are per client
    now = dt.datetime.now().isoformat(timespec="seconds")

    def base_record(f, **kw) -> dict:
        return {"run_id": cfg.run_id, "at": now, "source_rel": f.rel, "source_name": f.path.name,
                "sha256": f.sha256, "size": f.size, "client": f.client, **kw}

    for f in found:
        if cfg.client_filter and f.client != cfg.client_filter:
            continue
        if cfg.only and f.rel not in cfg.only:
            continue
        if f.kind in ("ignored", "deferred"):
            rows.append({"rel": f.rel, "client": f.client, "status": f.kind, "reason": f.reason})
            continue
        if f.client is None or f.kind == "unsupported":
            reason = f.reason if f.kind == "unsupported" else "no_client_mapping: folder matches no entry in clients.yaml"
            kind = "unsupported_format" if f.kind == "unsupported" else "no_client_mapping"
            rec = base_record(f, status="failed", failure_kind=kind, reason=reason)
            _write_reason(out / "failed" / (f.client or "_unmapped") / "_unknown_feed" / f.path.stem, rec)
            manifest.add(rec)
            if db:
                db.finish(cfg.run_id, rec, "failed")
            rows.append({"rel": f.rel, "client": f.client, "status": "failed", "failure_kind": kind, "reason": reason})
            continue
        prev = manifest.latest_by_rel(f.rel)
        if not cfg.force and prev and prev["sha256"] == f.sha256 and prev.get("failure_kind") not in RETRY \
                and prev.get("spec") and prev.get("status") != "skipped_duplicate" \
                and not (prev.get("status") == "dry_run_passed" and not cfg.dry_run):
            # a dry run never published anything, so a real run must still process the file
            cur = specs.of(prev["spec"], prev.get("spec_version"))
            cur_edl = cur.edl.version if cur and cur.edl else None
            # reprocess when the spec version, its (effective) status or its EDL version changed
            # (a changed mapping table or named conversion chain also counts as a change)
            if cur and not cur.edl_problems and (cur.version, cur.status, cur_edl, cur.conversion_fingerprint) == (
                    prev.get("spec_version"), prev.get("spec_status"), prev.get("edl_version"),
                    prev.get("conversions_sha")):
                rows.append({"rel": f.rel, "client": f.client, "status": "skipped", "spec": f"{cur.name}@{cur.version}",
                             "reason": f"unchanged since run {prev['run_id']} ({prev['status']})",
                             "rows": prev.get("rows")})
                continue
        if not (prev and prev["sha256"] == f.sha256):
            holder = seen_sha.get((f.client, f.sha256)) or \
                (manifest.first_holder_of_sha(f.sha256, f.rel, f.client) or {}).get("source_rel")
            if holder and not cfg.force:
                rec = base_record(f, status="skipped_duplicate", duplicate_of=holder,
                                  reason=f"same content as {holder}")
                manifest.add(rec)
                rows.append({"rel": f.rel, "client": f.client, "status": "skipped_duplicate", "reason": rec["reason"]})
                continue
        seen_sha.setdefault((f.client, f.sha256), f.rel)
        lane, est = classify(f.path, f.size, cfg.large_file_rows, cfg.large_file_bytes, cfg.hard_limit_rows)
        if lane == "too_large":
            reason = (f"too_large: the workbook has about {est:,} rows ({f.size / 1e6:.1f} MB); the limit is "
                      f"{cfg.hard_limit_rows:,} rows (batch.hard_limit_rows)")
            rec = base_record(f, status="failed", failure_kind="too_large", reason=reason, rows_estimate=est)
            _write_reason(out / "failed" / f.client / "_unknown_feed" / f.path.stem, rec)
            manifest.add(rec)
            if db:
                db.finish(cfg.run_id, {**rec, "lane": "too_large"}, "failed")
            rows.append({"rel": f.rel, "client": f.client, "status": "failed", "failure_kind": "too_large",
                         "reason": reason, "lane": "too_large", "rows_estimate": est})
            continue
        idx = len(tasks)
        tasks.append({"idx": idx, "path": str(f.path), "rel": f.rel, "client": f.client, "specs_dir": str(cfg.specs_dir),
                      "out_root": str(out), "run_id": cfg.run_id, "dry_run": cfg.dry_run, "timeout_s": cfg.timeout_s,
                      "lane": lane, "rows_estimate": est,
                      "status_db": str(out / DB_NAME) if db else None})
        by_task[idx] = f
    if db and tasks:
        db.queue(cfg.run_id, [{"rel": t["rel"], "client": t["client"], "name": by_task[t["idx"]].path.name,
                               "sha256": by_task[t["idx"]].sha256, "size": by_task[t["idx"]].size, "lane": t["lane"]}
                              for t in tasks])
    tick = (lambda: db.heartbeat(cfg.run_id)) if db else None

    results: list[dict] = []
    normal = [t for t in tasks if t["lane"] == "normal"]
    large = [t for t in tasks if t["lane"] == "large"]
    if normal:
        results += _execute(normal, max(1, cfg.workers), cfg.timeout_s, on_tick=tick)
    if large:   # after the normal files, one at a time, each in a fresh process (its memory is returned after it)
        results += _execute(large, 1, cfg.timeout_s, fresh_process=True, on_tick=tick)

    touched: set[tuple[str, str]] = set()
    for res in sorted(results, key=lambda r: r["idx"]):
        f = by_task[res["idx"]]
        rec = base_record(f, status=res["status"], reason=res.get("reason", ""), spec=res.get("spec"),
                          spec_version=res.get("spec_version"), spec_status=res.get("spec_status"),
                          edl=res.get("edl"), edl_version=res.get("edl_version"), feed=res.get("feed"),
                          conversions_sha=res.get("conversions_sha"),
                          rows=res.get("rows"), certificate=res.get("certificate"),
                          failing_checks=res.get("failing_checks"), engine_version=res.get("engine_version"),
                          validator_version=res.get("validator_version"), failure_kind=res.get("failure_kind"),
                          convert_s=res.get("convert_s"), validate_s=res.get("validate_s"),
                          worker_pid=res.get("pid"), peak_rss_mb=res.get("peak_rss_mb"))
        task = tasks[res["idx"]]
        rec.update(lane=task["lane"], rows_estimate=task["rows_estimate"])
        if res.get("exceptions") is not None:
            rec["exceptions"] = res["exceptions"]
        feed = res.get("feed") or "_unknown_feed"
        if res["status"] == "needs_layout":
            info = {**rec, "pointer": str(f.path), "fingerprint": res["fingerprint"], "preview_redacted": res["preview"]}
            ex = explain.layout_explanations(res["fingerprint"], list(specs.values()), f.client,
                                             res.get("other_layouts"))
            info["explanations"] = ex
            dest = out / "needs_layout" / f.client / f"{f.path.stem}.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
            (dest.parent / f"{f.path.stem}.reason.md").write_text(explain.render_md(rec, ex), encoding="utf-8")
            rec["reason"] = f"{ex[0]['case']}: {ex[0]['found']}"
            rec["outputs"] = {"needs_layout": dest.relative_to(out).as_posix()}
        elif res["status"] == "staged":
            _publish(cfg, manifest, f, res, rec, feed, cleansing_mode(specs.get(res.get("spec"))) == "per_file")
        elif res["status"] == "failed" and res.get("failure_kind"):
            rec_r = {**rec, "traceback": res.get("traceback"), "edl_problems": res.get("edl_problems")}
            _write_reason(out / "failed" / f.client / feed / f.path.stem, rec_r)
        elif res["status"] == "failed" and res.get("report_path"):
            # dry run (draft spec) that failed: artifacts stay in dryrun/, the explanation goes to failed/
            rec["outputs"] = {"dryrun_report": Path(res["report_path"]).relative_to(out).as_posix(),
                              "certificate": Path(res["certificate_path"]).relative_to(out).as_posix()
                              if res.get("certificate_path") else None}
            _write_reason(out / "failed" / f.client / feed / f.path.stem, rec, res.get("certificate_path"),
                          res.get("report_path"))
        elif res.get("report_path"):
            rec["outputs"] = {"dryrun_report": Path(res["report_path"]).relative_to(out).as_posix(),
                              "certificate": Path(res["certificate_path"]).relative_to(out).as_posix()
                              if res.get("certificate_path") else None}
        if res.get("spec_status") == "draft" and res["status"] in ("awaiting_approval", "failed") \
                and res.get("report_path"):
            # held for a draft layout: the Layout Builder trial-runs it against the draft (LB-5 decision 2)
            held = out / "held" / f.client / f"{f.path.stem}.json"
            held.parent.mkdir(parents=True, exist_ok=True)
            held.write_text(json.dumps({**rec, "pointer": str(f.path)}, indent=2, default=str) + "\n",
                            encoding="utf-8")
        _record_scan(out, rec, res)
        manifest.add(rec)
        if db:
            db.finish(cfg.run_id, rec, final_stage(rec["status"]))
        if rec["status"] in PUBLISHED:
            touched.add((f.client, feed))
        rows.append({"rel": f.rel, "client": f.client, "feed": rec.get("feed"),
                     "spec": f"{rec['spec']}@{rec['spec_version']}" if rec.get("spec") else None,
                     "spec_status": rec.get("spec_status"), "failure_kind": rec.get("failure_kind"),
                     "status": rec["status"], "rows": rec.get("rows"), "convert_s": rec.get("convert_s"),
                     "validate_s": rec.get("validate_s"), "certificate": rec.get("certificate"),
                     "worker_pid": rec.get("worker_pid"), "peak_rss_mb": rec.get("peak_rss_mb"),
                     "lane": rec.get("lane"), "rows_estimate": rec.get("rows_estimate"),
                     "exceptions": (rec.get("exceptions") or {}).get("rows"),
                     "started": res.get("started"), "ended": res.get("ended"),
                     "reason": rec.get("reason", "")})
    shutil.rmtree(out / ".staging", ignore_errors=True)        # ours, and any left by an interrupted run
    for client, feed in sorted(touched):
        write_ready_index(out, client, feed, manifest, cfg.run_id)

    summary = _summary(cfg, rows, specs, time.perf_counter() - t0)
    summary["source"] = _source_label(cfg)
    summary["source_notes"] = notes
    rdir = out / "runs" / cfg.run_id
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    (rdir / "summary.md").write_text(render_md(summary), encoding="utf-8")
    code = exit_code(rows)
    summary["exit_code"] = code
    (rdir / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    if db:
        db.end_run(cfg.run_id, len(tasks), code, summary["totals"])
        db.close()
    return summary, code


READY_INDEX = "_ready.json"


def write_ready_index(out: Path, client: str, feed: str, manifest: Manifest, run_id: str) -> Path:
    """Hand-off index out/<client>/<report>/_ready.json: every CSV published in that folder now (latest
    publish per CSV, file still present), with hashes, certificate result, layout/EDL versions and times.
    Written atomically (temporary file + rename), so a reader never sees half a file."""
    folder = out / client / feed
    prefix = f"{client}/{feed}/"
    latest: dict[str, dict] = {}
    for r in manifest.records:
        csv_rel = (r.get("outputs") or {}).get("csv") if r.get("status") in PUBLISHED else None
        if csv_rel and csv_rel.startswith(prefix) and "/" not in csv_rel[len(prefix):]:
            latest[csv_rel] = r
    files = []
    for csv_rel, r in sorted(latest.items()):
        p = out / csv_rel
        if not p.exists():
            continue
        files.append({"csv": p.name, "csv_sha256": r["outputs"].get("csv_sha256"), "rows": r.get("rows"),
                      "certificate": r.get("certificate"),
                      "certificate_file": Path(r["outputs"].get("certificate") or "").name or None,
                      "source_file": r.get("source_name"), "source_rel": r.get("source_rel"),
                      "source_sha256": r.get("sha256"),
                      "spec": r.get("spec"), "spec_version": r.get("spec_version"),
                      "edl": r.get("edl"), "edl_version": r.get("edl_version"),
                      "exceptions": (r.get("exceptions") or {}).get("rows") or 0,
                      "exceptions_file": Path(r["outputs"]["exceptions"]).name if r["outputs"].get("exceptions") else None,
                      "published_at": r.get("at"), "run_id": r.get("run_id")})
    doc = {"client": client, "report": feed, "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
           "run_id": run_id, "files": files,
           "note": "Every CSV here PASSED its certificate (the validator's checks) before it was published. "
                   "A CSV with exceptions > 0 left those rows out; they are listed in its exceptions file."}
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{READY_INDEX}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, folder / READY_INDEX)
    return folder / READY_INDEX


HARD_FAILURES = {"unreadable", "unsupported_format", "no_client_mapping", "exception", "timeout", "too_large",
                 "output_name_collision", "validation_failed", "conversion_error"}


def attention_items(rows: list[dict]) -> list[dict]:
    """Rows that need a person but are not hard failures: blocked, awaiting approval, needs layout,
    and failed dry runs of draft or blocked specs."""
    out = []
    for r in rows:
        st = r["status"]
        if st in ("blocked", "awaiting_approval", "needs_layout", "awaiting_cleansing_approval"):
            out.append(r)
        elif st == "skipped" and str(r.get("reason", "")).endswith("(awaiting_cleansing_approval)"):
            out.append(r)                  # still waiting for an analyst: every run says so (exit 3)
        elif st == "failed" and r.get("failure_kind") is None and r.get("spec_status") in ("draft", "blocked"):
            out.append(r)
    return out


def exit_code(rows: list[dict]) -> int:
    """0: every approved-spec file PASSED or was skipped. 1: any hard failure (approved-spec file failed,
    or the file could not be processed at all). 3: attention needed. 4: published, but with quarantined rows
    (exceptions files) and nothing else to attend to. (2 = config error, set by the CLI.)"""
    if any(r["status"] == "failed" and (r.get("failure_kind") in HARD_FAILURES or r.get("spec_status") == "approved")
           for r in rows):
        return 1
    if attention_items(rows):
        return 3
    return 4 if any(r["status"] == "published_with_exceptions" for r in rows) else 0


def cleansing_mode(spec) -> str:
    """automatic (default) or per_file: whether a passing file is published at once or waits for an analyst to
    approve its cleansing. The layout may set it (cleansing.approval), else the EDL."""
    if spec is None:
        return "automatic"
    own = (spec.raw.get("cleansing") or {}).get("approval")
    edl = ((spec.edl.doc if spec.edl else None) or {}).get("cleansing") or {}
    return own or edl.get("approval") or "automatic"


HELD = "awaiting_cleansing"


def held_dir(out: Path, client: str, feed: str, source_name: str) -> Path:
    return out / HELD / client / feed / Path(source_name).stem


def place(out: Path, manifest, run_id: str, f, feed: str, staged: list[Path], csv_name: str, ex: dict,
          rec: dict) -> bool:
    """Publish staged artifacts into out/<client>/<feed>: earlier outputs of this source (or an orphan of an
    interrupted run) move to superseded/<run_id>/, the CSV moves last. False (rec marked failed) on a name
    collision with another source's CSV. f needs rel, sha256, client and path.name."""
    dest = out / f.client / feed
    target = dest / csv_name
    csv_rel = target.relative_to(out).as_posix()
    supersede: list[tuple[Path, str]] = []
    if target.exists():
        owner = manifest.publisher_of(csv_rel)
        if owner is None and _orphan_of(dest, target, f):
            rec["recovered"] = "an interrupted run had published this CSV without its manifest record"
            supersede.append((dest, csv_name))
        elif owner is None or owner["source_rel"] != f.rel:
            rec.update(status="failed", failure_kind="output_name_collision",
                       reason=f"output_name_collision: {csv_rel} already published from "
                              f"{owner['source_rel'] if owner else 'an unknown source'}")
            return False
        else:
            supersede.append((dest, csv_name))
    prev = manifest.latest_published_by_rel(f.rel)
    if prev and prev["outputs"]["csv"] != csv_rel and (out / prev["outputs"]["csv"]).exists():
        p = out / prev["outputs"]["csv"]
        supersede.append((p.parent, p.name))
    moved = []
    for folder, name in supersede:
        old = _stem_files(folder, name)
        sdir = folder / "superseded" / run_id
        _move_all(old, sdir)
        moved.append({"csv": (folder / name).relative_to(out).as_posix(),
                      "moved_to": sdir.relative_to(out).as_posix()})
    _move_all(staged, dest)
    rec.update(status="published_with_exceptions" if ex.get("rows") else "published", outputs={
        "csv": csv_rel, "csv_sha256": _sha(target),
        "certificate": (dest / f"{target.stem}.certificate.json").relative_to(out).as_posix()})
    if ex.get("file"):
        rec["outputs"]["exceptions"] = (dest / ex["file"]).relative_to(out).as_posix()
    if moved:
        rec["supersedes"] = moved
    return True


def _hold(out: Path, f, feed: str, staged: list[Path], res: dict, rec: dict) -> None:
    """Per-file cleansing approval: the passing outputs wait in awaiting_cleansing/<client>/<feed>/<stem>/ until an
    analyst approves them (cli approve-cleansing); then exactly these files are published."""
    hdir = held_dir(out, f.client, feed, f.path.name)
    if hdir.exists():                                   # an earlier, never-approved hold of this file: replaced
        shutil.rmtree(hdir)
    _move_all(staged, hdir)
    target = hdir / res["csv_name"]
    ex = res.get("exceptions") or {}
    rec.update(status="awaiting_cleansing_approval",
               reason="the EDL asks for per-file cleansing approval: review the corrections and approve on the "
                      "Cleansing page (or cli approve-cleansing)"
                      + (f"; {ex['rows']} row(s) would be quarantined" if ex.get("rows") else ""),
               outputs={"held_dir": hdir.relative_to(out).as_posix(), "csv": target.relative_to(out).as_posix(),
                        "csv_sha256": _sha(target), "csv_name": res["csv_name"], "feed": feed,
                        "certificate": (hdir / f"{target.stem}.certificate.json").relative_to(out).as_posix()})
    if ex.get("file"):
        rec["outputs"]["exceptions"] = (hdir / ex["file"]).relative_to(out).as_posix()


def _publish(cfg, manifest, f, res, rec, feed, hold: bool = False) -> None:
    out = cfg.out_root
    staged = _artifacts(Path(res["report_path"]), res.get("certificate_path"))
    ok = res.get("conversion") == "ok" and res.get("certificate") == "PASSED"
    if ok and hold:
        _hold(out, f, feed, staged, res, rec)
        return
    if ok and place(out, manifest, cfg.run_id, f, feed, staged, res["csv_name"], res.get("exceptions") or {}, rec):
        return
    cert_path = res.get("certificate_path")
    if rec["status"] != "failed" or not rec.get("failure_kind"):
        why = res.get("failing_checks") or res.get("errors") or []
        rec.update(status="failed", failure_kind="validation_failed" if res.get("conversion") == "ok" else "conversion_error",
                   reason=("validation failed: " if res.get("conversion") == "ok" else "conversion error: ")
                   + "; ".join(map(str, why))[:500])
    fdir = out / "failed" / f.client / feed / f.path.stem
    _move_all(staged, fdir)
    _write_reason(fdir, rec, str(fdir / Path(cert_path).name) if cert_path else None)
    rec["outputs"] = {"failed_dir": fdir.relative_to(out).as_posix()}


# --------------------------------------------------------------------------- summary

def _execute(tasks: list[dict], workers: int, timeout_s: float, fresh_process: bool = False,
             on_tick=None) -> list[dict]:
    """Run tasks in worker processes. fresh_process: one process per file (large-file lane).
    on_tick: called about every 2 s while files are running (run heartbeat)."""
    kw = {}
    if fresh_process:
        import multiprocessing
        kw = {"max_tasks_per_child": 1, "mp_context": multiprocessing.get_context("spawn")}
    out = []
    with ProcessPoolExecutor(max_workers=workers, **kw) as ex:
        futs = [ex.submit(process, t) for t in tasks]
        if on_tick:
            pending = set(futs)
            rounds = -(-len(tasks) // max(1, workers))
            deadline = time.time() + ((timeout_s or 3600) * 2 + 60) * rounds
            while pending and time.time() < deadline:
                _, pending = wait(pending, timeout=2, return_when=FIRST_COMPLETED)
                on_tick()
        for t, fut in zip(tasks, futs):
            try:
                out.append(fut.result(timeout=(timeout_s or 3600) * 2 + 60))
            except Exception as exc:          # worker process died
                out.append({"idx": t["idx"], "rel": t["rel"], "status": "failed", "failure_kind": "exception",
                            "reason": f"worker failure: {type(exc).__name__}: {exc}"})
    return out


def _summary(cfg, rows, specs, seconds) -> dict:
    per_client = collections.defaultdict(collections.Counter)
    for r in rows:
        per_client[r.get("client") or "_unmapped"][r["status"]] += 1
    blocked_specs = {s.name: [b["question"] + ": " + b["item"] for b in s.raw.get("blocked_by", [])]
                     for s in specs.values() if s.status == "blocked"}
    return {
        "run_id": cfg.run_id, "root": str(cfg.root), "output_root": str(cfg.out_root), "dry_run": cfg.dry_run,
        "workers": cfg.workers, "seconds": round(seconds, 2),
        "files": sorted(rows, key=lambda r: r["rel"]),
        "per_client": {k: dict(v) for k, v in sorted(per_client.items())},
        "totals": dict(collections.Counter(r["status"] for r in rows)),
        "needs_layout": [r["rel"] for r in rows if r["status"] == "needs_layout"],
        "blocked": [r["rel"] for r in rows if r["status"] == "blocked"],
        "blocked_open_items": blocked_specs,
        "awaiting_approval": [r["rel"] for r in rows if r["status"] == "awaiting_approval"],
        "awaiting_cleansing_approval": [r["rel"] for r in rows if r["status"] == "awaiting_cleansing_approval"],
        "with_exceptions": [{"rel": r["rel"], "rows": r.get("exceptions")} for r in sorted(rows, key=lambda r: r["rel"])
                            if r["status"] == "published_with_exceptions"],
        "large_lane": [{"rel": r["rel"], "rows_estimate": r.get("rows_estimate"), "status": r["status"],
                        "peak_rss_mb": r.get("peak_rss_mb"), "seconds": (round(r["ended"] - r["started"], 1)
                                                                         if r.get("ended") else None)}
                       for r in sorted(rows, key=lambda r: r["rel"]) if r.get("lane") in ("large", "too_large")],
        "limits": {"large_file_rows": cfg.large_file_rows, "large_file_bytes": cfg.large_file_bytes,
                   "hard_limit_rows": cfg.hard_limit_rows},
        "attention": [{"rel": r["rel"], "status": r["status"], "reason": r.get("reason", "")}
                      for r in sorted(attention_items(rows), key=lambda r: r["rel"])],
        "hard_failures": [{"rel": r["rel"], "reason": r.get("reason", "")} for r in sorted(rows, key=lambda r: r["rel"])
                          if r["status"] == "failed" and r not in attention_items(rows)],
    }


def render_md(s: dict) -> str:
    L = [f"# Run {s['run_id']}", "",
         f"Root `{s['root']}` → `{s['output_root']}` · {'DRY RUN · ' if s['dry_run'] else ''}"
         f"{s['workers']} worker(s) · {s['seconds']} s", "",
         "| File | Client | Feed | Spec | Status | Rows | Convert s | Validate s | Certificate | Reason |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in s["files"]:
        L.append("| " + " | ".join(str(x if x is not None else "") for x in (
            f"`{r['rel']}`", r.get("client"), r.get("feed"), r.get("spec"), r["status"], r.get("rows"),
            r.get("convert_s"), r.get("validate_s"), r.get("certificate"),
            (r.get("reason") or "").replace("|", "/")[:160])) + " |")
    L += ["", "## Per client", "", "| Client | " + " | ".join(sorted(s["totals"])) + " |",
          "|---|" + "---|" * len(s["totals"])]
    for c, cnt in s["per_client"].items():
        L.append(f"| {c} | " + " | ".join(str(cnt.get(k, 0)) for k in sorted(s["totals"])) + " |")
    L += ["", f"## Failed ({len(s['hard_failures'])})", ""] + [f"- `{x['rel']}`: {x['reason']}" for x in s["hard_failures"]]
    L += ["", f"## Attention ({len(s['attention'])})", ""] + \
         [f"- `{x['rel']}`: **{x['status']}** {x['reason']}" for x in s["attention"]]
    lim = s["limits"]
    L += ["", f"## Large-file lane ({len(s['large_lane'])})", "",
          f"Files above {lim['large_file_rows']:,} rows or {lim['large_file_bytes'] / 1e6:.0f} MB run one at a time after "
          f"the others; above {lim['hard_limit_rows']:,} rows they are refused (too_large).", ""]
    if s["large_lane"]:
        L += ["| File | Rows (estimate) | Status | Peak memory (MB) | Seconds |", "|---|---:|---|---:|---:|"]
        L += [f"| `{x['rel']}` | {x['rows_estimate'] or '?'} | {x['status']} | {x['peak_rss_mb'] or '-'} | "
              f"{x['seconds'] or '-'} |" for x in s["large_lane"]]
    L += ["", f"## Published with exceptions ({len(s['with_exceptions'])})", ""] + \
         [f"- `{x['rel']}`: {x['rows']} row(s) quarantined (see its exceptions file)" for x in s["with_exceptions"]]
    for title, key in (("Needs layout", "needs_layout"), ("Blocked", "blocked"), ("Awaiting approval", "awaiting_approval"),
                       ("Awaiting cleansing approval", "awaiting_cleansing_approval")):
        L += ["", f"## {title} ({len(s[key])})", ""] + [f"- `{x}`" for x in s[key]]
    if s["blocked_open_items"]:
        L += ["", "### Open items of blocked specs", ""]
        for name, items in s["blocked_open_items"].items():
            L += [f"- **{name}**"] + [f"  - {i}" for i in items]
    return "\n".join(L) + "\n"
