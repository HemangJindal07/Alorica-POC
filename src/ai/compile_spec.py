"""
Deterministic compiler: draft form v2 (filled by the model) -> full layout spec (YAML).

The model never writes a regex and never invents a name. It refers to things as they appear in the sheet
("ITEMS"):
  - a header column:       'Start', 'Start#2' (second column with the same label)
  - a line field:          'Agent:#1' (first field after the label 'Agent:'), 'Agent:#2'
  - a whole line:          'Supervisor:' (all fields of that line; for dropped items)
  - '@E' may be added when the same label appears in two columns: 'From:@E#1'
The compiler generates every rule, level and field name from labels and positions, and resolves each item.
Every compile problem states what is wrong AND the expected fix.

Field types: id_token (one word), rest_of_text (rest of the cell; trim strips spaces, otherwise exact),
date, time, number, text_until_label (text up to the next field's label_before).
"""

from __future__ import annotations

import collections
import csv
import datetime as dt
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.converter.fingerprint import detect
from src.converter.reader import iter_rows

TYPE_RX = {
    "id_token": r"\S+",
    "date": r"\d{1,2}/\d{1,2}/\d{2,4}",
    "time": r"\d{1,2}:\d{2}(?::\d{2})?\s?[AaPp][Mm]",
    "number": r"-?\d+(?:\.\d+)?",
}
SUFFIX = {"id_token": "id", "rest_of_text": "text", "date": "date", "time": "time", "number": "number",
          "text_until_label": "text"}
COND_RX = {
    "date_text": r"^\d{1,2}/\d{1,2}/\d{2,4}$",
    "time_text": r"^\d{1,2}:\d{2}(?::\d{2})?\s?[AaPp][Mm]$",
    "yes_no": r"^(Yes|No)$",
}
DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
REPORT_FORM_LEVEL = "(report)"            # draft form: a report-level (grand) totals line
REPORT_LEVEL = "report"                   # its spec level (reserved)
COUNT_RX = r"^\s*(\d+)\b"               # the number at the start of a row-count text ('3 orders')
DEFAULT_TOLERANCE = 1e-9     # proposal mode only; flagged as a business decision
# Generated names live in their own namespaces, so they can never collide with a name a person or the client chose
# (feed, client, EDL column or check names): rules r_*, levels lvl_*, captured fields fld_*, dropped items drop_*,
# checks chk_*. Labels written in the sheet (conditions, regexes) are unchanged.
RULE, LEVEL, FIELD, DROP, CHECK = "r_", "lvl_", "fld_", "drop_", "chk_"


class CompileError(Exception):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_")
    return s if s and s[0].isalpha() else (f"x_{s}" if s else "")


def norm_label(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).rstrip(":").strip().lower()


# --------------------------------------------------------------------------- registry of names

@dataclass
class CellInfo:
    col: str
    label: str
    fields: list[dict]
    names: list[str]
    line_kind: str
    scope: str


@dataclass
class Registry:
    header_labels: list[str]
    header_cols: list[str]
    cells: list[CellInfo] = field(default_factory=list)
    used: set = field(default_factory=set)
    levels: dict[str, str] = field(default_factory=dict)       # normalized start label -> level name
    level_names: list[str] = field(default_factory=list)
    item_of: dict[str, str] = field(default_factory=dict)      # field name -> canonical item

    def unique(self, base: str) -> str:
        base = FIELD + (base or "field")
        name, i = base, 2
        while name in self.used:
            name, i = f"{base}_{i}", i + 1
        self.used.add(name)
        return name

    def add_cell(self, cell: dict, line_kind: str, scope: str) -> CellInfo:
        base = slug(cell.get("label", "")) or cell["col"].lower()
        names = []
        n = len(cell.get("fields", []))
        for f in cell.get("fields", []):
            lb = slug(f.get("label_before", ""))
            nm = lb if lb else (base if n == 1 else f"{base}_{SUFFIX[f['type']]}")
            names.append(self.unique(nm))
        info = CellInfo(cell["col"], cell.get("label", ""), cell.get("fields", []), names, line_kind, scope)
        self.cells.append(info)
        return info

    def finish(self) -> None:
        counts = collections.Counter(norm_label(c.label) for c in self.cells if c.fields)
        for c in self.cells:
            at = f"@{c.col}" if counts[norm_label(c.label)] > 1 else ""
            for i, nm in enumerate(c.names, 1):
                self.item_of[nm] = f"{c.label or c.col}{at}#{i}"

    # ----------------------------------------------------------------- items
    def parse(self, item: str) -> tuple[str, str | None, int | None]:
        s = (item or "").strip()
        col = None
        m = re.search(r"@([A-Z]{1,3})(?=#|$)", s)
        if m:
            col = m.group(1)
            s = s[: m.start()] + s[m.end():]
        n = None
        m = re.search(r"#(\d+)$", s)
        if m:
            n = int(m.group(1))
            s = s[: m.start()]
        return s.strip(), col, n

    def resolve(self, item: str, want: str = "any") -> tuple[str, object]:
        """('span', 'Label#n') | ('field', name) | ('fields', [names]) | ('error', message)."""
        base, col, n = self.parse(item)
        if base in self.header_labels and col is None:
            occ = n or 1
            if occ > self.header_labels.count(base):
                return "error", (f"{item!r}: there is no column {base!r} number {occ}; the header has "
                                 f"{self.header_labels.count(base)}. Use {base!r} or '{base}#2'.")
            if want == "field":
                return "error", f"{item!r} is a header column, but a line field is needed here (e.g. 'Agent:#1')."
            return "span", f"{base}#{occ}"
        cands = [c for c in self.cells if c.fields and base and norm_label(c.label) == norm_label(base)
                 and (col is None or c.col == col)]
        if not cands:
            heads = sorted(set(self.header_labels))
            lines = sorted({c.label for c in self.cells if c.fields and c.label})
            return "error", (f"{item!r} is neither a header column {heads} nor a line label with fields {lines}. "
                             "Write a header column such as 'Start' / 'Start#2', or a line field such as 'Agent:#1'.")
        if len(cands) > 1:
            return "error", (f"{item!r}: the label {base!r} appears on {len(cands)} lines (columns "
                             f"{[c.col for c in cands]}). Add the column, e.g. '{base}@{cands[0].col}#1'.")
        c = cands[0]
        if want == "span":
            return "error", (f"{item!r} is a line, but a header column is needed here; header columns are "
                             f"{sorted(set(self.header_labels))}.")
        if n is None:
            if len(c.names) == 1:
                return "field", c.names[0]
            if want == "field":
                kinds = ", ".join(f"#{i} {f['type']}" for i, f in enumerate(c.fields, 1))
                return "error", (f"{item!r} has {len(c.names)} fields ({kinds}); write '{base}#1' or '{base}#2' "
                                 "to pick one.")
            return "fields", list(c.names)
        if not 1 <= n <= len(c.names):
            return "error", f"{item!r}: the line {base!r} has {len(c.names)} field(s); use #1..#{len(c.names)}."
        return "field", c.names[n - 1]

    def level(self, label: str) -> str | None:
        if not label:
            return None
        if label in self.level_names:
            return label
        return self.levels.get(norm_label(label))


# --------------------------------------------------------------------------- patterns

def field_rx(f: dict, name: str) -> str:
    typ = f["type"]
    pre = r"\s*" + re.escape(f["label_before"]) if f.get("label_before") else ""
    if typ == "rest_of_text":
        if f.get("in_parentheses"):
            body = rf"\((?P<{name}>.*?)\)" if not f.get("trim") else rf"\(\s*(?P<{name}>.*?)\s*\)"
            return pre + r"\s*" + body
        if f.get("trim"):
            return pre + rf"\s*(?P<{name}>.*?)"
        return pre + rf"(?P<{name}>.*)"            # verbatim (leading spaces kept)
    if typ == "text_until_label":
        return pre + rf"\s*(?P<{name}>.+?)"
    rx = TYPE_RX[typ]
    if f.get("in_parentheses"):
        return pre + rf"\s*\((?P<{name}>{rx})\)"
    return pre + rf"\s*(?P<{name}>{rx})"


def cell_capture_rx(cell: dict, names: list[str]) -> str:
    parts = ["^", re.escape(cell["label"])] if cell.get("label") else ["^"]
    for i, (f, nm) in enumerate(zip(cell.get("fields", []), names)):
        if i == 0 and cell.get("label") and f["type"] == "rest_of_text" and not f.get("trim") \
                and not f.get("in_parentheses") and not f.get("label_before"):
            parts.append(r" ?")
        parts.append(field_rx(f, nm))
    parts.append(r"\s*$")
    return "".join(parts)


def cell_condition(cell: dict) -> dict:
    if cell.get("label"):
        return {"col": cell["col"], "regex": "^" + re.escape(cell["label"]) + ".*$"}
    return {"col": cell["col"], "type": "nonempty"}


def condition(c: dict) -> dict:
    k = c["kind"]
    if k == "equals":
        return {"col": c["col"], "equals": c.get("value", "")}
    if k in COND_RX:
        return {"col": c["col"], "regex": COND_RX[k]}
    return {"col": c["col"], "type": {"text": "text", "number": "number", "datetime": "datetime_or_date",
                                      "empty": "empty"}[k]}


def line_rule(reg: Registry, name: str, kind: str, line: dict, scope: str, level: str | None = None) -> dict:
    cells = line["cells"]
    infos = [reg.add_cell(c, kind, scope) for c in cells]
    conds = [cell_condition(c) for c in cells] or [{"blank": True}]
    rule = {"name": name, "kind": kind, "when": {"all": conds} if len(conds) > 1 else conds[0]}
    caps = [{"col": c["col"], "regex": cell_capture_rx(c, info.names)} for c, info in zip(cells, infos) if c.get("fields")]
    if caps:
        rule["captures"] = caps
    if level:
        rule["level"] = level
    return rule


# --------------------------------------------------------------------------- files

def csv_profile(reference: Path) -> dict:
    b = reference.read_bytes()
    bom = b.startswith(b"\xef\xbb\xbf")
    text = b.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    trailing = 0
    while len(rows) > 1 and all(f == "" for f in rows[-1]):
        rows.pop()
        trailing += 1
    header, data = rows[0], rows[1:]
    blanks = {h: any(j >= len(r) or r[j] == "" for r in data) for j, h in enumerate(header)}
    first_line = b.split(b"\n", 1)[0]               # the header line's own ending (fields may hold newlines)
    return {"bom": bom, "line_ending": "crlf" if first_line.endswith(b"\r") else "lf",
            "final_newline": b.endswith(b"\n"), "header": header, "trailing_empty_rows": trailing,
            "has_blanks": blanks, "sample_rows": data[:5]}


def filename_regex(name: str) -> str:
    out, i = "", 0
    for m in re.finditer(r"\d+", name):
        out += re.escape(name[i:m.start()]) + rf"\d{{{len(m.group())}}}"
        i = m.end()
    return "^" + out + re.escape(name[i:]) + "$"


def title_cell(sample: Path) -> str | None:
    first = []
    for item in iter_rows(sample, 0, data_only=True):
        first.append(item)
        if len(first) >= 60:
            break
    return detect(first).title_cell


# --------------------------------------------------------------------------- compile

def compile_form_with_registry(form: dict, *, sample: Path, mode: str, reference: Path | None = None,
                               drafted_by: dict | None = None, project_root: Path | None = None):
    P: list[str] = []
    title = form["title"]
    hdr = form["header"]
    if len(hdr["labels"]) != len(hdr["cols"]):
        P.append(f"header: {len(hdr['labels'])} labels but {len(hdr['cols'])} cols; give one column letter per label.")
    reg = Registry(hdr["labels"], hdr["cols"])
    rules: list[dict] = [{"name": f"{RULE}blank", "kind": "noise", "when": {"blank": True}}]
    reg.used.update({f"{FIELD}section_title"})
    levels: list[dict] = []
    tcell = title_cell(sample)
    tcol = re.match(r"[A-Z]+", tcell).group() if tcell else "B"
    if form["title_repeats_per_section"]:
        rules.append({"name": f"{RULE}section_title", "kind": "block_start", "level": f"{LEVEL}section",
                      "when": {"col": tcol, "equals": title},
                      "captures": [{"col": tcol, "regex": f"^(?P<{FIELD}section_title>{re.escape(title)})$"}]})
        levels.append({"name": f"{LEVEL}section", "key": ["#ordinal"], "start_rule": f"{RULE}section_title",
                       "continuation": "none"})
        reg.level_names.append(f"{LEVEL}section")
    else:
        rules.append({"name": f"{RULE}report_title", "kind": "report_title", "when": {"col": tcol, "equals": title}})
    rule_names = {f"{RULE}blank", f"{RULE}section_title", f"{RULE}report_title", f"{RULE}data_row"}

    def rname(base: str) -> str:
        base = RULE + base
        nm, i = base, 2
        while nm in rule_names:
            nm, i = f"{base}_{i}", i + 1
        rule_names.add(nm)
        return nm

    for ln in form["report_lines"]:
        lab = ln["cells"][0].get("label", "") if ln["cells"] else ""
        rules.append(line_rule(reg, rname(f"report_{slug(lab) or 'line'}"), "report_field", ln, "report"))
    by_col: dict[str, list[str]] = {}
    for n in form["noise_lines"]:
        by_col.setdefault(n["col"], []).append(n["prefix"])
    for col, prefixes in sorted(by_col.items()):
        rules.append({"name": rname(f"noise_{col.lower()}"), "kind": "noise",
                      "when": {"col": col, "regex": "^(?:" + "|".join(re.escape(p) for p in prefixes) + ").*$"}})
    rules.append({"name": rname("column_header"), "kind": "column_header", "repeats": bool(hdr["repeats"]),
                  "when": {"matches_header": True}})
    level_cfg = []
    for lv in form["levels"]:
        first = lv["start"]["cells"][0] if lv["start"]["cells"] else {"label": "", "col": "B"}
        base = LEVEL + (slug(first.get("label", "")) or "block")
        name, k = base, 2
        while name in reg.level_names:
            name, k = f"{base}_{k}", k + 1
        reg.level_names.append(name)
        reg.levels[norm_label(first.get("label", ""))] = name
        start_rule = rname(f"{name}_header")
        rules.append(line_rule(reg, start_rule, "block_start", lv["start"], name, level=name))
        for ctx in lv["context_lines"]:
            lab = ctx["cells"][0].get("label", "") if ctx["cells"] else ""
            rules.append(line_rule(reg, rname(f"{name}_{slug(lab) or 'line'}_line"), "block_field", ctx, name, level=name))
        level_cfg.append((lv, name, start_rule, rname(f"orphan_{name}_header") if lv["has_orphan_headers"] else None))
    totals_rule_of_level: dict[str, str] = {}
    count_of_level: dict[str, dict] = {}
    for i, t in enumerate(form["totals"], 1):
        lvl = REPORT_LEVEL if t["level"] == REPORT_FORM_LEVEL else reg.level(t["level"])
        if lvl is None:
            P.append(f"totals #{i}: level {t['level']!r} is not the start label of a level; use one of "
                     f"{sorted(reg.levels)} written as in the sheet (e.g. 'Employee:').")
            continue
        r = line_rule(reg, rname(f"totals_{i}"), "totals", t["line"], lvl, level=lvl)
        conds = r["when"]["all"] if "all" in r["when"] else [r["when"]]
        for item in t["numeric_columns"]:
            kind, val = reg.resolve(item, want="span")
            if kind == "span":
                lab, occ = val.split("#")
                idx = [k for k, x in enumerate(hdr["labels"]) if x == lab][int(occ) - 1]
                conds.append({"col": hdr["cols"][idx], "type": "number"})
            else:
                P.append(f"totals #{i} numeric_columns: {val}")
        r["when"] = {"all": conds} if len(conds) > 1 else conds[0]
        rules.append(r)
        totals_rule_of_level.setdefault(lvl, r["name"])
        if t.get("count_column"):
            kind, val = reg.resolve(t["count_column"], want="span")
            if kind == "span":
                count_of_level[lvl] = {"span": val, "regex": COUNT_RX}
            else:
                P.append(f"totals #{i} count_column: {val}")
    excl = []
    for i, e in enumerate(form["excludes"], 1):
        eq = next((c.get("value") for c in e["conditions"] if c["kind"] == "equals" and c.get("value")), "")
        nm = rname(f"exclude_{slug(eq)}" if slug(eq) else f"exclude_{i}")
        excl.append((nm, e))
        rules.append({"name": nm, "kind": "exclude", "data_like": bool(e["sum_in_totals"]), "description": e["reason"],
                      "when": {"all": [condition(c) for c in e["conditions"]]}})
    data_conds = [condition(c) for c in form["data_row"]["conditions"]]
    if not data_conds:
        P.append("data_row.conditions: give at least one condition that every data row meets "
                 "(e.g. {col 'G', kind 'text'}).")
    rules.append({"name": f"{RULE}data_row", "kind": "data",
                  "when": {"all": data_conds} if len(data_conds) > 1 else (data_conds[0] if data_conds else {"blank": True})})
    reg.finish()

    # ---- levels (keys need the registry)
    for lv, name, start_rule, orphan_rule in level_cfg:
        keys = []
        for item in lv["key"]:
            kind, val = reg.resolve(item, want="field")
            if kind == "field":
                keys.append(val)
            else:
                P.append(f"level {name!r} key: {val}")
        if not keys and not [p for p in P if p.startswith(f"level {name!r} key")]:
            lab = lv["start"]["cells"][0].get("label", "Agent:") if lv["start"]["cells"] else "Agent:"
            P.append(f"level {name!r}: key is empty; give the line field that identifies a block, e.g. '{lab}#1'.")
        entry = {"name": name, "key": keys or ["missing"], "start_rule": start_rule, "continuation": lv["continuation"]}
        if orphan_rule:
            entry["orphan"] = {"name": orphan_rule, "action": "exclude_and_count"}
        levels.append(entry)

    # ---- output and csv
    prof = csv_profile(reference) if (mode == "reference" and reference) else None
    out_spans, out_fields = set(), set()
    if mode == "reference":
        columns = []
        for o in form["output"]:
            kind, val = reg.resolve(o["item"], want="any")
            col = {"name": o["name"]}
            if kind == "span":
                lab, occ = val.split("#")
                col["source"] = {"span": lab} if occ == "1" else {"span": lab, "occurrence": int(occ)}
                out_spans.add(val)
            elif kind == "field":
                col["source"] = {"field": val}
                out_fields.add(val)
            elif kind == "fields":
                base = reg.parse(o["item"])[0]
                P.append(f"output {o['name']!r}: the line {base!r} has several fields; write '{base}#1', '{base}#2', ...")
                continue
            else:
                P.append(f"output {o['name']!r}: {val}")
                continue
            if o.get("fill_down"):
                lvl = reg.level(o["fill_down"])
                if lvl is None:
                    P.append(f"output {o['name']!r}: fill_down {o['fill_down']!r} is not a level start label; use "
                             f"one of {sorted(reg.levels)} written as in the sheet, or ''.")
                else:
                    col["fill_down"] = lvl
            col["convert"] = _convert(o["convert"])
            if prof and not prof["has_blanks"].get(o["name"], True):
                col["validate"] = {"required": True}
            columns.append(col)
        csvb = {"encoding": "utf-8", "bom": prof["bom"], "line_ending": prof["line_ending"],
                "final_newline": prof["final_newline"], "quoting": "minimal",
                "header": prof["header"], "pad_to_lines": None}
    else:
        columns = _proposal_columns(form, reg, sample)
        csvb = {"encoding": "utf-8", "bom": True, "line_ending": "crlf", "final_newline": True,
                "quoting": "minimal", "header": [c["name"] for c in columns], "pad_to_lines": None}

    # ---- dropped: the compiler decides the category from what the item references
    dropped = []
    if mode == "reference":
        span_drops, field_drops = collections.defaultdict(list), collections.defaultdict(list)
        for d in form["dropped"]:
            kind, val = reg.resolve(d["item"], want="any")
            if kind == "span":
                if val in out_spans:
                    P.append(f"dropped {d['item']!r} is also an output column; remove it from dropped.")
                span_drops[d["reason"]].append(val)
            elif kind in ("field", "fields"):
                vals = [val] if kind == "field" else val
                if kind == "field" and val in out_fields:
                    P.append(f"dropped {d['item']!r} is also an output column; remove it from dropped.")
                field_drops[d["reason"]].extend(v for v in vals if v not in out_fields)
            else:
                P.append(f"dropped {d['item']!r}: {val}")
        for i, (reason, sp) in enumerate(span_drops.items(), 1):
            dropped.append({"name": f"{DROP}columns_{i}", "reason": reason,
                            "covers": {"spans": sorted(set(sp)), "on_rules": [f"{RULE}data_row"]}})
        for i, (reason, fl) in enumerate(field_drops.items(), 1):
            if fl:
                dropped.append({"name": f"{DROP}fields_{i}", "reason": reason, "covers": {"fields": sorted(set(fl))}})
    for nm, e in excl:
        dropped.append({"name": f"{DROP}{nm.removeprefix(RULE)}_rows", "reason": e["reason"], "covers": {"rows": [nm]}})
    if form["title_repeats_per_section"]:
        dropped.append({"name": f"{DROP}section_titles", "reason": "The report title repeated at each section start; "
                        "sections are numbered instead.", "covers": {"fields": [f"{FIELD}section_title"]}})
    for lv in levels:
        if "orphan" in lv:
            dropped.append({"name": f"{DROP}{lv['orphan']['name'].removeprefix(RULE)}s", "reason":
                            "Repeated block headers with no rows under them (page breaks).",
                            "covers": {"rows": [lv["orphan"]["name"]]}})

    # ---- checks
    incl = [nm for nm, e in excl if e["sum_in_totals"]]
    checks = []

    def spans_of(items, where):
        out = []
        for it in items:
            kind, val = reg.resolve(it, want="span")
            if kind == "span":
                out.append(val)
            else:
                P.append(f"{where}: {val}")
        return out

    for i, c in enumerate(form["checks"], 1):
        k, nm = c["kind"], f"{CHECK}{c['kind']}_{i}"
        tol = c.get("tolerance") or DEFAULT_TOLERANCE
        extra = {"origin": c["origin"]} if c.get("origin") else {}
        lvl = None
        if k in ("block_totals", "text_totals"):
            lvl = REPORT_LEVEL if c["level"] == REPORT_FORM_LEVEL else reg.level(c["level"])
            if lvl is None or lvl not in totals_rule_of_level:
                P.append(f"check {k} #{i}: level {c['level']!r} has no totals line. Set level to the start label of "
                         f"a level that has a totals line ({[t['level'] for t in form['totals']]}), or remove the check.")
                continue
        if k == "block_totals":
            ch = {"name": nm, "kind": k, "totals_rule": totals_rule_of_level[lvl], "level": lvl,
                  "sum": spans_of(c["columns"], f"check block_totals #{i} columns"),
                  "include_excluded": incl, "tolerance": tol, **extra}
            if lvl in count_of_level:
                ch["count"] = count_of_level[lvl]
            if not ch["sum"] and "count" not in ch:
                P.append(f"check block_totals #{i}: give the summed columns, or a count_column on its totals line.")
                continue
            checks.append(ch)
        elif k == "row_sum":
            sp = spans_of(c["columns"], f"check row_sum #{i} columns")
            if len(sp) < 3:
                P.append(f"check row_sum #{i}: give at least two term columns and the total column LAST, e.g. "
                         "['Paid Time (Hours)', 'Unpaid Time (Hours)', 'Total Time (Hours)'].")
                continue
            checks.append({"name": nm, "kind": k, "terms": sp[:-1], "total": sp[-1], "tolerance": tol, **extra})
        elif k == "time_order":
            se = spans_of([c["start"], c["end"]], f"check time_order #{i}")
            if len(se) == 2:
                checks.append({"name": nm, "kind": k, "start": se[0], "end": se[1],
                               "overnight_ok": bool(c["overnight_ok"]), "on_equal": "warn", **extra})
        elif k == "required_fields":
            outn = {o["name"] for o in form["output"]}
            bad = [f for f in c.get("fields", []) if f not in outn]
            if not c.get("fields") or bad:
                P.append(f"check required_fields #{i}: fields must be output column names; not output columns: {bad}")
                continue
            checks.append({"name": nm, "kind": k, "fields": list(c["fields"]), **extra})
        elif k == "report_date_consistency":
            outn = {o["name"] for o in form["output"]}
            ch = {"name": nm, "kind": k}
            names = {}
            for key in ("report_date", "range_from", "range_to"):
                if c.get(key):
                    fk, fv = reg.resolve(c[key], want="field")
                    if fk != "field":
                        P.append(f"check report_date_consistency #{i} {key}: {fv}")
                    names[key] = fv
            if c.get("report_date") and not (c.get("range_from") or c.get("range_to")):
                ch.update(report_date=names.get("report_date"), report_date_format=c.get("date_format", ""))
            elif c.get("range_from") and c.get("range_to") and not c.get("report_date"):
                ch.update(range_from=names.get("range_from"), range_to=names.get("range_to"),
                          range_format=c.get("date_format", ""))
            else:
                P.append(f"check report_date_consistency #{i}: give report_date, or range_from and range_to.")
                continue
            if not c.get("date_format") or c.get("data_column") not in outn or not c.get("data_formats"):
                P.append(f"check report_date_consistency #{i}: date_format, data_column (an output column) and "
                         "data_formats are needed.")
                continue
            ch.update(data_date=c["data_column"], data_date_format=list(c["data_formats"]), **extra)
            checks.append(ch)
        elif k == "text_totals":
            se = spans_of([c["start"], c["end"]], f"check text_totals #{i}")
            items = []
            for it in c["items"]:
                fk, fv = reg.resolve(it["field"], want="field")
                if fk != "field":
                    P.append(f"check text_totals #{i} item field: {fv}")
                    continue
                if not it["where_column"]:
                    items.append({"field": fv, "where": "all"})
                else:
                    wk, wv = reg.resolve(it["where_column"], want="span")
                    if wk != "span":
                        P.append(f"check text_totals #{i} where_column: {wv}")
                        continue
                    items.append({"field": fv, "where": {"span": wv, "equals": it["where_equals"]}})
            if len(se) == 2 and items:
                checks.append({"name": nm, "kind": k, "totals_rule": totals_rule_of_level[lvl], "level": lvl,
                               "start": se[0], "end": se[1], "tolerance": c.get("tolerance") or 0.005,
                               "items": items, **extra})
    for lv in levels:
        if lv["key"] != ["#ordinal"]:
            checks.append({"name": f"{CHECK}{lv['name'].removeprefix(LEVEL)}_blocks_are_distinct", "kind": "distinct_keys", "level": lv["name"]})

    name = "draft_" + (slug(title)[:40] or "layout")
    feed = {"name": "main", "filename_regex": filename_regex(sample.name), "output_filename": {"template": "{stem}.csv"}}
    refs = {"dir": None, "files": []}
    if prof:
        root = project_root or Path.cwd()
        try:
            rdir = reference.parent.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rdir = str(reference.parent.resolve())
        refs = {"dir": rdir, "files": [{"source": sample.name, "reference": reference.name, "role": "golden",
                                         "expect": "identical_after_trailing_empty_rows" if prof["trailing_empty_rows"]
                                         else "identical", **({"trailing_empty_rows": prof["trailing_empty_rows"]}
                                                              if prof["trailing_empty_rows"] else {})}]}
    doc = {
        "schema_version": 1, "name": name, "version": 1, "status": "draft",
        "approval": {"approved_by": None, "approved_on": None},
        "description": f"AI-drafted ({mode} mode). Every value, exclusion and dropped item needs review.",
        "notes": ["Drafted by a model and compiled by code; never auto-approved."]
                 + (["PROPOSAL: output columns need a business decision."] if mode == "proposal" else []),
        "source": {"producer": "unknown (drafted)", "sheet_index": 0, "other_sheets": "fail"},
        "fingerprint": {"title": title, "header_labels": hdr["labels"], "header_cols": hdr["cols"]},
        "spans": {"last_col": hdr["last_col"], "multiple_values_in_span": "fail_on_data_rows"},
        "parsing": {"empty_string_is_empty": True, "date_only_cell_is_midnight": True},
        "rows": rules, "context": {"levels": levels}, "output": {"columns": columns}, "csv": csvb,
        "feeds": [feed], "references": refs, "dropped": dropped, "checks": checks,
    }
    if drafted_by:
        doc["drafted_by"] = drafted_by
    if P:
        raise CompileError(P)
    if prof:
        feed["output_filename"] = _reference_name_template(doc, sample, reference.name)
    return doc, reg


def compile_form(form: dict, **kw) -> dict:
    return compile_form_with_registry(form, **kw)[0]


def _convert(c: str):
    if c == "excel_general":
        return {"excel_general": {"max_chars": 11, "fail_on_unverified_branch": True}}
    if c == "datetime":
        return {"strftime": DATETIME_FORMAT}
    return "passthrough"


def _proposal_columns(form: dict, reg: Registry, sample: Path) -> list[dict]:
    """All captured fields (report and block lines, in order), then every header column."""
    cols = []
    for c in reg.cells:
        if c.line_kind in ("block_start", "block_field", "report_field"):
            for nm in c.names:
                cols.append({"name": nm.removeprefix(FIELD), "source": {"field": nm}, "convert": "passthrough"})
    kinds = _span_kinds(form, sample)
    counts: dict[str, int] = {}
    for lab in form["header"]["labels"]:
        counts[lab] = counts.get(lab, 0) + 1
        occ = counts[lab]
        conv = {"number": _convert("excel_general"), "datetime": _convert("datetime")}.get(kinds.get((lab, occ)),
                                                                                           "passthrough")
        src = {"span": lab} if occ == 1 else {"span": lab, "occurrence": occ}
        cols.append({"name": lab if occ == 1 else f"{lab} ({occ})", "source": src, "convert": conv})
    return cols


def _span_kinds(form: dict, sample: Path) -> dict[tuple[str, int], str]:
    from openpyxl.utils import column_index_from_string
    hdr = form["header"]
    idx = [column_index_from_string(c) for c in hdr["cols"]]
    last = column_index_from_string(hdr["last_col"])
    ranges, counts = [], {}
    for i, lab in enumerate(hdr["labels"]):
        counts[lab] = counts.get(lab, 0) + 1
        ranges.append(((lab, counts[lab]), idx[i], idx[i + 1] - 1 if i + 1 < len(idx) else last))
    votes: dict = collections.defaultdict(collections.Counter)
    for n, (_, cells) in enumerate(iter_rows(sample, 0, data_only=True)):
        if n > 5000:
            break
        for c in cells:
            ci = column_index_from_string(c.col)
            for key, lo, hi in ranges:
                if lo <= ci <= hi and c.value not in (None, ""):
                    v = c.value
                    votes[key]["datetime" if isinstance(v, (dt.datetime, dt.date)) else
                               "number" if isinstance(v, (int, float)) and not isinstance(v, bool) else "text"] += 1
    return {k: cnt.most_common(1)[0][0] for k, cnt in votes.items()}


def _reference_name_template(doc: dict, sample: Path, ref_name: str) -> dict:
    """'{stem}.csv' if the reference has the sample's stem; else a template with a reformatted report date."""
    if Path(ref_name).stem == sample.stem:
        return {"template": "{stem}.csv"}
    values: dict[str, str] = {}
    rules = [r for r in doc["rows"] if r["kind"] == "report_field"]
    for _, cells in iter_rows(sample, 0, data_only=True):
        row = {c.col: c.value for c in cells}
        for r in rules:
            for cap in r.get("captures", []):
                v = row.get(cap["col"])
                m = re.fullmatch(cap["regex"], v) if isinstance(v, str) else None
                if m:
                    for g, val in m.groupdict().items():
                        values.setdefault(g, val or "")
        if len(values) > 20:
            break
    for g, val in values.items():
        for parse in ("%m/%d/%Y", "%m/%d/%y"):
            try:
                d = dt.datetime.strptime(val, parse)
            except ValueError:
                continue
            for fmt in ("%Y%m%d", "%Y-%m-%d", "%m%d%Y", "%m%d%y", "%d%m%Y"):
                s = d.strftime(fmt)
                if s in ref_name:
                    return {"template": ref_name.replace(s, "{report_date}"),
                            "vars": {"report_date": {"field": g, "parse": parse, "format": fmt}}}
    return {"template": ref_name}


def to_yaml(doc: dict) -> str:
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)
