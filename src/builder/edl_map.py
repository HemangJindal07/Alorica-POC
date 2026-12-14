"""
EDL mapper (Layout Builder LB-2, rules path; no AI). Maps every column of the client's EDL to where its value is in
the report, using the structure the detector found:

    header column  ('Start#2')        line field  ('Agent:#1', 'From:#1')

Evidence, in order: the labels quoted in the EDL column's source text ("the second report column 'Start'",
"the 'Agent:' line"), then the column's name and source words against the header labels (same words, or the same
words abbreviated). The field of a line is chosen by the EDL type; whether a text field is trimmed is decided by the
EDL's observed pattern. fill_down is set when a column has values only on the first data row of each block.

Everything the EDL does not use is dropped ("not in the client's EDL"). Checks come from the detected totals, the
EDL's business checks and its uniqueness key. The EDL's excluded rows are found in the samples (detect.apply_excludes).

Anything that is not resolved with confidence goes to `unresolved` with the reason: the mapper never guesses.
"""

from __future__ import annotations

import collections
import datetime as dt
import re
from dataclasses import dataclass, field

from src.builder.detect import (CONFIRM_SHARE, LineCell, Structure, _totals, after_label, apply_excludes,
                                cond_kind, field_values, vkind)
from src.converter.fingerprint import norm_label

DROP_REASON = "not in the client's EDL"
ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
STOP = {"of", "the", "a", "an", "in", "per", "for", "and", "column", "report", "source", "line", "each", "value",
        "values", "field"}
WANT_FIELD = {"date": ("date",), "time": ("time",), "number": ("number",), "id": ("id_token",),
              "text": ("rest_of_text", "text_until_label"), "code": ("id_token", "rest_of_text")}


@dataclass
class Source:
    column: str                          # EDL column name
    kind: str                            # span | field
    item: str                            # draft-form item ('Start#2', 'Agent:#1')
    key: str                             # 'Label#n' of a span, or 'Label:#n' of a line field
    how: str                             # edl_source_text | name | name_abbreviation | source_words
    confidence: str
    evidence: str
    cell: LineCell | None = None
    field_no: int = 0                    # 1-based field number of a line field
    line_kind: str = ""
    fill_down: str = ""                  # level start label, or ''


@dataclass
class Mapping:
    columns: dict[str, Source | None]
    trims: dict[tuple[str, str, int], bool] = field(default_factory=dict)   # (col, label, field#) -> trim
    excludes: list[dict] = field(default_factory=list)                     # draft-form excludes
    dropped: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)                       # draft-form checks
    covered_elsewhere: list[dict] = field(default_factory=list)            # EDL checks the validator already runs
    cannot_express: list[dict] = field(default_factory=list)               # checks the draft form has no kind for
    exclusion_candidates: list[dict] = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- words

def words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", s.lower().replace("_", " ")) if w and w not in STOP]


def _abbrev_match(name_w: list[str], label_w: list[str]) -> bool:
    """Same number of words, in order, each label word equal to or a 3+ letter prefix of the name's word."""
    if len(name_w) != len(label_w) or not name_w:
        return False
    abbreviated = False
    for n, lab in zip(name_w, label_w):
        if n == lab:
            continue
        if len(lab) >= 3 and n.startswith(lab):
            abbreviated = True
            continue
        return False
    return abbreviated


def _phrase_in(text: str, label: str) -> bool:
    lw = words(label)
    if not lw:
        return False
    return re.search(r"\b" + r"\s+".join(map(re.escape, lw)) + r"\b",
                     " ".join(re.split(r"[^a-z0-9]+", text.lower()))) is not None


# --------------------------------------------------------------------------- items

def _span_item(st: Structure, key: str) -> str:
    lab, n = key.rsplit("#", 1)
    return lab if st.header_labels.count(lab) == 1 else key


def _line_item(st: Structure, cell: LineCell, n: int | None) -> str:
    same = [c for _, c in st.line_cells() if norm_label(c.label) == norm_label(cell.label) and c.fields]
    at = f"@{cell.col}" if len(same) > 1 else ""
    return f"{cell.label}{at}" + (f"#{n}" if n else "")


def _ordinal(src: str, quoted: str) -> int | None:
    m = re.search(r"\b(" + "|".join(ORDINALS) + r")\b[^']{0,30}'" + re.escape(quoted) + "'", src, re.I)
    return ORDINALS[m.group(1).lower()] if m else None


# --------------------------------------------------------------------------- one EDL column

def _find(st: Structure, col: dict) -> tuple[list[tuple[str, object, str, str]], list[str]]:
    """Candidates [(kind, target, how, evidence)] and problems. target: span key | LineCell."""
    src = str(col.get("source") or "")
    name = col["name"]
    labels = list(dict.fromkeys(st.header_labels))
    cells = [c for _, c in st.line_cells() if c.fields]
    cands, problems = [], []
    quoted = re.findall(r"'([^']+)'", src)
    for q in quoted:
        q0 = q.strip()
        hl = [lab for lab in labels if norm_label(lab) == norm_label(q0)] or \
             [lab for lab in labels if norm_label(lab).lower() == norm_label(q0).lower()]
        lc = [c for c in cells if c.label.rstrip(":").strip().lower() == q0.rstrip(":").strip().lower()]
        if hl:
            lab = hl[0]
            n = st.header_labels.count(lab)
            occ = _ordinal(src, q)
            if occ is None and n > 1:
                problems.append(f"the source names header column {lab!r}, which appears {n} times, without saying "
                                "which (first, second ...)")
                continue
            occ = occ or 1
            if occ > n:
                problems.append(f"the source names the {occ}. column {lab!r}; the header has {n}")
                continue
            cands.append(("span", f"{lab}#{occ}", "edl_source_text", f"the source names report column {q0!r}"
                          + (f" (number {occ})" if n > 1 else "")))
        elif lc:
            if len(lc) > 1:
                problems.append(f"the source names line {q0!r}, which is in {len(lc)} places")
                continue
            cands.append(("field", lc[0], "edl_source_text", f"the source names the {lc[0].label!r} line"))
    if cands or problems:
        return cands, problems
    if quoted:
        problems.append(f"the source names {quoted}, which is not a header column or line label in the samples")
    # names and source words
    nw = words(name)
    by_how = collections.defaultdict(set)
    for lab in labels:
        lw = words(lab)
        if lw and set(lw) == set(nw):
            by_how["name"].add(lab)
        elif _abbrev_match(nw, lw):
            by_how["name_abbreviation"].add(lab)
        if src and _phrase_in(src, lab) and len(words(lab)) >= 1:
            by_how["source_words"].add(lab)
    for c in cells:
        lw = words(c.label)
        if lw and set(lw) == set(nw):
            by_how["name_line"].add(c.label)
    found = set().union(*by_how.values()) if by_how else set()
    if len(found) == 1:
        lab = next(iter(found))
        how = next(h for h in ("name", "source_words", "name_abbreviation", "name_line") if lab in by_how.get(h, ()))
        if how == "name_line":
            c = next(c for c in cells if c.label == lab)
            return [("field", c, "name", f"the line label {lab!r} has the column's words")], problems
        if st.header_labels.count(lab) > 1:
            return [], problems + [f"{lab!r} matches by name but appears {st.header_labels.count(lab)} times"]
        ev = {"name": f"header {lab!r} has the same words as the column name",
              "source_words": f"the source text mentions {lab!r}",
              "name_abbreviation": f"header {lab!r} abbreviates the column name"}[how]
        return [("span", f"{lab}#1", how, ev)], problems
    if len(found) > 1:
        problems.append(f"several headers or lines match by name or source words: {sorted(found)}")
    return [], problems


def _pick_field(st: Structure, col: dict, cell: LineCell) -> tuple[int | None, str]:
    if len(cell.fields) == 1:
        return 1, ""
    want = WANT_FIELD.get(col.get("type"), ())
    hits = [i for i, f in enumerate(cell.fields, 1) if f["type"] in want]
    if len(hits) == 1:
        return hits[0], ""
    kinds = [f["type"] for f in cell.fields]
    return None, (f"line {cell.label!r} has fields {kinds}; {'none' if not hits else 'several'} fit the EDL type "
                  f"{col.get('type')!r}")


def _decide_trim(col: dict, cell: LineCell, n: int) -> tuple[bool | None, str]:
    """For a text field: trim or keep spaces, whichever makes every value meet the EDL's observed pattern."""
    f = cell.fields[n - 1]
    if f["type"] != "rest_of_text":
        return f.get("trim", False), ""
    pat = (((col.get("observed") or {}).get("pattern") or {}).get("rule"))
    if not pat:
        return f.get("trim", True), ""
    ok = {}
    for trim in (True, False):
        fields = [dict(x) for x in cell.fields]
        fields[n - 1]["trim"] = trim
        vals = field_values(LineCell(cell.col, cell.label, fields, cell.values))[n - 1]
        ok[trim] = bool(vals) and all(re.fullmatch(pat, v) for v in vals)
    if ok[True] and ok[False]:
        return f.get("trim", True), ""
    if ok[True] or ok[False]:
        return ok[True], ""
    return None, "neither the trimmed nor the untrimmed text meets the EDL's observed pattern"


def _fill_down(st: Structure, key: str) -> tuple[str, str]:
    """The fill-down rule (never a silent fill):
    - fill_down <level> ONLY when, in every block of every sample, the value is on the block's first data row (a
      page-break continuation of the same block carries it on) and every later data row of the block is empty, and
      at least one block has two or more data rows;
    - otherwise no fill-down: an empty cell stays a MISSING value. For a required column it is a record exception
      (EDL quarantine, within the limit) or fails the file (EDL fail_file, or above the limit); never filled from
      the row above. Returns (fill_down level or '', note)."""
    vc = st.value_col[key]
    rows = [(f, r) for f in st.files for r, i in f.rows.items() if i.type == "data"]
    empty = sum(1 for f, r in rows if f.cells[r].get(vc) is None)
    if not empty:
        return "", ""
    if st.levels:
        lv = st.levels[0]
        first_ok = later_empty = True
        multi = False
        for f in st.files:
            prev_key = None
            for (r0, _, k, rr) in f.blocks:
                data = [x for x in rr if f.rows[x].type == "data"]
                if not data:
                    continue
                cont = k == prev_key
                prev_key = k
                if len(data) > 1:
                    multi = True
                if f.cells[data[0]].get(vc) is None and not cont:
                    first_ok = False
                if any(f.cells[x].get(vc) is not None for x in data[1:]):
                    later_empty = False
        if first_ok and later_empty and multi:
            return lv.label, ""
    return "", (f"{empty} empty cell(s) on data rows that do not follow the block pattern (a value only on each "
                "block's first data row): no fill-down; they are missing values")


# --------------------------------------------------------------------------- the mapping

def map_edl(st: Structure, edl: dict) -> Mapping:
    mp = Mapping(columns={})
    cols = edl["columns"]
    for col in cols:
        cands, problems = _find(st, col)
        uniq = {(k, t if k == "span" else id(t)) for k, t, _, _ in cands}
        if len(uniq) != 1:
            mp.columns[col["name"]] = None
            reason = "; ".join(problems) if problems else ("no header column or line matches its name or source text"
                                                           if not cands else "its source text names several places")
            mp.unresolved.append({"what": "column", "column": col["name"], "reason": reason})
            continue
        kind, target, how, ev = cands[0]
        conf = "high" if how in ("edl_source_text", "name") else "medium"
        if kind == "span":
            mp.columns[col["name"]] = Source(col["name"], "span", _span_item(st, target), target, how, conf, ev)
            continue
        cell: LineCell = target
        n, why = _pick_field(st, col, cell)
        if n is None:
            mp.columns[col["name"]] = None
            mp.unresolved.append({"what": "column", "column": col["name"], "reason": why})
            continue
        trim, why = _decide_trim(col, cell, n)
        if trim is None:
            mp.columns[col["name"]] = None
            mp.unresolved.append({"what": "column", "column": col["name"], "reason": f"line {cell.label!r}: {why}"})
            continue
        mp.trims[(cell.col, cell.label, n)] = trim
        kinds = [k for k, c in st.line_cells() if c is cell]
        mp.columns[col["name"]] = Source(col["name"], "field", _line_item(st, cell, n), f"{cell.label}#{n}", how, conf,
                                         ev + f", field {n} ({cell.fields[n - 1]['type']})", cell, n, kinds[0])
    # one place per column
    used = collections.defaultdict(list)
    for nm, s in mp.columns.items():
        if s:
            used[(s.kind, s.key, s.cell.col if s.cell else "")].append(nm)
    for _, names in used.items():
        if len(names) > 1:
            for nm in names:
                mp.columns[nm] = None
                mp.unresolved.append({"what": "column", "column": nm,
                                      "reason": f"the same place is matched by several EDL columns {names}"})
    tol = totals_tolerance(edl)
    if tol:
        st.tolerance = max(st.tolerance, tol)
        _totals(st)
    _excludes(st, edl, mp)
    for nm, s in mp.columns.items():
        if s and s.kind == "span":
            fd, why = _fill_down(st, s.key)
            s.fill_down = fd
            if why:
                rec = edl.get("records") or {}
                req = next((c for c in edl["columns"] if c["name"] == nm), {}).get("required")
                fate = ("record exceptions when within the EDL limit, else the file fails"
                        if rec.get("on_invalid_record") == "quarantine" else "the file fails (EDL fail_file)") \
                    if req else "written empty (the column is optional)"
                mp.notes.append(f"{nm}: {s.key!r}: {why}: {fate}")
    _dropped(st, mp)
    _checks(st, edl, mp)
    return mp


def _excludes(st: Structure, edl: dict, mp: Mapping) -> None:
    req = []
    for ex in (edl.get("rows") or {}).get("excluded") or []:
        det = ex.get("detect")
        if not det:
            if st.levels and st.levels[0].orphans:
                mp.notes.append(f"EDL excluded row {ex['name']!r} has no detect rule; the samples have "
                                f"{st.levels[0].orphans} block headers without rows (orphan headers), which the "
                                "layout leaves out")
            else:
                mp.notes.append(f"EDL excluded row {ex['name']!r} has no detect rule and nothing like it was found")
            continue
        s = mp.columns.get(det.get("column"))
        if s is None or s.kind != "span":
            mp.unresolved.append({"what": "excluded_row", "name": ex["name"],
                                  "reason": f"its detect column {det.get('column')!r} is not mapped to a header column"})
            continue
        req.append({"name": ex["name"], "reason": ex["reason"], "span": s.key, "equals": det.get("equals")})
    before = len(st.anomalies)
    apply_excludes(st, req)
    for a in st.anomalies[before:]:
        if a.startswith("EDL excluded row"):
            mp.unresolved.append({"what": "excluded_row", "reason": a})
    for e in st.excludes:
        mp.excludes.append({"conditions": e["conditions"], "reason": e["reason"],
                            "sum_in_totals": bool(e["sum_in_totals"])})
        mp.exclusion_candidates.append({"from": "edl", "name": e["name"], "rows": e["rows"]})
    # remaining kind deviations (after the EDL's exclusions): rows the EDL does not explain
    for key, lo, hi in st.spans:
        vals = st.span_values(key)
        kinds = collections.Counter(vkind(v) for _, _, v in vals)
        if len(vals) < 20 or len(kinds) < 2:
            continue
        maj = kinds.most_common(1)[0][0]
        for k, m in kinds.items():
            if k != maj and m / len(vals) < 0.05 and {k, maj} not in ({"dt", "date"}, {"num", "text"}):
                mp.exclusion_candidates.append({"from": "deviation", "span": key, "kind": k, "usual": maj, "rows": m})
                mp.unresolved.append({"what": "exclusion_candidate", "span": key,
                                      "reason": f"{m} data row(s) hold a {k} value where the column usually holds "
                                                f"{maj}; the EDL has no excluded row for them"})


def _dropped(st: Structure, mp: Mapping) -> None:
    used_spans = {s.key for s in mp.columns.values() if s and s.kind == "span"}
    for key, _, _ in st.spans:
        if key not in used_spans:
            mp.dropped.append({"item": _span_item(st, key), "reason": DROP_REASON})
    used_fields = {(s.cell.col, s.cell.label, s.field_no) for s in mp.columns.values() if s and s.kind == "field"}
    for _, c in st.line_cells():
        if not c.fields:
            continue
        mine = [n for n in range(1, len(c.fields) + 1) if (c.col, c.label, n) in used_fields]
        if not mine:
            mp.dropped.append({"item": _line_item(st, c, None), "reason": DROP_REASON})
        else:
            for n in range(1, len(c.fields) + 1):
                if n not in mine:
                    mp.dropped.append({"item": _line_item(st, c, n), "reason": DROP_REASON})


def _num_rows(st: Structure, keys: list[str]) -> list[list[float]]:
    out = []
    for f in st.files:
        for r, i in f.rows.items():
            if i.type == "data":
                out.append([f.cells[r].get(st.value_col[k]) for k in keys])
    return out


def _row_sum(st: Structure) -> list[str] | None:
    nums = [k for k, _, _ in st.spans
            if cond_kind([v for _, _, v in st.span_values(k)]) == "number"
            and len(st.span_values(k)) == sum(1 for f in st.files for i in f.rows.values() if i.type == "data")]
    hits = []
    for t in nums:
        terms = [k for k in nums if k != t]
        if len(terms) < 2:
            continue
        rows = _num_rows(st, terms + [t])
        if rows and all(abs(sum(r[:-1]) - r[-1]) <= 1e-6 * max(1.0, abs(r[-1])) for r in rows):
            hits.append(terms + [t])
    return hits[0] if len(hits) == 1 else None


def _time_order(st: Structure, edl: dict, mp: Mapping, b: dict) -> dict | None:
    desc = b.get("description", "")
    names = sorted((c["name"] for c in edl["columns"] if c.get("type") == "time"), key=len, reverse=True)
    found, rest = [], desc
    for n in names:
        if re.search(r"\b" + re.escape(n) + r"\b", rest):
            found.append(n)
            rest = re.sub(r"\b" + re.escape(n) + r"\b", " ", rest)
    if len(found) != 2:
        return None
    srcs = [mp.columns.get(n) for n in found]
    if any(s is None or s.kind != "span" for s in srcs):
        return None
    a, b2 = (st.value_col[s.key] for s in srcs)

    def t(v):
        if isinstance(v, dt.time):
            return v.hour * 60 + v.minute
        if isinstance(v, dt.datetime):
            return v.hour * 60 + v.minute
        if isinstance(v, str):
            for fmt in ("%I:%M %p", "%H:%M", "%I:%M%p", "%H:%M:%S"):
                try:
                    x = dt.datetime.strptime(v.strip(), fmt)
                    return x.hour * 60 + x.minute
                except ValueError:
                    pass
        return None
    ab = ba = 0
    for f in st.files:
        for r, i in f.rows.items():
            if i.type == "data":
                x, y = t(f.cells[r].get(a)), t(f.cells[r].get(b2))
                if x is not None and y is not None:
                    ab += x < y
                    ba += y < x
    if ab == ba:
        return None
    start, end = (srcs[0], srcs[1]) if ab > ba else (srcs[1], srcs[0])
    return {"kind": "time_order", "level": "", "columns": [], "start": start.item, "end": end.item,
            "overnight_ok": "overnight" in desc.lower(), "items": []}


START_WORDS, END_WORDS = {"start", "begin", "from"}, {"end", "finish", "stop", "to"}


def time_pairs(edl: dict, mp: Mapping) -> list[tuple[str, str]]:
    """(start column, end column) of every mapped EDL time column pair whose names differ only in a start/end word
    ('Schedule Start' / 'Schedule End', 'START_TIME' / 'END_TIME')."""
    tcols = [c["name"] for c in edl["columns"] if c.get("type") == "time" and mp.columns.get(c["name"])
             and mp.columns[c["name"]].kind == "span"]

    def split(n):
        w = words(n)
        role = [x for x in w if x in START_WORDS | END_WORDS]
        if len(role) != 1:
            return None
        return ("start" if role[0] in START_WORDS else "end"), tuple("*" if x == role[0] else x for x in w)
    sp = {n: split(n) for n in tcols}
    out = []
    for a in tcols:
        for b in tcols:
            if sp[a] and sp[b] and sp[a][0] == "start" and sp[b][0] == "end" and sp[a][1] == sp[b][1]:
                out.append((a, b))
    return out


def _sample_overnight(st: Structure, mp: Mapping, a: str, b: str) -> bool:
    ka, kb = (st.value_col[mp.columns[n].key] for n in (a, b))
    for f in st.files:
        for r, i in f.rows.items():
            if i.type == "data":
                x, y = _minutes(f.cells[r].get(ka)), _minutes(f.cells[r].get(kb))
                if x is not None and y is not None and y < x:
                    return True
    return False


def _minutes(v):
    if isinstance(v, (dt.time, dt.datetime)):
        return v.hour * 60 + v.minute
    if isinstance(v, str):
        for fmt in ("%I:%M %p", "%H:%M", "%I:%M%p", "%H:%M:%S"):
            try:
                x = dt.datetime.strptime(v.strip(), fmt)
                return x.hour * 60 + x.minute
            except ValueError:
                pass
    return None


def chk(kind, level="", columns=(), start="", end="", overnight_ok=False, **extra) -> dict:
    """A draft-form check (the optional keys only when given)."""
    c = {"kind": kind, "level": level, "columns": list(columns), "start": start, "end": end,
         "overnight_ok": overnight_ok, "items": []}
    c.update({k: v for k, v in extra.items() if v not in (None, "", [])})
    return c


def _origin(listed: bool) -> str:
    return "edl_business_check" if listed else "default_safety_check"


def totals_tolerance(edl: dict) -> float | None:
    tols = [b["tolerance"] for b in (edl.get("checks") or {}).get("business") or []
            if b.get("spec_check_kind") == "block_totals" and b.get("tolerance")]
    return max(tols) if tols else None


def _checks(st: Structure, edl: dict, mp: Mapping) -> None:
    """Checks of the draft: the EDL's business checks, plus the default safety checks every draft gets whatever the
    EDL lists (totals checks for every confirmed totals line, required values; the report-date check is added by
    to_form once the date conversions are known)."""
    biz = (edl.get("checks") or {}).get("business") or []
    edl_totals = [b for b in biz if b.get("spec_check_kind") == "block_totals"]
    used = set()
    for t in st.totals:
        named = [b for b in edl_totals if t.text.lower() in b["description"].lower()
                 or t.text.lower() in b["name"].lower().replace("_", " ")]
        if not named and len(edl_totals) == 1 and len(st.totals) == 1:
            named = edl_totals
        b = named[0] if len(named) == 1 else None
        if b:
            used.add(b["name"])
        mp.checks.append(chk("block_totals", t.level, [_span_item(st, k) for k in t.numeric_spans],
                             tolerance=(b or {}).get("tolerance"), origin=_origin(b is not None)))
        if t.mismatches:
            mp.notes.append(f"totals line {t.text!r}: {len(t.mismatches)} row(s) do not add up in the samples "
                            f"({t.mismatches[:3]}): data problems the totals check reports")
    for b in edl_totals:
        if b["name"] not in used:
            mp.unresolved.append({"what": "check", "name": b["name"],
                                  "reason": "the EDL asks for totals, but no confirmed totals line matches it (name its "
                                            "line, e.g. 'Team Total', in the check's description)"})
    for b in biz:
        k = b.get("spec_check_kind")
        if k == "block_totals":
            continue
        if k == "row_sum":
            cols = _row_sum(st)
            if cols:
                mp.checks.append(chk("row_sum", columns=[_span_item(st, x) for x in cols],
                                     tolerance=b.get("tolerance"), origin="edl_business_check"))
            else:
                mp.unresolved.append({"what": "check", "name": b["name"],
                                      "reason": "the EDL asks for a row sum, but no column is the sum of the others "
                                                "on every data row"})
        elif k == "time_order":
            c = _time_order(st, edl, mp, b)
            if c:
                c["origin"] = "edl_business_check"
                mp.checks.append(c)
            else:
                mp.unresolved.append({"what": "check", "name": b["name"],
                                      "reason": "could not tell which two mapped time columns the check compares"})
        elif k in ("required_fields", "report_date_consistency"):
            pass                                       # default safety checks below / in to_form
        else:
            mp.cannot_express.append({"check": b["name"], "detail": f"check kind {k!r} is not in the draft form yet"})
    # default safety check: every start/end time pair (End == Start is a warning; End < Start allowed as overnight
    # when the EDL mentions overnight for the pair or the samples show it)
    have = {(c["start"], c["end"]) for c in mp.checks if c["kind"] == "time_order"}
    ecol = {c["name"]: c for c in edl["columns"]}
    for a, b in time_pairs(edl, mp):
        sa, sb = mp.columns[a].item, mp.columns[b].item
        if (sa, sb) in have:
            continue
        text = " ".join(str(ecol[n].get(k) or "") for n in (a, b) for k in ("description", "source"))
        on = "overnight" in text.lower() or _sample_overnight(st, mp, a, b)
        mp.checks.append(chk("time_order", start=sa, end=sb, overnight_ok=on, origin="default_safety_check"))
        mp.notes.append(f"time order {a} -> {b}: default safety check (overnight {'allowed' if on else 'not allowed'}"
                        f": {'the EDL or the samples show it' if on else 'neither the EDL nor the samples show it'})")
    req = [c["name"] for c in edl["columns"] if c.get("required") and mp.columns.get(c["name"])]
    if req:
        mp.checks.append(chk("required_fields", fields=req,
                             origin=_origin(any(b.get("spec_check_kind") == "required_fields" for b in biz))))
    uk = (edl.get("checks") or {}).get("uniqueness_key")
    if uk:
        mp.covered_elsewhere.append({"check": "uniqueness_key", "detail": f"{' + '.join(uk['columns'])} once per file: "
                                     "run by the validator's edl_conformance check, not by the layout"})


# --------------------------------------------------------------------------- report date

def _day(v: object, fmts: list[str]) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str):
        for f in fmts:
            try:
                return dt.datetime.strptime(v.strip(), f).date()
            except ValueError:
                continue
    return None


def report_date_check(st: Structure, edl: dict, mp: Mapping, data_formats: dict[str, list[str]]) -> tuple[dict | None, str]:
    """The report_date_consistency check (default safety check) when a report date field is detected and the samples
    agree with it: a range line (two dates) -> every data date in the range; a single date -> every data date equals
    it. data_formats: EDL column -> the strptime formats its source text is read with (from its conversion)."""
    listed = any(b.get("spec_check_kind") == "report_date_consistency"
                 for b in (edl.get("checks") or {}).get("business") or [])
    dcols = [c["name"] for c in edl["columns"] if c.get("type") == "date" and mp.columns.get(c["name"])]
    if not dcols:
        return None, "no EDL date column is mapped"
    col = next((n for n in dcols if mp.columns[n].kind == "span"), dcols[0])
    src = mp.columns[col]
    fmts = data_formats.get(col) or []
    cands = []                                                 # (variant, [(cell, field#)], format)
    for ln in st.report_lines:
        for c in ln:
            ds = sorted(c.date_formats)
            if src.kind == "field" and src.cell is c:
                continue                                       # the data date IS this field
            if len(ds) >= 2 and len({c.date_formats[n] for n in ds[:2]}) == 1:
                cands.append(("range", [(c, ds[0]), (c, ds[1])], c.date_formats[ds[0]]))
            elif len(ds) == 1:
                cands.append(("single", [(c, ds[0])], c.date_formats[ds[0]]))
    if not cands:
        return None, "no report date field detected"

    def file_values(f):
        out = {}
        for c, n in list({(id(c), n): (c, n) for cand in cands for c, n in cand[1]}.values()):
            for r, i in sorted(f.rows.items()):
                if i.type == "report_field" and c.col in f.cells[r] and str(f.cells[r][c.col]).strip().startswith(
                        c.label):
                    vals = field_values(LineCell(c.col, c.label, c.fields, [after_label(f.cells[r][c.col], c.label)]))
                    if vals[n - 1]:
                        out[(id(c), n)] = _day(vals[n - 1][0], [c.date_formats[n]])
                    break
        return out

    def data_days(f):
        if src.kind == "span":
            vc = st.value_col[src.key]
            return [_day(f.cells[r].get(vc), fmts) for r, i in f.rows.items() if i.type == "data"
                    and f.cells[r].get(vc) is not None]
        return []

    clean = [f for f in st.files if f.path.name not in st.file_problems]
    for variant, fields, fmt in cands:
        agree = 0
        for f in clean:
            rv = file_values(f)
            days = data_days(f)
            if not days or any(d is None for d in days):
                continue
            ks = [rv.get((id(c), n)) for c, n in fields]
            if any(k is None for k in ks):
                continue
            lo, hi = (ks[0], ks[-1])
            if all(lo <= d <= hi for d in days):
                agree += 1
        if clean and agree >= CONFIRM_SHARE * len(clean):
            items = [_line_item(st, c, n) for c, n in fields]
            c = chk("report_date_consistency", data_column=col, data_formats=fmts or [fmt], date_format=fmt,
                    origin=_origin(listed), **({"report_date": items[0]} if variant == "single" else
                                              {"range_from": items[0], "range_to": items[1]}))
            return c, f"{variant} report date {items[0]!r}: the samples' data dates agree with it ({agree}/{len(clean)})"
    return None, "the samples' data dates do not agree with any report date field"


