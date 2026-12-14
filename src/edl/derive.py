"""
Derive an EDL template FROM THE DATA: the verified final CSVs (ours, published and certified) plus the
analysts' reference CSVs.

Everything that can be measured is measured on ALL values of all files: file rules (BOM, line endings,
final newline, quoting, blank rows, padding), file-name pattern, each column's type, format, pattern,
required-ness, number range, allowed values, and whether a candidate uniqueness key holds.
Only words come from people: descriptions, what one row represents, the meaning of the file-name date,
and the business checks (cross-checked against the linked spec). Examples are synthetic.

The derivation report holds counts, patterns and formats only, never client values.
"""

from __future__ import annotations

import collections
import csv
import datetime as dt
import io
import re
from pathlib import Path

BOM = b"\xef\xbb\xbf"


def _esc(s: str) -> str:
    return re.escape(s).replace("\\ ", " ")

DATE_FORMATS = [("%m/%d/%Y", "MM/DD/YYYY"), ("%m/%d/%y", "MM/DD/YY"), ("%Y-%m-%d", "YYYY-MM-DD"),
                ("%Y%m%d", "YYYYMMDD"), ("%d/%m/%Y", "DD/MM/YYYY"), ("%d.%m.%Y", "DD.MM.YYYY")]
TIME_FORMATS = [("%I:%M %p", "h:mm AM/PM"), ("%H:%M", "HH:mm"), ("%I:%M:%S %p", "h:mm:ss AM/PM"),
                ("%H:%M:%S", "HH:mm:ss")]
ALLOWED_MAX_DISTINCT = 60          # a text column with at most this many distinct values ...
ALLOWED_MIN_RATIO = 20             # ... each seen on average this many times gets an allowed-values list
_NUM = re.compile(r"^-?\d+(\.\d+)?$")


# --------------------------------------------------------------------------- reading

def read_csv(path: Path) -> dict:
    b = path.read_bytes()
    bom = b.startswith(BOM)
    text = (b[3:] if bom else b).decode("utf-8")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    trailing_empty = 0
    while rows and all(x == "" for x in rows[-1]):
        rows.pop()
        trailing_empty += 1
    body = text
    crlf, lf_only = body.count("\r\n"), body.count("\n") - body.count("\r\n")
    # minimal quoting: re-serialise and compare (only meaningful on the un-padded part)
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n" if crlf and not lf_only else "\n")
    w.writerows(rows)
    core = text if not trailing_empty else None
    minimal = (core == buf.getvalue()) if core is not None else None
    blank_inside = sum(1 for r in rows[1:] if all(x == "" for x in r))
    return {"path": path, "name": path.name, "bom": bom, "crlf": crlf, "lf_only": lf_only,
            "final_newline": text.endswith(("\n", "\r\n")), "header": rows[0] if rows else [],
            "rows": rows[1:], "trailing_empty_rows": trailing_empty, "minimal_quoting": minimal,
            "blank_rows_inside": blank_inside}


# --------------------------------------------------------------------------- patterns

def _runs(v: str) -> list[tuple[str, str]]:
    out = []
    for m in re.finditer(r"\d+|[A-Za-z]+|.", v, re.S):
        s = m.group()
        out.append(("d" if s[0].isdigit() else "a" if s[0].isalpha() else "o", s))
    return out


def _letters_class(vals: set[str]) -> str:
    up = any(c.isupper() for v in vals for c in v)
    lo = any(c.islower() for v in vals for c in v)
    return "[A-Za-z]" if up and lo else "[A-Z]" if up else "[a-z]"


def _q(lo: int, hi: int) -> str:
    return "" if lo == hi == 1 else f"{{{lo}}}" if lo == hi else f"{{{lo},{hi}}}"


def structure_pattern(values: list[str], max_alternatives: int = 6) -> str:
    """A regex every value fully matches, as tight as the data allows:
    one token structure -> per-token pattern (digit runs with their length range, small letter sets as
    alternatives, separators literal); several structures -> character classes with a length range."""
    vals = [v for v in values if v != ""]
    if not vals:
        return ""
    skel = collections.defaultdict(list)
    for v in vals:
        r = _runs(v)
        skel[tuple(k if k != "o" else "o" + s for k, s in r)].append(r)
    if len(skel) == 1:
        (key, runs_list), = skel.items()
        parts = []
        for i, k in enumerate(key):
            toks = [r[i][1] for r in runs_list]
            if k == "d":
                parts.append(r"\d" + _q(min(map(len, toks)), max(map(len, toks))))
            elif k == "a":
                distinct = sorted(set(toks))
                if len(distinct) <= max_alternatives and len(toks) >= 10 * len(distinct):   # well supported
                    parts.append(distinct[0] if len(distinct) == 1 else "(" + "|".join(distinct) + ")")
                else:
                    parts.append(_letters_class(set(toks)) + _q(min(map(len, toks)), max(map(len, toks))))
            else:
                parts.append(_esc(k[1:]))
        return "^" + "".join(parts) + "$"
    # several structures: classes + length
    chars = set("".join(vals))
    cls = []
    if any(c.isdigit() for c in chars):
        cls.append("0-9")
    if any(c.isupper() for c in chars):
        cls.append("A-Z")
    if any(c.islower() for c in chars):
        cls.append("a-z")
    others = sorted(c for c in chars if not c.isalnum())
    body = "".join(cls) + "".join(re.escape(c) if c not in " " else " " for c in others)
    lens = [len(v) for v in vals]
    return f"^[{body}]{_q(min(lens), max(lens)) or ''}$"


def whitespace_pattern(values: list[str]) -> tuple[str, str]:
    """Free text: only the edges are fixed. Returns (pattern, plain-words rule)."""
    lead = {len(v) - len(v.lstrip(" ")) for v in values if v}
    trail = {len(v) - len(v.rstrip(" ")) for v in values if v}
    if lead == {0} and trail == {0}:
        return r"^\S(.*\S)?$", "no leading or trailing spaces"
    if lead == {1} and trail == {0}:
        return r"^ \S(.*\S)?$", "always exactly one leading space, no trailing spaces"
    return "", f"leading spaces {sorted(lead)}, trailing spaces {sorted(trail)}"


def _all_parse(values: list[str], fmt: str) -> bool:
    try:
        for v in values:
            dt.datetime.strptime(v, fmt)
        return True
    except ValueError:
        return False


# --------------------------------------------------------------------------- column derivation

def _obs(rule, **kw) -> dict:
    return {"rule": rule, **kw, "on_violation": None}


def derive_column(name: str, values: list[str]) -> tuple[dict, dict]:
    """(EDL column, evidence). STRUCTURAL: type, strptime format, required. OBSERVED (sample-derived, warn while
    inferred): exact pattern, number range, allowed values (the list goes to col['_values'], written to a local
    git-ignored file, never into the template). Evidence: counts only."""
    from src.edl.template import human_pattern
    n = len(values)
    nonempty = [v for v in values if v != ""]
    ev = {"values": n, "empty": n - len(nonempty), "distinct": len(set(nonempty))}
    col: dict = {"name": name, "required": len(nonempty) == n and n > 0}
    pat = structure_pattern(nonempty)
    obs: dict = {}
    for fmt, human in DATE_FORMATS:
        if nonempty and re.fullmatch(r"[\d/.\-]+", nonempty[0]) and _all_parse(nonempty, fmt):
            col.update(type="date", format=fmt, format_human=human)
            obs["pattern"] = _obs(pat, words=human_pattern(pat))
            ev["structural"] = f"all {len(nonempty)} values parse as {human} ({fmt})"
            ev["observed"] = f"all match {pat}"
            col["observed"] = obs
            return col, ev
    for fmt, human in TIME_FORMATS:
        if nonempty and _all_parse(nonempty, fmt):
            if fmt.startswith("%I") and not re.search(r"\\d\{1,2\}", pat):
                human = "hh" + human[1:]
            col.update(type="time", format=fmt, format_human=human)
            obs["pattern"] = _obs(pat, words=human_pattern(pat))
            ev["structural"] = f"all {len(nonempty)} values parse as {human} ({fmt})"
            ev["observed"] = f"all match {pat}"
            col["observed"] = obs
            return col, ev
    is_id = bool(re.search(r"\bID\b", name, re.I))
    if not is_id and nonempty and all(_NUM.fullmatch(v) for v in nonempty):
        nums = [float(v) for v in nonempty]
        dec = max((len(v.split(".")[1]) if "." in v else 0) for v in nonempty)
        mc = max(len(v) for v in nonempty)
        col["type"] = "number"
        np_ = r"^-?\d+(\.\d+)?$" if min(nums) < 0 else r"^\d+(\.\d+)?$"
        obs["pattern"] = _obs(np_, words=human_pattern(np_))
        obs["number"] = _obs({"min": 0, "max_chars": mc, "max_decimals": dec} if min(nums) >= 0 else
                             {"max_chars": mc, "max_decimals": dec})
        ev.update(min=min(nums), max=max(nums), max_chars=mc, max_decimals=dec,
                  structural=f"all {len(nonempty)} values parse as numbers",
                  observed=f"plain decimals; {'none negative; ' if min(nums) >= 0 else ''}"
                           f"at most {mc} characters and {dec} decimals")
        col["observed"] = obs
        return col, ev
    if is_id:
        col["type"] = "id"
        obs["pattern"] = _obs(pat, words=human_pattern(pat))
        ev["structural"] = "column name says ID; text, no format to parse"
        ev["observed"] = f"all {len(nonempty)} values match {pat}"
        col["observed"] = obs
        return col, ev
    col["type"] = "text"
    wp, words = whitespace_pattern(nonempty)
    ev["structural"] = "free text"
    ev["observed"] = words
    if wp:
        obs["pattern"] = _obs(wp, words=human_pattern(wp))
    if nonempty and ev["distinct"] <= ALLOWED_MAX_DISTINCT and len(nonempty) / ev["distinct"] >= ALLOWED_MIN_RATIO:
        obs["allowed_values"] = {"values_file": "", "count": ev["distinct"], "on_violation": None}
        col["_values"] = sorted(set(nonempty))
        ev["allowed_values"] = ev["distinct"]
        ev["observed"] += f"; {ev['distinct']} distinct values -> allowed-values list (local file)"
    if obs:
        col["observed"] = obs
    return col, ev


def name_pattern(names: list[str]) -> tuple[str, dict | None, str]:
    """File-name regex from the observed names: digit runs generalised, the 8-digit run that parses as
    a date for every file becomes the named group 'date'."""
    runs = [_runs(n) for n in names]
    keys = {tuple(k if k == "d" else s for k, s in r) for r in runs}
    if len(keys) != 1:
        return "^" + "|".join(_esc(n) for n in names) + "$", None, "file names differ in structure"
    parts, date = [], None
    for i, (k, s) in enumerate(runs[0]):
        if k == "d":
            toks = [r[i][1] for r in runs]
            lo, hi = min(map(len, toks)), max(map(len, toks))
            if date is None and lo == hi == 8 and _all_parse(toks, "%Y%m%d"):
                parts.append(r"(?P<date>\d{8})")
                date = {"group": "date", "format": "%Y%m%d"}
            else:
                parts.append(r"\d" + _q(lo, hi))
        else:
            parts.append(_esc(s))
    return "^" + "".join(parts) + "$", date, f"{len(names)} file names share one structure"


def uniqueness(files: list[dict], header: list[str], cols: list[str]) -> dict:
    idx = [header.index(c) for c in cols]
    broken = []
    for f in files:
        cnt = collections.Counter(tuple(r[i] for i in idx) for r in f["rows"])
        dups = sum(v - 1 for v in cnt.values() if v > 1)
        if dups:
            broken.append({"file": f["name"], "duplicate_rows": dups, "keys_repeated": sum(1 for v in cnt.values() if v > 1)})
    return {"columns": cols, "holds": not broken, "files_tested": len(files), "broken": broken}


# --------------------------------------------------------------------------- spec facts

def _spans(spec: dict) -> list[tuple[str, int, int, int]]:
    from openpyxl.utils import column_index_from_string as ci
    fp = spec["fingerprint"]
    nums = [ci(c) for c in fp["header_cols"]]
    last = ci(spec["spans"]["last_col"])
    seen: dict[str, int] = {}
    out = []
    for i, lab in enumerate(fp["header_labels"]):
        seen[lab] = seen.get(lab, 0) + 1
        out.append((lab, seen[lab], nums[i], nums[i + 1] - 1 if i + 1 < len(nums) else last))
    return out


def _label_of(regex: str) -> str:
    m = re.match(r"^\^?([^\\(\[.*+?]+)", regex)
    return m.group(1).strip() if m else ""


def source_words(spec: dict, col: dict) -> str:
    src = col["source"]
    ordinal = {1: "first", 2: "second", 3: "third"}
    if "span" in src:
        lab = src["span"]
        n = src.get("occurrence", 1)
        same = sum(1 for x in spec["fingerprint"]["header_labels"] if x == lab)
        s = f"report column '{lab}'" if same == 1 else f"the {ordinal.get(n, n)} report column '{lab}'"
    else:
        rule = next(r for r in spec["rows"] for c in r.get("captures", []) if f"(?P<{src['field']}>" in c["regex"])
        cap = next(c for c in rule["captures"] if f"(?P<{src['field']}>" in c["regex"])
        lab = _label_of(cap["regex"])
        where = f" of each {rule['level']} block" if rule.get("level") else " (report header)"
        s = f"the '{lab}' line{where}" if lab else f"rule {rule['name']}"
    if col.get("fill_down"):
        s += f"; written on the first row of each {col['fill_down']} block and repeated on its other rows"
    return s


def excluded_rows(spec: dict) -> list[dict]:
    from openpyxl.utils import column_index_from_string as ci
    spans = _spans(spec)
    out_cols = (spec.get("output") or {}).get("columns", [])
    rules = {r["name"]: r for r in spec["rows"]}
    res = []
    for d in spec.get("dropped", []):
        for rn in d.get("covers", {}).get("rows", []):
            detect = None
            r = rules.get(rn)
            conds = (r["when"].get("all") if r and "all" in r["when"] else [r["when"]]) if r else []
            for c in conds:
                if "equals" in c and isinstance(c["equals"], str):
                    n = ci(c["col"])
                    span = next(((lab, occ) for lab, occ, lo, hi in spans if lo <= n <= hi), None)
                    oc = next((o for o in out_cols if span and o["source"].get("span") == span[0]
                               and o["source"].get("occurrence", 1) == span[1]), None)
                    if oc:
                        detect = {"column": oc["name"], "equals": c["equals"]}
                        break
            res.append({"name": rn, "reason": d["reason"], "detect": detect})
    return res


# --------------------------------------------------------------------------- template

def derive(cfg: dict, spec: dict, ours: list[Path], references: list[Path]) -> tuple[dict, dict]:
    """(EDL document, derivation report). `cfg`: name, client, report, represents, name_date_meaning,
    descriptions{col}, examples{col}, business[...], uniqueness_candidate[cols], name_example."""
    o = [read_csv(p) for p in ours]
    r = [read_csv(p) for p in references]
    allf = o + r
    header = o[0]["header"]
    problems = [f"{f['name']}: header differs" for f in allf if f["header"] != header]
    file_ev = {
        "files": {"ours": [f["name"] for f in o], "references": [f["name"] for f in r]},
        "rows": {"ours": sum(len(f["rows"]) for f in o), "references": sum(len(f["rows"]) for f in r)},
        "bom": collections.Counter(f["bom"] for f in allf),
        "line_endings": {"crlf": sum(f["crlf"] for f in allf), "lf_only": sum(f["lf_only"] for f in allf)},
        "final_newline": collections.Counter(f["final_newline"] for f in allf),
        "minimal_quoting": collections.Counter(f["minimal_quoting"] for f in allf),
        "blank_rows_inside": sum(f["blank_rows_inside"] for f in allf),
        "trailing_empty_rows": {f["name"]: f["trailing_empty_rows"] for f in allf if f["trailing_empty_rows"]},
    }
    if len(file_ev["bom"]) != 1:
        problems.append("BOM differs between files")
    if file_ev["line_endings"]["crlf"] and file_ev["line_endings"]["lf_only"]:
        problems.append("line endings are mixed")
    if False in file_ev["minimal_quoting"]:
        problems.append("some files are not minimally quoted")
    pat, date, why = name_pattern([f["name"] for f in allf])
    if date:
        date["meaning"] = cfg["name_date_meaning"]
    file_ev["name_pattern"] = why

    spec_cols = {c["name"]: c for c in spec["output"]["columns"]}
    columns, col_ev, local_values = [], {}, {}
    for i, h in enumerate(header):
        vals = [row[i] if i < len(row) else "" for f in allf for row in f["rows"]]
        col, ev = derive_column(h, vals)
        col["description"] = cfg["descriptions"][h]
        col["source"] = source_words(spec, spec_cols[h]) if h in spec_cols else "(not in the spec)"
        if h in cfg.get("examples", {}):
            col["example"] = cfg["examples"][h]
        if "_values" in col:
            local_values[h] = col.pop("_values")
            col["observed"]["allowed_values"]["values_file"] = f"local/{cfg['name']}.values.yaml"
        columns.append(_ordered(col))
        ev["type"] = col["type"]
        ev["shape"] = " ".join(x for x in (col.get("format_human"),
                                           f"`{col['observed']['pattern']['rule']}`" if col.get("observed", {}).get("pattern") else "") if x)
        col_ev[h] = ev

    excl = excluded_rows(spec)
    for x in excl:
        if x["detect"]:
            i = header.index(x["detect"]["column"])
            x_seen = sum(1 for f in allf for row in f["rows"] if row[i] == x["detect"]["equals"])
            col_ev.setdefault("_excluded", {})[x["name"]] = x_seen
    uq = uniqueness(allf, header, cfg["uniqueness_candidate"])

    doc = {
        "edl_schema_version": 1,
        "identity": {
            "name": cfg["name"], "client": cfg["client"], "report": cfg["report"], "version": 1, "status": "inferred",
            "source_of_truth": (f"inferred from the analysts' final CSVs ({', '.join(f['name'] for f in r)}) and our "
                                f"certified outputs of the same files ({file_ev['rows']['references']} + "
                                f"{file_ev['rows']['ours']} data rows)"),
            "confirmed_by": None, "confirmed_on": None},
        "output": {"granularity": "one_csv_per_source_file"},
        "file": {"name_pattern": pat, "name_example": cfg["name_example"], "name_date": date, "encoding": "utf-8",
                 "bom": next(iter(file_ev["bom"])),
                 "delimiter": ",", "line_ending": "lf" if file_ev["line_endings"]["lf_only"] and
                 not file_ev["line_endings"]["crlf"] else "crlf",
                 "final_newline": all(f["final_newline"] for f in allf), "quoting": "minimal", "header_row": True,
                 "blank_rows": "none", "padding": "none"},
        "columns": columns,
        "rows": {"represents": cfg["represents"], "excluded": excl},
        "checks": {"business": cfg["business"],
                   "uniqueness_key": {"columns": uq["columns"], "scope": "per_file"} if uq["holds"] else None},
    }
    if not uq["holds"]:
        doc["checks"]["uniqueness_note"] = (
            f"Candidate key {uq['columns']} does not hold: duplicates in {len(uq['broken'])} of {uq['files_tested']} "
            f"files ({sum(b['duplicate_rows'] for b in uq['broken'])} duplicate rows); no uniqueness key is enforced.")
    report = {"name": cfg["name"], "file": file_ev, "columns": col_ev, "uniqueness": uq, "problems": problems,
              "excluded_rows": excl, "local_values": local_values}
    return doc, report


def _ordered(col: dict) -> dict:
    order = ["name", "type", "format", "format_human", "required", "observed", "example", "description", "source"]
    return {k: col[k] for k in order if k in col}


# --------------------------------------------------------------------------- report (no values)

def report_md(rep: dict) -> str:
    f = rep["file"]
    L = [f"## {rep['name']}", "",
         f"Files: {len(f['files']['ours'])} of ours (certified) + {len(f['files']['references'])} analysts' references; "
         f"data rows: {f['rows']['ours']} + {f['rows']['references']}.", "",
         "| File rule | Derived | Evidence |", "|---|---|---|",
         f"| BOM | {'yes' if True in f['bom'] else 'no'} | {dict(f['bom'])} files |",
         f"| Line endings | {'CRLF' if f['line_endings']['crlf'] else 'LF'} | {f['line_endings']['crlf']} CRLF, "
         f"{f['line_endings']['lf_only']} LF-only line breaks |",
         f"| Final newline | {'yes' if all(f['final_newline']) else 'no'} | {dict(f['final_newline'])} files |",
         f"| Quoting | minimal | re-serialised identical: {dict(f['minimal_quoting'])} (None = padded file, not compared) |",
         f"| Blank rows | none | {f['blank_rows_inside']} blank rows inside data |",
         f"| Padding | none | trailing empty rows only in: {f['trailing_empty_rows'] or 'no file'} (reference padding is not part of the EDL, Q18) |",
         f"| File name | pattern | {f['name_pattern']} |", "",
         "| Column | Type | Format / pattern | Required | Values | Distinct | Structural (fails) | Observed (warns until confirmed) |",
         "|---|---|---|---|---|---|---|---|"]
    for name, ev in rep["columns"].items():
        if name.startswith("_"):
            continue
        L.append(f"| {name} | {ev['type']} | {ev['shape'].replace('|', '&#124;')} | {'yes' if ev['empty'] == 0 else 'no'} | "
                 f"{ev['values']} | {ev['distinct']} | {ev['structural']} | {ev['observed'].replace('|', '&#124;')} |")
    u = rep["uniqueness"]
    L += ["", f"Uniqueness key candidate {u['columns']} (per file): "
          + ("**holds** on all " + str(u["files_tested"]) + " files." if u["holds"] else
             "**does not hold**: " + "; ".join(f"{b['file']}: {b['duplicate_rows']} duplicate rows over "
                                                f"{b['keys_repeated']} repeated keys" for b in u["broken"]))]
    ex = rep["columns"].get("_excluded", {})
    for x in rep["excluded_rows"]:
        d = x["detect"]
        L.append(f"- Excluded row type `{x['name']}`: " + (
            f"detectable in the CSV ({d['column']} = fixed marker); seen {ex.get(x['name'], 0)} times in the data."
            if d else "cannot appear in the CSV by construction (no detection rule)."))
    if rep["problems"]:
        L += ["", "**Problems:** " + "; ".join(rep["problems"])]
    return "\n".join(L) + "\n"
