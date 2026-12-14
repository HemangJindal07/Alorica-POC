"""
The spec as DATA, interpreted by the validator's own code (independent of src/converter/spec.py).

It reads the same YAML and JSON Schema, then compiles its own regexes, works out its own column
spans, and evaluates rule conditions with its own code.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from src.edl.template import EdlError, approval_state, edl_dir_for, load_edl
from src.validator.conversions import VChain, is_chain
from src.validator.normalise import Refused
from src.validator.xlsx_read import col_letter, col_number

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "config" / "spec.schema.json"
SPECS = ROOT / "config" / "specs"
_WS = re.compile(r"\s+")


@dataclass
class VRule:
    index: int
    name: str
    kind: str
    level: str | None
    when: dict
    conds: list[dict]          # flattened cell conditions with compiled "rx"
    captures: list[tuple[str, re.Pattern]]
    data_like: bool
    consumed_cols: list[str]   # columns the rule tests or captures


_OWN = {"name", "version", "status", "approval", "clients", "edl", "blocked_by", "description", "notes",
        "references", "drafted_by", "inherits"}


def _with_parent(doc: dict, path: Path) -> dict:
    """`inherits: {layout, version}`: the parent's reading rules under this layout's own identity (validator's
    own reading of the spec format; the parent must be at the pinned version)."""
    inh = (doc or {}).get("inherits")
    if not inh:
        return doc
    parent = yaml.safe_load((path.parent / f"{inh['layout']}.yaml").read_text(encoding="utf-8"))
    if parent.get("version") != inh["version"] or parent.get("inherits"):
        raise ValueError(f"spec {path.name}: inherited layout {inh['layout']} is not at v{inh['version']}")
    out = {k: v for k, v in parent.items() if k not in _OWN}
    out.update(doc)
    return out


class VSpec:
    def __init__(self, path: Path):
        self.path = path
        self.doc = _with_parent(yaml.safe_load(path.read_text(encoding="utf-8")), path)
        errs = list(Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).iter_errors(self.doc))
        if errs:
            raise ValueError(f"spec {path.name} does not match the schema: {errs[0].message}")
        d = self.doc
        self.name, self.version, self.status = d["name"], d["version"], d["status"]
        # the linked EDL template (the contract the CSV must meet); effective status as in the contract module
        self.edl, self.edl_error = None, None
        if d.get("edl"):
            try:
                self.edl = load_edl(d["edl"], edl_dir_for(path))
            except EdlError as exc:
                self.edl_error = "; ".join(exc.problems)
        self.status, self.status_note = approval_state(d, self.edl)
        self.empty_string_is_empty = d.get("parsing", {}).get("empty_string_is_empty", False)
        fp = d["fingerprint"]
        self.header_cols, self.header_labels = fp["header_cols"], fp["header_labels"]
        # spans: label occurrence -> (first col no, last col no)
        nums = [col_number(c) for c in self.header_cols]
        last = col_number(d["spans"]["last_col"])
        self.spans: dict[str, tuple[int, int]] = {}
        seen: dict[str, int] = {}
        for i, lab in enumerate(self.header_labels):
            seen[lab] = seen.get(lab, 0) + 1
            end = nums[i + 1] - 1 if i + 1 < len(nums) else last
            self.spans[f"{lab}#{seen[lab]}"] = (nums[i], end)
        self.rules: list[VRule] = []
        for i, r in enumerate(d["rows"]):
            w = r["when"]
            conds = []
            for c in (w["all"] if "all" in w else ([w] if "col" in w else [])):
                c = dict(c)
                if "regex" in c:
                    c["rx"] = re.compile(c["regex"])
                conds.append(c)
            caps = [(c["col"], re.compile(c["regex"])) for c in r.get("captures", [])]
            cols = set(self.header_cols) if "matches_header" in w else {c["col"] for c in conds if c.get("type") != "empty"}
            cols |= {c for c, _ in caps}
            self.rules.append(VRule(i, r["name"], r["kind"], r.get("level"), w, conds, caps,
                                    bool(r.get("data_like")), sorted(cols, key=lambda x: (len(x), x))))
        self.by_name = {r.name: r for r in self.rules}
        self.levels = d["context"]["levels"]
        self.level_names = [lv["name"] for lv in self.levels]
        self.output = (d.get("output") or {}).get("columns", [])
        self.record_keys = list((d.get("output") or {}).get("record_keys") or [])
        # conversion chains, resolved by the validator's own code (src/validator/conversions.py)
        self.chains: dict[str, VChain] = {}
        self.chain_errors: dict[str, str] = {}
        for col in self.output:
            if is_chain(col["convert"]):
                try:
                    vc = VChain(col["convert"], path)
                except (Refused, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
                    self.chain_errors[col["name"]] = str(exc)
                    continue
                modes = vc.number_modes()
                if modes:
                    # the rounding mode is the EDL column's; no default
                    ecol = next((c for c in (self.edl.doc["columns"] if self.edl else []) if c["name"] == col["name"]), {})
                    mode = ecol.get("rounding")
                    if mode is None or any(m not in (None, mode) for m in modes):
                        self.chain_errors[col["name"]] = ("number conversion without a rounding mode in its EDL column"
                                                          if mode is None else "chain and EDL rounding modes disagree")
                        continue
                    vc.set_rounding(mode)
                self.chains[col["name"]] = vc
        self.csv = d.get("csv")
        self.checks = d["checks"]
        self.feeds = d.get("feeds") or []
        self.dropped = d.get("dropped", [])

    # ----------------------------------------------------------------- spans
    def span_of(self, ref: str) -> tuple[int, int]:
        return self.spans[ref if "#" in ref else f"{ref}#1"]

    def span_value(self, row: dict[str, object], ref: str) -> tuple[str, object] | None:
        lo, hi = self.span_of(ref)
        for n in range(lo, hi + 1):
            c = col_letter(n)
            if c in row:
                return c, row[c]
        return None

    def col_span(self, col: str) -> str | None:
        n = col_number(col)
        for key, (lo, hi) in self.spans.items():
            if lo <= n <= hi:
                return key
        return None

    # ----------------------------------------------------------------- conditions
    def matches(self, rule: VRule, row: dict[str, object]) -> bool:
        w = rule.when
        if "blank" in w:
            return not row
        if "matches_header" in w:
            if set(row) != set(self.header_cols):
                return False
            return all(isinstance(row[c], str) and _WS.sub(" ", row[c]).strip() == lab
                       for c, lab in zip(self.header_cols, self.header_labels))
        return all(_cond(c, row.get(c["col"])) for c in rule.conds)

    def first_match(self, row: dict[str, object]) -> VRule | None:
        for r in self.rules:
            if self.matches(r, row):
                return r
        return None

    @staticmethod
    def capture(rule: VRule, row: dict[str, object]) -> dict[str, tuple[str, str]] | None:
        """field -> (value, col); None if any capture fails."""
        out = {}
        for col, rx in rule.captures:
            v = row.get(col)
            m = rx.fullmatch(v) if isinstance(v, str) else None
            if m is None:
                return None
            for g, val in m.groupdict().items():
                out[g] = (val if val is not None else "", col)
        return out


def _cond(c: dict, v: object) -> bool:
    t = c.get("type")
    if t == "empty":
        if v is not None:
            return False
    elif t is not None:
        if v is None:
            return False
        ok = {"text": isinstance(v, str),
              "number": isinstance(v, (int, float)) and not isinstance(v, bool),
              "datetime": isinstance(v, dt.datetime),
              "datetime_or_date": isinstance(v, (dt.datetime, dt.date)),
              "nonempty": True}[t]
        if not ok:
            return False
    if "equals" in c and v != c["equals"]:
        return False
    if "rx" in c and not (isinstance(v, str) and c["rx"].fullmatch(v)):
        return False
    return True


def load(name_or_path: str) -> VSpec:
    p = Path(name_or_path)
    if not p.suffix:
        p = SPECS / f"{name_or_path}.yaml"
    return VSpec(p)
