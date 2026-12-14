"""
Discovery: find candidate files under a run root and map them to clients.

Ignored silently (listed in the summary as ignored): hidden files and folders, Excel lock files (~$...),
zero-byte files, files of other types. Deferred: files modified in the last `settle_seconds` (probably
still being copied). Unsupported: .xls (old binary format) fails with unsupported_format.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

EXCEL = {".xlsx", ".xlsm"}


class ConfigError(Exception):
    pass


@dataclass
class Found:
    path: Path
    rel: str                  # path relative to the run root (POSIX)
    client: str | None
    kind: str                 # candidate | unsupported | ignored | deferred
    reason: str = ""
    sha256: str = ""
    size: int = 0


def load_clients(path: Path) -> tuple[list[tuple[re.Pattern, str]], str]:
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
        entries = [(re.compile(c["folder_regex"]), c["name"]) for c in cfg["clients"]]
        return entries, cfg.get("output_root", "output")
    except (OSError, KeyError, TypeError, re.error, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read client mapping {path}: {exc}") from exc


def client_for(rel_folder: str, entries) -> str | None:
    for rx, name in entries:
        if rx.fullmatch(rel_folder):
            return name
    return None


def discover(root: Path, entries, settle_seconds: float) -> list[Found]:
    out: list[Found] = []
    now = time.time()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        parts = Path(rel).parts
        client = client_for(Path(rel).parent.as_posix(), entries)
        if any(x.startswith(".") for x in parts):
            out.append(Found(p, rel, client, "ignored", "hidden file"))
            continue
        if p.name.startswith("~$"):
            out.append(Found(p, rel, client, "ignored", "Excel lock file"))
            continue
        ext = p.suffix.lower()
        if ext not in EXCEL | {".xls"}:
            out.append(Found(p, rel, client, "ignored", f"not a workbook ({ext or 'no extension'})"))
            continue
        st = p.stat()
        if st.st_size == 0:
            out.append(Found(p, rel, client, "ignored", "zero-byte file"))
            continue
        if settle_seconds and now - st.st_mtime < settle_seconds:
            out.append(Found(p, rel, client, "deferred", f"modified {now - st.st_mtime:.0f}s ago (< {settle_seconds}s)"))
            continue
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        if ext == ".xls":
            out.append(Found(p, rel, client, "unsupported", "unsupported_format: .xls (convert to .xlsx)", sha, st.st_size))
            continue
        out.append(Found(p, rel, client, "candidate", "", sha, st.st_size))
    return out
