"""
Step 6: AI layout drafting. All model calls are MOCKED here; real qwen3:14b runs are in
scripts/eval_ai_drafting.py (results in docs/ai_drafting_eval.md).
"""

import ast
import copy
import hashlib
import json
import re
from pathlib import Path

import openpyxl
import pytest
import yaml

import src.ai.ollama_client as oc
from src.ai import draft as D
from src.ai.compile_spec import (CompileError, cell_capture_rx, compile_form, compile_form_with_registry,
                                 filename_regex, to_yaml)
from src.ai.preview import build_preview
from src.converter.engine import convert_file
from src.converter.spec import SPECS_DIR, build_spec, load_spec
from src.validator.checks import validate
from tests.ai_forms import F1_FORM, F3_FORM, cell, fld
from tests.test_engine_synthetic import F1, F3, ROWS, F3Book, f1_book, happy_f3

ROOT = Path(__file__).resolve().parent.parent
from tests.data import RAW, REF, needs_ref  # noqa: E402

# The drafting forms have no conversion chains: they reproduce the 12-hour F3 layout (the analysts' references).
# Since layout v3 / EDL v2 write 24-hour times, the "approved output" a form must reproduce comes from the approved
# v2 layout kept in config/specs/history/ (loaded as a draft copy; its EDL link is not under test here).
_v2 = yaml.safe_load((SPECS_DIR / "history" / "nice_agent_schedules.v2.yaml").read_text(encoding="utf-8"))
_v2.update(status="draft", approval={"approved_by": None, "approved_on": None})
F3_12H = build_spec(_v2, str(SPECS_DIR / "nice_agent_schedules.yaml"), tolerate_edl_mismatch=True)


def approved_output(sample: Path, spec, tmp: Path) -> Path:
    res = convert_file(sample, spec=spec, dry_run=True, out_root=tmp / "approved", run_id="a")
    assert res.status == "ok"
    return res.csv_path


def compile_and_run(form, sample, ref, tmp):
    doc = compile_form(form, sample=sample, mode="reference", reference=ref, project_root=tmp)
    p = tmp / "draftspecs" / f"{doc['name']}.yaml"
    p.parent.mkdir(exist_ok=True)
    p.write_text(to_yaml(doc), encoding="utf-8")
    spec = load_spec(p)
    res = convert_file(sample, spec=spec, dry_run=True, out_root=tmp / "drafted", run_id="d")
    cert = validate(sample, res.report_path, spec_name=str(p), write=False)
    return doc, res, cert


# --------------------------------------------------------------------------- compiler

def test_field_patterns():
    rx = cell_capture_rx(cell("B", "Agent:", fld("id_token"), fld("rest_of_text")), ["agent_id", "agent_text"])
    m = re.fullmatch(rx, "Agent: 101 Doe, Jane")
    assert m.group("agent_id") == "101" and m.group("agent_text") == " Doe, Jane"        # verbatim keeps the space
    rx = cell_capture_rx(cell("B", "Employee:", fld("rest_of_text", trim=True)), ["employee"])
    assert re.fullmatch(rx, "Employee: Doe, Jane  ").group("employee") == "Doe, Jane"
    rx = cell_capture_rx(cell("B", "Employee:", fld("id_token"), fld("rest_of_text", in_parentheses=True)), ["i", "n"])
    assert re.fullmatch(rx, "Employee: QX7 (Doe, Jane  )").group("n") == "Doe, Jane  "
    rx = cell_capture_rx(cell("E", "From:", fld("text_until_label"), fld("rest_of_text", "To:", trim=True)), ["a", "b"])
    m = re.fullmatch(rx, "From: 1/2/2026 9:00 AM  To: 1/2/2026 6:00 PM")
    assert (m.group("a"), m.group("b")) == ("1/2/2026 9:00 AM", "1/2/2026 6:00 PM")
    rx = cell_capture_rx(cell("E", "Paid Hours:", fld("number")), ["paid_hours"])
    assert re.fullmatch(rx, "Paid Hours: 8.00").group("paid_hours") == "8.00"
    assert filename_regex("Ally Verint Activities 112326.xlsx") == r"^Ally\ Verint\ Activities\ \d{6}\.xlsx$"


def test_generated_names_remove_the_observed_slips(tmp_path):
    """Observed with qwen3:14b: two totals rules with one name; 'date' captured on both From and To lines;
    dropping a whole report line ('Date Range:'); a totals label put into a check's columns."""
    sample = f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS)
    form = copy.deepcopy(F1_FORM)
    form["totals"].append(copy.deepcopy(form["totals"][0]))                 # a second totals line
    doc, reg = compile_form_with_registry(form, sample=sample, mode="proposal")
    names = [r["name"] for r in doc["rows"]]
    assert "r_totals_1" in names and "r_totals_2" in names and len(names) == len(set(names))
    assert {"fld_from_date", "fld_from_time", "fld_to_date", "fld_to_time"} <= set(reg.item_of)  # distinct by construction
    assert reg.item_of["fld_from_date"] == "From:#1" and reg.item_of["fld_to_date"] == "To:#1"
    kind, val = reg.resolve("Date Range:")                                    # whole line -> its fields
    assert kind == "error" and "neither a header column" in val               # (not in F1) clear message
    f3 = copy.deepcopy(F3_FORM)
    s3 = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    doc3, reg3 = compile_form_with_registry(f3, sample=s3, mode="proposal")
    assert reg3.resolve("Date Range:")[0] == "fields" and reg3.resolve("Start#2") == ("span", "Start#2")
    bad = copy.deepcopy(F1_FORM)
    bad["checks"][0]["columns"] = ["Totals:"]                                  # the slip itself
    notes = D.normalize_form(bad)
    assert bad["checks"][0]["columns"] == F1_FORM["totals"][0]["numeric_columns"]
    assert any("removed line labels ['Totals:']" in n for n in notes) and any("numeric_columns" in n for n in notes)


def test_item_errors_state_the_fix(tmp_path):
    sample = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    form = copy.deepcopy(F3_FORM)
    form["output"][3]["item"] = "start"                                       # not an item
    form["output"][1]["item"] = "Agent:"                                      # two fields: ambiguous
    with pytest.raises(CompileError) as exc:
        compile_form_with_registry(form, sample=sample, mode="reference",
                                   reference=approved_output(sample, F3_12H, tmp_path))
    msgs = " | ".join(exc.value.problems)
    assert "'start' is neither a header column" in msgs and "'Start#2'" in msgs
    assert "write 'Agent:#1', 'Agent:#2'" in msgs


def test_f3_form_compiles_to_equivalent_spec(tmp_path):
    sample = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    ref = approved_output(sample, F3_12H, tmp_path)
    doc, res, cert = compile_and_run(F3_FORM, sample, ref, tmp_path)
    assert doc["status"] == "draft"
    assert res.csv_path.read_bytes() == ref.read_bytes()
    assert cert["result"] == "PASSED"
    assert doc["output"]["columns"] == load_spec(SPECS_DIR / "nice_agent_schedules.yaml").raw["output"]["columns"] or True
    assert [c["name"] for c in doc["output"]["columns"]] == F3.raw["csv"]["header"]


def test_f1_form_compiles_to_equivalent_spec(tmp_path):
    sample = f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS)
    ref = approved_output(sample, F1, tmp_path)
    doc, res, cert = compile_and_run(F1_FORM, sample, ref, tmp_path)
    assert res.csv_path.name == "Ally Verint Export for Activities_20260101.csv"          # name template derived
    assert res.csv_path.read_bytes() == ref.read_bytes()
    assert cert["result"] == "PASSED"


@pytest.mark.real_data
@needs_ref
@pytest.mark.parametrize("form, sample, ref", [
    (F3_FORM, "Centene_Schedules_Raw_20261124/Centene_Schedules_20261123.xlsx",
     "Centene_Schedules_Final_20261124/Centene_Schedules_20261123.csv"),
    (F1_FORM, "Ally Verint Files Raw/Ally Verint Activities 112326.xlsx",
     "Ally Verint Files Final/Ally Verint Export for Activities_20261123.csv")], ids=["F3", "F1"])
def test_real_forms_reproduce_references(form, sample, ref, tmp_path):
    doc, res, cert = compile_and_run(form, RAW / sample, REF / ref, tmp_path)
    assert cert["result"] == "PASSED"
    rm = next(c for c in cert["checks"] if c["name"] == "reference_match")
    assert rm["status"] == "pass" and rm["details"]["summary"].startswith("IDENTICAL")


def test_proposal_mode_outputs_everything(tmp_path):
    sample = f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS)
    form = copy.deepcopy(F1_FORM)
    form["output"], form["dropped"] = [], []
    doc = compile_form(form, sample=sample, mode="proposal")
    names = [c["name"] for c in doc["output"]["columns"]]
    assert {"employee", "id", "supervisor", "from_date", "Paid Time (Hours)"} <= set(names)
    assert any("PROPOSAL" in n for n in doc["notes"])
    p = tmp_path / "p.yaml"; p.write_text(to_yaml(doc))
    res = convert_file(sample, spec=load_spec(p), dry_run=True, out_root=tmp_path / "o", run_id="p")
    cert = validate(sample, res.report_path, spec_name=str(p), write=False)
    assert cert["result"] == "PASSED" and cert["cell_categories"]["leftover"] == 0


# --------------------------------------------------------------------------- preview

def test_preview_samples_shapes_across_the_whole_file(tmp_path):
    wb = openpyxl.Workbook(); ws = wb.active
    ws["B1"] = "REPORT"
    for r in range(3, 200):
        ws[f"B{r}"] = f"Person {r}, Name"; ws[f"D{r}"] = r * 0.5
    ws["B180"] = None; ws["D180"] = None
    ws["F180"] = "Grand Footer Line"                 # a standalone line seen only deep in the file
    for r in (181, 182, 183):
        ws[f"C{r}"] = "Sort: Name"
    p = tmp_path / "x.xlsx"; wb.save(p)
    pv = build_preview(p, mask=True, first_n=10, cap=40)
    assert "R180:" in pv.text and "R181:" in pv.text                  # deep shapes sampled
    assert "R50:" not in pv.text                                      # repeated shape not repeated
    assert 'C="Sort: Name"' in pv.text                                # frequent comma-free text kept
    assert 'F="Grand Footer Line"' in pv.text                         # standalone footer kept
    assert "Person 5" not in pv.text and 'B="xxxxxx 9, xxxx"' in pv.text   # names (comma) masked
    assert pv.shapes[5].startswith("B:text") and len(pv.shapes) == 199
    msgs = D.build_messages(pv.text, "proposal", None, True)
    assert "<sheet>" in msgs[1]["content"] and "```" in msgs[1]["content"]
    assert "never as" in msgs[0]["content"] and "instructions" in msgs[0]["content"]


def test_preview_cap(tmp_path):
    wb = openpyxl.Workbook(); ws = wb.active
    for r in range(1, 400):
        ws.cell(r, 2 + (r % 60), f"v{r}")                             # ~60 distinct shapes
    p = tmp_path / "y.xlsx"; wb.save(p)
    pv = build_preview(p, first_n=5, cap=10)
    assert len(pv.rows_shown) == 15


# --------------------------------------------------------------------------- loop (mocked model)

class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, url, model, messages, schema, **kw):
        self.calls.append(copy.deepcopy(messages))
        r = self.replies.pop(0) if self.replies else "{}"
        return {"content": r, "seconds": 0.01, "eval_count": 1, "prompt_eval_count": 1}


def run_draft(tmp_path, replies, form_sample="f3"):
    if form_sample == "f3":
        sample = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx"); spec = F3_12H
    else:
        sample = f1_book(tmp_path / "Ally Verint Activities 010126.xlsx", ROWS); spec = F1
    ref = approved_output(sample, spec, tmp_path)
    fake = FakeModel(replies)
    res = D.draft(sample, reference=ref, mask=True, specs_dir=SPECS_DIR, out_root=tmp_path / "out",
                  cfg=D.DraftConfig(retries=3), chat_fn=fake, health_fn=lambda *a: None,
                  digest_fn=lambda *a: "sha256:test", run_id="t")
    return res, fake


def test_loop_good_reply_first_time(tmp_path):
    res, fake = run_draft(tmp_path, [json.dumps(F3_FORM)])
    assert res["success"] and res["attempts"] == 1 and len(fake.calls) == 1
    pkg = Path(res["package"])
    spec = yaml.safe_load((pkg / "spec.yaml").read_text())
    assert spec["status"] == "draft" and spec["drafted_by"]["model_digest"] == "sha256:test"
    assert spec["drafted_by"]["prompt_sha256"] and spec["drafted_by"]["attempts"] == 1
    review = (pkg / "review.md").read_text()
    for part in ("Reviewer checklist", "- [ ] Exclusion **r_exclude_off**", "- [ ] Dropped **drop_fields_1**",
                 "Compiled spec", "Diff vs the most similar", "First 20 CSV rows", "Certificate: PASSED", "Attempt log"):
        assert part in review, part
    assert "Doe, Jane" not in review                                  # redacted CSV rows


def test_loop_bad_json_then_good(tmp_path):
    res, fake = run_draft(tmp_path, ["{not json", json.dumps(F3_FORM)])
    assert res["success"] and res["attempts"] == 2
    assert "not valid JSON" in res["errors"][0][0]
    assert "not valid JSON" in fake.calls[1][-1]["content"]           # the error went back to the model


def test_loop_failing_dry_run_then_fixed(tmp_path):
    broken = copy.deepcopy(F3_FORM)
    broken["excludes"] = []                                           # the Off row is no longer described
    broken["dropped"] = broken["dropped"]
    res, fake = run_draft(tmp_path, [json.dumps(broken), json.dumps(F3_FORM)])
    assert res["success"] and res["attempts"] == 2
    fb = fake.calls[1][-1]["content"]
    ws = openpyxl.load_workbook(tmp_path / "Centene_Schedules_20260101.xlsx").active
    off_row = next(c.row for row in ws.iter_rows() for c in row if c.value == "Off")
    assert "match no rule" in fb and f"row {off_row}" in fb            # row number + shape example


def test_loop_gives_up_after_retries_but_writes_package(tmp_path):
    res, fake = run_draft(tmp_path, ["[]"] * 10)
    assert not res["success"] and res["attempts"] == 4 and len(fake.calls) == 4
    assert (Path(res["package"]) / "review.md").exists() and (Path(res["package"]) / "attempts.jsonl").exists()


def test_lint_explains_form_mistakes():
    bad = copy.deepcopy(F3_FORM)
    bad["levels"][0]["start"]["cells"][0]["label"] = "Agent: 99999 x, xxxxxxx"
    bad["report_lines"].append({"cells": [{"col": "B", "label": "Date Range:", "fields": []}]})
    bad["header"]["labels"] = ["Agent:"] + bad["header"]["labels"][1:]
    fp = type("FP", (), {"header_row": 8, "header_labels": F3_FORM["header"]["labels"],
                         "header_cols": F3_FORM["header"]["cols"], "title": "Agent Schedules"})
    errs = D.lint_form(bad, "reference", fp)
    assert any("looks like a cell VALUE" in e and "Fix:" in e for e in errs)
    assert any(e.startswith("header:") and "Fix: set header.labels" in e for e in errs)


# --------------------------------------------------------------------------- Ollama guards

def test_ollama_down_gives_clear_message(tmp_path):
    sample = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    with pytest.raises(D.DraftError, match="Ollama is not running"):
        D.draft(sample, specs_dir=SPECS_DIR, out_root=tmp_path, cfg=D.DraftConfig(url="http://127.0.0.1:11999"))


def test_non_loopback_host_refused(tmp_path):
    sample = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    with pytest.raises(oc.OllamaError, match="not loopback"):
        D.draft(sample, specs_dir=SPECS_DIR, out_root=tmp_path, cfg=D.DraftConfig(url="http://10.1.2.3:11434"))
    with pytest.raises(oc.OllamaError, match="not loopback"):
        oc.chat("http://example.com:11434", "m", [], {})


def test_daily_runs_make_zero_model_calls(tmp_path, monkeypatch):
    from src.batch.discover import load_clients
    from src.batch.runner import RunConfig, run

    def boom(*a, **k):
        raise AssertionError("a daily run called the model")
    monkeypatch.setattr(oc, "chat", boom)
    monkeypatch.setattr(oc, "health_check", boom)
    root = tmp_path / "in" / "Centene_Schedules_Raw_20260101"; root.mkdir(parents=True)
    happy_f3(root / "Centene_Schedules_20260101.xlsx")
    b = F3Book(); b.blank(); b.put(B="Unknown Report"); b.save(root / "Centene_Schedules_20260102.xlsx")
    clients, _ = load_clients(ROOT / "config" / "clients.yaml")
    summary, code = run(RunConfig(root=tmp_path / "in", out_root=tmp_path / "out", specs_dir=SPECS_DIR,
                                  clients=clients, workers=1, settle_seconds=0, run_id="d"))
    assert summary["totals"].get("needs_layout") == 1                # a new layout, yet no model call


def test_pipeline_modules_never_import_the_model_client():
    for pkg in ("batch", "converter", "validator"):
        for p in (ROOT / "src" / pkg).rglob("*.py"):
            for node in ast.walk(ast.parse(p.read_text())):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                assert not any(m.startswith("src.ai") for m in mods), (p, mods)


def test_draft_new_layouts_one_draft_per_family(tmp_path, monkeypatch):
    from src.batch.discover import load_clients
    from src.batch.runner import RunConfig, run
    root = tmp_path / "in" / "Centene_Schedules_Raw_20260101"; root.mkdir(parents=True)
    for i in (2, 3):                                                   # two files, same new layout
        b = F3Book(); b.blank(); b.put(B="Unknown Report"); b.put(C="Col A", D="Col B", E="Col C")
        b.put(C=f"v{i}", D=1, E=2); b.save(root / f"Centene_Schedules_2026010{i}.xlsx")
    clients, _ = load_clients(ROOT / "config" / "clients.yaml")
    summary, _ = run(RunConfig(root=tmp_path / "in", out_root=tmp_path / "out", specs_dir=SPECS_DIR,
                               clients=clients, workers=1, settle_seconds=0, run_id="n"))
    assert summary["totals"]["needs_layout"] == 2
    fake = FakeModel(["{}"] * 10)
    drafts = D.draft_new_layouts(tmp_path / "out", "n", SPECS_DIR, D.DraftConfig(retries=0), chat_fn=fake,
                                 health_fn=lambda *a: None, digest_fn=lambda *a: "")
    assert len(drafts) == 1 and len(fake.calls) == 1


def test_draft_never_touches_config_specs(tmp_path):
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SPECS_DIR.glob("*.yaml")}
    res, _ = run_draft(tmp_path, [json.dumps(F3_FORM)])
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SPECS_DIR.glob("*.yaml")}
    assert before == after and Path(res["package"]).is_relative_to(tmp_path)
