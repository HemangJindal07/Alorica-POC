"""
The client EDL workbook: ONE canonical .xlsx format for an EDL template, used both ways.

- `write(edl_doc, path)` is what `cli edl-export` writes (to send to the client for confirmation);
- `read(path)` turns such a workbook back into an EDL document (`cli edl-import`, src/builder/edl_import.py).

Documented in docs/edl/workbook_format.md. Six sheets: About, Columns, File rules, Row rules, Checks, Record
handling. Every sheet is a plain table, header in row 1 (About may leave its header out). In About, File rules,
Row rules and Record handling the first column holds a fixed label (the key); in Columns and Checks each row is one
column / one check. Columns headed "... (generated)" are plain words for people and are ignored on import.

`read` never guesses. It returns (doc, errors, open_items):
- errors: the workbook cannot be read as this format (a missing sheet or header column, an unknown column type, a
  duplicate or empty column name). Nothing may be written.
- open_items: what it could not translate (a label, column or value that is not part of the format, i.e. free text;
  an unknown check kind; a missing required field). The field is left out of the document, and the item names it
  ("field": a path such as columns/2/description) when a required one is missing.

Allowed-value lists are never in the workbook (only their local file name and count), exactly as in the template.
"""

from __future__ import annotations

import json
from pathlib import Path

FORMAT_ID = "client EDL workbook v1"
SHEETS = ("About", "Columns", "File rules", "Row rules", "Checks", "Record handling")

TYPES = ("text", "date", "time", "number", "id")
CHECK_KINDS = ("block_totals", "row_sum", "time_order", "text_totals", "distinct_keys", "required_fields",
               "report_date_consistency")
ON_VIOLATION = ("warn", "fail")
GRANULARITY = ("one_csv_per_source_file", "merged_per_period")
YES, NO = ("yes", "true", "y"), ("no", "false", "n")

# About: label -> what it holds (the label is the key)
ABOUT = (
    ("Format", f"always '{FORMAT_ID}'"),
    ("EDL name", "the template name (lower case, digits, _)"),
    ("Client", "the client the template belongs to"),
    ("Clients", "the clients whose layouts may write this format, one per line (empty: only Client)"),
    ("Report", "the report this is the target CSV of"),
    ("EDL version", "a whole number, 1 or more"),
    ("Status", "inferred or confirmed (set on import: confirmed only with --confirmed-by)"),
    ("Confirmed by", "who confirmed it (set on import)"),
    ("Confirmed on", "YYYY-MM-DD (set on import)"),
    ("Source of truth", "what the template was derived from"),
    ("Output", "one_csv_per_source_file or merged_per_period"),
    ("Mapping table", "mapping tables (<name>.csv next to this workbook) used by the columns, one per line"),
    ("Derivation", "optional: how the template was derived (counts only), as JSON"),
)

COLUMNS = (
    "#", "EDL column", "Type", "Format", "Required", "Source in the report", "Example", "Description",
    "Format (as written)", "Decimals", "Rounding", "Case", "Mapping table",
    "Observed pattern", "Observed pattern (words)", "Observed pattern: on violation",
    "Observed number: min", "Observed number: max", "Observed number: max characters",
    "Observed number: max decimals", "Observed number: on violation",
    "Allowed values: file", "Allowed values: count", "Allowed values: on violation",
    "Must be (generated)",
)
COLUMNS_REQUIRED = ("EDL column", "Type", "Required")

# File rules: Rule label -> EDL file key
FILE = (
    ("File name pattern", "name_pattern"),
    ("File name example", "name_example"),
    ("File name date rule", "file_name_rule"),
    ("Date in file name: group", "name_date_group"),
    ("Date in file name: format", "name_date_format"),
    ("Date in file name: meaning", "name_date_meaning"),
    ("Encoding", "encoding"),
    ("Byte order mark", "bom"),
    ("Delimiter", "delimiter"),
    ("Line endings", "line_ending"),
    ("Final newline", "final_newline"),
    ("Quoting", "quoting"),
    ("Header row", "header_row"),
    ("Blank rows", "blank_rows"),
    ("Padding", "padding"),
)
FILE_REQUIRED = ("name_pattern", "encoding", "bom", "delimiter", "line_ending", "final_newline", "quoting",
                 "header_row", "blank_rows", "padding")
FILE_BOOL = ("bom", "final_newline", "header_row")
FILE_ENUM = {"file_name_rule": ("warn", "strict"), "encoding": ("utf-8",), "delimiter": (",",),
             "line_ending": ("crlf", "lf"), "quoting": ("minimal",), "blank_rows": ("none",), "padding": ("none",)}
FILE_HELP = {"name_pattern": "regular expression the whole file name matches", "name_example": "synthetic",
             "file_name_rule": "warn or strict", "name_date_group": "named group of the pattern",
             "name_date_format": "strptime, e.g. %Y%m%d", "encoding": "utf-8", "bom": "yes or no", "delimiter": ",",
             "line_ending": "crlf or lf", "final_newline": "yes or no", "quoting": "minimal",
             "header_row": "yes or no", "blank_rows": "none", "padding": "none"}

ROWS = ("Rule", "Value", "Name", "Detect column", "Detect equals")
ROW_REPRESENTS, ROW_EXCLUDED = "One output row", "Leave out"

CHECKS = ("Check", "Rule", "Kind", "Columns", "Scope", "Tolerance")

# Record handling: Topic label -> key
RECORDS = (
    ("Bad single records", "on_invalid_record", "fail_file or quarantine"),
    ("Maximum share of bad records", "max_exception_share", "with quarantine: a number from 0 to 1, e.g. 0.05"),
    ("Release", "cleansing_approval", "automatic or per_file"),
)


# ---------------------------------------------------------------------------------------------------------- write

def _yn(v: bool) -> str:
    return "yes" if v else "no"


def _must_be(c: dict) -> str:
    if c["type"] in ("date", "time"):
        return f"a real {c['type']} in {c.get('format_human') or c.get('format', '?')}"
    s = {"number": "a number", "id": "text (an identifier)", "text": "text"}[c["type"]]
    if c.get("decimals") is not None:
        s = f"a plain decimal with exactly {c['decimals']} decimal(s)"
    if c.get("rounding"):
        s += f", rounded {c['rounding'].replace('_', ' ')}"
    if c.get("case"):
        s += f", in {c['case']} case"
    return s


def rows_for(doc: dict) -> dict[str, list[tuple]]:
    """The six tables (header first) of an EDL document, as plain values."""
    i, f = doc["identity"], doc["file"]
    tables = sorted({c["mapping_table"] for c in doc["columns"] if c.get("mapping_table")})
    vals = {"Format": FORMAT_ID, "EDL name": i["name"], "Client": i["client"],
            "Clients": "\n".join(i["clients"]) if i.get("clients") else None, "Report": i["report"],
            "EDL version": i["version"], "Status": i["status"], "Confirmed by": i["confirmed_by"],
            "Confirmed on": i["confirmed_on"], "Source of truth": i["source_of_truth"],
            "Output": doc["output"]["granularity"],
            "Mapping table": "\n".join(f"{t}.csv" for t in tables) or None,
            "Derivation": json.dumps(doc["derivation"], ensure_ascii=False) if "derivation" in doc else None}
    about = [("Field", "Value", "What it holds (generated)")] + [(k, vals[k], what) for k, what in ABOUT]

    cols = [COLUMNS]
    for n, c in enumerate(doc["columns"], 1):
        o = c.get("observed", {})
        pat, num, av = o.get("pattern"), o.get("number"), o.get("allowed_values")
        nr = (num or {}).get("rule", {})
        cols.append((n, c["name"], c["type"], c.get("format"), _yn(c["required"]), c["source"], c.get("example"),
                     c["description"], c.get("format_human"), c.get("decimals"), c.get("rounding"), c.get("case"),
                     f"{c['mapping_table']}.csv" if c.get("mapping_table") else None,
                     pat["rule"] if pat else None, (pat or {}).get("words"), (pat or {}).get("on_violation"),
                     nr.get("min"), nr.get("max"), nr.get("max_chars"), nr.get("max_decimals"),
                     num["on_violation"] if num else None,
                     av["values_file"] if av else None, av["count"] if av else None,
                     av["on_violation"] if av else None, _must_be(c)))

    nd = f["name_date"] or {}
    fv = {**f, "name_date_group": nd.get("group"), "name_date_format": nd.get("format"),
          "name_date_meaning": nd.get("meaning")}
    files = [("Rule", "Value", "Allowed (generated)")]
    for label, k in FILE:
        v = fv.get(k)
        files.append((label, _yn(v) if k in FILE_BOOL and v is not None else v, FILE_HELP.get(k, "")))

    rows = [ROWS, (ROW_REPRESENTS, doc["rows"]["represents"], None, None, None)]
    for x in doc["rows"]["excluded"]:
        d = x["detect"] or {}
        rows.append((ROW_EXCLUDED, x["reason"], x["name"], d.get("column"), d.get("equals")))

    chk = [CHECKS]
    for b in doc["checks"]["business"]:
        chk.append((b["name"], b["description"], b["spec_check_kind"], None, None, b.get("tolerance")))
    uk = doc["checks"]["uniqueness_key"]
    if uk:
        chk.append(("Uniqueness", None, "uniqueness_key", "\n".join(uk["columns"]), uk["scope"], None))
    if "uniqueness_note" in doc["checks"]:
        chk.append(("Uniqueness note", doc["checks"]["uniqueness_note"], "uniqueness_note", None, None, None))

    r, cl = doc.get("records") or {}, doc.get("cleansing") or {}
    rv = {"on_invalid_record": r.get("on_invalid_record"), "max_exception_share": r.get("max_exception_share"),
          "cleansing_approval": cl.get("approval")}
    rec = [("Topic", "Rule", "Allowed (generated)")] + [(label, rv[k], allowed) for label, k, allowed in RECORDS]
    return {"About": about, "Columns": cols, "File rules": files, "Row rules": rows, "Checks": chk,
            "Record handling": rec}


def write(doc: dict, path: Path) -> Path:
    """Write the canonical client EDL workbook. Every value is written as the EDL holds it (text stays text)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    bold, fill = Font(bold=True), PatternFill("solid", fgColor="DDEBF7")
    wb = Workbook()
    wb.remove(wb.active)
    for name, table in rows_for(doc).items():
        ws = wb.create_sheet(name)
        for r, row in enumerate(table, 1):
            for j, v in enumerate(row, 1):
                if v is None:
                    continue
                c = ws.cell(r, j)
                c.value = v
                if isinstance(v, str):
                    c.data_type = "s"                  # never a formula, even if it starts with '='
                c.alignment = Alignment(wrap_text=True, vertical="top")
                if r == 1:
                    c.font, c.fill = bold, fill
        ws.freeze_panes = "A2"
        for j in range(1, len(table[0]) + 1):
            ws.column_dimensions[ws.cell(1, j).column_letter].width = 18 if name == "Columns" else 40
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


# ---------------------------------------------------------------------------------------------------------- read

class _Reader:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.open: list[dict] = []

    def item(self, where: str, item: str, field: str | None = None) -> None:
        x = {"where": where, "item": item}
        if field:
            x["field"] = field
        self.open.append(x)


def _cell(v):
    """A cell value as the EDL holds it (spaces kept); None for an empty cell."""
    if v is None:
        return None
    if isinstance(v, str):
        return v if v.strip() != "" else None
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _text(v) -> str | None:
    v = _cell(v)
    if v is None:
        return None
    if isinstance(v, bool):
        return "yes" if v else "no"
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return str(v)


def _label(v) -> str:
    return (_text(v) or "").strip()


def _short(v, n: int = 80) -> str:
    t = _text(v) or ""
    return repr(t if len(t) <= n else t[:n] + "...")


def _table(ws, rd: _Reader, required: tuple[str, ...], known: tuple[str, ...], headless: bool = False):
    """[(excel row, {header: value})] of one sheet. Unknown non-empty columns become open items (one per value).
    headless: the sheet may leave its header out (its first `len(required)` columns are then those headers)."""
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        rd.errors.append(f"sheet {ws.title!r} is empty (needs the header row {list(required)})")
        return None
    head = [_label(h) for h in rows[0]]
    first = 2
    if headless and not all(h in head for h in required):
        head, first = list(required) + [""] * max(0, len(rows[0]) - len(required)), 1
    miss = [h for h in required if h not in head]
    if miss:
        rd.errors.append(f"sheet {ws.title!r}: missing header column(s) {miss} (found {[h for h in head if h]})")
        return None
    dup = sorted({h for h in head if h and head.count(h) > 1})
    if dup:
        rd.errors.append(f"sheet {ws.title!r}: header column(s) {dup} appear more than once")
        return None
    out = []
    for r, row in enumerate(rows[first - 1:] if first == 1 else rows[1:], first):
        d = {head[j]: row[j] for j in range(min(len(head), len(row))) if head[j]}
        if all(_cell(v) is None for v in row):
            continue
        out.append((r, d))
        for h, v in d.items():
            if h not in known and not h.endswith("(generated)") and _cell(v) is not None:
                key = _label(d.get(required[0])) or f"row {r}"
                rd.item(f"{ws.title}!{key}", f"{h}: {_short(v)} is not part of the format (free text; translate it "
                                             "by hand)")
    return out


def _yesno(v, rd, where, field):
    t = _label(v).lower()
    if t in YES:
        return True
    if t in NO:
        return False
    rd.item(where, f"{'missing' if not t else _short(v)}: needs yes or no", field)
    return None


def _word(v, allowed, rd, where, field, required=True):
    t = _text(v)
    if t is None:
        if required:
            rd.item(where, f"missing: needs one of {list(allowed)}", field)
        return None
    if t.strip() in allowed:
        return t.strip()
    rd.item(where, f"{_short(v)} is not one of {list(allowed)} (free text; translate it by hand)", field)
    return None


def _int(v, rd, where, field, required=False, minimum=None):
    v = _cell(v)
    if v is None:
        if required:
            rd.item(where, "missing: needs a whole number", field)
        return None
    if isinstance(v, str):
        try:
            v = int(v.strip())
        except ValueError:
            rd.item(where, f"{_short(v)} is not a whole number", field)
            return None
    if isinstance(v, bool) or not isinstance(v, int) or (minimum is not None and v < minimum):
        rd.item(where, f"{v!r} is not a whole number" + (f" >= {minimum}" if minimum is not None else ""), field)
        return None
    return v


def _num(v, rd, where, field):
    v = _cell(v)
    if v is None:
        return None
    if isinstance(v, str):
        try:
            f = float(v.strip())
            v = int(f) if f.is_integer() and "." not in v else f
        except ValueError:
            rd.item(where, f"{_short(v)} is not a number", field)
            return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        rd.item(where, f"{v!r} is not a number", field)
        return None
    return v


def _onv(v, rd, where, field):
    """on_violation: empty = null (inferred template: a warning), else warn or fail."""
    t = _text(v)
    if t is None:
        return None
    if t.strip() in ON_VIOLATION:
        return t.strip()
    rd.item(where, f"{_short(v)} is not warn or fail", field)
    return None


def _keyed(ws, rd, head: tuple[str, str], labels: dict[str, str], known_extra=()) -> dict[str, object]:
    """{key: value} of a label/value sheet; unknown labels become open items."""
    rows = _table(ws, rd, head, head + tuple(known_extra), headless=ws.title == "About")
    if rows is None:
        return {}
    out: dict[str, object] = {}
    for r, d in rows:
        lab = _label(d.get(head[0]))
        if lab in labels:
            if labels[lab] in out:
                rd.item(f"{ws.title}!{lab}", "given twice: the second one was not imported")
            else:
                out[labels[lab]] = d.get(head[1])
        else:
            rd.item(f"{ws.title}!{lab or f'row {r}'}", f"{_short(d.get(head[1]))} is not part of the format (free "
                                                       "text; translate it by hand)")
    return out


def read(path: Path) -> tuple[dict, list[str], list[dict]]:
    """(EDL document, errors, open items) of a client EDL workbook. identity.name/client/status/confirmed_* are
    as the workbook says; the importer sets them from its own arguments."""
    from openpyxl import load_workbook

    rd = _Reader()
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as exc:                                           # noqa: BLE001 - any unreadable file
        return {}, [f"cannot open {Path(path).name} as an .xlsx workbook ({type(exc).__name__})"], []
    missing = [s for s in SHEETS if s not in wb.sheetnames]
    if missing:
        rd.errors.append(f"missing sheet(s) {missing} (a client EDL workbook has {list(SHEETS)})")
    for s in wb.sheetnames:
        if s not in SHEETS:
            rd.item(f"sheet {s!r}", "sheet is not part of the format: not imported")
    sheet = {s: wb[s] for s in SHEETS if s in wb.sheetnames}
    doc: dict = {"edl_schema_version": 1}

    # ------------------------------------------------------------------ About
    a = _keyed(sheet["About"], rd, ("Field", "Value"), {k: k for k, _ in ABOUT}) if "About" in sheet else {}
    if "About" in sheet and _label(a.get("Format")) != FORMAT_ID:
        rd.item("About!Format", f"the workbook does not say Format = {FORMAT_ID!r}; read as that format anyway")
    ident = {"name": _text(a.get("EDL name")), "client": _text(a.get("Client"))}
    for k, label in (("report", "Report"), ("source_of_truth", "Source of truth")):
        v = _text(a.get(label))
        if v is None:
            rd.item(f"About!{label}", "missing", f"identity/{k}")
        else:
            ident[k] = v
    v = _int(a.get("EDL version"), rd, "About!EDL version", "identity/version", required=True, minimum=1)
    if v is not None:
        ident["version"] = v
    ident.update(status=_text(a.get("Status")), confirmed_by=_text(a.get("Confirmed by")),
                 confirmed_on=_text(a.get("Confirmed on")))
    cl = _text(a.get("Clients"))
    if cl:
        ident["clients"] = [x.strip() for x in cl.splitlines() if x.strip()]
    doc["identity"] = ident
    g = _word(a.get("Output"), GRANULARITY, rd, "About!Output", "output/granularity")
    doc["output"] = {"granularity": g} if g else {}
    about_tables = [x.strip() for x in (_text(a.get("Mapping table")) or "").splitlines() if x.strip()]
    if _text(a.get("Derivation")):
        try:
            doc["derivation"] = json.loads(_text(a.get("Derivation")))
        except ValueError:
            rd.item("About!Derivation", "not valid JSON: not imported")

    # ------------------------------------------------------------------ File rules
    file: dict = {}
    if "File rules" in sheet:
        seen = _keyed(sheet["File rules"], rd, ("Rule", "Value"), {lab: k for lab, k in FILE})
        label_of = {k: lab for lab, k in FILE}
        for _, k in FILE:
            if k.startswith("name_date_"):
                continue
            where, field, v = f"File rules!{label_of[k]}", f"file/{k}", seen.get(k)
            if k in FILE_BOOL:
                x = _yesno(v, rd, where, field)
            elif k in FILE_ENUM:
                x = _word(v, FILE_ENUM[k], rd, where, field, required=k in FILE_REQUIRED)
            else:
                x = _text(v)
                if x is None and k in FILE_REQUIRED:
                    rd.item(where, "missing", field)
            if x is not None:
                file[k] = x
        nd = [_text(seen.get(f"name_date_{p}")) for p in ("group", "format", "meaning")]
        if all(x is None for x in nd):
            file["name_date"] = None
        elif all(x is not None for x in nd):
            file["name_date"] = dict(zip(("group", "format", "meaning"), nd))
        else:
            rd.item("File rules!Date in file name", "needs group, format and meaning (or none of them)",
                    "file/name_date")
        order = ["name_pattern", "name_example", "file_name_rule", "name_date"] + \
            [k for _, k in FILE if k not in ("name_pattern", "name_example", "file_name_rule")
             and not k.startswith("name_date_")]
        file = {k: file[k] for k in order if k in file}
    doc["file"] = file

    # ------------------------------------------------------------------ Columns
    cols: list[dict] = []
    if "Columns" in sheet:
        rows = _table(sheet["Columns"], rd, COLUMNS_REQUIRED, COLUMNS)
        names: list[str] = []
        for r, d in rows or []:
            name = _text(d.get("EDL column"))
            if name is None:
                rd.errors.append(f"Columns!row {r}: a column without a name")
                continue
            where = f"Columns!{name}"
            if name in names:
                rd.errors.append(f"Columns: duplicate column {name!r}")
                continue
            names.append(name)
            i = len(cols)
            typ = _label(d.get("Type"))
            c: dict = {"name": name}
            if typ in TYPES:
                c["type"] = typ
            else:
                rd.errors.append(f"{where}: unknown type {_text(d.get('Type'))!r} (one of {list(TYPES)})")
            fmt = _text(d.get("Format"))
            if fmt is not None:
                if typ in ("date", "time") and "%" in fmt:
                    c["format"] = fmt
                elif typ in ("date", "time"):
                    rd.item(where, f"Format {_short(fmt)} is not a strptime format (e.g. %Y-%m-%d); translate it",
                            f"columns/{i}/format")
                else:
                    rd.item(where, f"Format {_short(fmt)}: a format is only for date and time columns (free text; "
                                   "translate it into Case, Decimals or an observed pattern by hand)")
            elif typ in ("date", "time"):
                rd.item(where, f"a {typ} column needs Format (strptime, e.g. %Y-%m-%d)", f"columns/{i}/format")
            if _text(d.get("Format (as written)")) is not None:
                c["format_human"] = _text(d.get("Format (as written)"))
            req = _yesno(d.get("Required"), rd, where, f"columns/{i}/required")
            if req is not None:
                c["required"] = req
            obs: dict = {}
            prule = _text(d.get("Observed pattern"))
            if prule is not None:
                p = {"rule": prule}
                if _text(d.get("Observed pattern (words)")) is not None:
                    p["words"] = _text(d.get("Observed pattern (words)"))
                p["on_violation"] = _onv(d.get("Observed pattern: on violation"), rd, where,
                                         f"columns/{i}/observed/pattern/on_violation")
                obs["pattern"] = p
            nrule = {}
            for k, h in (("min", "Observed number: min"), ("max", "Observed number: max")):
                x = _num(d.get(h), rd, where, f"columns/{i}/observed/number/rule/{k}")
                if x is not None:
                    nrule[k] = x
            for k, h in (("max_chars", "Observed number: max characters"),
                         ("max_decimals", "Observed number: max decimals")):
                x = _int(d.get(h), rd, where, f"columns/{i}/observed/number/rule/{k}", minimum=0)
                if x is not None:
                    nrule[k] = x
            nonv = _cell(d.get("Observed number: on violation"))
            if nrule or nonv is not None:
                obs["number"] = {"rule": nrule, "on_violation": _onv(nonv, rd, where,
                                                                     f"columns/{i}/observed/number/on_violation")}
            avf = _text(d.get("Allowed values: file"))
            if avf is not None:
                cnt = _int(d.get("Allowed values: count"), rd, where, f"columns/{i}/observed/allowed_values/count",
                           required=True, minimum=0)
                av = {"values_file": avf}
                if cnt is not None:
                    av["count"] = cnt
                av["on_violation"] = _onv(d.get("Allowed values: on violation"), rd, where,
                                          f"columns/{i}/observed/allowed_values/on_violation")
                obs["allowed_values"] = av
            elif _cell(d.get("Allowed values: count")) is not None:
                rd.item(where, "Allowed values: a count without a file: not imported")
            if obs:
                c["observed"] = {k: obs[k] for k in ("pattern", "number", "allowed_values") if k in obs}
            dec = _int(d.get("Decimals"), rd, where, f"columns/{i}/decimals", minimum=0)
            if dec is not None:
                c["decimals"] = dec
            rnd = _word(d.get("Rounding"), ("half_up", "half_even", "half_ceiling"), rd, where,
                        f"columns/{i}/rounding", required=False)
            if rnd:
                c["rounding"] = rnd
            case = _word(d.get("Case"), ("upper", "lower"), rd, where, f"columns/{i}/case", required=False)
            if case:
                c["case"] = case
            mt = _text(d.get("Mapping table"))
            if mt is not None:
                mt = mt.strip()
                c["mapping_table"] = mt[:-4] if mt.lower().endswith(".csv") else mt
            if _text(d.get("Example")) is not None:
                c["example"] = _text(d.get("Example"))
            for k, h in (("description", "Description"), ("source", "Source in the report")):
                v = _text(d.get(h))
                if v is None:
                    rd.item(where, f"{h}: missing", f"columns/{i}/{k}")
                else:
                    c[k] = v
            cols.append(c)
        if rows is not None and not rows:
            rd.errors.append("sheet 'Columns' has no columns")
    doc["columns"] = cols
    used = {c["mapping_table"] for c in cols if c.get("mapping_table")}
    for t in about_tables:
        stem = t[:-4] if t.lower().endswith(".csv") else t
        if stem not in used:
            rd.item("About!Mapping table", f"{t}: no column names it in 'Mapping table'; say which column uses it")
    doc["_mapping_tables"] = sorted(used | {t[:-4] if t.lower().endswith(".csv") else t for t in about_tables})

    # ------------------------------------------------------------------ Row rules
    rws: dict = {"excluded": []}
    if "Row rules" in sheet:
        for r, d in _table(sheet["Row rules"], rd, ("Rule", "Value"), ROWS) or []:
            kind, where = _label(d.get("Rule")), f"Row rules!{_label(d.get('Rule')) or f'row {r}'}"
            if kind == ROW_REPRESENTS:
                if "represents" in rws:
                    rd.item(where, "given twice: the second one was not imported")
                elif _text(d.get("Value")) is None:
                    rd.item(where, "missing", "rows/represents")
                else:
                    rws["represents"] = _text(d.get("Value"))
            elif kind == ROW_EXCLUDED:
                name, reason = _text(d.get("Name")), _text(d.get("Value"))
                dc, de = _text(d.get("Detect column")), _text(d.get("Detect equals"))
                if name is None or reason is None:
                    rd.item(where, f"{_short(reason)}: a left-out row needs Name and Value (the reason); not imported")
                    continue
                if (dc is None) != (de is None):
                    rd.item(where, f"{name}: Detect column and Detect equals go together (or both empty); not imported")
                    continue
                rws["excluded"].append({"name": name, "reason": reason,
                                        "detect": {"column": dc, "equals": de} if dc is not None else None})
            else:
                rd.item(where, f"{_short(d.get('Value'))} is not part of the format (rules are {ROW_REPRESENTS!r} "
                               f"and {ROW_EXCLUDED!r}; free text, translate it by hand)")
        if "represents" not in rws and not any(x.get("field") == "rows/represents" for x in rd.open):
            rd.item(f"Row rules!{ROW_REPRESENTS}", "missing (what one output row is)", "rows/represents")
    doc["rows"] = {k: rws[k] for k in ("represents", "excluded") if k in rws}

    # ------------------------------------------------------------------ Checks
    chk: dict = {"business": [], "uniqueness_key": None}
    if "Checks" in sheet:
        for r, d in _table(sheet["Checks"], rd, ("Check", "Rule"), CHECKS) or []:
            kind, name, desc = _label(d.get("Kind")), _text(d.get("Check")), _text(d.get("Rule"))
            where = f"Checks!{name or f'row {r}'}"
            if kind in CHECK_KINDS:
                if name is None or desc is None:
                    rd.item(where, f"check of kind {kind}: needs Check (name) and Rule; not imported")
                    continue
                b = {"name": name, "description": desc, "spec_check_kind": kind}
                tol = _num(d.get("Tolerance"), rd, where, f"checks/{name}/tolerance")
                if tol is not None:
                    if tol <= 0:
                        rd.item(where, f"Tolerance {tol} must be greater than 0", f"checks/{name}/tolerance")
                    else:
                        b["tolerance"] = tol
                chk["business"].append(b)
            elif kind == "uniqueness_key":
                cs = [x.strip() for x in (_text(d.get("Columns")) or "").splitlines() if x.strip()]
                sc = _word(d.get("Scope"), ("per_file",), rd, where, "checks/uniqueness_key/scope")
                if not cs:
                    rd.item(where, "uniqueness_key: no Columns (one per line)", "checks/uniqueness_key")
                if not cs or not sc:
                    chk.pop("uniqueness_key", None)
                else:
                    chk["uniqueness_key"] = {"columns": cs, "scope": sc}
            elif kind == "uniqueness_note":
                if desc is not None:
                    chk["uniqueness_note"] = desc
            else:
                rd.item(where, f"{_short(desc)}: " + (f"unknown check kind {kind!r}" if kind else "no check kind") +
                        f" (one of {list(CHECK_KINDS)}, uniqueness_key, uniqueness_note); not imported")
    doc["checks"] = chk

    # ------------------------------------------------------------------ Record handling
    if "Record handling" in sheet:
        seen = _keyed(sheet["Record handling"], rd, ("Topic", "Rule"), {lab: k for lab, k, _ in RECORDS})
        oir = _word(seen.get("on_invalid_record"), ("fail_file", "quarantine"), rd,
                    "Record handling!Bad single records", "records/on_invalid_record", required=False)
        share = _num(seen.get("max_exception_share"), rd, "Record handling!Maximum share of bad records",
                     "records/max_exception_share")
        if oir:
            doc["records"] = {"on_invalid_record": oir}
            if share is not None:
                doc["records"]["max_exception_share"] = share
            elif oir == "quarantine":
                rd.item("Record handling!Maximum share of bad records", "quarantine needs a maximum share (0 to 1)",
                        "records/max_exception_share")
        elif share is not None:
            rd.item("Record handling!Maximum share of bad records", "a share without 'Bad single records': not "
                                                                    "imported")
        ca = _word(seen.get("cleansing_approval"), ("automatic", "per_file"), rd, "Record handling!Release",
                   "cleansing/approval", required=False)
        if ca:
            doc["cleansing"] = {"approval": ca}
    return doc, rd.errors, rd.open
