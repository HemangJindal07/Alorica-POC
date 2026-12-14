"""
Rule book of a layout, per client: everything the converter and the validator do with one report, in plain words.

Sections:
- overview: layout, version, status, approval, clients, EDL link and versions, cleansing approval mode;
- recognition: report title, column headings and their columns, column spans, file names, what happens when the
  file does not look like this (needs_layout with the header diff, leftover cells fail);
- rows: every row rule in order (first match wins): condition, kind, what it captures, what happens to it;
- columns: Excel → EDL, one line per CSV column: source (span with its columns, or captured field with its rule),
  fill-down, conversion, validation, and the EDL's type, format and observed rules;
- conversions: every conversion step per column in words (mapping tables by name, version and size only);
- dropped: what is read but deliberately not written, with its reason (layout `dropped:` and EDL excluded rows);
- checks: layout checks, EDL business checks, uniqueness key;
- output: CSV file name and format.

No client values: reference file names, EDL examples and source-of-truth notes, allowed-value lists and mapping
table contents are left out (lists are given by count). Export: Markdown and .xlsx (one sheet per section).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from openpyxl.utils import get_column_letter

KIND_WORDS = {
    "noise": "ignored (empty or boilerplate line)",
    "report_title": "report structure: title",
    "column_header": "report structure: column headings",
    "section_start": "report structure: section start",
    "totals": "report structure: totals line (used by checks)",
    "report_field": "report field(s), captured once",
    "block_start": "starts a block",
    "block_field": "block field(s)",
    "exclude": "excluded row (not written)",
    "data": "data row: one CSV row",
}
TEXT_STEP_WORDS = {"trim": "trim spaces at both ends", "collapse_spaces": "collapse runs of spaces to one",
                   "upper": "UPPER CASE", "lower": "lower case", "title": "Title Case"}
_FMT = {"%Y": "YYYY", "%y": "YY", "%m": "MM", "%d": "DD", "%H": "HH", "%I": "hh", "%M": "mm", "%S": "ss",
        "%p": "AM/PM", "%b": "Mon", "%B": "Month", "%j": "day-of-year", "%f": "micro"}
CHECK_WORDS = {
    "block_totals": "per {level} block, the rows add up to the block's totals line ({totals_rule}) for {sum}"
                    "{incl} (tolerance {tolerance})",
    "row_sum": "on every data row, {terms_plus} = {total} (tolerance {tolerance})",
    "text_totals": "the report's text totals agree with the rows",
    "time_order": "{start} ≤ {end} on every row{overnight}; equal times: {on_equal}",
    "distinct_keys": "every {level} block appears once (the same key in two separate blocks fails)",
    "required_fields": "these values are never empty: {fields}",
    "report_date_consistency": "every section states the same report period ({range_from} – {range_to}), every "
                               "row's {data_date} lies inside it, and the file-name date is inside it",
}


def human_format(f: str) -> str:
    for k, v in _FMT.items():
        f = f.replace(k, v)
    return f


def cond_words(cond: dict) -> str:
    if cond.get("blank"):
        return "the row is empty"
    if cond.get("matches_header"):
        return "the row holds exactly the column headings, in their columns"
    if "all" in cond:
        return " and ".join(cond_words(c) for c in cond["all"])
    col = cond["col"]
    bits = []
    t = cond.get("type")
    if t:
        bits.append(f"{col} is empty" if t == "empty" else f"{col} is {'a' if t != 'text' else ''} {t}".replace("  ", " "))
    if "equals" in cond:
        bits.append(f"{col} = {cond['equals']!r}")
    if "regex" in cond:
        bits.append(f"{col} matches `{cond['regex']}`")
    return " and ".join(bits) or f"{col} (any)"


def step_words(st: object, tables: dict) -> str:
    if isinstance(st, str):
        return TEXT_STEP_WORDS.get(st, st)
    if "date" in st:
        o = st["date"]
        src = [human_format(f) for f in o.get("input", [])]
        s = "date: read " + (" or ".join(src) if src else "")
        if o.get("excel_date"):
            s += (" or " if src else "") + "a real Excel date"
        return s + f"; write {human_format(o['output'])} (a value two formats read differently is refused)"
    if "number" in st:
        o = st["number"]
        bits = [f"{o['decimals']} decimal(s)" if o.get("decimals") is not None else "as many decimals as given"]
        if o.get("rounding"):
            bits.append(f"rounding {o['rounding'].replace('_', ' ')}")
        if o.get("currency"):
            bits.append(f"currency sign(s) {o['currency']} removed")
        if o.get("thousands"):
            bits.append(f"thousands separator {o['thousands']!r} removed")
        if o.get("parentheses_negative"):
            bits.append("(x) = negative")
        return "number: plain decimal, " + ", ".join(bits)
    if "map" in st:
        o = st["map"]
        t = tables.get(o["table"])
        size = f", {t.rows} rows" if t is not None else ""
        key = f"; key compared after {', '.join(o['key'])}" if o.get("key") else ""
        return (f"map through table {o['table']} v{o.get('version')}{size} (contents kept in the mappings folder)"
                f"{key}; a value not in the table: {o.get('on_unmapped', 'fail')}")
    return str(st)


def _convert_steps(col: dict, chain) -> list[str]:
    c = col.get("convert", "passthrough")
    if chain is not None:
        src = f" ({chain.source})" if chain.source != "inline" else ""
        return [f"{i}. {step_words(s, chain.tables)}" + (src if i == 1 else "") for i, s in enumerate(chain.steps, 1)]
    if c == "passthrough":
        return ["as written in the source (no change; a number must be a whole number, else the file fails)"]
    if isinstance(c, dict) and "excel_general" in c:
        return [f"number as Excel shows it in General format (at most {c['excel_general']['max_chars']} characters); "
                "a value outside the verified range fails the file"]
    if isinstance(c, dict) and "strftime" in c:
        return [f"real Excel date/time written as {human_format(c['strftime'])}"]
    return [str(c)]


def _validate_words(v: dict) -> str:
    bits = []
    if v.get("required"):
        bits.append("required")
    if v.get("strptime"):
        bits.append(f"must read as {human_format(v['strptime'])}")
    if v.get("regex"):
        bits.append(f"must match `{v['regex']}`")
    return ", ".join(bits) or "-"


def _edl_words(c: dict | None) -> tuple[str, str]:
    if not c:
        return "-", "-"
    fmt = c["type"]
    if c.get("format"):
        fmt += f" {c.get('format_human') or human_format(c['format'])}"
    if c.get("decimals") is not None:
        fmt += f", {c['decimals']} decimal(s)"
    if c.get("rounding"):
        fmt += f", rounding {c['rounding'].replace('_', ' ')}"
    fmt += ", required" if c.get("required") else ", optional"
    obs = []
    for k, r in (c.get("observed") or {}).items():
        if k == "pattern":
            obs.append(r.get("words") or f"pattern `{r['rule']}`")
        elif k == "number":
            obs.append(", ".join(f"{a} {b}" for a, b in r["rule"].items()))
        elif k == "allowed_values":
            obs.append(f"one of {r['count']} known values (list kept locally, not shown)")
    return fmt, "; ".join(obs) or "-"


def build(spec, client: str | None = None) -> dict:
    """The rule book as tables: {section: [header row, rows...]} plus 'title' and 'meta'."""
    raw, edl = spec.raw, spec.edl
    clients = spec.clients
    client = client or (clients[0] if clients else None)
    fp = raw["fingerprint"]
    ap = raw.get("approval") or {}
    edl_cols = {c["name"]: c for c in (edl.doc["columns"] if edl else [])}
    cleansing = (raw.get("cleansing") or (edl.doc.get("cleansing") if edl else None) or {}).get("approval", "automatic")

    overview = [("Item", "Value"),
                ("Layout", f"{spec.name} v{spec.version}"),
                ("Status", spec.status + (f" ({spec.status_note})" if spec.status_note else "")),
                ("Approved", f"by {ap.get('approved_by')} on {ap.get('approved_on')}" if ap.get("approved_by")
                 else "not approved"),
                ("Client", client or "-"),
                ("Clients of this layout", ", ".join(clients) or "-"),
                ("Report producer", raw["source"].get("producer", "-")),
                ("What one CSV row is", (edl.doc["rows"]["represents"] if edl else raw.get("description", "-"))),
                ("Layout description", " ".join(str(raw.get("description", "-")).split())),
                ("EDL (target CSV contract)", f"{edl.name} v{edl.version} ({edl.doc['identity']['status']}), "
                 f"config/edl/{edl.name}.yaml; readable copy docs/edl/{edl.name}.md" if edl else "none"),
                ("EDL version the approval covers", str(ap.get("edl_version", "-"))),
                ("Layout matches its EDL", "yes" if not spec.edl_problems else "NO: " + "; ".join(spec.edl_problems)),
                ("Conversion chains fingerprint", spec.conversion_fingerprint[:12] if spec.conversion_fingerprint
                 else "none (no chains)"),
                ("Golden references", f"{sum(1 for f in raw['references']['files'] if f['role'] == 'golden')} "
                 "file(s) (names not shown); the CSV must equal them byte for byte" + (
                     ", except the declared format changes: " + "; ".join(
                         f"{d['column']} ({d['reason']})" for d in raw["references"]["declared_changes"]) +
                     " — each must equal the reference value through the column's own conversion"
                     if raw["references"].get("declared_changes") else "")),
                ("Cleansing approval", cleansing + (" (each converted file waits for an analyst's approval before "
                                                    "it is published)" if cleansing == "per_file" else "")),
                ("Rule", "Every non-empty cell of the sheet is written to the CSV, part of the report's structure, "
                         "or dropped by design with a reason (below). Anything else fails the file: nothing is "
                         "dropped silently.")]

    spans = [("Heading", "Occurrence", "Columns", "Used for")]
    used: dict[str, list[str]] = {}
    for c in (raw.get("output") or {}).get("columns", []):
        if "span" in c["source"]:
            used.setdefault(f"{c['source']['span']}#{c['source'].get('occurrence', 1)}", []).append(
                f"CSV column {c['name']}")
    for d in raw.get("dropped", []):
        for sref in d["covers"].get("spans", []):
            used.setdefault(sref if "#" in sref else f"{sref}#1", []).append(f"dropped by design ({d['name']})")
    for key, sp in spec.spans.items():
        a, b = get_column_letter(sp.first_col), get_column_letter(sp.last_col)
        spans.append((sp.label, str(sp.occurrence), a if a == b else f"{a}..{b}",
                      "; ".join(used.get(key, [])) or "read by row rules / checks only"))
    recognition = [("Rule", "Value"),
                   ("Sheet", f"sheet {raw['source']['sheet_index'] + 1}; other sheets with data: "
                             f"{raw['source']['other_sheets']}"),
                   ("Report title", fp["title"]),
                   ("Column headings (in order)", ", ".join(f"{lab} ({col})" for lab, col in
                                                           zip(fp["header_labels"], fp["header_cols"]))),
                   ("Last column read", raw["spans"]["last_col"]),
                   ("Two values in one heading's span on a data row", raw["spans"]["multiple_values_in_span"]
                    .replace("_", " ")),
                   ("A file whose title or headings differ", "not converted: needs_layout, reason 'Layout changed' "
                    "with the header difference (new, renamed, missing or moved column)"),
                   ("A heading that differs in a repeated header row", "the file fails: 'Layout changed' with the "
                    "row and the header difference"),
                   ("A value in a column with no heading", "the file fails: leftover cell, listed with its cell")]
    for f in raw["feeds"]:
        of = (f.get("output_filename") or {}).get("template", "{stem}.csv")
        recognition.append((f"File name (feed {f['name']})", f"`{f['filename_regex']}` → CSV `{of}`"))

    drop_rows = {r: d["name"] for d in raw.get("dropped", []) for r in d["covers"].get("rows", [])}
    drop_fields = {f: d["name"] for d in raw.get("dropped", []) for f in d["covers"].get("fields", [])}
    out_fields = {c["source"]["field"]: c["name"] for c in (raw.get("output") or {}).get("columns", [])
                  if "field" in c["source"]}
    rows = [("#", "Rule", "Kind", "Level", "When (first match wins)", "Captures", "What happens")]
    for i, r in enumerate(raw["rows"], 1):
        caps = []
        for cp in r.get("captures", []):
            import re
            for g in re.findall(r"\(\?P<(\w+)>", cp["regex"]):
                dest = (f"→ CSV {out_fields[g]}" if g in out_fields else
                        f"→ dropped ({drop_fields[g]})" if g in drop_fields else "→ checks/context")
                caps.append(f"{g} from {cp['col']} {dest}")
        what = KIND_WORDS.get(r["kind"], r["kind"])
        if r["kind"] == "exclude":
            what += (f"; dropped by design ({drop_rows[r['name']]})" if r["name"] in drop_rows else
                     "; NOT declared dropped: its cells fail the file")
            if r.get("data_like"):
                what += "; still summed by the totals check"
        if r.get("description"):
            what += f". {r['description']}"
        rows.append((str(i), r["name"], r["kind"], r.get("level", "-"), cond_words(r["when"]),
                     "; ".join(caps) or "-", what))
    for lv in raw["context"]["levels"]:
        orphan = f"; orphan headers ({lv['orphan']['name']}): {lv['orphan']['action'].replace('_', ' ')}" \
            if "orphan" in lv else ""
        rows.append(("-", f"block: {lv['name']}", "block", lv["name"], f"starts at rule {lv['start_rule']}",
                     f"key {lv['key']}", f"continuation: {lv['continuation'].replace('_', ' ')}{orphan}"))

    columns = [("#", "CSV column", "Excel source", "Fill down", "Conversion", "Layout validation",
                "EDL type / format", "EDL observed rules")]
    conversions = [("CSV column", "Step")]
    for i, c in enumerate((raw.get("output") or {}).get("columns", []), 1):
        s = c["source"]
        if "span" in s:
            key = f"{s['span']}#{s.get('occurrence', 1)}"
            sp = spec.spans.get(key)
            cols = (f"{get_column_letter(sp.first_col)}..{get_column_letter(sp.last_col)}"
                    if sp and sp.first_col != sp.last_col else get_column_letter(sp.first_col) if sp else "?")
            src = f"heading '{s['span']}'" + (f" (#{s['occurrence']})" if s.get("occurrence", 1) > 1 else "") + \
                  f", column{'s' if '..' in cols else ''} {cols}, on data rows"
        else:
            rule = spec.fields.get(s["field"], "?")
            src = f"field {s['field']} captured by row rule {rule}"
        steps = _convert_steps(c, spec.chains.get(c["name"]))
        efmt, eobs = _edl_words(edl_cols.get(c["name"]))
        columns.append((str(i), c["name"], src, c.get("fill_down") and f"within the {c['fill_down']} block" or "no",
                        " → ".join(x.split(". ", 1)[-1] for x in steps) if len(steps) > 1 else steps[0],
                        _validate_words(c.get("validate", {})), efmt, eobs))
        for st in steps:
            conversions.append((c["name"], st))

    dropped = [("Name", "Covers", "Reason", "Declared in")]
    for d in raw.get("dropped", []):
        cov = d["covers"]
        bits = []
        if cov.get("spans"):
            bits.append(f"heading(s) {cov['spans']} on rule(s) {cov.get('on_rules', [])}")
        if cov.get("fields"):
            bits.append(f"field(s) {cov['fields']}")
        if cov.get("rows"):
            bits.append(f"row rule(s) {cov['rows']}")
        dropped.append((d["name"], "; ".join(bits), " ".join(d["reason"].split()), f"layout {spec.name}"))
    for x in (edl.doc["rows"].get("excluded", []) if edl else []):
        dropped.append((x["name"], f"rows where {x['detect'].get('column')} = {x['detect'].get('equals')!r}"
                        if x.get("detect") else "rows", " ".join(x["reason"].split()), f"EDL {edl.name}"))
    if not raw.get("output"):
        dropped.append(("output_blocked", "every cell", "the layout is blocked: no output defined yet", "layout"))

    checks = [("Check", "Kind", "Rule", "Declared in")]
    for c in raw.get("checks", []):
        p = dict(c)
        p.setdefault("level", "-")
        p["sum"] = ", ".join(c.get("sum", []))
        p["incl"] = f", including excluded rows {c['include_excluded']}" if c.get("include_excluded") else ""
        p["terms_plus"] = " + ".join(c.get("terms", []))
        p["overnight"] = " (End before Start = overnight, allowed)" if c.get("overnight_ok") else ""
        p["fields"] = ", ".join(c.get("fields", []))
        try:
            rule = CHECK_WORDS[c["kind"]].format_map(p)
        except (KeyError, IndexError):
            rule = c.get("description", c["kind"])
        if c.get("description"):
            rule += f". {' '.join(c['description'].split())}"
        checks.append((c["name"], c["kind"], rule, f"layout {spec.name}"))
    if edl:
        for b in edl.doc["checks"].get("business", []):
            checks.append((b["name"], b.get("spec_check_kind", "-"), " ".join(b["description"].split()),
                           f"EDL {edl.name}"))
        uk = edl.doc["checks"].get("uniqueness_key")
        if uk:
            checks.append(("uniqueness_key", "edl", f"{' + '.join(uk['columns'])} appears once per file",
                           f"EDL {edl.name}"))
        checks.append(("edl_conformance", "edl", "every CSV value has the EDL column's type and format; observed "
                       "rules warn until the client confirms the EDL, then follow its on_violation", f"EDL {edl.name}"))
    checks.append(("excel_to_csv", "validator", "every non-empty cell is in the CSV, structure, or dropped by design "
                   "(leftovers fail the file)", "validator"))
    checks.append(("csv_to_excel", "validator", "every CSV value traces back to its Excel cell (source map)",
                   "validator"))

    csvd = raw.get("csv") or {}
    output = [("Rule", "Value")]
    if csvd:
        output += [("Header", ", ".join(csvd["header"])),
                   ("Encoding", csvd["encoding"].upper() + (" with BOM" if csvd["bom"] else " without BOM")),
                   ("Line endings", csvd["line_ending"].upper()), ("Final newline", "yes" if csvd["final_newline"] else "no"),
                   ("Quoting", csvd["quoting"])]
    if edl:
        output.append(("EDL file name", edl.doc["file"]["name_pattern"]))
        output.append(("EDL granularity", edl.doc["output"]["granularity"].replace("_", " ")))
    notes = [("Note",)] + [(" ".join(str(n).split()),) for n in raw.get("notes", [])]

    title = f"Rule book: {spec.name} v{spec.version}" + (f" for client {client}" if client else "")
    return {"title": title, "generated": dt.datetime.now().isoformat(timespec="seconds"),
            "sections": {"Overview": overview, "Recognition": recognition, "Column spans": spans, "Rows": rows,
                         "Columns (Excel → EDL)": columns, "Conversions": conversions, "Dropped by design": dropped,
                         "Checks": checks, "Output file": output, "Layout notes": notes}}


def _md_table(rows: list[tuple]) -> list[str]:
    esc = [[str(x).replace("|", "\\|").replace("\n", " ") for x in r] for r in rows]
    return ["| " + " | ".join(esc[0]) + " |", "|" + "---|" * len(esc[0])] + ["| " + " | ".join(r) + " |" for r in esc[1:]]


def to_markdown(book: dict) -> str:
    L = [f"# {book['title']}", "", f"Generated {book['generated']} from the layout and its EDL. No client values: "
         "reference files, examples, allowed-value lists and mapping-table contents are not included.", ""]
    for name, rows in book["sections"].items():
        if len(rows) > 1:
            L += [f"## {name}", ""] + _md_table(rows) + [""]
    return "\n".join(L)


def to_xlsx(book: dict, path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    wb.remove(wb.active)
    bold, fill = Font(bold=True), PatternFill("solid", fgColor="DDEBF7")
    for name, rows in book["sections"].items():
        if len(rows) <= 1:
            continue
        ws = wb.create_sheet(name.replace("→", "to")[:31])
        ws.cell(1, 1, book["title"] + f" — {name}").font = Font(bold=True, size=13)
        for k, row in enumerate(rows):
            for j, v in enumerate(row, 1):
                c = ws.cell(k + 3, j, v)
                c.alignment = Alignment(wrap_text=True, vertical="top")
                if k == 0:
                    c.font, c.fill = bold, fill
        for j in range(1, len(rows[0]) + 1):
            longest = max(len(str(r[j - 1])) for r in rows)
            ws.column_dimensions[get_column_letter(j)].width = max(10, min(60, longest + 2))
        ws.freeze_panes = "A4"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def export(spec, out_dir: Path, client: str | None = None) -> tuple[Path, Path]:
    book = build(spec, client)
    stem = f"{spec.name}.{client or (spec.clients[0] if spec.clients else 'any')}.rulebook"
    md, xl = Path(out_dir) / f"{stem}.md", Path(out_dir) / f"{stem}.xlsx"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(to_markdown(book), encoding="utf-8")
    to_xlsx(book, xl)
    return md, xl
