"""
Data safety (Step 7): no client value anywhere in what could be committed.

- real_data: names, IDs and organisations read from Raw/ (calamine, independent of the converter) must not appear
  in any text file under docs/, tests/, scripts/, config/ (except the git-ignored config/edl/local/), src/ or the
  README, nor in the exported EDL workbooks. Only counts and file names are reported, never the values.
  Not checkable, so skipped: name parts that are ordinary English words (system dictionary; a surname that is also
  a word cannot be told apart from the word), numbers under 5 digits, and round numbers ending in 00 (limits and
  durations in the code, e.g. a lock age in seconds).
- always: no spreadsheet or CSV file would be committed: nothing untracked-and-not-ignored or staged outside
  tests/fixtures/ (fixtures are generated in code). Files tracked by earlier commits are reported, not failed:
  the history clean-up is handled outside the code (as `cli doctor` does).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.data import ROOT, needs_raw

SCAN_DIRS = ("docs", "tests", "scripts", "config", "src")
TEXT = {".md", ".py", ".yaml", ".yml", ".json", ".txt", ".ini", ".cfg", ".toml", ".sh", ".csv"}


def _files() -> list[Path]:
    out = [ROOT / "README.md"]
    for d in SCAN_DIRS:
        for p in (ROOT / d).rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts and "local" not in p.relative_to(ROOT).parts[:3]:
                if p.suffix in TEXT or p.suffix == ".xlsx":
                    out.append(p)
    return out


def _dictionary() -> set[str]:
    p = Path("/usr/share/dict/words")
    return {w.strip().lower() for w in p.read_text(errors="replace").splitlines()} if p.exists() else set()


def _text(p: Path) -> str:
    if p.suffix == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True)
        return "\n".join(str(v) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for v in row if v)
    return p.read_text(encoding="utf-8", errors="replace")


ALLOWLIST = Path(__file__).with_name("data_safety_allowlist.yaml")


def _allowlist() -> dict[str, set[str]]:
    """token -> the files (repo-relative) where it is allowed; see tests/data_safety_allowlist.yaml."""
    import yaml
    doc = yaml.safe_load(ALLOWLIST.read_text(encoding="utf-8")) or {}
    out: dict[str, set[str]] = {}
    for e in doc.get("entries") or []:
        assert str(e.get("token", "")).strip() and str(e.get("reason", "")).strip() and e.get("where"), \
            f"allow-list entry needs token, reason and where: {e!r}"
        files = {w["file"] for w in e["where"]}
        assert all(w.get("context") for w in e["where"]), f"allow-list entry {e['token']!r}: every place needs context"
        for f in files:
            assert re.search(rf"(?<![\w]){re.escape(str(e['token']))}(?![\w])", (ROOT / f).read_text(encoding="utf-8")), \
                f"stale allow-list entry: {e['token']!r} no longer appears in {f}; remove it"
        out[str(e["token"])] = files | {ALLOWLIST.relative_to(ROOT).as_posix()}
    return out


def test_allowlist_is_well_formed():
    """Runs without client data: every entry has a reason and context, and still appears where it says."""
    assert _allowlist()


@pytest.mark.real_data
@needs_raw
def test_no_client_names_or_ids_in_repo_files():
    from tests.test_profiler_real_data import sensitive_tokens
    words = _dictionary()
    toks = {t for t in sensitive_tokens(org_parts=False)
            if not (t.isdigit() and (len(t) < 5 or t.endswith("00"))) and t.lower() not in words}
    assert len(toks) > 1000                                  # the token list really was built
    allowed = _allowlist()                                   # reviewed technical values: allowed only where listed
    rx = [(t, re.compile(rf"(?<![\w]){re.escape(t)}(?![\w])")) for t in toks]
    hits = {}
    files = _files()
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        text = _text(p)
        n = sum(1 for t, r in rx if rel not in allowed.get(t, ()) and r.search(text))
        if n:
            hits[rel] = n
    assert len(files) > 50
    assert hits == {}, f"client tokens found (counts only): {hits}"


def test_no_spreadsheets_or_csvs_would_be_committed():
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)
    if git("rev-parse", "--is-inside-work-tree").returncode != 0:
        pytest.skip("not a git work tree")
    data = (".xlsx", ".xls", ".xlsm", ".csv")
    new = git("ls-files", "-o", "--exclude-standard").stdout.splitlines() + \
        git("diff", "--cached", "--name-only").stdout.splitlines()
    bad = [p for p in new if p.lower().endswith(data) and not p.startswith("tests/fixtures/")]
    assert bad == [], bad
    tracked = [p for p in git("ls-files").stdout.splitlines() if p.lower().endswith(data)]
    if tracked:
        print(f"\nNOTE: {len(tracked)} data file(s) tracked by earlier commits (history clean-up handled separately)")
