"""
EDL templates: load, validate, and link to layout specs.

An EDL template (config/edl/<name>.yaml) says what the client's data lake expects for one report:
file rules, ordered columns with type/format/pattern, row rules and business checks. A layout spec
links to one (`edl: <name>`); on load the spec must produce exactly these columns with these file rules.

Approval is tied to the EDL version: a spec's `approval.edl_version` records the EDL version it was
approved against. If the linked EDL's version differs (or the approval predates the link), the spec's
EFFECTIVE status is `draft` (it needs re-approval) whatever its file says.

This module is a contract shared by the converter side, the validator and the batch runner. It holds
no conversion and no validation logic.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EDL_SCHEMA = PROJECT_ROOT / "config" / "edl.schema.json"
EDL_DIR = PROJECT_ROOT / "config" / "edl"
_STRPTIME_OK = set("aAbBdHIjmMpSyY%")


class EdlError(Exception):
    def __init__(self, where: str, problems: list[str]):
        self.problems = problems
        super().__init__(f"{where}: {len(problems)} problem(s):\n  - " + "\n  - ".join(problems))


@dataclass
class Edl:
    path: str
    doc: dict

    @property
    def confirmed(self) -> bool:
        return self.doc["identity"]["status"] == "confirmed"

    def severity(self, rule: dict) -> str:
        """Severity of an OBSERVED rule: warn while the template is inferred, else its on_violation."""
        return (rule.get("on_violation") or "warn") if self.confirmed else "warn"

    def values_for(self, column: str) -> tuple[list[str] | None, str]:
        """(allowed values, note). The lists are client vocabulary, kept in a git-ignored local file next to the
        template; a missing file gives (None, why) so the check is skipped with a warning, never a crash."""
        c = next((x for x in self.doc["columns"] if x["name"] == column), None)
        av = (c or {}).get("observed", {}).get("allowed_values")
        if not av:
            return None, "no allowed-values rule"
        p = Path(self.path).parent / av["values_file"] if self.path not in ("", "<memory>") and not \
            self.path.startswith("<") else EDL_DIR / av["values_file"]
        if not p.exists():
            return None, f"allowed-values file {av['values_file']} not found (local, git-ignored); check skipped"
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            vals = (data.get("columns") or {}).get(column)
        except (OSError, yaml.YAMLError) as exc:
            return None, f"allowed-values file {av['values_file']} unreadable ({exc}); check skipped"
        if not isinstance(vals, list):
            return None, f"allowed-values file {av['values_file']} has no list for {column!r}; check skipped"
        return [str(v) for v in vals], ""

    @property
    def name(self) -> str:
        return self.doc["identity"]["name"]

    @property
    def version(self) -> int:
        return self.doc["identity"]["version"]

    @property
    def columns(self) -> list[dict]:
        return self.doc["columns"]

    @property
    def column_names(self) -> list[str]:
        return [c["name"] for c in self.doc["columns"]]

    @property
    def file(self) -> dict:
        return self.doc["file"]


def edl_dir_for(spec_path: str | Path | None) -> Path:
    """config/specs/x.yaml -> config/edl/ (a specs folder's sibling 'edl' folder when it exists)."""
    if spec_path and str(spec_path) != "<memory>":
        sib = Path(spec_path).resolve().parent.parent / "edl"
        if sib.is_dir():
            return sib
    return EDL_DIR


def load_edl(name_or_path: str | Path, edl_dir: Path | None = None) -> Edl:
    p = Path(name_or_path)
    if p.suffix not in (".yaml", ".yml"):
        p = (edl_dir or EDL_DIR) / f"{name_or_path}.yaml"
    if not p.exists():
        raise EdlError(str(p), [f"EDL template {p.name} not found in {p.parent}"])
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise EdlError(str(p), [f"yaml: {exc}"]) from exc
    return build_edl(doc, str(p))


def build_edl(doc: dict, path: str = "<memory>") -> Edl:
    if isinstance(doc, dict) and doc.get("open_items"):
        items = doc["open_items"]
        raise EdlError(path, [f"{len(items)} open item(s) need manual input before this EDL can be used or linked "
                              "to a layout (written by cli edl-import):"] +
                       [f"{x.get('where', '?')}: {x.get('item', '?')}" if isinstance(x, dict) else str(x)
                        for x in items])
    schema = json.loads(EDL_SCHEMA.read_text(encoding="utf-8"))
    problems = [f"schema: at /{'/'.join(map(str, e.absolute_path))}: {e.message}"
                for e in sorted(Draft202012Validator(schema).iter_errors(doc), key=lambda e: list(e.absolute_path))]
    if problems:
        raise EdlError(path, problems)
    names = [c["name"] for c in doc["columns"]]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        problems.append(f"columns: duplicate names {dup}")
    confirmed = doc["identity"]["status"] == "confirmed"
    for i, c in enumerate(doc["columns"]):
        where = f"columns/{i} ({c['name']})"
        obs = c.get("observed", {})
        pat = obs.get("pattern", {}).get("rule")
        if pat is not None:
            try:
                re.compile(pat)
            except re.error as exc:
                problems.append(f"{where}: bad observed pattern {pat!r}: {exc}")
                pat = None
        if c["type"] in ("date", "time"):
            if "format" not in c:
                problems.append(f"{where}: a {c['type']} column needs 'format' (strptime)")
            else:
                bad = [d for d in re.findall(r"%(.)", c["format"]) if d not in _STRPTIME_OK]
                if bad:
                    problems.append(f"{where}: unsupported strptime directive(s) {['%' + b for b in bad]}")
        if "number" in obs and c["type"] != "number":
            problems.append(f"{where}: an observed number rule only for number columns")
        if "allowed_values" in obs and c["type"] not in ("text", "id"):
            problems.append(f"{where}: allowed_values only for text or id columns")
        if "example" in c and pat and not re.fullmatch(pat, c["example"], re.S):
            problems.append(f"{where}: example {c['example']!r} does not match the observed pattern")
        if confirmed:
            for k, r in obs.items():
                if r.get("on_violation") not in ("warn", "fail"):
                    problems.append(f"{where}: confirmed template: observed rule {k!r} needs on_violation warn or fail "
                                    "(from the client's confirmation)")
    f = doc["file"]
    try:
        rx = re.compile(f["name_pattern"])
        if f["name_date"] and f["name_date"]["group"] not in rx.groupindex:
            problems.append(f"file: name_date group {f['name_date']['group']!r} is not a named group of name_pattern")
        if f.get("name_example") and not rx.fullmatch(f["name_example"]):
            problems.append(f"file: name_example {f['name_example']!r} does not match name_pattern")
    except re.error as exc:
        problems.append(f"file: bad name_pattern: {exc}")
    for i, x in enumerate(doc["rows"]["excluded"]):
        if x["detect"] and x["detect"]["column"] not in names:
            problems.append(f"rows/excluded/{i}: detect column {x['detect']['column']!r} is not a column")
    uk = doc["checks"]["uniqueness_key"]
    if uk:
        miss = [c for c in uk["columns"] if c not in names]
        if miss:
            problems.append(f"checks/uniqueness_key: unknown columns {miss}")
    st = doc["identity"]
    if st["status"] == "confirmed" and not (st["confirmed_by"] and st["confirmed_on"]):
        problems.append("identity: a confirmed template needs confirmed_by and confirmed_on")
    if problems:
        raise EdlError(path, problems)
    return Edl(path=path, doc=doc)


def _ok(p: str) -> bool:
    try:
        re.compile(p)
        return True
    except re.error:
        return False


# --------------------------------------------------------------------------- spec <-> EDL link

def link_problems(spec_doc: dict, edl: Edl) -> list[str]:
    """Why a spec does not produce what its EDL says (empty list: linked correctly)."""
    p: list[str] = []
    out = spec_doc.get("output") or {}
    cols = [c["name"] for c in out.get("columns", [])]
    want = edl.column_names
    if cols != want:
        missing = [c for c in want if c not in cols]
        extra = [c for c in cols if c not in want]
        for c in missing:
            p.append(f"EDL column {c!r} cannot be filled: the spec has no output column for it")
        for c in extra:
            p.append(f"spec output column {c!r} is not in EDL {edl.name} v{edl.version}")
        if not missing and not extra:
            p.append(f"spec output column order {cols} differs from the EDL order {want}")
    csvb = spec_doc.get("csv") or {}
    f = edl.file
    pairs = [("encoding", csvb.get("encoding"), f["encoding"]),
             ("bom", csvb.get("bom"), f["bom"]),
             ("line_ending", csvb.get("line_ending"), f["line_ending"]),
             ("final_newline", csvb.get("final_newline"), f["final_newline"]),
             ("quoting", csvb.get("quoting"), f["quoting"]),
             ("padding", "none" if csvb.get("pad_to_lines") is None else f"pad_to_lines {csvb.get('pad_to_lines')}",
              f["padding"])]
    for k, mine, theirs in pairs:
        if mine != theirs:
            p.append(f"csv.{k}: spec says {mine!r}, EDL {edl.name} says {theirs!r}")
    kinds = {c.get("kind") for c in spec_doc.get("checks", [])}
    for b in edl.doc["checks"]["business"]:
        if b["spec_check_kind"] not in kinds:
            p.append(f"business check {b['name']!r} needs a spec check of kind {b['spec_check_kind']!r}; the spec has none")
    return p


def approval_state(spec_doc: dict, edl: Edl | None) -> tuple[str, str]:
    """(effective status, note). An approved spec whose approval does not match the linked EDL version
    is effectively a draft: it needs re-approval."""
    status = spec_doc["status"]
    if status != "approved" or edl is None:
        return status, ""
    got = (spec_doc.get("approval") or {}).get("edl_version")
    if got is None:
        return "draft", (f"approved before it was linked to EDL {edl.name} v{edl.version}; "
                         "re-approval needed")
    if got != edl.version:
        return "draft", (f"approved for EDL {edl.name} v{got}, the EDL is now v{edl.version}; "
                         "re-approval needed")
    return "approved", ""


# --------------------------------------------------------------------------- plain words

def _n(q: str) -> str:
    lo, _, hi = q.partition(",")
    return lo if not hi or lo == hi else f"{lo} to {hi}"


def human_pattern(p: str) -> str:
    """A derived pattern in plain words (falls back to the regex)."""
    edges = {r"^\S(.*\S)?$": "no leading or trailing spaces",
             r"^ \S(.*\S)?$": "exactly one leading space, no trailing spaces",
             r"^\d+(\.\d+)?$": "plain decimal number (digits, optional decimal point; no sign, no exponent)",
             r"^-?\d+(\.\d+)?$": "plain decimal number (optional minus sign, no exponent)"}
    if p in edges:
        return edges[p]
    m = re.fullmatch(r"\^\\d\{(\d+(?:,\d+)?)\}\$", p)
    if m:
        return f"{_n(m.group(1))} digits"
    m = re.fullmatch(r"\^\[([^\]]+)\]\{(\d+(?:,\d+)?)\}\$", p)
    if m:
        kinds = [w for k, w in (("0-9", "digits"), ("A-Z", "capital letters"), ("a-z", "small letters")) if k in m.group(1)]
        return f"{_n(m.group(2))} characters: " + " and ".join(kinds)
    # digit runs and literals: 9 = digit, [9] = optional digit
    shape = re.sub(r"\\d\{(\d+),(\d+)\}", lambda x: "9" * int(x.group(1)) + "[" + "9" * (int(x.group(2)) - int(x.group(1))) + "]", p)
    shape = re.sub(r"\\d\{(\d+)\}", lambda x: "9" * int(x.group(1)), shape)
    shape = shape.replace("(AM|PM)", "AM/PM").replace("\\", "")
    if re.fullmatch(r"\^[9\[\]/:.\- A-Z/]+\$", shape):
        return "written as " + shape.strip("^$") + " (9 = digit, [9] = optional digit)"
    return f"pattern {p}"
