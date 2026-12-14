"""
Plain-English failure explanations (no AI): reason.md + reason.json for every file that failed.

Each explanation says WHAT failed, WHERE (file / Excel cell / CSV line, row, column), what was EXPECTED,
what was FOUND, and a SUGGESTED ACTION. Built deterministically from the run record, the certificate
(edl_conformance, control_totals and the other checks) and, for unknown layouts, the fingerprint
compared with the known specs.

Cases: unknown layout; layout changed (header diff); EDL column cannot be filled (spec/EDL mismatch);
value not in EDL format; required value empty; uniqueness broken; totals mismatch; file-rule mismatch;
plus every other check and run failure (unreadable, timeout, collision, ...), in the same shape.
Client values never appear unless the certificate itself shows them (--show-values runs).

Grouped: problems of the same kind (same case, same message apart from row numbers and cells) are explained ONCE,
with a count and the first locations, and a plain template: what it means, why it matters, what to do.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.converter.fingerprint import header_diff

SHOW_WHERE = 10            # locations listed per group in reason.md (reason.json keeps the same list)

# case -> (what it means, why it matters); plain words for an analyst, no values
TEMPLATES = {
    "Header with nothing under it": (
        "A header line (for example an agent) has no rows under it, and the next header is for someone else. In the "
        "usual export a header with nothing under it only appears as a repeat of the same header at a page break.",
        "Rows are missing from the export, or the file was edited (IDs changed or rows removed). Publishing it would "
        "silently lose that person's schedule."),
    "Report dates inconsistent": (
        "The dates the report states about itself do not agree: the sections give different Date Ranges, rows are "
        "dated outside their section's range, or the date in the file name is outside the range.",
        "A genuine export covers one period and says so consistently. Disagreeing dates mean the file was put "
        "together or edited by hand, or exported with the wrong settings; the CSV would carry the wrong dates."),
    "Unclassified row": (
        "A line of the report matches none of the line types the layout knows.",
        "The converter never guesses: an unknown line could be data, a note or a new section."),
    "Two values in one column span": (
        "A data row has two values where the layout expects one column.",
        "Values may have shifted columns, so they could end up in the wrong CSV column."),
    "Required value empty": (
        "A column the client requires has no value on this row.",
        "The client's file would have a gap the client said must never be empty."),
    "Value has no mapping": (
        "A value is not in the mapping table, so it cannot be translated to the client's code.",
        "Writing it untranslated, or guessing, would give the client a wrong code."),
    "Date cannot be read": (
        "A date is not in any of the formats the layout accepts, or could be read two ways.",
        "A wrongly read date (day and month swapped) is worse than no date."),
    "Amount cannot be read": (
        "An amount has an unexpected symbol, separator or format.",
        "A misread amount changes totals in the client's systems."),
    "Bad value": (
        "A value is not in the format the layout expects (for example a time that is not a time).",
        "It usually means a typo in the export or changed export settings."),
    "Report structure unexpected": (
        "The report's usual block structure (header, rows, totals) is broken somewhere.",
        "Rows could be attached to the wrong person or block."),
    "Totals mismatch": (
        "The rows of a block do not add up to the report's own totals line.",
        "Either a row was missed or read twice, or the report itself is inconsistent; the CSV cannot be trusted."),
    "Pre-flight trap in the workbook": (
        "The workbook has hidden data, formulas without values or error cells.",
        "Hidden or uncalculated content may not be what the analyst sees in Excel."),
    "Number cannot be written safely (excel_general fail-safe)": (
        "A number is outside the range whose Excel display was verified.",
        "The converter refuses rather than risk writing it differently from Excel."),
}

CASE = {   # edl_conformance kind -> case title
    "file_rule": "File rule mismatch",
    "header": "Output columns differ from the EDL",
    "format": "Value not in the EDL format",
    "required": "Required value empty",
    "uniqueness": "Uniqueness broken",
    "excluded_row": "Excluded row type present",
    "observed_pattern": "Value breaks an observed rule",
    "observed_number": "Value breaks an observed rule",
    "observed_allowed_values": "New value not in the known list",
    "values_file_missing": "Allowed values not checked",
    "edl_link": "EDL template unreadable",
}
RUN_FAILURES = {
    "unreadable": ("Workbook cannot be read", "a readable .xlsx workbook",
                   "Ask for the file to be exported again (without a password); check it opens in Excel."),
    "unsupported_format": ("File type not supported", "an .xlsx workbook", "Export the report as .xlsx."),
    "no_client_mapping": ("Folder belongs to no client", "a folder listed in config/clients.yaml",
                          "Move the file into a client folder, or add the folder to config/clients.yaml."),
    "timeout": ("Conversion took too long", "conversion within the time limit",
                "Check the file size; raise batch.timeout_s in config/settings.yaml if the file is genuinely large."),
    "exception": ("Unexpected program error", "no error", "Send reason.json (it holds the traceback) to the developer."),
    "too_large": ("File too large", "at most batch.hard_limit_rows rows (config/settings.yaml)",
                  "Ask the client to split the export (for example by date range or site). If this machine has the "
                  "memory, raise batch.hard_limit_rows in config/settings.yaml: a file needs about 7 MB of memory "
                  "per 1,000 rows."),
    "output_name_collision": ("Output name already used by another source", "a unique output file name",
                              "Two source files produce the same CSV name; check which one is the correct one."),
}


def _where(w: dict) -> str:
    if not w:
        return "-"
    parts = []
    if w.get("file"):
        parts.append(f"file {w['file']}")
    if w.get("cell"):
        parts.append(f"Excel cell {w['cell']}")
    if w.get("excel_row"):
        parts.append(f"Excel row {w['excel_row']}" + (f" ({w['what']})" if w.get("what") else ""))
    if w.get("line"):
        parts.append(f"CSV line {w['line']}")
    if w.get("row"):
        parts.append(f"data row {w['row']}")
    if w.get("column"):
        parts.append(f"column {w['column']}" + (f" ({w['col_letter']})" if w.get("col_letter") else ""))
    return ", ".join(parts) or json.dumps(w)


def _x(case, what, where, expected, found, action) -> dict:
    return {"case": case, "what": what, "where": where, "where_text": _where(where), "expected": expected,
            "found": found, "action": action}


def from_certificate(cert: dict, no_csv: bool = False) -> list[dict]:
    """no_csv: the converter refused to write the CSV, so the CSV-side checks fail as a CONSEQUENCE;
    only the source-side business checks (totals, time order, ...) are listed then."""
    out = []
    for c in cert.get("checks", []):
        if c["status"] != "fail":
            continue
        name = c["name"]
        if no_csv and name != "control_totals":
            continue
        if name == "edl_conformance":
            for f in c["failures"]:
                out.append(_x(CASE.get(f["kind"], f["kind"]), f["what"], f["where"], f["expected"], f["found"],
                              f["action"]))
            shown = len(c["failures"])
            if c["failure_count"] > shown:
                out.append(_x("More of the same", f"{c['failure_count'] - shown} more EDL problems not listed", {},
                              "-", "see the certificate (details.by_kind)", "Fix the ones above first; most share a cause."))
        elif name == "control_totals":
            for f in c["failures"]:
                dates = bool(re.search(r"report date range|dated outside the report date|date in the file name",
                                       str(f.get("problem", ""))))
                if no_csv and not (f.get("span") or f.get("field") or f.get("cell") or f.get("cells") or dates):
                    continue
                if f.get("span") or f.get("field"):
                    what = f"{f.get('check')}: {f.get('span') or f.get('field')} does not add up"
                    diff = f.get("difference", None)
                    found = (f"the rows of this block sum to a different value (difference {diff})" if diff is not None
                             else f"report says {f.get('report_value')}, rows sum to {f.get('computed')}"
                             if f.get("computed") is not None else f.get("problem", "differs"))
                    out.append(_x("Totals mismatch", what, {"cell": f.get("cell")},
                                  "the block's rows add up to the report's own totals line (this cell)", found,
                                  "Open the Excel at this cell: a row of the block may be missing, read twice or "
                                  "excluded by mistake, or the report's totals are wrong (ask the client)."))
                elif dates:
                    r = f.get("row") or f.get("range_row") or f.get("first_row")
                    w = {"excel_row": r} if r else {}
                    if r and f.get("rows"):
                        w["what"] = f"section whose Date Range is on this row: {f['rows']} data row(s), first at " \
                                    f"row {f.get('first_row')}"
                    out.append(_x("Report dates inconsistent", f"{f.get('check')}: {f.get('problem')}", w,
                                  "one report period, stated the same way in every section, with every row and "
                                  "the file name inside it", f.get("problem", "-"),
                                  "Ask for a fresh export of the period named in the file name. Do not change the "
                                  "layout to accept it."))
                else:
                    where = {"cell": f.get("cell") or (", ".join(f["cells"]) if f.get("cells") else None),
                             "row": f.get("row")}
                    out.append(_x("Totals mismatch" if "total" in str(f.get("check", "")).lower() else "Business check failed",
                                  f"{f.get('check') or 'control totals'}: {f.get('problem')}",
                                  {k: v for k, v in where.items() if v}, "the check holds",
                                  f.get("problem", "-"), "Open the Excel at this location and compare with the report."))
        elif name == "excel_to_csv":
            # every non-empty cell must be mapped, structure, or dropped by design: anything else is a leftover
            for f in c["failures"]:
                p = str(f.get("problem") or "")
                out.append(_x("Leftover cell: neither in the CSV nor dropped by design",
                              p.removeprefix("leftover: "), {k: f[k] for k in ("cell",) if f.get(k)},
                              "every non-empty cell is in the CSV, part of the report's structure (titles, headers, "
                              "totals), or covered by a `dropped:` entry of the layout with its reason",
                              p.removeprefix("leftover: "),
                              "Nothing is dropped silently. Look at the cell in Excel: new content (a column or note "
                              "the layout does not know) needs a new layout version; content that should be ignored "
                              "needs a `dropped:` entry with its reason (new version, re-approval)."))
            if c["failure_count"] > len(c["failures"]):
                out.append(_x("More of the same", f"{c['failure_count'] - len(c['failures'])} more leftover cells "
                              "not listed", {}, "-", "see the certificate (excel_to_csv)",
                              "Fix the ones above first; most share a cause."))
        else:
            for f in c["failures"][:5]:
                where = {k: f[k] for k in ("cell", "line", "row", "column", "file") if f.get(k)}
                out.append(_x(f"Check {name} failed", f.get("problem") or f.get("what") or name, where,
                              str(f.get("expected", "the check holds")), str(f.get("found", f.get("detail", "-"))),
                              _CHECK_ACTION.get(name, "See the certificate for details.")))
    return out


_CHECK_ACTION = {
    "artifacts": "Files changed after conversion; reconvert.",
    "csv_format": "The CSV bytes do not follow the spec's csv block; check the writer settings.",
    "ledger_claims": "The row ledger is inconsistent with the workbook; reconvert and report to the developer.",
    "csv_to_excel": "A CSV value does not trace back to its Excel cell; check the spec's column source.",
    "excel_to_csv": "Source cells are neither in the CSV nor dropped on purpose; the layout may have new content.",
    "excel_traps": "The workbook has hidden rows/columns with data, formulas without values or error cells; "
                   "ask for a clean export.",
    "reference_match": "The CSV differs from the analysts' reference; compare them with `cli compare`.",
}


def layout_explanations(fingerprint: dict, specs: list, client: str | None = None,
                        other_layouts: list | None = None) -> list[dict]:
    """Another client's layout vs unknown layout vs layout changed (a spec with the same title but a different
    header = changed). With a client, only that client's layouts count as its own."""
    if other_layouts:
        name, owners = other_layouts[0]
        return [_x("Another client's layout", f"no approved layout for client {client}",
                   {"excel_row": (fingerprint or {}).get("header_row"), "what": "header row"},
                   f"a layout listed for client {client} (clients: [{client}])",
                   f"no approved layout for client {client}; the report matches layout {name} of client(s) "
                   f"{', '.join(owners)}",
                   f"Layouts and EDLs apply only to their own clients. Create a layout for {client} (it may reuse the "
                   f"reading rules with `inherits: {{layout: {name}, version: <n>}}`), linked to {client}'s own EDL, "
                   "and approve it.")]
    if client is not None:
        specs = [s for s in specs if client in getattr(s, "clients", [])]
    title = (fingerprint or {}).get("title")
    same = [s for s in specs if s.raw["fingerprint"].get("title") == title] if title else []
    if not same:
        known = sorted({s.raw["fingerprint"].get("title") for s in specs})
        return [_x("Unknown layout", f"no approved layout for client {client}" if client else
                   "no layout spec matches this report", {"excel_row": fingerprint.get("header_row"), "what": "header row"},
                   f"one of the known report titles: {', '.join(known) or '(none for this client)'}",
                   (f"no approved layout for client {client}; " if client else "") + f"title {title!r}, header "
                   f"{fingerprint.get('header_labels')}",
                   "A new report type: run `cli draft <file> --reference <final csv>` to draft a spec, "
                   "and a new EDL template from the client's final CSV.")]
    s = same[0]
    want = list(zip(s.raw["fingerprint"]["header_labels"], s.raw["fingerprint"]["header_cols"]))
    got = list(zip(fingerprint.get("header_labels") or [], fingerprint.get("header_cols") or []))
    diff = header_diff(s.raw["fingerprint"]["header_labels"], s.raw["fingerprint"]["header_cols"],
                       fingerprint.get("header_labels") or [], fingerprint.get("header_cols") or [])
    return [_x("Layout changed", f"the {title!r} report's header row differs from spec {s.name}",
               {"excel_row": fingerprint.get("header_row"), "what": "header row"},
               f"header {[f'{a} ({b})' for a, b in want]}", "; ".join(diff) or f"header {got}",
               f"The report layout changed. If the change is intended, update spec {s.name} (new version) and "
               "re-approve it; otherwise ask the client for the usual export.")]


# converter error text -> (case, expected, action); first match wins
_CONVERTER = [
    (r"empty \w+ block", "Header with nothing under it",
     "every header line has rows under it (a header with nothing under it only as a page-break repeat of the same "
     "header)",
     "Compare the file with the source system, or ask for a fresh, unedited export. Do not change the layout to "
     "accept it."),
    (r"report date range|dated outside the report date|date in the file name", "Report dates inconsistent",
     "one report period, stated the same way in every section, with every row and the file name inside it",
     "Ask for a fresh export of the period named in the file name. Do not change the layout to accept it."),
    (r"no rule matches|blank row and the spec has no blank rule", "Unclassified row",
     "every row matches one of the spec's row rules",
     "A row the layout spec does not know (new content, a stray note or a changed layout). Look at the row in "
     "Excel; if it is legitimate, the spec needs a new rule (new version, re-approval)."),
    (r"header row differs from the layout's header", "Layout changed",
     "every header row equal to the layout's header (labels and columns)",
     "The report layout changed inside the file (a repeated header row has other headings). If the change is "
     "intended, update the layout (new version) and re-approve it; otherwise ask the client for the usual export."),
    (r"outside every column span", "Leftover cell: value with no column heading",
     "every value on a data row under one of the layout's column headings",
     "A value sits in a column that has no heading (a new unlabelled column, a stray note or shifted cells). It is "
     "neither written nor dropped by design, so the file is not published. Check the cell in Excel; if the column "
     "is legitimate, the layout needs it (new version, re-approval)."),
    (r"second value in span", "Two values in one column span",
     "at most one value per column span on a data row",
     "A value sits in an unexpected column of a data row (shifted or merged cells). Check the row in Excel."),
    (r"unverified branch|scientific notation|excel_general", "Number cannot be written safely (excel_general fail-safe)",
     "a number Excel shows without scientific notation (0.0001 to 1e10, not negative)",
     "The value is outside the range whose Excel display was verified; check the cell in Excel. The converter "
     "refuses rather than guess."),
    (r"hidden rows WITH data|hidden columns WITH data|formulas without a cached value|error cells|cells with data",
     "Pre-flight trap in the workbook", "no hidden data, no formulas without values, no error cells, no extra sheets",
     "Ask for a clean export (unhide or remove the hidden data, save with calculated values)."),
    (r"required value is empty", "Required value empty", "a value in this required column",
     "The cell is empty (or its value was refused above); check the row in Excel."),
    (r"no mapping for", "Value has no mapping",
     "a value listed in the mapping table",
     "Add the value to the mapping table (the CSV in the mappings folder) and raise the table version in the layout "
     "description, or correct the source file if the value is wrong. The file is processed again on the next run."),
    (r"matches none of the input formats|is ambiguous: formats", "Date cannot be read",
     "a date in one of the input formats of the layout's date step",
     "Check the cell in Excel. If the client changed its date format, add the format to the date step (new layout "
     "version). A date that could be read two ways (day/month order) is refused rather than guessed."),
    (r"not a plain amount|thousands separators|two negative signs|number .* cannot be read|number step cannot",
     "Amount cannot be read", "an amount such as 1250, 1,250.00, $1,250.00 or (300.50)",
     "Check the cell in Excel: the amount has an unexpected symbol or separator. If the client uses a new currency "
     "or format, add it to the number step (new layout version)."),
    (r"needs text \(add|excel_date is not allowed|date step needs|number step needs|chain ended",
     "Value of an unexpected kind", "the kind of value (text, number or date) the conversion chain expects",
     "The cell holds a different kind of value than usual (for example a number where text is expected); check the "
     "cell or adjust the conversion chain (new layout version)."),
    (r"capture pattern|not a time|unparseable|does not match|needs a real date|not a number",
     "Bad value", "a value in the format the layout spec expects",
     "Open the Excel at this cell: the value is not in the usual format (typo or changed export settings)."),
    (r"follows a .* header with no rows|outside any .* block|totals rows|repeated", "Report structure unexpected",
     "the report's usual block structure (header, rows, totals)",
     "A block of the report is incomplete or out of order; check the rows in Excel."),
]


def _shape(s: str) -> str:
    return re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", s))[:40]


def redact(msg: str) -> str:
    """Converter messages may quote the offending cell value; reason.md describes it by its shape only
    (9 = digit, A = letter), as the EDL explanations do."""
    import re
    subs = [
        (r"'((?:[^'\\]|\\.)*)' does not match", lambda m: f"value shaped '{_shape(m.group(1))}' does not match"),
        (r"not a time: '?(.*?)'?$", lambda m: f"not a time (value shaped '{_shape(m.group(1))}')"),
        (r"\(([^()]*)\) needs an explicit conversion", lambda m: "(value not shown) needs an explicit conversion"),
        (r"(unverified branch: .*?\)): \S+$", lambda m: f"{m.group(1)}: value not shown"),
        (r"scientific notation for \S+$", lambda m: "scientific notation for this value"),
        (r"excel_general: \S+ rounds up", lambda m: "excel_general: the value rounds up"),
        (r"cannot fit \S+ in", lambda m: "cannot fit the value in"),
        (r"cannot format \S+$", lambda m: "cannot format this value"),
        (r"(no mapping for|date|number) ('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")",
         lambda m: f"{m.group(1)} value shaped '{_shape(m.group(2)[1:-1])}'"),
        (r"got (\w+) .+$", lambda m: f"got a {m.group(1)}"),
    ]
    for rx, fn in subs:
        msg = re.sub(rx, fn, msg)
    return msg


def from_converter(errors: list[str]) -> list[dict]:
    """The converter's own error messages, in plain words (the cell/row they name is the 'where');
    cell values are replaced by their shape (see redact)."""
    import re
    out = []
    for e in map(redact, errors):
        if e.startswith("checks failed:") or e.startswith("level ") or " rows read but " in e:
            continue                                   # summaries; the details are listed separately
        case, exp, act = next(((c, x, a) for rx, c, x, a in _CONVERTER if re.search(rx, e)),
                              ("Converter error", "a clean conversion", "Read the convert report's errors."))
        where: dict = {}
        m = re.search(r"\b(?:cell )?([A-Z]{1,3}[1-9]\d*)\b", e)
        if m:
            where["cell"] = m.group(1)
        m = re.match(r"row (\d+):", e)
        if m:
            where["excel_row"] = int(m.group(1))
        m = re.match(r"row (\d+): ([A-Z]{1,3}): ", e)     # a column problem on a row: name the cell
        if m:
            where["cell"] = f"{m.group(2)}{m.group(1)}"
        out.append(_x(case, e.split(": ", 1)[-1] if e.startswith("row ") else e, where, exp, e, act))
        if len(out) >= 5000:
            break
    return out


def build(rec: dict, cert: dict | None = None, specs: list | None = None, fingerprint: dict | None = None,
          converter_errors: list[str] | None = None) -> list[dict]:
    kind = rec.get("failure_kind")
    if rec.get("status") == "needs_layout":
        return layout_explanations(fingerprint or {}, specs or [])
    if kind == "edl_mismatch":
        return [_x("EDL column cannot be filled" if p.startswith("EDL column") else "Spec does not match its EDL",
                   p, {"file": rec.get("spec")}, "the spec produces exactly the EDL's columns and file rules", p,
                   "Add or rename the spec's output column (or fix the csv block) so it matches the EDL; if the client "
                   "changed the contract, update the EDL (new version) instead.")
                for p in rec.get("edl_problems") or [rec.get("reason", "")]]
    if kind in RUN_FAILURES:
        t, exp, act = RUN_FAILURES[kind]
        why = str(rec.get("reason", "-")).split(": ", 1)[-1][:200]
        return [_x(t, why, {"file": rec.get("source_rel")}, exp, rec.get("reason", "-"), act)]
    no_csv = kind == "conversion_error" or bool(cert and not (cert.get("artifacts") or {}).get("csv"))
    out = from_converter(converter_errors or []) if no_csv else []
    out += from_certificate(cert, no_csv=no_csv) if cert else []
    if no_csv and out:
        out.append(_x("No CSV written", "the converter refused to write the CSV because of the problem(s) above",
                      {"file": rec.get("source_rel")}, "a CSV for this file",
                      "no CSV (the CSV-side checks of the certificate fail as a consequence)",
                      "Fix the problem(s) above; nothing else needs fixing."))
    if not out:
        out.append(_x("Conversion failed" if kind == "conversion_error" else "Failed",
                      rec.get("reason", "-"), {"file": rec.get("source_rel")}, "a clean conversion",
                      rec.get("reason", "-"), "Read the convert report's errors; usually the layout differs from the spec."))
    return group(out)


def _norm(text: str) -> str:
    """The message without its row numbers and cell references: problems that differ only there are one kind."""
    return re.sub(r"\d+", "N", re.sub(r"\b[A-Z]{1,3}[1-9]\d*\b", "<cell>", str(text)))


def group(ex: list[dict]) -> list[dict]:
    """One entry per kind of problem, in first-seen order. A case with a plain template is ONE entry (its distinct
    findings listed inside); other cases group by case + message without numbers. Each entry has the number of
    occurrences and, per finding, the first SHOW_WHERE locations. Idempotent."""
    groups: dict[tuple, dict] = {}
    for e in ex:
        k = (e["case"],) if e["case"] in TEMPLATES else (e["case"], _norm(e["what"]))
        g = groups.get(k)
        if g is None:
            g = groups[k] = {**e, "count": 0, "findings": []}
            if e["case"] in TEMPLATES:
                g["meaning"], g["why"] = TEMPLATES[e["case"]]
        for f in e.get("findings") or [{"found": e["found"], "count": e.get("count", 1),
                                        "wheres": [e["where_text"]]}]:
            fk = _norm(f["found"])
            h = next((x for x in g["findings"] if _norm(x["found"]) == fk), None)
            if h is None:
                h = {"found": f["found"], "count": 0, "wheres": []}
                g["findings"].append(h)
            h["count"] += f["count"]
            g["count"] += f["count"]
            for w in f["wheres"]:
                if w and w != "-" and w not in h["wheres"] and len(h["wheres"]) < SHOW_WHERE:
                    h["wheres"].append(w)
    return list(groups.values())


def _where_line(f: dict) -> str:
    n, ws = f["count"], f["wheres"]
    more = f" … ({len(ws)} of {n} shown; reason.json and the convert report list them)" if n > len(ws) > 0 else ""
    return ("; ".join(ws) or "-") + more


def render_md(rec: dict, ex: list[dict]) -> str:
    ex = group(ex)
    total = sum(e["count"] for e in ex)
    L = [f"# Why `{rec.get('source_name') or rec.get('source_rel')}` was not published", "",
         f"- Status: **{rec.get('status')}**" + (f" ({rec.get('failure_kind')})" if rec.get("failure_kind") else ""),
         f"- Source: `{rec.get('source_rel')}`  (client {rec.get('client')}, run {rec.get('run_id')})",
         f"- Spec: {rec.get('spec') or '-'}" + (f" v{rec.get('spec_version')}" if rec.get("spec_version") else "")
         + (f" · EDL {rec.get('edl')} v{rec.get('edl_version')}" if rec.get("edl") else ""),
         f"- Problems: {len(ex)} kind(s), {total} occurrence(s). Each kind is explained once.", ""]
    if len(ex) > 1:
        L += ["| # | Problem | Times |", "|---|---|---|"]
        L += [f"| {i} | {e['case']} | {e['count']} |" for i, e in enumerate(ex, 1)]
        L.append("")
    for i, e in enumerate(ex, 1):
        n, fs = e["count"], e["findings"]
        title = e["case"] if len(fs) > 1 else f"{e['case']}: {e['what']}"
        L += [f"## {i}. {title}" + (f" ({n} times)" if n > 1 else ""), ""]
        if e.get("meaning"):
            L += [f"**What it means:** {e['meaning']}", "", f"**Why it matters:** {e['why']}", ""]
        if len(fs) == 1:
            L += [f"- **Where:** {_where_line(fs[0])}",
                  f"- **Expected:** {e['expected']}",
                  f"- **Found:** {fs[0]['found']}" + (" (first occurrence)" if n > 1 else "")]
        else:
            L += [f"- **Expected:** {e['expected']}", "- **Found:**"]
            for j, f in enumerate(fs, 1):
                L.append(f"  {j}. {f['found']}" + (f" ({f['count']} times)" if f["count"] > 1 else "")
                         + f". **Where:** {_where_line(f)}")
        L += [f"- **Suggested action:** {e['action']}", ""]
    L.append("Nothing was published for this file. Fix the cause, then run again: unchanged files are skipped, "
             "changed files and changed specs/EDLs are reprocessed.")
    return "\n".join(L) + "\n"


def write(folder: Path, rec: dict, ex: list[dict], stem: str = "reason") -> None:
    import os
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in ((f"{stem}.json", json.dumps({**rec, "explanations": ex}, indent=2, default=str) + "\n"),
                       (f"{stem}.md", render_md(rec, ex))):
        tmp = folder / f".{name}.tmp"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, folder / name)
