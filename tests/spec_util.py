"""Tests run on DRAFT copies of the real specs, whatever their status in config/specs (the person approves
the real files; tests must not depend on that)."""

import copy
import re
import shutil
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def as_draft(doc: dict) -> dict:
    d = copy.deepcopy(doc)
    if d["status"] == "approved":
        d["status"] = "draft"
        d["approval"] = {"approved_by": None, "approved_on": None}
    return d


def draft_doc(path: Path) -> dict:
    return as_draft(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def draft_text(text: str) -> str:
    """An approved spec file turned back into a draft, keeping its exact layout."""
    text = re.sub(r"(?m)^status: approved\b", "status: draft", text, count=1)
    return re.sub(r"(?m)^approval: \{.*\}$", "approval: {approved_by: null, approved_on: null}", text, count=1)


_COPIES: list[Path] = []


def draft_copies() -> Path:
    """A temp specs folder with draft copies of every real spec, and the EDL templates beside it."""
    if not _COPIES:
        base = Path(tempfile.mkdtemp(prefix="spec_drafts_"))
        shutil.copytree(ROOT / "config" / "edl", base / "edl")
        if (ROOT / "config" / "mappings").is_dir():        # mapping tables the layouts' chains use (local only)
            shutil.copytree(ROOT / "config" / "mappings", base / "mappings")
        (base / "specs").mkdir()
        for p in (ROOT / "config" / "specs").glob("*.yaml"):
            (base / "specs" / p.name).write_text(draft_text(p.read_text(encoding="utf-8")), encoding="utf-8")
        _COPIES.append(base / "specs")
    return _COPIES[0]
