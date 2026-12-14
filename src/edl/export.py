"""
EDL export: docs/edl/<name>.md (plain words) and docs/edl/<name>.xlsx (the canonical client EDL workbook).

Meant to be sent to the client for confirmation and used as the example for new clients. The .md holds the
column table, the file rules, the row rules and the checks in plain words. The .xlsx is the client EDL workbook
(src/edl/workbook.py, docs/edl/workbook_format.md): the same template in six sheets that `cli edl-import` reads
back. Examples are the template's SYNTHETIC examples; allowed-value lists are summarised by count (the list itself
stays in the template's local file).
"""

from __future__ import annotations

from pathlib import Path

from src.edl.template import Edl, human_pattern

LINE = {"crlf": "CRLF (Windows, \\r\\n)", "lf": "LF (\\n)"}
_DATE_WORDS = {"%Y": "YYYY", "%m": "MM", "%d": "DD", "%y": "YY"}


def human_name(f: dict) -> str:
    import re
    nd = f["name_date"]
    word = nd["format"] if nd else ""
    for k, v in _DATE_WORDS.items():
        word = word.replace(k, v)
    s = re.sub(r"\(\?P<\w+>[^)]*\)", word, f["name_pattern"].strip("^$"))
    return s.replace("\\.", ".").replace("\\", "")


def _fmt(c: dict) -> str:
    """Structural format: what the value must parse as."""
    if c["type"] in ("date", "time"):
        return f"a real {c['type']} in {c.get('format_human') or c['format']}"
    base = {"number": "a number", "id": "text (an identifier)", "text": "text"}[c["type"]]
    if c.get("decimals") is not None:
        base = f"a plain decimal with exactly {c['decimals']} decimal(s), e.g. 1250.{'0' * c['decimals']}".rstrip(".")
    if c.get("rounding"):
        base += f", rounded {c['rounding'].replace('_', ' ')}"
    if c.get("case"):
        base += f", in {c['case']} case"
    return base


def _observed(c: dict, confirmed: bool) -> str:
    obs = c.get("observed", {})
    bits = []
    if obs.get("pattern"):
        bits.append(obs["pattern"].get("words") or human_pattern(obs["pattern"]["rule"]))
    if obs.get("number"):
        words = {"min": "min {:g}", "max": "max {:g}", "max_chars": "at most {} characters",
                 "max_decimals": "at most {} decimals"}
        bits.append(", ".join(words[k].format(v) for k, v in obs["number"]["rule"].items()))
    if obs.get("allowed_values"):
        bits.append(f"one of {obs['allowed_values']['count']} known values (list kept locally)")
    if not bits:
        return "-"
    if not confirmed:
        return "; ".join(bits) + " — observed, please confirm"
    return "; ".join(bits) + " — confirmed (" + ", ".join(f"{k}: {r.get('on_violation')}" for k, r in obs.items()) + ")"


def tables(edl: Edl) -> dict:
    d = edl.doc
    i, f = d["identity"], d["file"]
    head = [("Template", f"{i['name']} v{i['version']}"), ("Client", i["client"]), ("Report", i["report"]),
            ("Status", i["status"] + ("" if i["status"] == "confirmed" else " (please confirm)")),
            ("Source of truth", i["source_of_truth"]),
            ("Confirmed by", f"{i['confirmed_by']} on {i['confirmed_on']}" if i["confirmed_by"] else "not yet confirmed")]
    conf = i["status"] == "confirmed"
    cols = [("#", "Column", "Type", "Must be (structural)", "Required", "Observed in the data (please confirm)",
             "Example (synthetic)", "Description", "Source in the report")]
    for n, c in enumerate(d["columns"], 1):
        cols.append((str(n), c["name"], c["type"], _fmt(c), "yes" if c["required"] else "no", _observed(c, conf),
                     c.get("example", "-"), c["description"], c["source"]))
    nd = f["name_date"]
    files = [("Rule", "Value"),
             ("Output", "one CSV per source file" if d["output"]["granularity"] == "one_csv_per_source_file"
              else "one CSV per period (merged)"),
             ("File name", human_name(f) + (f" (e.g. {f['name_example']})" if f.get("name_example") else "")),
             ("Date in the file name", nd["meaning"] if nd else "none"),
             ("Encoding", f["encoding"].upper() + (" with BOM" if f["bom"] else " without BOM")),
             ("Delimiter", "comma"), ("Line endings", LINE[f["line_ending"]]),
             ("Final newline", "yes" if f["final_newline"] else "no"),
             ("Quoting", "minimal (only values containing a comma, quote or line break are quoted)"),
             ("Header row", "yes, exactly the column names above, in this order" if f["header_row"] else "no"),
             ("Blank rows", "none"), ("Padding", "none (no empty rows after the data)")]
    rows = [("Rule", "Value"), ("One row is", d["rows"]["represents"])]
    for x in d["rows"]["excluded"]:
        rows.append((f"Excluded: {x['name']}", x["reason"]))
    chk = [("Check", "Description")]
    for b in d["checks"]["business"]:
        chk.append((b["name"], b["description"]))
    uk = d["checks"]["uniqueness_key"]
    chk.append(("uniqueness_key", f"{' + '.join(uk['columns'])} appears once per file (a repeated row = error)" if uk
                else d["checks"].get("uniqueness_note", "none")))
    return {"head": head, "columns": cols, "file": files, "rows": rows, "checks": chk}


def _md_table(rows: list[tuple]) -> list[str]:
    esc = [[str(x).replace("|", "\\|") for x in r] for r in rows]
    return ["| " + " | ".join(esc[0]) + " |", "|" + "---|" * len(esc[0])] + ["| " + " | ".join(r) + " |" for r in esc[1:]]


def to_markdown(edl: Edl) -> str:
    t = tables(edl)
    i = edl.doc["identity"]
    L = [f"# EDL template: {i['report']} ({i['client']})", "",
         "The target CSV this report is converted into. Please check every row and confirm or correct it.", ""]
    L += [f"- **{k}:** {v}" for k, v in t["head"]]
    L += ["", "**How to read this.** *Structural* rules (columns, order, file rules, required values, the type of each "
          "value, excluded rows, checks) always apply. Rules marked *observed, please confirm* were derived only from "
          "sample files: until you confirm them, a file that breaks one is still delivered, with a warning. When you "
          "confirm, tell us for each observed rule whether a violation should block the file or only warn.", ""]
    L += ["## Columns (in this order)", ""] + _md_table(t["columns"])
    L += ["", "## File rules", ""] + _md_table(t["file"])
    L += ["", "## Row rules", ""] + _md_table(t["rows"])
    L += ["", "## Checks", ""] + _md_table(t["checks"])
    L += ["", "Examples are synthetic (made up); they only show the format.", ""]
    return "\n".join(L)


def to_xlsx(edl: Edl, path: Path) -> None:
    """The canonical client EDL workbook (src/edl/workbook.py, docs/edl/workbook_format.md): six sheets that
    `cli edl-import` reads back into the same template."""
    from src.edl.workbook import write

    write(edl.doc, path)


def export(edl: Edl, out_dir: Path) -> tuple[Path, Path]:
    md, xl = out_dir / f"{edl.name}.md", out_dir / f"{edl.name}.xlsx"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(to_markdown(edl), encoding="utf-8")
    to_xlsx(edl, xl)
    return md, xl
