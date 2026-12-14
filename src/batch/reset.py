"""
Reset a workspace's transformation outputs, so every input file is processed again on the next run.

Deleted (only these names, only inside the output root):
- <client>/                 published CSVs, certificates, source maps, _ready.json   (per client)
- failed/, needs_layout/    failure folders and reasons                              (per client)
- awaiting_cleansing/       outputs held for per-file cleansing approval            (per client)
- dryrun/                   dry-run outputs                                          (per client)
- runs/, .staging/, .ui/    run summaries, staging, dashboard run logs              (whole reset only)
- manifest.jsonl            the record of processed files                           (client: its lines only)
- transform.db              run status rows (file_status; runs on a whole reset). The audit table is KEPT.
Kept: golden/ (frozen samples of approvals: approval evidence), the audit table, anything else in the folder.
Never touched: input files (Raw/, landing/, reference/, source/) and layouts, EDLs, mapping tables.

Refused while a run holds the lock, and for an output root that is (or is inside) an input or reference folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from pathlib import Path

from src.batch.status_db import DB_NAME, connect, record_audit

PER_CLIENT = ("failed", "needs_layout", "awaiting_cleansing")
WHOLE_ONLY = ("runs", ".staging", ".ui")
PROTECTED = ("Raw", "landing", "reference", "source", "config", "src", "tests", "demo/input", "demo/landing",
             "demo/reference", "demo/config")
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ResetRefused(Exception):
    pass


def _lock_held(out: Path) -> dict | None:
    try:
        info = json.loads((out / ".run.lock").read_text())
    except (OSError, ValueError):
        return None
    try:
        os.kill(int(info.get("pid")), 0)
    except ProcessLookupError:
        return None
    except (PermissionError, TypeError, ValueError):
        pass
    return info


def _check_root(out: Path) -> Path:
    out = out.resolve()
    if not out.is_dir():
        raise ResetRefused(f"output root {out} does not exist")
    if out == PROJECT_ROOT or out in PROJECT_ROOT.parents or out == Path(out.anchor):
        raise ResetRefused(f"{out} is the project folder or above it; refused")
    for p in PROTECTED:
        q = (PROJECT_ROOT / p).resolve()
        if out == q or q in out.parents:
            raise ResetRefused(f"{out} is an input/configuration folder ({p}); refused")
    return out


def plan(out_root: Path, clients: list[str], client: str | None = None) -> list[Path]:
    """The paths a reset deletes (folders and files), without deleting anything."""
    out = _check_root(Path(out_root))
    if client is not None and (client not in clients or not re.fullmatch(r"[A-Za-z0-9_\-.]+", client)):
        raise ResetRefused(f"unknown client {client!r}")
    names = [client] if client else list(clients)
    paths = [out / c for c in names]
    for d in PER_CLIENT:
        paths += [out / d / c for c in names] if client else [out / d]
    if client:
        for run in sorted((out / "dryrun").glob("*")):
            paths += [run / client, run / "failed" / client]
    else:
        paths.append(out / "dryrun")
        paths += [out / d for d in WHOLE_ONLY]
        paths.append(out / "manifest.jsonl")
    return [p for p in paths if p.exists()]


def _count_files(paths: list[Path]) -> int:
    n = 0
    for p in paths:
        n += sum(1 for x in p.rglob("*") if x.is_file()) if p.is_dir() else 1
    return n


def reset(out_root: Path, clients: list[str], by: str, client: str | None = None, workspace: str | None = None,
          dry_run: bool = False) -> dict:
    if not by.strip():
        raise ResetRefused("--by must name who resets")
    out = _check_root(Path(out_root))
    held = _lock_held(out)
    if held:
        raise ResetRefused(f"a run is active (run {held.get('run_id')}); wait for it to finish")
    paths = plan(out, clients, client)
    man = out / "manifest.jsonl"
    man_lines = 0
    if client and man.exists():
        man_lines = sum(1 for line in man.read_text(encoding="utf-8").splitlines()
                        if line.strip() and json.loads(line).get("client") == client)
    info = {"output_root": str(out), "client": client or "all clients", "files": _count_files(paths),
            "paths": [p.relative_to(out).as_posix() for p in paths], "manifest_lines": man_lines,
            "kept": ["golden/", "audit table"], "dry_run": dry_run}
    if dry_run:
        return info
    for p in paths:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
    if client and man.exists():
        keep = [line for line in man.read_text(encoding="utf-8").splitlines()
                if line.strip() and json.loads(line).get("client") != client]
        tmp = man.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(line + "\n" for line in keep), encoding="utf-8")
        tmp.replace(man)
    if (out / DB_NAME).exists():
        con = connect(out / DB_NAME)
        try:
            if client:
                con.execute("DELETE FROM file_status WHERE client = ?", (client,))
            else:
                con.execute("DELETE FROM file_status")
                con.execute("DELETE FROM runs")
        except sqlite3.Error as exc:
            raise ResetRefused(f"transform.db could not be cleared: {exc}") from exc
        finally:
            con.close()
    record_audit(out, by, "reset", workspace, client or "all clients",
                 {"files_deleted": info["files"], "manifest_lines": man_lines, "kept": "golden/, audit"}, "done")
    return info
