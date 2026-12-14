"""
edl_conformance: does the CSV meet the client's EDL template (config/edl/<name>.yaml)?

Validator code (independent of the converter): reads the CSV bytes with the validator's own tokenizer and
checks them against the EDL, not against the spec:
  file name, encoding, BOM, line endings, final newline, no blank rows, no padding;
  header == EDL columns (renamed / missing / extra / reordered columns told apart);
  STRUCTURAL rules (always fail): file rules, header, required values, the type parses (date/time format,
  number), excluded row types absent, uniqueness key per file;
  OBSERVED rules (derived from sample data: exact pattern, number range, allowed values): a warning per column
  and rule with count + first location while the EDL is inferred; once confirmed, the rule's on_violation.

Every failure is a dict with: kind, what, where (file / line / row / column / col_letter), expected,
found, action. Values are shown as shapes (9 = digit, x = letter) unless show_values; header names, file
names and new values of an allowed-values column are vocabulary and shown as they are.
"""

from __future__ import annotations

import collections
import datetime as dt
import re

from src.edl.template import human_pattern
from src.validator.csv_strict import BOM, CsvSyntaxError, tokenize

MAX_PER_COLUMN = 5          # failures kept per column and kind (all are counted)


def _letter(i: int) -> str:
    s, n = "", i + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def shape(v: str) -> str:
    return re.sub(r"[A-Za-z]", "x", re.sub(r"\d", "9", v))


def _found(v: str, show: bool) -> str:
    if v == "":
        return "empty"
    return repr(v) if show else f"a value shaped {shape(v)!r} ({len(v)} characters)"


def check_edl(chk, csv_bytes: bytes, csv_name: str, edl_obj, show: bool = False) -> None:
    """edl_obj: src.edl.template.Edl (severity of observed rules, local allowed-value lists)."""
    edl = edl_obj.doc
    f = edl["file"]
    cols = edl["columns"]
    names = [c["name"] for c in cols]
    chk.details = {"edl": edl["identity"]["name"], "edl_version": edl["identity"]["version"],
                   "edl_status": edl["identity"]["status"]}

    # ---- file rules
    m = re.fullmatch(f["name_pattern"], csv_name)
    if not m:
        chk.fail(kind="file_rule", what="file name", where={"file": csv_name},
                 expected=f"a name matching {f['name_pattern']}" + (f", e.g. {f['name_example']}" if f.get("name_example") else ""),
                 found=csv_name, action="Fix the spec's output_filename (or the EDL name pattern if the client changed it).")
    elif f["name_date"]:
        g = m.group(f["name_date"]["group"])
        try:
            dt.datetime.strptime(g, f["name_date"]["format"])
        except ValueError:
            chk.fail(kind="file_rule", what="date in file name", where={"file": csv_name},
                     expected=f"{f['name_date']['format']} ({f['name_date']['meaning']})", found=g,
                     action="Check the date the spec writes into the file name.")
    has_bom = csv_bytes.startswith(BOM)
    if has_bom != f["bom"]:
        chk.fail(kind="file_rule", what="BOM", where={"file": csv_name, "byte": 0},
                 expected="UTF-8 BOM (EF BB BF) at the start" if f["bom"] else "no BOM",
                 found="a BOM" if has_bom else "no BOM",
                 action="Set csv.bom in the spec to match the EDL." if f["bom"] else "Remove the BOM.")
    body = csv_bytes[3:] if has_bom else csv_bytes
    try:
        text = body.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        chk.fail(kind="file_rule", what="encoding", where={"file": csv_name, "byte": exc.start + (3 if has_bom else 0)},
                 expected="UTF-8", found="bytes that are not UTF-8", action="Write the file as UTF-8.")
        return
    try:
        recs = tokenize(text)
    except CsvSyntaxError as exc:
        chk.fail(kind="file_rule", what="CSV syntax", where={"file": csv_name}, expected="valid CSV",
                 found=str(exc), action="Regenerate the file; it is not valid CSV.")
        return
    want = "\r\n" if f["line_ending"] == "crlf" else "\n"
    bad_end = [r for k, r in enumerate(recs) if r.ending not in (want, "") or (r.ending == "" and k < len(recs) - 1)]
    if bad_end:
        r = bad_end[0]
        chk.fail(kind="file_rule", what="line endings", where={"file": csv_name, "line": r.line},
                 expected="CRLF (\\r\\n)" if want == "\r\n" else "LF (\\n)", found=repr(r.ending) +
                 f" on {len(bad_end)} line(s), first at line {r.line}", action="Set csv.line_ending in the spec to match the EDL.")
    if recs and (recs[-1].ending != "") != f["final_newline"]:
        chk.fail(kind="file_rule", what="final newline", where={"file": csv_name, "line": recs[-1].line},
                 expected="a line break after the last row" if f["final_newline"] else "no line break after the last row",
                 found="none" if not recs[-1].ending else "one", action="Set csv.final_newline in the spec to match the EDL.")
    blank = [r for r in recs[1:] if all(x == "" for x in r.fields)]
    if blank:
        tail = 0
        for r in reversed(recs):
            if all(x == "" for x in r.fields):
                tail += 1
            else:
                break
        if tail:
            chk.fail(kind="file_rule", what="padding", where={"file": csv_name, "line": recs[-tail].line},
                     expected="no padding (no empty rows after the data)", found=f"{tail} empty rows at the end",
                     action="Set csv.pad_to_lines to null.")
        inner = [r for r in blank if r.line < (recs[-tail].line if tail else 10**12)]
        for r in inner[:MAX_PER_COLUMN]:
            chk.fail(kind="file_rule", what="blank row", where={"file": csv_name, "line": r.line},
                     expected="no blank rows", found="a blank row", action="Find why the converter wrote an empty row.")
    if not recs:
        chk.fail(kind="file_rule", what="header row", where={"file": csv_name, "line": 1}, expected=", ".join(names),
                 found="an empty file", action="The file is empty; reconvert.")
        return

    # ---- header
    hdr = recs[0].fields
    pos: dict[str, int] = {}
    if hdr != names:
        missing = [n for n in names if n not in hdr]
        extra = [h for h in hdr if h not in names]
        if missing and extra and len(missing) == len(extra):
            for mi, ex in zip(missing, extra):
                j = hdr.index(ex)
                chk.fail(kind="header", what="column renamed", where={"line": 1, "column": mi, "col_letter": _letter(j)},
                         expected=mi, found=ex,
                         action=f"Rename output column {ex!r} to {mi!r} in the spec (the EDL name is the contract).")
        else:
            for mi in missing:
                chk.fail(kind="header", what="column missing", where={"line": 1, "column": mi,
                                                                       "col_letter": _letter(names.index(mi))},
                         expected=f"column {mi!r} at position {names.index(mi) + 1}", found="no such column",
                         action=f"The EDL column {mi!r} cannot be filled: add an output column for it to the spec.")
            for ex in extra:
                chk.fail(kind="header", what="unexpected column", where={"line": 1, "column": ex,
                                                                          "col_letter": _letter(hdr.index(ex))},
                         expected="only the EDL columns " + ", ".join(names), found=ex,
                         action=f"Remove output column {ex!r} from the spec, or add it to the EDL (new EDL version).")
        if not missing and not extra:
            moved = [(n, i) for i, n in enumerate(names) if hdr[i] != n]      # EDL column, position it belongs at
            chk.fail(kind="header", what="columns reordered",
                     where={"line": 1, "column": ", ".join(n for n, _ in moved),
                            "col_letter": ", ".join(_letter(j) for _, j in moved)},
                     expected="order " + ", ".join(names), found="order " + ", ".join(hdr),
                     action="Put the spec's output columns in the EDL order.")
    for j, h in enumerate(hdr):
        pos.setdefault(h, j)

    # ---- values
    # STRUCTURAL (always fail): required present, date/time parses with its format, number parses.
    # OBSERVED (sample-derived): exact pattern, number range, allowed values. Inferred template -> one warning per
    # column and rule (count + first location + example); confirmed -> the rule's on_violation (fail: per row).
    kept = collections.Counter()
    counts = collections.Counter()
    obs_hits: dict[tuple[str, str], dict] = {}
    allowed: dict[str, set] = {}
    for c in cols:
        if c.get("observed", {}).get("allowed_values"):
            vals, note = edl_obj.values_for(c["name"])
            if vals is None:
                chk.warn(kind="values_file_missing", what=f"{c['name']} allowed values not checked",
                         where={"column": c["name"]}, expected="the local allowed-values file", found=note,
                         action="Run scripts/derive_edl.py on this machine, or copy the local values file "
                                "(config/edl/local/, git-ignored) from the machine that has it.")
            else:
                allowed[c["name"]] = set(vals)

    def bad(kind, col, j, r, k, what, expected, found, action):
        key = (kind, col)
        counts[key] += 1
        if kept[key] < MAX_PER_COLUMN:
            kept[key] += 1
            chk.fail(kind=kind, what=what, where={"line": r.line, "row": k, "column": col, "col_letter": _letter(j)},
                     expected=expected, found=found, action=action)
        else:
            chk.failure_count += 1

    def observed(c, rule_name, j, r, k, what, expected, found, action, value):
        sev = edl_obj.severity(c["observed"][rule_name])
        if sev == "fail":
            bad(f"observed_{rule_name}", c["name"], j, r, k, what, expected, found, action)
            return
        h = obs_hits.setdefault((c["name"], rule_name), {
            "c": c, "rule": rule_name, "what": what, "expected": expected, "action": action, "count": 0,
            "where": {"line": r.line, "row": k, "column": c["name"], "col_letter": _letter(j)}, "found": found,
            "values": collections.Counter()})
        h["count"] += 1
        if rule_name == "allowed_values":
            h["values"][value] += 1

    data = recs[1:]
    clean: dict[str, set] = {c["name"]: set() for c in cols}     # values already found to break no rule
    for k, r in enumerate(data, start=1):
        if all(x == "" for x in r.fields):
            continue
        if len(r.fields) != len(hdr):
            bad("format", "(row)", 0, r, k, "column count", f"{len(hdr)} fields", f"{len(r.fields)} fields",
                "The row has a different number of fields; check quoting in the converter.")
            continue
        for c in cols:
            n = c["name"]
            if n not in pos:
                continue
            j = pos[n]
            v = r.fields[j]
            if v in clean[n]:
                continue
            before = (chk.failure_count, sum(h["count"] for h in obs_hits.values()))
            if v == "":
                if c["required"]:
                    bad("required", n, j, r, k, "required value empty", ("an id value" if c["type"] == "id" else f"a {c['type']} value"), "empty",
                        f"{n} is required by the EDL. Check the source cell for this row; the report may have "
                        "left it blank, or the spec reads the wrong cell.")
                continue
            # structural: the type parses
            if c["type"] in ("date", "time"):
                try:
                    dt.datetime.strptime(v, c["format"])
                except ValueError:
                    bad("format", n, j, r, k, f"{n} not in the EDL format",
                        f"a {c['type']} in {c.get('format_human') or c['format']}", _found(v, show),
                        f"Check the source cell; if the client now uses another {c['type']} format, update the EDL "
                        "(new version) after they confirm it.")
                    continue
            if c["type"] == "number":
                try:
                    x = float(v)
                except ValueError:
                    bad("format", n, j, r, k, f"{n} not in the EDL format", "a number", _found(v, show),
                        "The EDL says this column is a number; check the source cell and the conversion.")
                    continue
                dp = c.get("decimals")
                if dp is not None and not re.fullmatch(r"-?\d+" + (r"\.\d{%d}" % dp if dp else ""), v):
                    bad("format", n, j, r, k, f"{n} not in the EDL format",
                        f"a plain decimal with exactly {dp} decimal(s)", _found(v, show),
                        "The EDL fixes the number of decimals; check the number step of the conversion chain.")
                    continue
            case = c.get("case")
            if case and v != (v.upper() if case == "upper" else v.lower()):
                bad("format", n, j, r, k, f"{n} not in the EDL format", f"{case}-case text", _found(v, show),
                    "The EDL fixes the letter case; check the text steps of the conversion chain.")
                continue
            obs = c.get("observed", {})
            # observed: exact pattern
            pr = obs.get("pattern")
            if pr and not re.fullmatch(pr["rule"], v, re.S):
                observed(c, "pattern", j, r, k, f"{n} differs from the observed pattern",
                         f"{pr.get('words') or human_pattern(pr['rule'])} (pattern {pr['rule']}; observed in the "
                         "sample data, not yet confirmed by the client)" if not edl_obj.confirmed else
                         f"{pr.get('words') or human_pattern(pr['rule'])} (pattern {pr['rule']}; confirmed)",
                         _found(v, show), f"If this value is right, ask the client to confirm the wider rule and "
                                          f"update the EDL; otherwise check the source cell.", v)
            nr = obs.get("number")
            if nr and c["type"] == "number":
                nb, x = nr["rule"], float(v)
                why = ("below the observed minimum" if "min" in nb and x < nb["min"] else
                       "above the observed maximum" if "max" in nb and x > nb["max"] else
                       "longer than observed" if "max_chars" in nb and len(v) > nb["max_chars"] else
                       "more decimals than observed" if "max_decimals" in nb and "." in v and
                       len(v.split(".")[1]) > nb["max_decimals"] else "")
                if why:
                    observed(c, "number", j, r, k, f"{n} {why}",
                             ", ".join(f"{a} {b}" for a, b in nb.items()) + " (observed in the sample data)",
                             _found(v, show), "Check the source value; widen the EDL rule if the client confirms.", v)
            if n in allowed and v not in allowed[n]:
                observed(c, "allowed_values", j, r, k, f"new {n} value",
                         f"one of the {len(allowed[n])} {n} values seen so far (local list)", f"{v!r}",
                         f"If {v!r} is a real new {n}, add it to the local allowed-values list.", v)
            if (chk.failure_count, sum(h["count"] for h in obs_hits.values())) == before:
                clean[n].add(v)
    for (n, rule), h in obs_hits.items():
        extra = ""
        if rule == "allowed_values":
            extra = "; values: " + ", ".join(f"{v!r} x{t}" for v, t in sorted(h["values"].items()))
            found = f"{len(h['values'])} new value(s) on {h['count']} row(s){extra}"
        else:
            found = f"{h['count']} value(s) differ; first: {h['found']}"
        chk.warn(kind=f"observed_{rule}", what=h["what"], where=h["where"], count=h["count"],
                 expected=h["expected"], found=found, action=h["action"] + " (observed rule: warning while the "
                 "EDL is inferred)" if not edl_obj.confirmed else h["action"])
    if obs_hits:
        chk.details["observed_warnings"] = {f"{n}:{r}": h["count"] for (n, r), h in obs_hits.items()}
        nv = {n: sorted(h["values"]) for (n, r), h in obs_hits.items() if r == "allowed_values"}
        if nv:
            chk.details["new_values"] = nv

    # ---- excluded row types
    for x in edl["rows"]["excluded"]:
        d = x["detect"]
        if not d or d["column"] not in pos:
            continue
        j = pos[d["column"]]
        hits = [(k, r) for k, r in enumerate(data, start=1) if len(r.fields) > j and r.fields[j] == d["equals"]]
        for k, r in hits[:MAX_PER_COLUMN]:
            chk.fail(kind="excluded_row", what=f"excluded row type {x['name']} present",
                     where={"line": r.line, "row": k, "column": d["column"], "col_letter": _letter(j)},
                     expected=f"no such rows ({x['reason']})", found=f"{d['column']} = {d['equals']!r}",
                     action="The spec must exclude these rows; check its exclude rule.")

    # ---- uniqueness key
    uk = edl["checks"]["uniqueness_key"]
    if uk and all(c in pos for c in uk["columns"]):
        idx = [pos[c] for c in uk["columns"]]
        seen: dict[tuple, int] = {}
        dups = 0
        for k, r in enumerate(data, start=1):
            if len(r.fields) != len(hdr) or all(x == "" for x in r.fields):
                continue
            key = tuple(r.fields[i] for i in idx)
            if key in seen:
                dups += 1
                if dups <= MAX_PER_COLUMN:
                    first = seen[key]
                    chk.fail(kind="uniqueness", what="uniqueness key repeated",
                             where={"line": r.line, "row": k, "column": " + ".join(uk["columns"]),
                                    "col_letter": " + ".join(_letter(i) for i in idx), "first_row": first,
                                    "first_line": data[first - 1].line},
                             expected=f"each {' + '.join(uk['columns'])} once per file",
                             found=f"rows {first} and {k} (lines {data[first - 1].line} and {r.line}) have the same "
                                   + (repr(key) if show else "key"),
                             action="Check the source report for a duplicated line, or a block read twice "
                                    "(page-break continuation).")
                else:
                    chk.failure_count += 1
            else:
                seen[key] = k
        chk.details["uniqueness_key"] = {"columns": uk["columns"], "duplicates": dups}
    chk.details["rows"] = len(data)
    chk.details["by_kind"] = {f"{a}:{b}": n for (a, b), n in sorted(counts.items())}
