"""
Layout specs: load, validate, compile.

A spec is a YAML file under config/specs/. Loading it:

1. validates it against config/spec.schema.json (every error is reported with its path);
2. compiles every regular expression (conditions, captures, feed file names, validators);
3. cross-checks the references the schema cannot see:
   - rule, level, orphan, check and feed names are unique within the spec;
   - every output column points at a declared span (label + occurrence) or a captured field;
   - context levels, fill-down levels and check references exist and have the right kind;
   - the CSV header equals the output column names;
   - capture regexes define named groups;
4. exposes the status gate: only `approved` specs may publish; `draft` and `blocked` specs may
   only be used in a dry run.

This module holds no conversion logic. The engine (Step 3) uses `Spec.match_rule` to
classify rows and the compiled spans and fields.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from openpyxl.utils import column_index_from_string

from src.converter.chain import Chain, ChainError, compile_chain, is_chain, with_rounding
from src.edl.template import Edl, EdlError, approval_state, edl_dir_for, link_problems, load_edl

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = PROJECT_ROOT / "config" / "spec.schema.json"
SPECS_DIR = PROJECT_ROOT / "config" / "specs"

CAPTURING_KINDS = {"report_field", "section_start", "block_start", "block_field", "totals"}
_SPAN_REF = re.compile(r"^(?P<label>.+?)(?:#(?P<n>\d+))?$")
_SPACE = re.compile(r"\s+")
_STRPTIME_DIRECTIVES = set("aAbBdHIjmMpSyYfzZ%")
REPORT_LEVEL = "report"      # reserved level name: report-level (grand) totals rows and their block_totals checks


class SpecError(Exception):
    """The spec is invalid. `problems` lists every problem found, each with its location."""

    def __init__(self, spec_path: str, problems: list[str]):
        self.problems = problems
        super().__init__(f"{spec_path}: {len(problems)} problem(s):\n  - " + "\n  - ".join(problems))


class SpecNotRunnable(Exception):
    """The spec's status does not allow this kind of run."""


@dataclass
class Span:
    label: str
    occurrence: int
    first_col: int
    last_col: int


@dataclass
class Spec:
    path: str
    raw: dict
    name: str
    version: int
    status: str
    spans: dict[str, Span]                       # key "Label#n"
    fields: dict[str, str]                       # captured field -> rule name that captures it
    rules: list[dict]                            # rows, in order, with compiled conditions
    regexes: dict[str, re.Pattern] = field(default_factory=dict)
    edl: Edl | None = None                       # the linked EDL template
    edl_problems: list[str] = field(default_factory=list)   # spec does not produce what the EDL says
    file_status: str = ""                        # status as written in the file
    status_note: str = ""                        # why the effective status differs (stale approval)
    chains: dict[str, Chain] = field(default_factory=dict)   # output column -> compiled conversion chain
    clients: list[str] = field(default_factory=list)         # clients this layout applies to (empty: none)

    @property
    def conversion_fingerprint(self) -> str | None:
        """SHA-256 over the named chains and mapping tables this spec uses (None: no chains). A change makes
        the batch runner reprocess files of this spec, like a new spec or EDL version."""
        if not self.chains:
            return None
        parts = []
        for col, ch in sorted(self.chains.items()):
            parts.append(f"{col}|{ch.source}|{ch.library_sha256 or ''}")
            parts += [f"{t.name}|{t.version}|{t.sha256}" for t in sorted(ch.tables.values(), key=lambda t: t.name)]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    # ----------------------------------------------------------------- status gate
    def ensure_runnable(self, dry_run: bool) -> None:
        if self.status == "retired":
            r = self.raw.get("retired") or {}
            raise SpecNotRunnable(f"Spec {self.name} v{self.version} was retired by {r.get('by')} on {r.get('on')}; "
                                  "it no longer runs")
        if dry_run or self.status == "approved":
            return
        if self.edl_problems:
            raise SpecNotRunnable(f"Spec {self.name} v{self.version} does not match EDL "
                                  f"{self.edl.name if self.edl else '?'}: " + "; ".join(self.edl_problems))
        if self.status == "blocked":
            items = "; ".join(f"{b['question']}: {b['item']}" for b in self.raw.get("blocked_by", []))
            raise SpecNotRunnable(
                f"Spec {self.name} v{self.version} is BLOCKED and cannot publish. Open items: {items}. "
                "Use --dry-run to test it.")
        if self.status_note:
            raise SpecNotRunnable(f"Spec {self.name} v{self.version} needs re-approval: {self.status_note}. "
                                  "Use --dry-run to test it.")
        raise SpecNotRunnable(
            f"Spec {self.name} v{self.version} is a DRAFT and cannot publish. It needs approval "
            "(status: approved, approved_by, approved_on). Use --dry-run to test it.")

    # ----------------------------------------------------------------- row matching
    def match_rule(self, cells: dict[str, object]) -> dict | None:
        """First rule whose condition matches. `cells`: column letter -> value (non-empty)."""
        for rule in self.rules:
            if _cond_matches(rule["_when"], cells, self):
                return rule
        return None

    def capture(self, rule: dict, cells: dict[str, object]) -> dict[str, str] | None:
        """Apply a rule's captures. Returns field -> value, or None if a capture does not match."""
        out: dict[str, str] = {}
        for cap in rule.get("_captures", []):
            v = cells.get(cap["col"])
            m = cap["_re"].fullmatch(v) if isinstance(v, str) else None
            if not m:
                return None
            out.update(m.groupdict())
        return out


# --------------------------------------------------------------------------- conditions

def _is_empty(v: object, empty_string_is_empty: bool) -> bool:
    return v is None or (empty_string_is_empty and v == "")


def _cell_ok(c: dict, cells: dict[str, object]) -> bool:
    v = cells.get(c["col"])
    t = c.get("type")
    if t == "empty":
        if v is not None:
            return False
    elif t is not None:
        if v is None:
            return False
        if t == "text" and not isinstance(v, str):
            return False
        if t == "number" and (isinstance(v, bool) or not isinstance(v, (int, float))):
            return False
        if t == "datetime" and not isinstance(v, dt.datetime):
            return False
        if t == "datetime_or_date" and not isinstance(v, (dt.datetime, dt.date)):
            return False
    if "equals" in c and v != c["equals"]:
        return False
    if "_re" in c and not (isinstance(v, str) and c["_re"].fullmatch(v)):
        return False
    return True


def _cond_matches(cond: dict, cells: dict[str, object], spec: Spec) -> bool:
    if "blank" in cond:
        return not cells
    if "matches_header" in cond:
        fp = spec.raw["fingerprint"]
        if set(cells) != set(fp["header_cols"]):
            return False
        return all(isinstance(cells[c], str) and _SPACE.sub(" ", cells[c]).strip() == lab
                   for c, lab in zip(fp["header_cols"], fp["header_labels"]))
    if "all" in cond:
        return all(_cell_ok(c, cells) for c in cond["all"])
    return _cell_ok(cond, cells)


# --------------------------------------------------------------------------- loading

def _schema_problems(doc: dict) -> list[str]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    v = Draft202012Validator(schema)
    out = []
    for e in sorted(v.iter_errors(doc), key=lambda e: list(map(str, e.absolute_path))):
        where = "/".join(str(p) for p in e.absolute_path) or "(top level)"
        # Expand oneOf/anyOf failures into their most specific cause.
        detail = e.message
        if e.context:
            best = min(e.context, key=lambda c: len(list(c.absolute_schema_path)))
            detail = f"{e.message.split(' is not valid')[0]} is not valid: {best.message}"
        out.append(f"schema: at {where}: {detail}")
    return out


def _compile(pattern: str, where: str, problems: list[str]) -> re.Pattern | None:
    try:
        return re.compile(pattern)
    except re.error as exc:
        problems.append(f"regex: at {where}: cannot compile {pattern!r}: {exc}")
        return None


def _parse_span_ref(ref: str) -> tuple[str, int]:
    m = _SPAN_REF.match(ref)
    return m.group("label"), int(m.group("n") or 1)


def _build_spans(doc: dict, problems: list[str]) -> dict[str, Span]:
    fp = doc["fingerprint"]
    labels, cols = fp["header_labels"], fp["header_cols"]
    if len(labels) != len(cols):
        problems.append(f"fingerprint: {len(labels)} header_labels but {len(cols)} header_cols")
        return {}
    idx = [column_index_from_string(c) for c in cols]
    if idx != sorted(set(idx)):
        problems.append(f"fingerprint: header_cols must be strictly left to right, got {cols}")
        return {}
    last = column_index_from_string(doc["spans"]["last_col"])
    if last < idx[-1]:
        problems.append(f"spans: last_col {doc['spans']['last_col']} is left of the last header column {cols[-1]}")
    spans, seen = {}, {}
    for i, (lab, c) in enumerate(zip(labels, idx)):
        seen[lab] = seen.get(lab, 0) + 1
        end = idx[i + 1] - 1 if i + 1 < len(idx) else last
        spans[f"{lab}#{seen[lab]}"] = Span(lab, seen[lab], c, end)
    return spans


def _span_key(ref: str, spans: dict[str, Span], where: str, problems: list[str]) -> str | None:
    label, n = _parse_span_ref(ref)
    key = f"{label}#{n}"
    if key not in spans:
        have = sorted({s.label for s in spans.values()})
        problems.append(f"span: at {where}: no header span {ref!r} (labels: {have}; use 'Label#2' for a repeated label)")
        return None
    return key


def load_spec(path: str | Path, tolerate_edl_mismatch: bool = False) -> Spec:
    path = Path(path)
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SpecError(str(path), [f"yaml: {exc}"]) from exc
    return build_spec(doc, str(path), tolerate_edl_mismatch)


OWN_KEYS = ("name", "version", "status", "approval", "clients", "edl", "blocked_by", "description", "notes",
            "references", "drafted_by", "inherits", "retired")


def resolve_inherits(doc: dict, path: str) -> tuple[dict, list[str]]:
    """A layout with `inherits: {layout, version}` takes the parent's reading rules (every key except its own
    identity, approval, clients, EDL and references). The parent must be at the pinned version."""
    inh = doc.get("inherits") if isinstance(doc, dict) else None
    if not inh:
        return doc, []
    if not isinstance(inh, dict) or "layout" not in inh or "version" not in inh:
        return doc, ["inherits: needs {layout: <name>, version: <n>}"]
    if path == "<memory>":
        return doc, ["inherits: needs a spec file location"]
    pp = Path(path).parent / f"{inh['layout']}.yaml"
    try:
        parent = yaml.safe_load(pp.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return doc, [f"inherits: layout {inh['layout']!r} cannot be read ({type(exc).__name__})"]
    if not isinstance(parent, dict):
        return doc, [f"inherits: layout {inh['layout']!r} is not a layout"]
    if parent.get("inherits"):
        return doc, [f"inherits: layout {inh['layout']!r} itself inherits; one level only"]
    if parent.get("version") != inh["version"]:
        return doc, [f"inherits: layout {inh['layout']!r} is now v{parent.get('version')}, this layout pins "
                     f"v{inh['version']}: give this layout a new version (and approval) for the parent's change"]
    merged = {k: v for k, v in parent.items() if k not in OWN_KEYS}
    merged.update(doc)
    return merged, []


def build_spec(doc: dict, path: str = "<memory>", tolerate_edl_mismatch: bool = False) -> Spec:
    """Load and cross-check a spec. A spec linked to an EDL (`edl:`) must produce exactly the EDL's columns
    and file rules, else it is invalid (SpecError); with `tolerate_edl_mismatch` (batch runs) the problems
    are kept in `spec.edl_problems` instead, so the runner can fail that family's files with an explanation."""
    doc, problems = resolve_inherits(doc, path)
    if problems:
        raise SpecError(path, problems)
    problems = _schema_problems(doc)
    if problems:
        raise SpecError(path, problems)

    spans = _build_spans(doc, problems)
    regexes: dict[str, re.Pattern] = {}

    # ---- unique names (one namespace: they all appear in certificates)
    names: dict[str, str] = {}

    def claim(name: str, where: str) -> None:
        if name in names:
            problems.append(f"names: {name!r} is used twice ({names[name]} and {where}); rule names must be unique")
        else:
            names[name] = where

    for i, r in enumerate(doc["rows"]):
        claim(r["name"], f"rows/{i}")
    for i, lv in enumerate(doc["context"]["levels"]):
        claim(lv["name"], f"context/levels/{i}")
        if "orphan" in lv:
            claim(lv["orphan"]["name"], f"context/levels/{i}/orphan")
    for i, c in enumerate(doc["checks"]):
        claim(c["name"], f"checks/{i}")
    for i, f in enumerate(doc["feeds"]):
        claim(f["name"], f"feeds/{i}")

    rules_by_name = {r["name"]: r for r in doc["rows"]}
    level_names = [lv["name"] for lv in doc["context"]["levels"]]
    if REPORT_LEVEL in level_names:
        problems.append(f"level: {REPORT_LEVEL!r} is reserved for report-level totals; rename the level")

    # ---- compile conditions and captures; collect captured fields
    fields: dict[str, str] = {}
    rules = []
    for i, r in enumerate(doc["rows"]):
        rule = dict(r)
        when = r["when"]
        conds = when.get("all", [when]) if isinstance(when, dict) else []
        compiled_when = dict(when)
        if "all" in when:
            compiled_when["all"] = []
        for j, c in enumerate(conds):
            c2 = dict(c)
            if "regex" in c:
                rx = _compile(c["regex"], f"rows/{i}/when" + (f"/all/{j}" if "all" in when else ""), problems)
                if rx:
                    c2["_re"] = rx
            if "all" in when:
                compiled_when["all"].append(c2)
            else:
                compiled_when = c2
        rule["_when"] = compiled_when
        caps = []
        for j, cap in enumerate(r.get("captures", [])):
            rx = _compile(cap["regex"], f"rows/{i}/captures/{j}", problems)
            if rx is None:
                continue
            if not rx.groupindex:
                problems.append(f"capture: at rows/{i}/captures/{j}: regex has no named group (?P<name>...)")
            for g in rx.groupindex:
                if g in fields and fields[g] != r["name"]:
                    problems.append(f"field: {g!r} is captured by both {fields[g]!r} and {r['name']!r}")
                fields[g] = r["name"]
            caps.append({**cap, "_re": rx})
        rule["_captures"] = caps
        if r["kind"] in ("block_start", "block_field", "totals") and r.get("level") not in level_names \
                and not (r["kind"] == "totals" and r.get("level") == REPORT_LEVEL):
            problems.append(f"level: at rows/{i} ({r['name']}): unknown level {r.get('level')!r}; levels: {level_names}")
        if r["kind"] == "column_header" and "matches_header" not in r["when"]:
            problems.append(f"rows/{i} ({r['name']}): a column_header rule must use when: {{matches_header: true}}")
        rules.append(rule)

    if not any(r["kind"] == "data" for r in doc["rows"]):
        problems.append("rows: no rule of kind 'data'")
    if not any(r["kind"] == "column_header" for r in doc["rows"]):
        problems.append("rows: no rule of kind 'column_header'")

    # ---- context levels
    known_fields: set[str] = set()
    for i, lv in enumerate(doc["context"]["levels"]):
        sr = rules_by_name.get(lv["start_rule"])
        if sr is None or sr["kind"] != "block_start" or sr.get("level") != lv["name"]:
            problems.append(f"context/levels/{i} ({lv['name']}): start_rule {lv['start_rule']!r} must be a "
                            f"block_start rule with level {lv['name']!r}")
        level_fields = {g for name, rr in rules_by_name.items() if rr.get("level") == lv["name"]
                        for cap in rr.get("captures", []) for g in re.compile(cap["regex"]).groupindex
                        if _safe(cap["regex"])}
        known_fields |= level_fields
        if "#ordinal" in lv["key"] and lv["key"] != ["#ordinal"]:
            problems.append(f"context/levels/{i} ({lv['name']}): '#ordinal' must be the only key field")
        for k in lv["key"]:
            if k == "#ordinal":
                continue
            if k not in known_fields:
                problems.append(f"context/levels/{i} ({lv['name']}): key field {k!r} is not captured by this "
                                "level or an outer level")

    # ---- output columns
    out = doc.get("output")
    chains: dict[str, Chain] = {}
    if out:
        seen_cols = set()
        for i, col in enumerate(out["columns"]):
            where = f"output/columns/{i} ({col['name']})"
            if col["name"] in seen_cols:
                problems.append(f"output: column name {col['name']!r} appears twice")
            seen_cols.add(col["name"])
            src = col["source"]
            if "span" in src:
                ref = f"{src['span']}#{src.get('occurrence', 1)}"
                _span_key(ref, spans, where, problems)
            elif src["field"] not in fields:
                problems.append(f"field: at {where}: field {src['field']!r} is not captured by any rule; "
                                f"captured fields: {sorted(fields)}")
            if "fill_down" in col and col["fill_down"] not in level_names:
                problems.append(f"level: at {where}: fill_down level {col['fill_down']!r} unknown; levels: {level_names}")
            if is_chain(col["convert"]):
                try:
                    chains[col["name"]] = compile_chain(col["convert"], path, f"convert: at {where}")
                except ChainError as exc:
                    problems.append(str(exc))
            val = col.get("validate", {})
            if "regex" in val:
                _compile(val["regex"], f"{where}/validate/regex", problems)
            if "strptime" in val:
                # Platform strftime accepts unknown directives silently, so check them explicitly.
                bad = [d for d in re.findall(r"%(.)", val["strptime"]) if d not in _STRPTIME_DIRECTIVES]
                if bad:
                    problems.append(f"validate: at {where}: bad strptime pattern {val['strptime']!r}: "
                                    f"unsupported directive(s) {['%' + b for b in bad]}")
        for k in out.get("record_keys") or []:
            if k not in seen_cols:
                problems.append(f"output: record_keys: {k!r} is not an output column; columns: {sorted(seen_cols)}")
        if doc.get("csv") and doc["csv"]["header"] != [c["name"] for c in out["columns"]]:
            problems.append(f"csv: header {doc['csv']['header']} must equal the output column names "
                            f"{[c['name'] for c in out['columns']]} (same order)")
    elif doc["status"] != "blocked":
        problems.append("output: only a blocked spec may leave output undefined")

    # ---- feeds
    for i, f in enumerate(doc["feeds"]):
        _compile(f["filename_regex"], f"feeds/{i}/filename_regex", problems)
        of = f.get("output_filename")
        if of:
            vars_ = of.get("vars", {})
            for ph in re.findall(r"{(\w+)}", of["template"]):
                if ph != "stem" and ph not in vars_:
                    problems.append(f"feeds/{i}: template placeholder {{{ph}}} is neither 'stem' nor a declared var")
            for vn, v in vars_.items():
                if v["field"] not in fields:
                    problems.append(f"feeds/{i}/vars/{vn}: field {v['field']!r} is not captured by any rule")

    # ---- references
    for i, rf in enumerate(doc["references"]["files"]):
        if rf["role"] == "golden" and rf["expect"] == "diagnostic":
            problems.append(f"references/files/{i}: a golden reference must expect identity, not 'diagnostic'")
        if rf["expect"] == "identical_after_trailing_empty_rows" and "trailing_empty_rows" not in rf:
            problems.append(f"references/files/{i}: state trailing_empty_rows for expect "
                            "'identical_after_trailing_empty_rows'")
    out_cols = {c["name"]: c for c in (out or {}).get("columns", [])}
    seen_dc: set[str] = set()
    for i, dc in enumerate(doc["references"].get("declared_changes", [])):
        col = out_cols.get(dc["column"])
        if col is None:
            problems.append(f"references/declared_changes/{i}: {dc['column']!r} is not an output column")
        elif not is_chain(col.get("convert")):
            problems.append(f"references/declared_changes/{i}: column {dc['column']!r} has no conversion chain; a "
                            "declared change must be the column's own declared conversion")
        if dc["column"] in seen_dc:
            problems.append(f"references/declared_changes/{i}: column {dc['column']!r} is listed twice")
        seen_dc.add(dc["column"])

    # ---- dropped by design (explicit; the validator classifies leftovers against these)
    orphan_names = {lv["orphan"]["name"] for lv in doc["context"]["levels"] if "orphan" in lv}
    out_spans = {f"{c['source']['span']}#{c['source'].get('occurrence', 1)}"
                 for c in (out or {}).get("columns", []) if "span" in c["source"]}
    out_fields = {c["source"]["field"] for c in (out or {}).get("columns", []) if "field" in c["source"]}
    for i, dr in enumerate(doc["dropped"]):
        claim(dr["name"], f"dropped/{i}")
        cov, where = dr["covers"], f"dropped/{i} ({dr['name']})"
        for ref in cov.get("spans", []):
            key = _span_key(ref, spans, where, problems)
            if key in out_spans:
                problems.append(f"dropped: at {where}: span {key} is an output column; it cannot be dropped")
        for rn in cov.get("on_rules", []):
            if rn not in rules_by_name or rules_by_name[rn]["kind"] not in ("data", "exclude"):
                problems.append(f"dropped: at {where}: on_rules {rn!r} must be a data or exclude rule")
        for f in cov.get("fields", []):
            if f not in fields:
                problems.append(f"dropped: at {where}: field {f!r} is not captured by any rule")
            if f in out_fields:
                problems.append(f"dropped: at {where}: field {f!r} is an output column; it cannot be dropped")
        for rn in cov.get("rows", []):
            if not ((rn in rules_by_name and rules_by_name[rn]["kind"] == "exclude") or rn in orphan_names):
                problems.append(f"dropped: at {where}: rows {rn!r} must be an exclude rule or an orphan rule")

    # ---- checks
    excl = {r["name"] for r in doc["rows"] if r["kind"] == "exclude"}
    for i, c in enumerate(doc["checks"]):
        where = f"checks/{i} ({c['name']})"
        if "totals_rule" in c:
            tr = rules_by_name.get(c["totals_rule"])
            if tr is None or tr["kind"] != "totals":
                problems.append(f"check: at {where}: totals_rule {c['totals_rule']!r} must name a 'totals' row rule")
        if "level" in c and c["level"] not in level_names \
                and not (c["kind"] == "block_totals" and c["level"] == REPORT_LEVEL):
            problems.append(f"level: at {where}: unknown level {c['level']!r}; levels: {level_names}")
        for e in c.get("include_excluded", []):
            if e not in excl:
                problems.append(f"check: at {where}: include_excluded {e!r} is not an 'exclude' row rule")
            elif not rules_by_name[e].get("data_like"):
                problems.append(f"check: at {where}: {e!r} must be data_like to be summed")
        for key in ("sum", "terms"):
            for ref in c.get(key, []):
                _span_key(ref, spans, where, problems)
        for key in ("total", "start", "end"):
            if key in c:
                _span_key(c[key], spans, where, problems)
        for it in c.get("items", []):
            if it["field"] not in fields:
                problems.append(f"field: at {where}: field {it['field']!r} is not captured by any rule")
            if isinstance(it["where"], dict):
                _span_key(it["where"]["span"], spans, where, problems)
        if "count" in c:
            _span_key(c["count"]["span"], spans, where, problems)
            try:
                if re.compile(c["count"]["regex"]).groups < 1:
                    problems.append(f"check: at {where}: count regex needs a group with the number")
            except re.error as exc:
                problems.append(f"check: at {where}: count regex: {exc}")
        if c["kind"] == "report_date_consistency":
            outcols = {col["name"] for col in (out or {}).get("columns", [])}
            for key in [k for k in ("range_from", "range_to", "report_date") if k in c]:
                if c[key] not in fields:
                    problems.append(f"field: at {where}: {key} {c[key]!r} is not captured by any rule")
                elif rules_by_name.get(fields[c[key]], {}).get("kind") != "report_field":
                    problems.append(f"check: at {where}: {key} {c[key]!r} must be captured by a report_field rule")
            if c["data_date"] not in outcols:
                problems.append(f"check: at {where}: data_date {c['data_date']!r} is not an output column")
            for key in ("range_format", "report_date_format", "data_date_format", "filename_date_format"):
                v = c.get(key, "")
                bad = [d for f in ([v] if isinstance(v, str) else v) for d in re.findall(r"%(.)", f)
                       if d not in _STRPTIME_DIRECTIVES]
                if bad:
                    problems.append(f"check: at {where}: {key} has unsupported directive(s) {['%' + b for b in bad]}")
            g = c.get("filename_date_group")
            if g and not any(f"(?P<{g}>" in f["filename_regex"] for f in doc["feeds"]):
                problems.append(f"check: at {where}: filename_date_group {g!r} is not a group of any feed's "
                                "filename_regex")
        for fname in c.get("fields", []):
            outcols = {col["name"] for col in (out or {}).get("columns", [])}
            if fname not in fields and fname not in outcols:
                problems.append(f"check: at {where}: {fname!r} is neither a captured field nor an output column")

    edl, edl_problems = None, []
    if doc.get("edl"):
        try:
            edl = load_edl(doc["edl"], edl_dir_for(path))
            edl_problems = link_problems(doc, edl)
        except EdlError as exc:
            edl_problems = [f"EDL {doc['edl']}: {p}" for p in exc.problems]
    if edl and chains:
        edl_problems += _chain_edl_problems(chains, edl)
    if edl:
        allowed = edl.doc["identity"].get("clients") or [edl.doc["identity"]["client"]]
        other = [c for c in doc.get("clients", []) if c not in allowed]
        if other:
            problems.append(f"clients: {other} are not clients of EDL {edl.name} ({allowed}); a layout may only "
                            "write a client's own EDL")
    if chains:
        problems += _apply_rounding(chains, edl)
    if edl_problems and not tolerate_edl_mismatch:
        problems += [f"edl: {p}" for p in edl_problems]
    if problems:
        raise SpecError(path, problems)
    status, note = approval_state(doc, edl)
    return Spec(path=path, raw=doc, name=doc["name"], version=doc["version"], status=status,
                spans=spans, fields=fields, rules=rules, regexes=regexes, edl=edl, edl_problems=edl_problems,
                file_status=doc["status"], status_note=note, chains=chains, clients=list(doc.get("clients", [])))


def _apply_rounding(chains: dict[str, Chain], edl: Edl | None) -> list[str]:
    """Every number step rounds with the mode declared in its EDL column (half_up | half_even | half_ceiling).
    There is no default: a number step without a declared mode makes the layout invalid. A mode written in the
    chain itself must agree with the EDL. Replaces each such chain with a copy that uses the EDL's mode."""
    p = []
    cols = {c["name"]: c for c in edl.doc["columns"]} if edl else {}
    for name, ch in list(chains.items()):
        nums = [s["number"] for s in ch.steps if isinstance(s, dict) and "number" in s]
        if not nums:
            continue
        mode = cols.get(name, {}).get("rounding")
        if mode is None:
            p.append(f"rounding: column {name!r} has a number conversion but no rounding mode is declared in its EDL "
                     "column (rounding: half_up | half_even | half_ceiling); there is no default")
            continue
        declared = {n["rounding"] for n in nums if "rounding" in n}
        if declared - {mode}:
            p.append(f"rounding: column {name!r}: the chain says {sorted(declared)}, the EDL column says {mode!r}")
            continue
        chains[name] = with_rounding(ch, mode)
    return p


def _chain_edl_problems(chains: dict[str, Chain], edl: Edl) -> list[str]:
    """A chain's output must be what the EDL column says: the last date step writes the EDL date format,
    the last number step writes the EDL's number of decimals, the last case step matches the EDL case."""
    p = []
    cols = {c["name"]: c for c in edl.doc["columns"]}
    for name, ch in chains.items():
        c = cols.get(name)
        if c is None:
            continue
        dates = [s["date"] for s in ch.steps if isinstance(s, dict) and "date" in s]
        nums = [s["number"] for s in ch.steps if isinstance(s, dict) and "number" in s]
        cases = [s for s in ch.steps if s in ("upper", "lower")]
        if dates and c["type"] in ("date", "time") and dates[-1]["output"] != c.get("format"):
            p.append(f"column {name!r}: the chain writes dates as {dates[-1]['output']!r}, the EDL wants {c.get('format')!r}")
        if nums and c.get("decimals") is not None and nums[-1]["decimals"] != c["decimals"]:
            p.append(f"column {name!r}: the chain writes {nums[-1]['decimals']} decimal(s), the EDL wants {c['decimals']}")
        if c.get("case") and cases and cases[-1] != c["case"]:
            p.append(f"column {name!r}: the chain writes {cases[-1]} case, the EDL wants {c['case']}")
    return p


def _safe(pattern: str) -> bool:
    try:
        re.compile(pattern)
        return True
    except re.error:
        return False


def load_all(specs_dir: Path = SPECS_DIR, tolerate_edl_mismatch: bool = False) -> list[Spec]:
    return [load_spec(p, tolerate_edl_mismatch) for p in sorted(specs_dir.glob("*.yaml"))]


class SpecIndex(dict):
    """Layouts by name. A layout may have several versions side by side (a layout change: <name>.yaml and
    <name>.v<N>.yaml), each matched by its own fingerprint until a person retires the old one. index[name] is the
    newest version that is not retired (else the newest); of(name, version) is that exact version when it exists;
    all lists every version."""

    def __init__(self, specs: list[Spec]):
        super().__init__()
        self.all = list(specs)
        for s in sorted(specs, key=lambda x: (x.status != "retired", x.version)):
            self[s.name] = s

    def of(self, name: str | None, version: int | None = None) -> Spec | None:
        if name is None:
            return None
        if version is not None:
            hit = next((s for s in self.all if s.name == name and s.version == version), None)
            if hit is not None:
                return hit
        return self.get(name)


def index_all(specs_dir: Path = SPECS_DIR, tolerate_edl_mismatch: bool = False) -> SpecIndex:
    return SpecIndex(load_all(specs_dir, tolerate_edl_mismatch))
