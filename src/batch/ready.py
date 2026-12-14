"""
Which files are READY for transformation.

A file is ready when it is
1. present in the active input source (src/batch/sources.py; read-only),
2. stable: not modified in the last settle_seconds (not still being copied), and
3. has no transformation outcome for the same content (SHA-256) and the same layout version, layout status,
   EDL version and conversion chains as today.

Otherwise it is done (published), failed, held (needs a person: awaiting approval, blocked, needs layout),
copying (not stable yet) or not a workbook.

Outcomes come from transform.db and, when it has none for that content, from the manifest (the source of
truth: transform.db may be deleted). A failure the runner retries anyway (exception, timeout, EDL mismatch)
leaves the file ready. A file whose last outcome was "needs layout" is ready again when the set of layouts
changes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from src.batch.manifest import RETRY, Manifest
from src.batch.sources import InputConfig, collect
from src.batch.status_db import final_stage, latest_outcomes, open_readonly


@dataclass
class FileState:
    client: str | None
    rel: str
    name: str
    state: str          # ready | done | failed | held | copying | ignored
    why: str
    sha256: str = ""
    size: int = 0
    received: float = 0.0       # modification time of the file in the source (when it arrived)
    path: str = ""
    layout: str | None = None           # recognised layout (only with recognise=True)
    layout_status: str | None = None    # approved | awaiting approval | blocked | unknown layout | another client's layout


_RECOGNISED: dict[tuple[str, str | None], tuple[str | None, str]] = {}


def recognise(path: Path, sha: str, specs: dict, client: str | None) -> tuple[str | None, str]:
    """(layout, layout status) for a file, the way a run would recognise it (client + fingerprint). Read-only;
    cached by content and client."""
    from src.converter.engine import match_spec, other_clients_layouts
    from src.converter.fingerprint import SCAN_ROWS, detect
    from src.converter.reader import iter_rows

    key = (sha, client)
    if key in _RECOGNISED:
        return _RECOGNISED[key]
    try:
        first = []
        for item in iter_rows(path, 0, data_only=True):
            first.append(item)
            if len(first) >= SCAN_ROWS:
                break
        fp = detect(first)
    except Exception as exc:              # unreadable: the run will say why
        return None, f"unreadable ({type(exc).__name__})"
    sl = list(getattr(specs, "all", None) or specs.values())
    spec = match_spec(sl, fp, client)
    if spec is not None:
        res = spec.name, {"approved": "approved", "draft": "awaiting approval", "blocked": "blocked"}.get(
            spec.status, spec.status)
    else:
        others = other_clients_layouts(sl, fp, client) if client else []
        owners = ", ".join(others[0][1]) if others else ""
        res = (others[0][0], f"another client's layout ({owners})" if owners else "layout not linked to a client") \
            if others else (None, "unknown layout")
    _RECOGNISED[key] = res
    return res


def layouts_fingerprint(specs: dict) -> str:
    """Every layout's name, version, effective status, EDL version and conversion fingerprint."""
    items = sorted((s.name, s.version, s.status, s.edl.version if s.edl else None, s.conversion_fingerprint)
                   for s in (getattr(specs, "all", None) or specs.values()))
    return hashlib.sha256(json.dumps(items, default=str).encode()).hexdigest()[:16]


def _from_manifest(manifest: Manifest) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in manifest.records:
        if r.get("status") in ("skipped", "skipped_duplicate", "ignored", "deferred", "dry_run_passed"):
            continue
        out[r["sha256"]] = {"outcome": r.get("status"), "stage": final_stage(r.get("status", "")),
                            "failure_kind": r.get("failure_kind"), "spec": r.get("spec"),
                            "spec_version": r.get("spec_version"), "spec_status": r.get("spec_status"),
                            "edl_version": r.get("edl_version"), "conversions_sha": r.get("conversions_sha"),
                            "reason": r.get("reason"), "run_id": r.get("run_id"), "layouts_sha": None}
    return out


def decide(sha: str, last: dict | None, specs: dict, layouts_now: str, layouts_then: str | None) -> tuple[str, str]:
    """(state, why) for one file content, given its latest outcome."""
    if last is None:
        return "ready", "new"
    if last.get("failure_kind") in RETRY:
        return "ready", f"retry after {last['failure_kind']}"
    spec = last.get("spec")
    if not spec:
        if last.get("outcome") == "needs_layout":
            if layouts_then and layouts_then != layouts_now:
                return "ready", "layouts changed since it needed a layout"
            return "held", "needs a layout"
        return last.get("stage") or "failed", last.get("reason") or last.get("outcome") or ""
    cur = specs.of(spec, last.get("spec_version")) if hasattr(specs, "of") else specs.get(spec)
    if cur is None:
        return "ready", f"layout {spec} no longer exists"
    now = (cur.version, cur.status, cur.edl.version if cur.edl else None, cur.conversion_fingerprint)
    then = (last.get("spec_version"), last.get("spec_status"), last.get("edl_version"), last.get("conversions_sha"))
    if now != then:
        names = ("layout version", "layout status", "EDL version", "conversion chains")
        changed = [f"{n} {a}→{b}" if n != "conversion chains" else n for n, a, b in zip(names, then, now) if a != b]
        return "ready", "changed: " + ", ".join(changed)
    st = last.get("stage") or final_stage(last.get("outcome", ""))
    label = {"published": "done", "failed": "failed", "held": "held"}.get(st, st)
    return label, f"{last.get('outcome')} ({spec} v{cur.version})"


def file_states(inp: InputConfig, out_root: Path, specs: dict, settle_seconds: float,
                client: str | None = None, override: str | None = None,
                with_layout: bool = False) -> tuple[list[FileState], list[str]]:
    found, notes = collect(inp, settle_seconds, override, client)
    con = open_readonly(out_root)
    try:
        db = latest_outcomes(con)
        run_layouts = {}
        if con is not None:
            run_layouts = {r["run_id"]: r["layouts_sha"] for r in con.execute("SELECT run_id, layouts_sha FROM runs")}
    finally:
        if con is not None:
            con.close()
    man = _from_manifest(Manifest(out_root / "manifest.jsonl")) if (out_root / "manifest.jsonl").exists() else {}
    now = layouts_fingerprint(specs)
    out = []
    for f in found:
        try:
            st = f.path.stat()
            size, received = st.st_size, st.st_mtime
        except OSError:
            size, received = 0, 0.0
        base = {"size": size, "received": received, "path": str(f.path)}
        if f.kind == "deferred":
            out.append(FileState(f.client, f.rel, f.path.name, "copying", f.reason, **base))
            continue
        if f.kind == "ignored":
            continue
        if f.kind == "unsupported":
            out.append(FileState(f.client, f.rel, f.path.name, "failed", f.reason, f.sha256, **base))
            continue
        last = db.get(f.sha256) or man.get(f.sha256)
        then = run_layouts.get(last.get("run_id")) if last else None
        state, why = decide(f.sha256, last, specs, now, then)
        fs = FileState(f.client, f.rel, f.path.name, state, why, f.sha256, **base)
        if with_layout and f.client:
            fs.layout, fs.layout_status = recognise(f.path, f.sha256, specs, f.client)
        out.append(fs)
    return out, notes
