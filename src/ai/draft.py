"""
AI layout drafting: preview -> model fills the draft form -> code compiles a spec -> dry run -> validator.

The loop:
  model reply -> form schema check -> compile -> spec checks -> engine dry run on the sample -> validator
  (-> reference comparison in reference mode). If anything fails, a concise error list WITH examples goes
  back to the model, for up to `retries` more attempts. Every attempt is recorded.

The model never edits data, never writes a regex, and never runs on daily files. A drafted spec is written
only into output/drafts/...; it is never copied into config/specs or approved automatically.
"""

from __future__ import annotations

import collections
import csv
import datetime as dt
import difflib
import hashlib
import io
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from src.ai import ollama_client
from src.ai.compile_spec import CompileError, compile_form_with_registry, norm_label, slug, to_yaml
from src.ai.preview import build_preview
from src.converter.compare import compare_bytes
from src.converter.engine import convert_file
from src.converter.fingerprint import detect
from src.converter.reader import iter_rows
from src.converter.spec import SpecError, build_spec, load_all, load_spec
from src.profiler.profile import char_shape
from src.validator.checks import validate

ROOT = Path(__file__).resolve().parents[2]
FORM_SCHEMA = json.loads((Path(__file__).parent / "draft_form.schema.json").read_text(encoding="utf-8"))
PROMPT = ROOT / "config" / "prompts" / "draft_form.md"
MAX_EXAMPLES = 5


@dataclass
class DraftConfig:
    url: str = "http://127.0.0.1:11434"
    model: str = "qwen3:14b"
    think: bool = False
    temperature: float = 0
    seed: int = 42
    num_ctx: int = 16384
    timeout: float = 300
    retries: int = 3

    @classmethod
    def from_settings(cls, s: dict, **over) -> "DraftConfig":
        o = s["ollama"]
        c = cls(url=o["url"], model=o["model"], think=bool(o.get("think", False)),
                temperature=o["options"].get("temperature", 0), seed=o["options"].get("seed", 42),
                num_ctx=o["options"].get("num_ctx", 16384), timeout=o.get("request_timeout_s", 300))
        for k, v in over.items():
            if v is not None:
                setattr(c, k, v)
        return c


class DraftError(Exception):
    pass


# --------------------------------------------------------------------------- prompt

def reference_block(ref: Path, mask: bool) -> str:
    b = ref.read_bytes().decode("utf-8-sig")
    rows = [r for r in csv.reader(io.StringIO(b, newline="")) if any(r)]
    head, data = rows[0], rows[1:6]
    show = (lambda v: char_shape(v)) if mask else (lambda v: v)
    lines = ["Reference CSV header (the output must have exactly these columns, in this order):",
             json.dumps(head), "First rows of the reference CSV" + (" (masked: a = letters, 9 = digits)" if mask else "") + ":"]
    lines += [json.dumps([show(v) for v in r]) for r in data]
    return "\n".join(lines)


def detected_facts(fp, preview) -> str:
    """Facts found deterministically by code, offered to the model to verify."""
    labels = collections.Counter()
    for sh, n in preview.shape_counts.items():
        for m in re.finditer(r"([A-Z]+):\w+\[([^\]]*:)\]", sh):
            labels[(m.group(1), m.group(2))] += n
    lines = ["Detected by code (verify, and use exactly unless clearly wrong):",
             f"- title: {fp.title!r} in cell {fp.title_cell}",
             f"- column-header row: row {fp.header_row}; labels {json.dumps(fp.header_labels)} in columns "
             f"{json.dumps(fp.header_cols)}",
             "- label prefixes found at the start of cells (column, label, rows): " +
             ", ".join(f"{c} {lab!r} x{n}" for (c, lab), n in labels.most_common(25))]
    return "\n".join(lines)


def build_messages(preview_text: str, mode: str, reference: Path | None, mask: bool, facts: str = "") -> list[dict]:
    task = ["TASK", facts] if facts else ["TASK"]
    if mode == "reference":
        task.append("Fill the form so the generated CSV equals the client's reference CSV exactly.")
        task.append(reference_block(reference, mask))
        task.append("Map each reference column to a header label (source span) or a captured field (source field). "
                    "Everything else you read must be listed in dropped (with a reason) or be noise/structure.")
    else:
        task.append("There is no reference CSV. Describe the layout; leave output and dropped as empty lists "
                    "(code will propose every field and column for a person to decide).")
    task.append("<sheet>\n```\n" + preview_text + "\n```\n</sheet>")
    return [{"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
            {"role": "user", "content": "\n\n".join(task)}]


def feedback(errors: list[str]) -> str:
    return ("The form you sent produced these problems when compiled and run on the sheet. Fix them and reply "
            "with the COMPLETE corrected form (JSON only):\n- " + "\n- ".join(errors))


# --------------------------------------------------------------------------- one attempt

def evaluate(reply: str, n: int, *, sample: Path, mode: str, reference: Path | None, work: Path, preview,
             drafted_by: dict, mask: bool, normalize: bool = True) -> dict:
    out: dict = {"errors": [], "success": False, "normalizations": []}
    errs = out["errors"]
    try:
        form = json.loads(reply)
    except json.JSONDecodeError as exc:
        errs.append(f"The reply is not valid JSON ({exc.msg} at character {exc.pos}).")
        return out
    out["form"] = form
    schema_errs = sorted(Draft202012Validator(FORM_SCHEMA).iter_errors(form), key=lambda e: list(e.absolute_path))
    for e in schema_errs[:8]:
        errs.append(f"form field {'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message}")
    if schema_errs:
        return out
    if normalize:
        out["normalizations"] = normalize_form(form)
    lint = lint_form(form, mode, fp_of(sample))
    if lint:
        errs += lint
        return out
    try:
        doc, reg = compile_form_with_registry(form, sample=sample, mode=mode, reference=reference,
                                              drafted_by={**drafted_by, "attempts": n}, project_root=ROOT)
    except CompileError as exc:
        errs += exc.problems
        return out
    except Exception as exc:              # a malformed but schema-valid form must not crash the loop
        errs.append(f"compile: {type(exc).__name__}: {exc}")
        return out
    spec_path = work / (f"spec_attempt{n}.yaml" if normalize else f"spec_attempt{n}_raw.yaml")
    spec_path.write_text(to_yaml(doc), encoding="utf-8")
    out["spec_path"] = spec_path
    try:
        spec = build_spec(yaml.safe_load(spec_path.read_text(encoding="utf-8")), str(spec_path))
    except SpecError as exc:
        errs += [translate(f"spec: {p}", reg) for p in exc.problems[:10]]
        return out
    try:
        res = convert_file(sample, spec=spec, dry_run=True, out_root=work,
                           run_id=f"attempt{n}" if normalize else f"attempt{n}_raw")
    except Exception as exc:
        errs.append(f"dry run crashed: {type(exc).__name__}: {exc}")
        return out
    out["result"] = res
    rep = res.report
    if res.status == "needs_layout":
        fp = rep["fingerprint"]
        errs.append(f"title/header do not match the sheet. Detected title {fp['title']!r}, header labels "
                    f"{fp['header_labels']} in columns {fp['header_cols']} (row {fp['header_row']}).")
        return out
    unclassified = rep.get("unclassified_rows", [])
    if rep.get("rule_counts", {}).get("UNCLASSIFIED"):
        by_shape = collections.defaultdict(list)
        rows_all = _unclassified_rows(rep)
        for r in rows_all:
            by_shape[preview.shapes.get(r, "?")].append(r)
        top = sorted(by_shape.items(), key=lambda kv: -len(kv[1]))[:MAX_EXAMPLES]
        errs.append(f"{rep['rule_counts']['UNCLASSIFIED']} rows match no rule. Examples by row shape: " +
                    "; ".join(f"{len(v)} x '{sh}' (e.g. row {v[0]})" for sh, v in top) +
                    ". Fix: describe these lines (report_lines, levels, noise_lines, totals or excludes), or relax "
                    "data_row.conditions if they are data rows.")
    other = [e for e in rep.get("errors", []) if "no rule matches" not in e and not e.startswith("checks failed")]
    errs += [translate(f"dry run: {e}", reg) for e in other[:MAX_EXAMPLES]]
    for c in rep.get("checks", []):
        if c["status"] == "fail":
            errs.append(translate(f"check {c['name']} failed {c['failure_count']} times, e.g. {c['failures'][:2]}. "
                                  "Fix: check that the columns and lines of this check are the right ones, or remove "
                                  "the check if it does not apply.", reg))
    if rep.get("rowledger"):
        cert = validate(sample, res.report_path, spec_name=str(spec_path), write=True)
        out["certificate"] = cert
        for c in cert["checks"]:
            if c["status"] != "fail" or c["name"] in ("artifacts",):
                continue
            if c["name"] == "excel_to_csv":
                errs += leftover_feedback(c, reg, spec)
            elif c["name"] == "control_totals":
                errs.append(translate(f"validator control_totals: {c['failure_count']} problem(s), e.g. "
                                      f"{c['failures'][:2]}. Fix: check the totals line, block_totals columns and "
                                      "exclusions (sum_in_totals).", reg))
            elif c["name"] == "reference_match":
                continue
            else:
                errs.append(translate(f"validator {c['name']}: {c['failure_count']} problem(s), e.g. "
                                      f"{c['failures'][:2]}", reg))
    if mode == "reference" and res.csv_path:
        cmp = compare_bytes(res.csv_path.read_bytes(), reference.read_bytes(), show_values=not mask, max_diffs=5)
        out["compare"] = cmp
        if not cmp["identical"]:
            errs.append("the CSV differs from the reference: " + "; ".join(
                json.dumps(d)[:300] for d in cmp["differences"][:MAX_EXAMPLES]) +
                ". Fix: check the item, fill_down and convert of the columns named above (e.g. trim=false keeps "
                "leading spaces exactly; excel_general writes numbers as Excel shows them).")
    elif mode == "reference" and res.status == "ok" and not res.csv_path:
        errs.append("no CSV was produced")
    cert = out.get("certificate")
    out["success"] = (not errs and res.status == "ok" and cert is not None and cert["result"] == "PASSED"
                      and (mode == "proposal" or out.get("compare", {}).get("identical", False)))
    return out


_FP_CACHE: dict = {}


def fp_of(sample: Path):
    if sample not in _FP_CACHE:
        first = []
        for item in iter_rows(sample, 0, data_only=True):
            first.append(item)
            if len(first) >= 60:
                break
        _FP_CACHE[sample] = detect(first)
    return _FP_CACHE[sample]


def normalize_form(form: dict) -> list[str]:
    """Deterministic fixes for unambiguous slips. Every change is recorded (attempt log and review) and counted."""
    notes: list[str] = []
    hdr = form["header"]
    clean = [re.sub(r"#\d+$", "", x) for x in hdr["labels"]]
    if clean != hdr["labels"]:
        notes.append(f"header labels {hdr['labels']} -> {clean} (the '#n' suffix is only used in items)")
        hdr["labels"] = clean
    level_lines = set()
    for lv in form["levels"]:
        for ln in [lv["start"], *lv["context_lines"]]:
            if ln["cells"]:
                level_lines.add((ln["cells"][0]["col"], norm_label(ln["cells"][0].get("label", ""))))
    keep = []
    for ln in form["report_lines"]:
        k = (ln["cells"][0]["col"], norm_label(ln["cells"][0].get("label", ""))) if ln["cells"] else None
        if k in level_lines:
            notes.append(f"report_lines: removed the {ln['cells'][0].get('label', '')!r} line (already a level line)")
        else:
            keep.append(ln)
    form["report_lines"] = keep
    described = level_lines | {(ln["cells"][0]["col"], norm_label(ln["cells"][0].get("label", ""))) for ln in keep if ln["cells"]}
    totals_labels = {norm_label(c.get("label", "")) for t in form["totals"] for c in t["line"]["cells"] if c.get("label")}
    nl = []
    for n in form["noise_lines"]:
        if any(n["col"] == c and lab and norm_label(n["prefix"]).startswith(lab) for c, lab in described):
            notes.append(f"noise_lines: removed {n['prefix']!r} (described as a report or level line)")
        elif norm_label(n["prefix"]) in totals_labels:
            notes.append(f"noise_lines: removed {n['prefix']!r} (described as a totals line)")
        else:
            nl.append(n)
    form["noise_lines"] = nl
    for ln in form["report_lines"] + [l for lv in form["levels"] for l in [lv["start"], *lv["context_lines"]]]:
        for cell in ln["cells"]:
            for f in cell["fields"]:
                if f.get("label_before") and norm_label(f["label_before"]) == norm_label(cell.get("label", "")):
                    f["label_before"] = ""
                    notes.append(f"line {cell.get('label', '')!r}: cleared a field's label_before (it repeated the label)")
    line_labels = {norm_label(c.get("label", "")) for ln in form["report_lines"] for c in ln["cells"]} | \
                  {norm_label(c.get("label", "")) for lv in form["levels"] for ln in [lv["start"], *lv["context_lines"]]
                   for c in ln["cells"]} | totals_labels
    for i, c in enumerate(form["checks"], 1):
        cols = [x for x in c["columns"] if norm_label(re.sub(r"#\d+$", "", x)) not in line_labels or x in hdr["labels"]]
        if cols != c["columns"]:
            notes.append(f"check {c['kind']} #{i}: removed line labels {[x for x in c['columns'] if x not in cols]} "
                         "from columns (columns are header columns; the totals line is found from totals)")
            c["columns"] = cols
        if c["kind"] == "block_totals" and not c["columns"]:
            t = next((t for t in form["totals"] if norm_label(t["level"]) == norm_label(c["level"])), None)
            if t and t["numeric_columns"]:
                c["columns"] = list(t["numeric_columns"])
                notes.append(f"check block_totals #{i}: columns were empty; used the totals line's numeric_columns "
                             f"{t['numeric_columns']}")
    return notes


def lint_form(form: dict, mode: str, fp) -> list[str]:
    """Form-level problems the compiler cannot phrase well. Each states the problem AND the expected fix."""
    errs: list[str] = []
    hdr = form["header"]
    if fp.header_row and (hdr["labels"] != fp.header_labels or hdr["cols"] != fp.header_cols):
        errs.append(f"header: the column-header row is row {fp.header_row}. Fix: set header.labels to "
                    f"{json.dumps(fp.header_labels)} and header.cols to {json.dumps(fp.header_cols)} "
                    "(block lines such as 'Agent: ...' are not header labels).")
    if fp.title and form["title"] != fp.title:
        errs.append(f"title: the sheet's title is {fp.title!r}. Fix: set title to exactly {fp.title!r}.")
    lines = [("report_lines", ln) for ln in form["report_lines"]]
    for lv in form["levels"]:
        lines.append(("levels start", lv["start"]))
        lines += [("levels context_lines", c) for c in lv["context_lines"]]
    lines += [("totals line", t["line"]) for t in form["totals"]]
    seen: dict = {}
    for where, ln in lines:
        for cell in ln["cells"]:
            lab = cell.get("label", "")
            if re.search(r"\d|\bx{2,}\b|9{2,}", lab) or len(lab) > 40:
                errs.append(f"{where}: cell label {lab!r} looks like a cell VALUE. Fix: the label is only the fixed "
                            "text at the start of the cell (e.g. 'Agent:'); describe the rest with fields.")
            k = (cell["col"], norm_label(lab))
            if lab and k in seen and seen[k] != where:
                errs.append(f"the line {lab!r} in column {cell['col']} is described twice ({seen[k]} and {where}). "
                            "Fix: keep it in one place only.")
            seen.setdefault(k, where)
    return errs[:12]


def translate(err: str, reg) -> str:
    """Make compiled-spec messages actionable: name the ITEM behind each generated field name."""
    for nm in sorted(reg.item_of, key=len, reverse=True):
        err = err.replace(f"'{nm}'", f"'{reg.item_of[nm]}'")
    return err


def leftover_feedback(c: dict, reg, spec) -> list[str]:
    """Group leftover cells by cause and say what to add to the form."""
    by_item: dict[str, list[str]] = collections.defaultdict(list)
    other: dict[str, list[str]] = collections.defaultdict(list)
    for f in c["failures"]:
        prob, cell = f["problem"], f["cell"]
        m = re.search(r"captured field\(s\) \[(.*?)\]", prob)
        sp = re.search(r"span (.+?)#(\d+) on", prob) or re.search(r"output span (.+?)#(\d+) not", prob)
        if m:
            for nm in re.findall(r"'([^']+)'", m.group(1)):
                by_item[reg.item_of.get(nm, nm)].append(cell)
        elif sp:
            lab, occ = sp.group(1), sp.group(2)
            by_item[lab if occ == "1" else f"{lab}#{occ}"].append(cell)
        else:
            other[re.sub(r"\s+", " ", prob)[:120]].append(cell)
    msgs = []
    if by_item:
        msgs.append(f"{c['failure_count']} source cells are read but neither output nor dropped. Fix: for each item "
                    "below, add it to output (if the reference has that column) or to dropped with a reason: " +
                    "; ".join(f"item {it!r} (e.g. cells {', '.join(cells[:3])})" for it, cells in
                              list(by_item.items())[:8]))
    for prob, cells in list(other.items())[:3]:
        msgs.append(f"cells {', '.join(cells[:3])}: {prob}. Fix: describe that value as part of its line, or add a "
                    "noise line for it.")
    return msgs


def _unclassified_rows(rep: dict) -> list[int]:
    rows = []
    for e in rep.get("errors", []):
        m = re.match(r"row (\d+): no rule matches", e)
        if m:
            rows.append(int(m.group(1)))
    return rows or rep.get("unclassified_rows", [])


# --------------------------------------------------------------------------- draft

def draft(sample: Path, *, reference: Path | None = None, mask: bool = False, specs_dir: Path, out_root: Path,
          cfg: DraftConfig, chat_fn=None, health_fn=None, digest_fn=None, run_id: str | None = None,
          family: str | None = None) -> dict:
    chat_fn = chat_fn or ollama_client.chat
    health_fn = health_fn or ollama_client.health_check
    digest_fn = digest_fn or ollama_client.model_digest
    ollama_client.ensure_loopback(cfg.url)
    try:
        health_fn(cfg.url, cfg.model)
    except ollama_client.OllamaError as exc:
        raise DraftError(str(exc)) from exc
    mode = "reference" if reference else "proposal"
    first = []
    for item in iter_rows(sample, 0, data_only=True):
        first.append(item)
        if len(first) >= 60:
            break
    fp = detect(first)
    family = family or f"{slug(fp.title or 'untitled')}_{fp.id or 'nofp'}"
    ts = run_id or dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    pkg = out_root / "drafts" / family / ts
    work = pkg / "work"
    work.mkdir(parents=True, exist_ok=True)
    preview = build_preview(sample, mask=mask)
    messages = build_messages(preview.text, mode, reference, mask, detected_facts(fp, preview))
    digest = ""
    try:
        digest = digest_fn(cfg.url, cfg.model)
    except Exception:
        pass
    attempts, final = [], None
    for n in range(1, cfg.retries + 2):
        prompt_sha = hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest()
        drafted_by = {"model": cfg.model, "model_digest": digest, "prompt_sha256": prompt_sha,
                      "at": dt.datetime.now().isoformat(timespec="seconds"), "mode": mode}
        try:
            rep = chat_fn(cfg.url, cfg.model, messages, FORM_SCHEMA, temperature=cfg.temperature, seed=cfg.seed,
                          num_ctx=cfg.num_ctx, think=cfg.think, timeout=cfg.timeout)
        except ollama_client.OllamaError as exc:
            attempts.append({"attempt": n, "prompt_sha256": prompt_sha, "seconds": None, "reply": "",
                             "errors": [f"Ollama: {exc}"], "success": False})
            break
        ev = evaluate(rep["content"], n, sample=sample, mode=mode, reference=reference, work=work, preview=preview,
                      drafted_by=drafted_by, mask=mask)
        raw_ok = ev["success"] and not ev["normalizations"]
        if ev["success"] and ev["normalizations"]:          # would the model's form have passed with no fixes?
            raw_ok = evaluate(rep["content"], n, sample=sample, mode=mode, reference=reference, work=work,
                              preview=preview, drafted_by=drafted_by, mask=mask, normalize=False)["success"]
        attempts.append({"attempt": n, "prompt_sha256": prompt_sha, "seconds": rep.get("seconds"),
                         "eval_tokens": rep.get("eval_count"), "prompt_tokens": rep.get("prompt_eval_count"),
                         "reply": rep["content"], "normalizations": ev.get("normalizations", []),
                         "errors": ev["errors"], "success": ev["success"], "success_model_alone": raw_ok})
        final = ev
        if ev["success"]:
            break
        messages = messages + [{"role": "assistant", "content": rep["content"]},
                               {"role": "user", "content": feedback(ev["errors"])}]
    summary = _write_package(pkg, sample, reference, mode, mask, cfg, digest, family, fp, attempts, final, specs_dir)
    return summary


# --------------------------------------------------------------------------- review package

def _most_similar(spec_doc: dict, specs_dir: Path):
    labels = set(spec_doc["fingerprint"]["header_labels"])
    best, score = None, 0.0
    for s in load_all(specs_dir) if specs_dir.exists() else []:
        other = set(s.raw["fingerprint"]["header_labels"])
        j = len(labels & other) / max(1, len(labels | other))
        if j > score:
            best, score = s, j
    return best, score


def _write_package(pkg, sample, reference, mode, mask, cfg, digest, family, fp, attempts, final, specs_dir) -> dict:
    with (pkg / "attempts.jsonl").open("w", encoding="utf-8") as fh:
        for a in attempts:
            fh.write(json.dumps(a) + "\n")
    success = bool(attempts and attempts[-1]["success"])
    spec_yaml, spec_doc = "", None
    if final and final.get("spec_path") and final["spec_path"].exists():
        shutil.copy2(final["spec_path"], pkg / "spec.yaml")
        spec_yaml = final["spec_path"].read_text(encoding="utf-8")
        spec_doc = yaml.safe_load(spec_yaml)
    res, cert = (final or {}).get("result"), (final or {}).get("certificate")
    sample_dir = pkg / "sample_output"
    if res is not None and res.report_path.exists():
        sample_dir.mkdir(exist_ok=True)
        for p in res.report_path.parent.iterdir():
            if p.is_file():
                shutil.copy2(p, sample_dir / p.name)
    L = [f"# Draft review: {fp.title} (`{family}`)", "",
         f"**Result: {'SUCCESS' if success else 'NOT SUCCESSFUL'}** after {len(attempts)} attempt(s) · mode **{mode}**"
         + (" (goal: reference IDENTICAL)" if mode == "reference" else " (PROPOSAL: columns need a business decision)"),
         f"Model `{cfg.model}` digest `{digest[:12] or 'unknown'}` · think {'on' if cfg.think else 'off'} · "
         f"temperature {cfg.temperature} · seed {cfg.seed} · sample `{sample.name}`"
         + (f" · reference `{reference.name}`" if reference else ""), "",
         "> This spec was drafted by a model and compiled by code. It is **never approved automatically**. "
         "To use it: tick every item below, copy `spec.yaml` to `config/specs/<name>.yaml` (choose a final name), "
         "run `python -m src.cli convert <sample> --dry-run --validate`, then `python -m src.cli approve <name> --by \"<you>\"`.",
         "", "## Reviewer checklist (every item must be ticked)", ""]
    if spec_doc:
        L.append("- [ ] Title, header labels and columns match the report")
        L.append("- [ ] Output columns, their order and their conversions are right"
                 + (" (**business decision needed: proposal mode**)" if mode == "proposal" else ""))
        for r in spec_doc["rows"]:
            if r["kind"] == "exclude":
                L.append(f"- [ ] Exclusion **{r['name']}**: {r.get('description', '')}")
        for d in spec_doc.get("dropped", []):
            L.append(f"- [ ] Dropped **{d['name']}** ({json.dumps(d['covers'])}): {d['reason']}")
        for lv in spec_doc["context"]["levels"]:
            if "orphan" in lv:
                L.append(f"- [ ] Orphan headers of level **{lv['name']}** are excluded")
            L.append(f"- [ ] Level **{lv['name']}**: key {lv['key']}, continuation {lv['continuation']}")
        for c in spec_doc["checks"]:
            L.append(f"- [ ] Check **{c['name']}** ({c['kind']}) is meaningful")
    else:
        L.append("- (no spec compiled: see the attempt log)")
    L += ["", "## Preview sent to the model" + (" (masked)" if mask else " (shown masked here)"), "", "```",
          build_preview(sample, mask=True).text, "```", ""]
    L += ["## Compiled spec", "", "```yaml", spec_yaml or "(none)", "```", ""]
    if spec_doc:
        sim, score = _most_similar(spec_doc, specs_dir)
        L += ["## Diff vs the most similar approved/known spec", ""]
        if sim:
            other = Path(sim.path).read_text(encoding="utf-8")
            diff = list(difflib.unified_diff(other.splitlines(), spec_yaml.splitlines(), fromfile=Path(sim.path).name,
                                             tofile="spec.yaml (draft)", lineterm="", n=1))
            L += [f"Most similar: `{sim.name}` (header-label overlap {score:.0%}).", "", "```diff"] + diff[:250] + \
                 (["... (diff truncated)"] if len(diff) > 250 else []) + ["```", ""]
        else:
            L += ["No spec in the specs folder shares header labels with this draft.", ""]
    if res is not None and res.csv_path and res.csv_path.exists():
        rows = list(csv.reader(io.StringIO(res.csv_path.read_bytes().decode("utf-8-sig"), newline="")))
        L += ["## First 20 CSV rows (redacted: a = letters, 9 = digits)", "",
              "| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0])]
        for r in rows[1:21]:
            L.append("| " + " | ".join(char_shape(v).replace("|", "/") for v in r) + " |")
        L.append("")
    if cert:
        L += [f"## Certificate: {cert['result']}", "", "| Check | Status | Failures |", "|---|---|---|"]
        for c in cert["checks"]:
            L.append(f"| {c['name']} | {c['status']} | {c['failure_count']} |")
        L += ["", f"Cell categories: {cert.get('cell_categories')}", ""]
    n_norm = sum(len(a.get("normalizations", [])) for a in attempts)
    L += ["## Attempt log", "", f"Normalisations applied: {n_norm} in total (listed below). "
          f"Success with the model's form alone (no normalisations): "
          f"{'yes' if any(a.get('success_model_alone') for a in attempts) else 'no'}.", "",
          "| # | Seconds | Prompt SHA-256 | Normalisations | Errors | First error |", "|---|---|---|---|---|---|"]
    for a in attempts:
        first_err = _redact((a["errors"][0] if a["errors"] else "")).replace("|", "/")
        L.append(f"| {a['attempt']} | {a['seconds']} | `{a['prompt_sha256'][:12]}` | {len(a.get('normalizations', []))} | "
                 f"{len(a['errors'])} | {first_err[:200]} |")
    norms = [(a["attempt"], x) for a in attempts for x in a.get("normalizations", [])]
    if norms:
        L += ["", "Deterministic normalisations applied by code (review them):", ""]
        L += [f"- attempt {n}: {_redact(x)}" for n, x in norms]
    (pkg / "review.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return {"family": family, "package": str(pkg), "success": success, "attempts": len(attempts), "mode": mode,
            "success_model_alone": any(a.get("success_model_alone") for a in attempts),
            "normalizations": [len(a.get("normalizations", [])) for a in attempts],
            "errors_per_attempt": [len(a["errors"]) for a in attempts],
            "seconds": [a["seconds"] for a in attempts], "errors": [a["errors"] for a in attempts],
            "spec_name": spec_doc["name"] if spec_doc else None,
            "columns": [c["name"] for c in spec_doc["output"]["columns"]] if spec_doc else []}


def _redact(text: str) -> str:
    """Quoted strings in error messages may carry cell values: reduce them to their shape."""
    def mask(m):
        t = m.group(2)
        looks_personal = "," in t or re.search(r"\d{3,}", t)       # names 'Last, First', IDs, values
        return m.group(1) + (char_shape(t) if looks_personal else t) + m.group(1)
    return re.sub(r"(['\"])(.*?)\1", mask, text)


# --------------------------------------------------------------------------- batch hook

def draft_new_layouts(out_root: Path, run_id: str, specs_dir: Path, cfg: DraftConfig, **kw) -> list[dict]:
    """One draft per needs_layout FAMILY (fingerprint) of this run, using the family's first file."""
    families: dict[str, Path] = {}
    for p in sorted((out_root / "needs_layout").rglob("*.json")):
        info = json.loads(p.read_text(encoding="utf-8"))
        if info.get("run_id") != run_id:
            continue
        fid = info["fingerprint"].get("id") or "nofp"
        families.setdefault(fid, Path(info["pointer"]))
    out = []
    for fid, sample in sorted(families.items()):
        try:
            out.append(draft(sample, specs_dir=specs_dir, out_root=out_root, cfg=cfg, run_id=run_id, **kw))
        except DraftError as exc:
            out.append({"family": fid, "success": False, "errors": [[str(exc)]], "package": None})
    return out
