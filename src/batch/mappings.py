"""
Add rows to a mapping table: the analyst's fix for "no mapping for <value>" failures.

A mapping table is <specs>/../mappings/<table>.csv (header source,target), referenced by `map:` steps in the
conversion chains (<specs>/../conversions/*.yaml) or inline in a layout, each with `version: N`.

add_rows() never edits a table in place:
- the current file is kept as mappings/history/<table>.v<N>.csv (never overwritten);
- the new table (old rows + the new ones) is written as <table>.csv;
- every `map:` step using the table gets `version: N+1` (only that number changes in those files);
- mappings/history/<table>.log.jsonl records who, when, which keys, and the versions.
The conversion fingerprint changes with the table, so files of the layouts that use it are ready again.

Validation (refused, nothing written): empty key or value, a key repeated in the request, a key that is
already in the table after the table's key normalisation (the `key:` steps of its map steps), references to the
table that disagree on version or key normalisation, or no reference at all.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
import shutil
from pathlib import Path

import yaml

from src.converter.chain import text_op


class MappingRefused(Exception):
    pass


def _map_steps(doc) -> list[dict]:
    """Every map step in a chain file or layout (any depth)."""
    out = []
    if isinstance(doc, dict):
        if isinstance(doc.get("map"), dict) and "table" in doc["map"]:
            out.append(doc["map"])
        for v in doc.values():
            out += _map_steps(v)
    elif isinstance(doc, list):
        for v in doc:
            out += _map_steps(v)
    return out


def references(base: Path, table: str) -> list[tuple[Path, dict]]:
    """(file, map step) for every use of the table in conversions/*.yaml and specs/*.yaml."""
    out = []
    for folder in ("conversions", "specs"):
        for p in sorted((base / folder).glob("*.yaml")):
            try:
                doc = yaml.safe_load(p.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            out += [(p, m) for m in _map_steps(doc) if m.get("table") == table]
    return out


def _norm(key: str, steps: list[str]) -> str:
    for st in steps:
        key = text_op(st, key)
    return key


def read_table(path: Path) -> list[tuple[str, str]]:
    rows = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"), newline="")))
    if not rows or rows[0] != ["source", "target"]:
        raise MappingRefused(f"{path.name}: header must be 'source,target'")
    return [(r[0], r[1]) for r in rows[1:] if r]


def _bump(text: str, table: str, old: int, new: int) -> tuple[str, int]:
    """Change `version: old` to `version: new` in map steps of this table (block or flow style)."""
    pat = re.compile(r"(table:\s*['\"]?" + re.escape(table) + r"['\"]?(?:\s*,\s*|\s*\n\s*)version:\s*)" + str(old)
                     + r"\b")
    return pat.subn(lambda m: m.group(1) + str(new), text)


def add_rows(specs_dir: Path, table: str, rows: list[tuple[str, str]], by: str,
             now: str | None = None) -> dict:
    base = Path(specs_dir).parent
    path = base / "mappings" / f"{table}.csv"
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", table):
        raise MappingRefused(f"table name {table!r} is not valid")
    if not path.is_file():
        raise MappingRefused(f"mapping table {table!r} not found at {path}")
    if not by.strip():
        raise MappingRefused("--by must name who adds the rows")
    refs = references(base, table)
    if not refs:
        raise MappingRefused(f"no conversion chain or layout uses table {table!r}")
    versions = {m.get("version") for _, m in refs}
    keys = {tuple(m.get("key") or []) for _, m in refs}
    if len(versions) != 1 or len(keys) != 1:
        raise MappingRefused(f"the uses of {table!r} disagree on version {sorted(map(str, versions))} or key "
                             "normalisation; fix them first")
    version, steps = versions.pop(), list(keys.pop())
    if not isinstance(version, int):
        raise MappingRefused(f"table {table!r} has no integer version in its map steps")
    if not rows:
        raise MappingRefused("no rows to add")
    existing = read_table(path)
    have = {_norm(k, steps): k for k, _ in existing}
    problems, seen = [], set()
    for i, (k, v) in enumerate(rows, start=1):
        if not str(k).strip():
            problems.append(f"row {i}: the source value is empty")
            continue
        if not str(v).strip():
            problems.append(f"row {i}: the mapped value is empty")
        nk = _norm(str(k), steps)
        if nk in seen:
            problems.append(f"row {i}: key repeats another row of this request after key normalisation {steps}")
        elif nk in have:
            problems.append(f"row {i}: key is already in the table (after key normalisation {steps})")
        seen.add(nk)
        if any(c in str(k) + str(v) for c in "\r\n"):
            problems.append(f"row {i}: values must be on one line")
    if problems:
        raise MappingRefused("; ".join(problems))

    hist = base / "mappings" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    kept = hist / f"{table}.v{version}.csv"
    if kept.exists() and kept.read_bytes() != path.read_bytes():
        raise MappingRefused(f"{kept} already exists with other content; history is never overwritten")
    # every edit is prepared before anything is written
    edits = {}
    for p in sorted({p for p, _ in refs}):
        text = p.read_text(encoding="utf-8")
        new_text, n = _bump(text, table, version, version + 1)
        if n == 0:
            raise MappingRefused(f"{p.name}: could not find 'table: {table}' followed by 'version: {version}'")
        edits[p] = new_text
    old_bytes = path.read_bytes()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["source", "target"])
    w.writerows(existing + [(str(k), str(v)) for k, v in rows])
    new_bytes = buf.getvalue().encode("utf-8")

    if not kept.exists():
        shutil.copy2(path, kept)
    tmp = path.with_suffix(".csv.tmp")
    tmp.write_bytes(new_bytes)
    tmp.replace(path)
    for p, t in edits.items():
        p.write_text(t, encoding="utf-8")
    left = {m.get("version") for _, m in references(base, table)}
    if left != {version + 1}:
        raise MappingRefused(f"version bump incomplete: uses now say {sorted(map(str, left))}")
    info = {"table": table, "from_version": version, "to_version": version + 1, "added": len(rows),
            "keys": [str(k) for k, _ in rows], "by": by, "at": now or dt.datetime.now().isoformat(timespec="seconds"),
            "previous_file": kept.relative_to(base).as_posix(), "file": path.relative_to(base).as_posix(),
            "previous_sha256": hashlib.sha256(old_bytes).hexdigest(),
            "sha256": hashlib.sha256(new_bytes).hexdigest(), "rows": len(existing) + len(rows),
            "updated": [p.relative_to(base).as_posix() for p in edits]}
    with open(hist / f"{table}.log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(info) + "\n")
    return info
