"""
Where the (local-only) client data lives, for the real_data tests.

- RAW_DIR (env, optional): the Raw/ folder to read (default <repo>/Raw). Lets the suite run against a copy,
  e.g. one without the F2 files, to prove the F2 tests skip cleanly.
- F2_DATA_DIR (env, optional): folder holding the four F2 (Verint Schedule by Agent ID) workbooks
  (default <RAW>/Ally Verint Files Raw). Tests that read one F2 file directly look there; tests that run the
  whole Raw/ tree only expect F2 outcomes when the F2 files are in that tree.

Nothing here reads client data; it only checks that files exist and hashes them.

Real-data tests check the APPROVED sample files only (approved_files / approved_tree): each approved layout's
`references.files[].source`, found in Raw/ by name and checked by SHA-256 against its published entry in the
real workspace manifest (Processed/manifest.jsonl). Extra files that arrive in Raw/ later are ignored.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RAW = Path(os.environ.get("RAW_DIR") or ROOT / "Raw")
REF = ROOT / "reference"
SRC = ROOT / "source"

F1_DIR = RAW / "Ally Verint Files Raw"
F3_DIR = RAW / "Centene_Schedules_Raw_20261124"
F2_FILES = ("Ally Verint Attendance 111226-112326.xlsx", "Ally Verint Attendance 111326-112426.xlsx",
            "Ally Verint Schedules 112426-113026.xlsx", "Ally Verint Schedules 112526-120126.xlsx")


def has_raw() -> bool:
    return RAW.is_dir() and any(RAW.rglob("*.xlsx"))


def has_ref() -> bool:
    return REF.is_dir() and any(REF.rglob("*.csv"))


def f2_dir() -> Path:
    return Path(os.environ.get("F2_DATA_DIR") or F1_DIR)


def f2_path(name: str) -> Path:
    return f2_dir() / name


def has_f2() -> bool:
    """All four F2 workbooks are available (in F2_DATA_DIR or Raw/)."""
    return all(f2_path(n).is_file() for n in F2_FILES)


def f2_in_raw() -> bool:
    """The F2 workbooks are part of the Raw/ tree (so whole-tree runs see them)."""
    return all((F1_DIR / n).is_file() for n in F2_FILES)


MANIFEST = Path(os.environ.get("APPROVED_MANIFEST") or ROOT / "Processed" / "manifest.jsonl")


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def approved_files() -> dict[str, Path]:
    """name -> path in RAW of every approved sample: the references of the approved layouts in config/specs, and of
    a draft layout whose previous version was approved (config/specs/history/<name>.v<N>.yaml; a new version awaits
    re-approval). The SHA-256 is checked against the manifest: a published entry, else a passing dry-run entry (a
    reset clears the published ones; the next run's dry run of the draft records the file again). A different
    SHA-256 fails the test (the approved file changed). Extra files in RAW are not listed."""
    known: dict[str, dict[str, set[str]]] = {"published": {}, "passed": {}}
    if MANIFEST.is_file():
        for line in MANIFEST.read_text(encoding="utf-8").splitlines():
            if line.strip():
                e = json.loads(line)
                kind = "published" if e.get("status") in ("published", "published_with_exceptions") else \
                    "passed" if e.get("certificate") == "PASSED" else None
                if kind:
                    known[kind].setdefault(e["source_name"], set()).add(e["sha256"])
    history = ROOT / "config" / "specs" / "history"
    out: dict[str, Path] = {}
    for sp in sorted((ROOT / "config" / "specs").glob("*.yaml")):
        doc = yaml.safe_load(sp.read_text(encoding="utf-8")) or {}
        if doc.get("status") == "blocked":
            continue
        refs = doc
        if doc.get("status") != "approved":
            olds = [yaml.safe_load(h.read_text(encoding="utf-8")) or {} for h in
                    sorted(history.glob(f"{doc.get('name')}.v*.yaml"))] if history.is_dir() else []
            olds = [o for o in olds if o.get("status") == "approved"]
            if not olds:
                continue
            refs = max(olds, key=lambda o: o.get("version") or 0)       # the approved predecessor's samples
        for ref in (refs.get("references") or {}).get("files") or []:
            name = ref["source"]
            hits = [p for p in RAW.rglob(name) if p.is_file()]
            if len(hits) != 1:
                pytest.fail(f"approved sample {name} ({doc['name']}): {len(hits)} file(s) of that name in {RAW}")
            shas = known["published"].get(name) or known["passed"].get(name)
            if shas and _sha(hits[0]) not in shas:
                pytest.fail(f"approved sample {name} ({doc['name']}): SHA-256 differs from its manifest entry; the "
                            "approved file changed")
            out[name] = hits[0]
    return out


def approved_tree(dest: Path) -> Path:
    """A copy of RAW holding only the approved samples (and the F2 files, when they are in RAW), at the same
    relative paths and with the same modification times. Returns the new root."""
    files = list(approved_files().values())
    if f2_in_raw():
        files += [F1_DIR / n for n in F2_FILES]
    for p in files:
        q = dest / p.relative_to(RAW)
        q.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, q)
    return dest


needs_raw = pytest.mark.skipif(not has_raw(), reason="client data not present (Raw/)")
needs_ref = pytest.mark.skipif(not (has_raw() and has_ref()), reason="client data not present (Raw/ + reference/)")
needs_f2 = pytest.mark.skipif(not has_f2(), reason="F2 files not present (Raw/ or F2_DATA_DIR)")
