"""
Rules path -> draft form (Layout Builder LB-2; no AI). Puts the detector, the EDL mapper and the chain chooser
together and emits the existing draft form (src/ai/draft_form.schema.json), then compiles it with the existing
compiler into a layout spec with status draft:

    files of one report family -> EDL (client feeds) -> detect.analyse -> edl_map.map_edl -> chains.choose
      -> draft form -> compile_spec (reference mode, header-only reference from the EDL) -> spec + EDL links

Everything is written to the scratch folder given by the caller, never to config/:

    <out>/form.json            the draft form
    <out>/specs/<name>.yaml    the compiled layout (status draft); only when nothing is unresolved
    <out>/edl, conversions, mappings   copies of the config folders the layout needs, so it can be dry-run in place
    <out>/result.json          row types, mapping, chains, dropped, checks, unresolved, evidence (no cell values)

If anything is unresolved, unsupported or odd, no layout is compiled: the result lists why ("needs an engineer").
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from src.ai.compile_spec import CompileError, compile_form_with_registry, slug, to_yaml
from src.builder import chains as CH
from src.builder.detect import LineCell, Structure, after_label, analyse, field_values
from src.builder.edl_map import Mapping, map_edl, report_date_check
from src.builder.edl_resolve import resolve
from src.builder.feeds import edl_dir_for, load as load_feeds

ROOT = Path(__file__).resolve().parents[2]
FORM_SCHEMA = ROOT / "src" / "ai" / "draft_form.schema.json"
PROTECTED = ("config", "Raw", "reference", "source", "Processed", "output", "landing")


class DraftError(Exception):
    pass


@dataclass
class DraftResult:
    status: str                          # drafted | unresolved | unsupported | no_edl
    out: Path
    form: dict | None = None
    spec: dict | None = None
    spec_path: Path | None = None
    result: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- guards

def check_out(out: Path) -> Path:
    out = Path(out).resolve()
    for p in PROTECTED:
        top = (ROOT / p).resolve()
        if out == top or top in out.parents:
            raise DraftError(f"--out must be a scratch folder, not under {p}/ ({out})")
    if (ROOT / "demo" / "config").resolve() in [out, *out.parents]:
        raise DraftError(f"--out must be a scratch folder, not under demo/config/ ({out})")
    return out


# --------------------------------------------------------------------------- form

def _cell(c: LineCell, trims: dict) -> dict:
    fields = []
    for n, f in enumerate(c.fields, 1):
        f = dict(f)
        if (c.col, c.label, n) in trims:
            f["trim"] = trims[(c.col, c.label, n)]
        fields.append(f)
    return {"col": c.col, "label": c.label, "fields": fields}


def build_form(st: Structure, mp: Mapping) -> dict:
    lv_forms = []
    for lv in st.levels[:1]:
        same = [c for _, c in st.line_cells() if c.label == lv.key.split("#")[0]]
        key = lv.key if len(same) <= 1 else lv.key.replace("#", f"@{lv.cells[0].col}#")
        lv_forms.append({"start": {"cells": [_cell(c, mp.trims) for c in lv.cells]}, "key": [key],
                         "continuation": lv.continuation, "has_orphan_headers": lv.orphans > 0,
                         "context_lines": [{"cells": [_cell(c, mp.trims) for c in ln]} for ln in lv.context]})
    totals = [_totals_form(st, t) for t in st.totals]
    return {
        "title": st.title or "",
        "title_repeats_per_section": st.title_repeats,
        "header": {"labels": st.header_labels, "cols": st.header_cols,
                   "repeats": any(i.type == "repeated_header" for f in st.files for i in f.rows.values()),
                   "last_col": st.last_col},
        "report_lines": [{"cells": [_cell(c, mp.trims) for c in ln]} for ln in st.report_lines],
        "levels": lv_forms,
        "noise_lines": [{"col": c, "prefix": p} for c, p in st.noise],
        "totals": totals,
        "excludes": mp.excludes,
        "data_row": {"conditions": st.data_conditions},
        "output": [{"name": n, "item": s.item, "fill_down": s.fill_down, "convert": "passthrough"}
                   for n, s in mp.columns.items() if s],
        "dropped": mp.dropped,
        "checks": mp.checks,
    }


def _totals_rows(st: Structure, t) -> list[tuple]:
    return [(f, r) for f in st.files for r, i in f.rows.items() if i.type == "totals"
            and str(f.cells[r].get(t.col, "")).strip().startswith(t.text)]


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _totals_form(st: Structure, t) -> dict:
    """The totals line: its label cell, the count cell ('3 orders') and, per summed column, a number condition on the
    heading column; a value column that is not the heading's own column (Sales over E:F, values in F) or that holds
    text numbers ('1,184') becomes a non-empty cell of the line instead."""
    cells = [{"col": t.col, "label": t.text, "fields": []}]
    rows = _totals_rows(st, t)
    numeric = []
    for k in t.numeric_spans:
        lab = k.rsplit("#", 1)[0]
        vc = st.value_col.get(k)
        heading_col = next((c for c, lbl, kk in zip(st.header_cols, st.header_labels, _span_keys(st)) if kk == k), None)
        if vc and (vc != heading_col or not all(_is_num(f.cells[r].get(vc)) for f, r in rows)):
            cells.append({"col": vc, "label": "", "fields": []})
        else:
            numeric.append(k if st.header_labels.count(lab) > 1 else lab)
    out = {"level": t.level, "line": {"cells": cells}, "numeric_columns": numeric}
    if t.count_col:
        cells.append({"col": t.count_col, "label": "", "fields": []})
        sk = st.span_of_col(t.count_col)
        if sk:
            out["count_column"] = sk if st.header_labels.count(sk.rsplit("#", 1)[0]) > 1 else sk.rsplit("#", 1)[0]
    return out


def _span_keys(st: Structure) -> list[str]:
    seen: dict[str, int] = {}
    keys = []
    for lab in st.header_labels:
        seen[lab] = seen.get(lab, 0) + 1
        keys.append(f"{lab}#{seen[lab]}")
    return keys


def column_values(st: Structure, mp: Mapping, name: str) -> list:
    return [v for v, _ in column_values_where(st, mp, name)]


def column_values_where(st: Structure, mp: Mapping, name: str) -> list[tuple[object, tuple[str, int]]]:
    """(value, (file name, Excel row)) of every sample value of an EDL column; for a report/block field the row is
    that of the line it is read from."""
    s = mp.columns[name]
    if s.kind == "span":
        return [(v, (f.path.name, r)) for f, r, v in st.span_values(s.key)]
    c = s.cell
    out = []
    for f in st.files:
        for r in sorted(f.rows):
            v = f.cells[r].get(c.col)
            if f.rows[r].type in ("report_field", "block_start", "block_field") and isinstance(v, str) \
                    and v.strip().startswith(c.label):
                vals = field_values(LineCell(c.col, c.label, _cell(c, mp.trims)["fields"], [after_label(v, c.label)]))
                out += [(x, (f.path.name, r)) for x in vals[s.field_no - 1]]
    if len(out) != len(field_values(LineCell(c.col, c.label, _cell(c, mp.trims)["fields"], c.values))[s.field_no - 1]):
        cell = LineCell(c.col, c.label, _cell(c, mp.trims)["fields"], c.values)
        return [(v, ("", 0)) for v in field_values(cell)[s.field_no - 1]]
    return out


def data_rows_per_file(st: Structure) -> dict[str, int]:
    return {f.path.name: sum(1 for i in f.rows.values() if i.type == "data") for f in st.files}


def date_formats(choice, col: dict, base: Path | None) -> list[str]:
    """The strptime formats a date column's source text is read with: the date step's inputs, or the EDL format for
    passthrough."""
    conv = choice.convert if choice else None
    if conv == "passthrough":
        return [col["format"]] if col.get("format") else []
    steps = conv
    if isinstance(conv, dict) and "use" in conv and base:
        doc = CH.named_chains(base).get(conv["use"]) or {}
        steps = doc.get("chain") or []
    out = []
    for stp in steps if isinstance(steps, list) else []:
        if isinstance(stp, dict) and "date" in stp:
            out += stp["date"].get("input") or []
    return out


# --------------------------------------------------------------------------- spec augmentation

def _output_filename(st: Structure, edl: dict, reg, files: list[Path]) -> tuple[dict | None, str]:
    f = edl["file"]
    pat = f.get("name_pattern")
    if pat and all(re.fullmatch(pat, p.stem + ".csv") for p in files):
        return {"template": "{stem}.csv"}, "the EDL file name is the source file's name with .csv"
    nd = f.get("name_date") or {}
    ex = f.get("name_example")
    if not (pat and ex and nd.get("group")):
        return None, "the EDL file name rule has no example or date group"
    m = re.fullmatch(pat, ex)
    if not m or m.group(nd["group"]) is None:
        return None, "the EDL file name example does not match its own pattern"
    template = ex[: m.start(nd["group"])] + "{report_date}" + ex[m.end(nd["group"]):]
    # the date field: a report line named in the EDL's meaning, else the only report date field
    dates = [(c, n) for ln in st.report_lines for c in ln for n, fd in enumerate(c.fields, 1)
             if fd["type"] == "date" or n in c.date_formats]
    meaning = str(nd.get("meaning") or "")
    named = [(c, n) for c, n in dates if c.label in meaning or c.label.rstrip(": ") in meaning]
    pick = named if len({id(c) for c, _ in named}) == 1 else (dates if len(dates) == 1 else [])
    if not pick:
        return None, (f"cannot tell which report date names the output file ({len(dates)} date fields; the EDL "
                      "meaning names none of them)")
    c, n = pick[0]
    vals = field_values(c)[n - 1]
    parse = c.date_formats.get(n) or next((p for p in CH.DATE_IN if vals and all(_parses(v, p) for v in vals)), None)
    if parse is None:
        return None, f"the {c.label!r} date is in no known format"
    item = f"{c.label}#{n}"
    fname = next((nm for nm, it in reg.item_of.items() if it.replace(f"@{c.col}", "") == item), None)
    if fname is None:
        return None, f"no compiled field for {item!r}"
    return ({"template": template, "vars": {"report_date": {"field": fname, "parse": parse, "format": nd["format"]}}},
            f"the EDL file name example with the {c.label!r} date as {nd['format']}")


def _parses(v: str, fmt: str) -> bool:
    try:
        dt.datetime.strptime(v.strip(), fmt)
        return True
    except ValueError:
        return False


def _header_reference(edl: dict, path: Path) -> Path:
    f = edl["file"]
    nl = "\r\n" if f.get("line_ending") == "crlf" else "\n"
    body = ",".join(c["name"] for c in edl["columns"]) + nl
    path.write_bytes((b"\xef\xbb\xbf" if f.get("bom") else b"") + body.encode("utf-8"))
    return path


def augment(doc: dict, reg, st: Structure, edl: dict, choices: dict, feed: dict, files: list[Path],
            clients: list[str]) -> list[str]:
    problems = []
    ecols = {c["name"]: c for c in edl["columns"]}
    doc["name"] = f"draft_{edl['identity']['name']}_{slug(st.title or 'layout')[:30]}"
    doc["edl"] = edl["identity"]["name"]
    doc["clients"] = clients
    doc["status"] = "draft"
    doc["description"] = ("Drafted by the Layout Builder rules path (no AI) from the client's EDL and "
                          f"{len(files)} sample file(s). Every mapping, exclusion and dropped item needs review.")
    doc["notes"] = ["Drafted by code (rules path), compiled by code; never auto-approved."]
    for col in doc["output"]["columns"]:
        e = ecols[col["name"]]
        col["convert"] = choices[col["name"]].convert
        v = {"required": bool(e.get("required"))}
        if e.get("type") in ("date", "time") and e.get("format"):
            v["strptime"] = e["format"]
        col["validate"] = v
    f = edl["file"]
    doc["csv"] = {"encoding": f["encoding"], "bom": f["bom"], "line_ending": f["line_ending"],
                  "final_newline": f["final_newline"], "quoting": f["quoting"],
                  "header": [c["name"] for c in edl["columns"]], "pad_to_lines": None}
    of, why = _output_filename(st, edl, reg, files)
    if of is None:
        problems.append(f"output file name: {why}")
        of = {"template": "{stem}.csv"}
    doc["feeds"] = [{"name": feed["name"], "filename_regex": feed["regex"], "output_filename": of}]
    doc["references"] = {"dir": None, "files": []}
    return problems


# --------------------------------------------------------------------------- layout change

def header_diff(old: dict, new: dict) -> dict:
    """Added / removed / renamed column headings between two layouts (a renamed heading keeps its column)."""
    of, nf = old.get("fingerprint") or {}, new.get("fingerprint") or {}
    o = list(zip(of.get("header_cols") or [], of.get("header_labels") or []))
    n = list(zip(nf.get("header_cols") or [], nf.get("header_labels") or []))
    removed = [x for x in o if x[1] not in {lab for _, lab in n}]
    added = [x for x in n if x[1] not in {lab for _, lab in o}]
    renamed = []
    for col, lab in list(removed):
        hit = next((a for a in added if a[0] == col), None)
        if hit and len(o) == len(n):
            renamed.append({"col": col, "from": lab, "to": hit[1]})
            removed.remove((col, lab))
            added.remove(hit)
    moved = [{"label": lab, "from": oc, "to": nc} for oc, lab in o for nc, l2 in n
             if lab == l2 and oc != nc]
    return {"added": [{"col": c, "label": lab} for c, lab in added],
            "removed": [{"col": c, "label": lab} for c, lab in removed], "renamed": renamed, "moved": moved}


def find_layout_change(doc: dict, dirs: list[Path], skip: list[Path] | None = None) -> dict | None:
    """An existing layout (approved or draft) with the same client and feed: the new family is a CHANGE of it.
    skip: layout files not to compare with (a redraft of v1 is not a change of its own later versions)."""
    skipped = {Path(x).resolve() for x in skip or []}
    clients = set(doc.get("clients") or [])
    feed = (doc.get("feeds") or [{}])[0].get("name")
    hits = []
    for d in dirs:
        for p in sorted(Path(d).glob("*.yaml")):
            if p.resolve() in skipped:
                continue
            try:
                old = yaml.safe_load(p.read_text(encoding="utf-8"))
            except (yaml.YAMLError, OSError):
                continue
            if not isinstance(old, dict) or old.get("fingerprint") == doc.get("fingerprint"):
                continue                       # the same layout, not a change of it
            if clients & set(old.get("clients") or []) and feed in [f.get("name") for f in old.get("feeds") or []] \
                    and old.get("edl") == doc.get("edl"):
                hits.append((p, old))
    if not hits:
        return None
    hits.sort(key=lambda h: (h[1].get("status") != "approved", -int(h[1].get("version") or 0)))
    p, old = hits[0]
    diff = header_diff(old, doc)
    return {"label": f"layout change vs {old['name']} v{old.get('version', 1)}", "vs": old["name"],
            "vs_version": old.get("version", 1), "vs_status": old.get("status"), "vs_file": str(p),
            "header": diff, "others": [h[1]["name"] for h in hits[1:]]}


# --------------------------------------------------------------------------- driver

def _resolve_edl(files: list[Path], clients_path: Path | None, client: str | None, edl_path: Path | None):
    res = resolve(str(files[0]), str(clients_path) if clients_path else None, client)
    cp = Path(clients_path) if clients_path else ROOT / "config" / "clients.yaml"
    if edl_path:
        from src.edl.template import EdlError, load_edl
        try:
            edl = load_edl(Path(edl_path)).doc
        except EdlError as exc:
            raise DraftError(f"--edl {edl_path}: not a valid EDL template: {exc}") from exc
        return res, edl, Path(edl_path).parent.parent, {"name": "main", "regex": ""}, \
            edl["identity"].get("clients") or [edl["identity"]["client"]]
    if not res.ok:
        return res, None, None, None, None
    edl_file = edl_dir_for(cp) / f"{res.edl}.yaml"
    edl = yaml.safe_load(edl_file.read_text(encoding="utf-8"))
    cfg = load_feeds(cp)
    fd = next((fe for c in cfg.clients if c.name == res.client for fe in c.feeds if fe.name == res.feed), None)
    feed = {"name": fd.name if fd else "main", "regex": fd.file_regex if fd else ""}
    return res, edl, edl_file.parent.parent, feed, [res.client]


def draft(files: list[Path], out: Path, *, clients_path: Path | None = None, client: str | None = None,
          edl_path: Path | None = None, compare_with: list[Path] | None = None,
          compare_only: bool = False, compare_skip: list[Path] | None = None) -> DraftResult:
    """compare_with: folders of existing layouts (approved or draft) a new family may be a change of; config/specs
    is one of them unless compare_only (the background builder: only the workspace's own layouts folder)."""
    files = [Path(f) for f in files]
    out = check_out(out)
    out.mkdir(parents=True, exist_ok=True)
    res, edl, base, feed, clients = _resolve_edl(files, clients_path, client, edl_path)
    result: dict = {"builder": "rules", "files": [p.name for p in files],
                    "edl_resolution": res.to_dict() if hasattr(res, "to_dict") else {}, "status": None}
    if edl is None:
        result.update(status="no_edl", needs_engineer=True, reason=res.reason)
        _write(out / "result.json", result)
        return DraftResult("no_edl", out, result=result)
    if not feed["regex"]:
        from src.ai.compile_spec import filename_regex
        feed["regex"] = filename_regex(files[0].name)
    result["edl"] = {"name": edl["identity"]["name"], "version": edl["identity"].get("version"),
                     "status": edl["identity"].get("status")}
    st = analyse(files)
    left_out = {}
    if st.file_problems:
        left_out = dict(st.file_problems)
        basis = [p for p in files if p.name not in left_out]
        if basis:
            st = analyse(basis)
            left_out.update(st.file_problems)
            files = [p for p in basis if p.name not in st.file_problems]
            if st.file_problems and files:
                st = analyse(files)
        else:
            files = []
    result["files_left_out"] = [{"file": k, "problems": v} for k, v in sorted(left_out.items())]
    result["basis_files"] = [p.name for p in files]
    if not files:
        result.update(status="unsupported", needs_engineer=True,
                      unsupported=["no sample file has a structure the detector can explain"])
        _write(out / "result.json", result)
        return DraftResult("unsupported", out, result=result)
    result["structure"] = _structure(st)
    if st.unsupported:
        result.update(status="unsupported", needs_engineer=True, unsupported=st.unsupported)
        _write(out / "result.json", result)
        return DraftResult("unsupported", out, result=result)
    mp = map_edl(st, edl)
    rec = edl.get("records") or {}
    max_share = rec.get("max_exception_share") if rec.get("on_invalid_record") == "quarantine" else None
    per_file = data_rows_per_file(st)
    choices = {}
    for col in edl["columns"]:
        s = mp.columns.get(col["name"])
        if s is None:
            continue
        vw = column_values_where(st, mp, col["name"])
        choices[col["name"]] = CH.choose(col, [v for v, _ in vw], base, where=[w for _, w in vw],
                                         max_share=max_share if s.kind == "span" else None, rows_per_file=per_file)
    ecol = {c["name"]: c for c in edl["columns"]}
    dfm = {n: date_formats(c, ecol[n], base) for n, c in choices.items() if ecol[n].get("type") == "date"}
    rdc, rdc_why = report_date_check(st, edl, mp, dfm)
    if rdc:
        mp.checks.append(rdc)
    result["report_date_check"] = rdc_why
    result["expected_record_exceptions"] = [{"column": n, **p} for n, c in choices.items() for p in c.problems]
    unresolved = list(mp.unresolved)
    rd_listed = [b["name"] for b in (edl.get("checks") or {}).get("business") or []
                 if b.get("spec_check_kind") == "report_date_consistency"]
    if rd_listed and not rdc:
        unresolved.append({"what": "check", "name": rd_listed[0], "reason": f"the EDL asks for a report-date check: "
                                                                             f"{rdc_why}"})
    unresolved += [{"what": "conversion", "column": n, "reason": c.evidence}
                   for n, c in choices.items() if c.convert is None]
    unresolved += [{"what": "structure", "reason": a} for a in st.anomalies]
    form = build_form(st, mp)
    errs = sorted(Draft202012Validator(json.loads(FORM_SCHEMA.read_text())).iter_errors(form), key=str)
    unresolved += [{"what": "form", "reason": f"draft form schema: {e.message}"} for e in errs]
    _write(out / "form.json", form)
    result.update(_mapping_result(st, mp, choices, form))
    result["row_types"] = st.counts()
    if unresolved:
        result.update(status="unresolved", needs_engineer=True, unresolved=unresolved)
        _write(out / "result.json", result)
        _write_rows(out, st)
        return DraftResult("unresolved", out, form=form, result=result)
    # compile in scratch
    ref = _header_reference(edl, out / "edl_header_only.csv")
    try:
        doc, reg = compile_form_with_registry(form, sample=files[0], mode="reference", reference=ref,
                                              project_root=ROOT)
    except CompileError as exc:
        result.update(status="unresolved", needs_engineer=True,
                      unresolved=[{"what": "compile", "reason": p} for p in exc.args[0]])
        _write(out / "result.json", result)
        _write_rows(out, st)
        return DraftResult("unresolved", out, form=form, result=result)
    ref.unlink()
    probs = augment(doc, reg, st, edl, choices, feed, files, clients)
    if probs:
        result.update(status="unresolved", needs_engineer=True, unresolved=[{"what": "spec", "reason": p}
                                                                              for p in probs])
        _write(out / "result.json", result)
        _write_rows(out, st)
        return DraftResult("unresolved", out, form=form, spec=doc, result=result)
    change = find_layout_change(doc, list(compare_with or []) if compare_only else
                                [ROOT / "config" / "specs", *(compare_with or [])], compare_skip)
    if change:
        doc["name"] = change["vs"]
        doc["version"] = int(change["vs_version"]) + 1
        h = change["header"]
        doc["notes"].append(f"{change['label']}: headings added {[x['label'] for x in h['added']]}, removed "
                            f"{[x['label'] for x in h['removed']]}, renamed "
                            f"{[(x['from'], x['to']) for x in h['renamed']]}.")
        result["layout_change"] = change
    spec_dir = out / "specs"
    spec_dir.mkdir(exist_ok=True)
    for sub in ("edl", "conversions", "mappings"):
        if (base / sub).is_dir() and not (out / sub).exists():
            shutil.copytree(base / sub, out / sub, ignore=shutil.ignore_patterns("history"))
    sp = spec_dir / f"{doc['name']}.yaml"
    sp.write_text("# Drafted by the Layout Builder rules path (scratch copy; status draft).\n" + to_yaml(doc),
                  encoding="utf-8")
    from src.converter.spec import SpecError, load_spec
    try:
        load_spec(sp)
    except SpecError as exc:
        sp.unlink()
        result.update(status="unresolved", needs_engineer=True,
                      unresolved=[{"what": "spec", "reason": f"the compiled layout does not load: {exc}"}])
        _write(out / "result.json", result)
        _write_rows(out, st)
        return DraftResult("unresolved", out, form=form, spec=doc, result=result)
    result.update(status="drafted", needs_engineer=False, unresolved=[], spec=str(sp.relative_to(out)),
                  output_filename=doc["feeds"][0]["output_filename"])
    _write(out / "result.json", result)
    _write_rows(out, st)
    return DraftResult("drafted", out, form=form, spec=doc, spec_path=sp, result=result)


# --------------------------------------------------------------------------- result.json

def _structure(st: Structure) -> dict:
    return {"title": st.title, "title_repeats": st.title_repeats, "header_labels": st.header_labels,
            "header_cols": st.header_cols, "last_col": st.last_col, "value_columns": st.value_col,
            "levels": [{"label": lv.label, "key": lv.key, "continuation": lv.continuation, "blocks": lv.blocks,
                        "orphan_headers": lv.orphans, "continuations": lv.continuations,
                        "empty_blocks": lv.empty_blocks,
                        "context_lines": [[c.label for c in ln] for ln in lv.context]} for lv in st.levels],
            "report_lines": [[{"col": c.col, "label": c.label, "fields": [f["type"] for f in c.fields]}
                              for c in ln] for ln in st.report_lines],
            "noise": [{"col": c, "prefix": p} for c, p in st.noise],
            "totals": [t.__dict__ for t in st.totals], "data_conditions": st.data_conditions,
            "unsupported": st.unsupported, "anomalies": st.anomalies, "notes": st.notes}


def _mapping_result(st: Structure, mp: Mapping, choices: dict, form: dict) -> dict:
    cols = []
    for n, s in mp.columns.items():
        c = choices.get(n)
        cols.append({"column": n, "item": s.item if s else None, "kind": s.kind if s else None,
                     "how": s.how if s else None, "confidence": s.confidence if s else None,
                     "evidence": s.evidence if s else None, "fill_down": s.fill_down if s else None,
                     "chain": c.convert if c else None, "chain_how": c.how if c else None,
                     "chain_evidence": c.evidence if c else None})
    return {"mapping": cols, "dropped": mp.dropped, "excludes": mp.excludes, "checks": mp.checks,
            "checks_covered_elsewhere": mp.covered_elsewhere, "checks_not_expressible": mp.cannot_express,
            "exclusion_candidates": mp.exclusion_candidates, "mapping_notes": mp.notes}


def _write_rows(out: Path, st: Structure) -> None:
    """Per file and Excel row: type, confidence and evidence (an index into a shared evidence list)."""
    ev: dict[str, int] = {}
    rows = {}
    for f in st.files:
        lst = []
        for r in sorted(f.rows):
            i = f.rows[r]
            if i.type == "blank":
                continue
            lst.append([r, i.type, i.confidence, ev.setdefault(i.evidence, len(ev))])
        rows[f.path.name] = lst
    _write(out / "rows.json", {"evidence": list(ev), "rows": rows})


def _write(p: Path, obj) -> None:
    p.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def summary(r: DraftResult) -> str:
    res = r.result
    L = [f"status: {r.status}" + ("  (needs an engineer)" if res.get("needs_engineer") else "")]
    if res.get("edl"):
        L.append(f"EDL: {res['edl']['name']} v{res['edl']['version']} ({res['edl']['status']})")
    for m in res.get("mapping", []):
        L.append(f"  {m['column']:<24} <- {m['item'] or 'UNRESOLVED'}"
                 + (f"  fill_down {m['fill_down']}" if m.get("fill_down") else "")
                 + (f"  chain {json.dumps(m['chain'])}" if m.get("chain") is not None else ""))
    for u in res.get("unresolved", []) or []:
        L.append(f"  UNRESOLVED {u.get('what')}: {u.get('column') or u.get('name') or u.get('span') or ''} "
                 f"{u['reason']}".rstrip())
    if res.get("reason"):
        L.append(f"  reason: {res['reason']}")
    for u in res.get("unsupported", []) or []:
        L.append(f"  UNSUPPORTED {u}")
    for c in res.get("checks_not_expressible", []):
        L.append(f"  check not expressible yet: {c['check']}")
    if res.get("layout_change"):
        lc = res["layout_change"]
        h = lc["header"]
        L.append(f"  {lc['label']}: added {[x['label'] for x in h['added']]}, removed "
                 f"{[x['label'] for x in h['removed']]}, renamed {[(x['from'], x['to']) for x in h['renamed']]}")
    for x in res.get("files_left_out") or []:
        L.append(f"  FILE LEFT OUT {x['file']}: {'; '.join(x['problems'])}")
    tr = res.get("test_run")
    if tr:
        L.append(f"test run: {'PROPOSED' if res.get('proposed') else 'NOT PROPOSED'} ({tr['why']})")
        for e in tr["files"]:
            L.append(f"  {e['file']:<40} {e['outcome']:<15} reference {e.get('reference', '-')}")
            for p in e["problems"]:
                L.append(f"      {p['class']}: {p['what']}" + "".join(
                    f" {k}={p[k]}" for k in ("cells", "excel_rows", "column", "count") if k in p))
    if r.spec_path:
        L.append(f"layout: {r.spec_path}")
    L.append(f"result: {r.out / 'result.json'}")
    return "\n".join(L)
