"""
Use case 6, step UC6-1: record-level exceptions (quarantine), on the synthetic demo's Client 3.

Client 3's EDL (demo_orders_q) says records.on_invalid_record: quarantine, max_exception_share: 0.05. Its 40-row
file has one blank and one unmapped customer ID: published with 2 exceptions (2/40 = 0.05). Every other demo
client keeps fail_file (no `records:` section), like F1 and F3.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import runpy
import sys
from pathlib import Path

import pytest

from src.batch.runner import exit_code, run
from src.converter.engine import convert_file
from src.converter.spec import load_spec
from src.validator.checks import validate
from tests.test_transform_status import ROOT, _approve_in_place, _cfg

DAY = "Demo_Order_Export_20260201.xlsx"


def _demo(tmp_path: Path) -> tuple[Path, dict]:
    """The demo with --exceptions-demo in tmp; returns (demo dir, make_demo's functions)."""
    script = tmp_path / "demo" / "make_demo.py"
    script.parent.mkdir(parents=True)
    script.write_text((ROOT / "demo" / "make_demo.py").read_text(encoding="utf-8"), encoding="utf-8")
    argv = sys.argv
    try:
        sys.argv = [str(script), "--exceptions-demo"]
        ns = runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = argv
    demo = tmp_path / "demo"
    for p in (demo / "config" / "specs").glob("*.yaml"):         # references: absolute (validator resolves them
        t = p.read_text(encoding="utf-8")                          # against the project root)
        p.write_text(re.sub(r"(?m)^(  dir: )demo/(.*)$", lambda m: f"{m.group(1)}{demo}/{m.group(2)}", t),
                     encoding="utf-8")
    return demo, ns


def _by(summary: dict) -> dict:
    return {(f["client"], f["rel"].split("/")[-1]): f for f in summary["files"]}


def _exc_rows(p: Path) -> list[dict]:
    return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"), newline="")))


def _set_edl(demo: Path, **records) -> None:
    p = demo / "config" / "edl" / "demo_orders_q.yaml"
    t = p.read_text(encoding="utf-8")
    t = t[: t.index("records:")] + "records:\n" + "".join(f"  {k}: {v}\n" for k, v in records.items())
    p.write_text(t, encoding="utf-8")


# --------------------------------------------------------------------------- end to end (runner)

def test_quarantine_publishes_good_rows_and_lists_exceptions(tmp_path):
    demo, ns = _demo(tmp_path)
    src = [x for _, x in ns["exceptions_day"]()]       # (customer id, amount, name, date) as written to the workbook
    out = tmp_path / "out"
    s, code = run(_cfg(demo, out, "r1"))
    f = _by(s)[("demo_client_3", DAY)]
    assert f["status"] == "awaiting_approval" and f["exceptions"] == 2       # draft: dry run, nothing published
    assert "2 row(s) would be quarantined" in f["reason"] and code == 3
    _approve_in_place(demo)
    s, code = run(_cfg(demo, out, "r2"))
    f = _by(s)[("demo_client_3", DAY)]
    assert (f["status"], f["exceptions"], f["rows"], f["certificate"]) == ("published_with_exceptions", 2, 38, "PASSED")
    assert _by(s)[("demo_client_3", "Demo_Order_Export_20260115.xlsx")]["status"] == "published"
    assert code == 4 and s["with_exceptions"] == [{"rel": f["rel"], "rows": 2}]
    folder = out / "demo_client_3" / "orders"
    ex = _exc_rows(folder / "Demo_Orders_20260201.exceptions.csv")
    # actionable: the actual source value and the row's key fields (layout record_keys) - client data like the CSV
    assert list(ex[0]) == ["excel_row", "column", "cell", "issue_kind", "source_value", "key_CUSTOMER_NAME",
                           "key_ORDER_DATE", "reason", "suggested_action"]
    assert [(e["excel_row"], e["column"], e["cell"], e["issue_kind"], e["source_value"], e["key_CUSTOMER_NAME"],
             e["key_ORDER_DATE"]) for e in ex] == [
        ("12", "CUSTOMER_ID", "A12", "required_empty", "", src[7][2], src[7][3]),       # Excel row 12 = data row 7; the empty cell
        ("28", "CUSTOMER_ID", "A28", "unmapped_value", "C-099", src[23][2], src[23][3])]
    assert "C-099" in ex[1]["reason"] and all(e["suggested_action"] for e in ex)
    # certificates and reports stay shape-only
    for name in ("Demo_Orders_20260201.certificate.json", "Demo_Orders_20260201.convert_report.json"):
        text = (folder / name).read_text(encoding="utf-8")
        assert "C-099" not in text and src[7][2] not in text and src[23][2] not in text, name
    body = (folder / "Demo_Orders_20260201.csv").read_text(encoding="utf-8-sig").splitlines()
    assert len(body) == 39 and all(",CUST-" in line for line in body[1:])    # no quarantined row in the CSV
    cert = json.loads((folder / "Demo_Orders_20260201.certificate.json").read_text())
    assert cert["result"] == "PASSED" and cert["exceptions"] == {
        "policy": "quarantine", "rows": 2, "issues": 2, "by_kind": {"required_empty": 1, "unmapped_value": 1},
        "data_rows": 40, "share": 0.05, "max_share": 0.05, "file": "Demo_Orders_20260201.exceptions.csv"}
    assert cert["cell_categories"]["quarantined"] == 7 and cert["cell_categories"]["leftover"] == 0
    idx = json.loads((folder / "_ready.json").read_text())
    assert {(x["csv"], x["exceptions"], x["exceptions_file"]) for x in idx["files"]} == {
        ("Demo_Orders_20260115.csv", 0, None),
        ("Demo_Orders_20260201.csv", 2, "Demo_Orders_20260201.exceptions.csv")}
    # unchanged: skipped on the next run (the outcome counts as done)
    s, code = run(_cfg(demo, out, "r3"))
    assert _by(s)[("demo_client_3", DAY)]["status"] == "skipped" and code == 0


def test_fix_reprocesses_shrinks_exceptions_and_supersedes(tmp_path):
    from src.batch.mappings import add_rows
    demo, _ = _demo(tmp_path)
    _approve_in_place(demo)
    out = tmp_path / "out"
    run(_cfg(demo, out, "r1"))
    add_rows(demo / "config" / "specs", "demo_customer_ids", [("C-099", "CUST-0099")], "Ana")
    s, code = run(_cfg(demo, out, "r2"))
    f = _by(s)[("demo_client_3", DAY)]
    assert (f["status"], f["exceptions"], f["rows"]) == ("published_with_exceptions", 1, 39)
    folder = out / "demo_client_3" / "orders"
    assert [e["issue_kind"] for e in _exc_rows(folder / "Demo_Orders_20260201.exceptions.csv")] == ["required_empty"]
    old = folder / "superseded" / "r2"
    assert (old / "Demo_Orders_20260201.exceptions.csv").exists() and (old / "Demo_Orders_20260201.csv").exists()
    assert len(_exc_rows(old / "Demo_Orders_20260201.exceptions.csv")) == 2


def test_above_max_share_the_whole_file_fails(tmp_path):
    demo, _ = _demo(tmp_path)
    _set_edl(demo, on_invalid_record="quarantine", max_exception_share=0.04)
    _approve_in_place(demo)
    out = tmp_path / "out"
    s, code = run(_cfg(demo, out, "r1"))
    f = _by(s)[("demo_client_3", DAY)]
    assert f["status"] == "failed" and code == 1
    assert not (out / "demo_client_3" / "orders" / "Demo_Orders_20260201.csv").exists()
    md = next(out.rglob("Demo_Order_Export_20260201/reason.md")).read_text(encoding="utf-8")
    assert "above max_exception_share 0.04" in md and "C-099" not in md


def test_fail_file_is_unchanged(tmp_path):
    """The same bad rows for a client whose EDL has no records: section: the file fails, nothing quarantined."""
    demo, ns = _demo(tmp_path)
    _approve_in_place(demo)
    ns["client2_book"](demo / "landing" / "demo-client-2" / "raw" / "Demo_Order_Export_20260201.xlsx", "02/01/2026",
                       [r for i, r in enumerate(ns["exceptions_day"]()) if i != 7])   # unmapped only
    out = tmp_path / "out"
    s, code = run(_cfg(demo, out, "r1"))
    f = _by(s)[("demo_client_2", DAY)]
    assert f["status"] == "failed" and f.get("exceptions") is None and code == 1
    assert not list((out / "demo_client_2").rglob("*.exceptions.csv"))
    ok = json.loads(next((out / "demo_client_2").rglob("Demo_Orders_20260115.certificate.json")).read_text())
    assert ok["exceptions"] is None and next(c for c in ok["checks"] if c["name"] == "exceptions")["status"] \
        == "not_applicable"
    rep = json.loads(next((out / "demo_client_2").rglob("Demo_Orders_20260115.convert_report.json")).read_text())
    assert "exceptions" not in rep


def test_file_level_problems_still_fail_under_quarantine(tmp_path):
    """A row the layout cannot classify (no customer name) is a structure problem: the whole file fails."""
    demo, ns = _demo(tmp_path)
    _approve_in_place(demo)
    rows = ns["exceptions_day"]()
    truth, src = rows[3]
    rows[3] = (truth, (src[0], src[1], None, src[3]))
    ns["client2_book"](demo / "landing" / "demo-client-3" / "raw" / DAY, "02/01/2026", rows)
    s, code = run(_cfg(demo, tmp_path / "out", "r1"))
    f = _by(s)[("demo_client_3", DAY)]
    assert f["status"] == "failed" and code == 1


def test_unparseable_value_is_quarantined(tmp_path):
    demo, ns = _demo(tmp_path)
    _approve_in_place(demo)
    rows = ns["exceptions_day"]()
    rows[7] = (rows[7][0], (rows[6][1][0], rows[7][1][1], rows[7][1][2], "31/31/2026"))   # ID mapped; bad date
    ns["client2_book"](demo / "landing" / "demo-client-3" / "raw" / DAY, "02/01/2026", rows)
    s, _ = run(_cfg(demo, tmp_path / "out", "r1"))
    f = _by(s)[("demo_client_3", DAY)]
    assert (f["status"], f["exceptions"], f["certificate"]) == ("published_with_exceptions", 2, "PASSED")
    ex = _exc_rows(next((tmp_path / "out").rglob("Demo_Orders_20260201.exceptions.csv")))
    assert {(e["column"], e["issue_kind"], e["source_value"]) for e in ex} == {
        ("ORDER_DATE", "unparseable_value", "31/31/2026"), ("CUSTOMER_ID", "unmapped_value", "C-099")}


# --------------------------------------------------------------------------- validator mutations

@pytest.fixture()
def converted(tmp_path):
    """Client 3's 40-row file converted (dry run) in tmp: (xlsx, report path, folder)."""
    demo, _ = _demo(tmp_path)
    spec = load_spec(demo / "config" / "specs" / "demo_order_export_q.yaml")
    xlsx = demo / "landing" / "demo-client-3" / "raw" / DAY
    res = convert_file(xlsx, spec=spec, dry_run=True, out_root=tmp_path / "out", run_id="m", client="demo_client_3")
    assert res.status == "ok" and res.report["exceptions"]["rows"] == 2
    cert = validate(xlsx, res.report_path, spec_name=spec.path, write=False)
    assert cert["result"] == "PASSED", [c for c in cert["checks"] if c["status"] == "fail"]
    return demo, xlsx, res.report_path


def _rewrite(report_path: Path, name: str, fn, sha_key: tuple[str, str]) -> None:
    """Change an artifact and record its new SHA-256 in the report (so only the substantive checks can catch it)."""
    p = report_path.parent / name
    p.write_bytes(fn(p.read_bytes()))
    rep = json.loads(report_path.read_text())
    rep[sha_key[0]][sha_key[1]] = hashlib.sha256(p.read_bytes()).hexdigest()
    report_path.write_text(json.dumps(rep))


def _failing(xlsx, report_path) -> set[str]:
    cert = validate(xlsx, report_path, write=False)
    return {c["name"] for c in cert["checks"] if c["status"] == "fail"}


def test_mutation_quarantined_row_also_in_csv(converted):
    demo, xlsx, rp = converted
    rep = json.loads(rp.read_text())
    ex = "Demo_Orders_20260201.exceptions.csv"
    # claim a kept row (row 6) is quarantined: it is in the CSV, and it has no issue
    _rewrite(rp, ex, lambda b: b + b"6,CUSTOMER_ID,A6,unmapped_value,C-001,x,x,x,y\n", ("exceptions", "sha256"))
    assert {"csv_to_excel", "exceptions"} <= _failing(xlsx, rp)
    assert rep["exceptions"]["rows"] == 2


def test_mutation_missing_exception(converted):
    _, xlsx, rp = converted
    _rewrite(rp, "Demo_Orders_20260201.exceptions.csv",
             lambda b: b"\n".join(b.split(b"\n")[:2]) + b"\n", ("exceptions", "sha256"))    # drop the 2nd issue
    assert "exceptions" in _failing(xlsx, rp)


def test_mutation_wrong_counts_and_wrong_kind(converted):
    _, xlsx, rp = converted
    rep = json.loads(rp.read_text())
    rep["exceptions"]["rows"] = 1
    rp.write_text(json.dumps(rep))
    assert "exceptions" in _failing(xlsx, rp)
    rep["exceptions"]["rows"] = 2
    rp.write_text(json.dumps(rep))
    _rewrite(rp, "Demo_Orders_20260201.exceptions.csv", lambda b: b.replace(b"unmapped_value", b"unparseable_value"),
             ("exceptions", "sha256"))
    cert = validate(xlsx, rp, write=False)
    ex = next(c for c in cert["checks"] if c["name"] == "exceptions")
    assert ex["status"] == "fail" and any("issue claimed" in f["problem"] for f in ex["failures"])


def test_mutation_threshold_and_policy(converted):
    demo, xlsx, rp = converted
    _set_edl(demo, on_invalid_record="quarantine", max_exception_share=0.01)
    assert "exceptions" in _failing(xlsx, rp)
    _set_edl(demo, on_invalid_record="fail_file")
    cert = validate(xlsx, rp, write=False)
    ex = next(c for c in cert["checks"] if c["name"] == "exceptions")
    assert ex["status"] == "fail" and "fail_file" in ex["failures"][0]["problem"]


def test_exit_code_precedence():
    assert exit_code([{"status": "published_with_exceptions"}]) == 4
    assert exit_code([{"status": "published_with_exceptions"}, {"status": "awaiting_approval"}]) == 3
    assert exit_code([{"status": "published_with_exceptions"},
                      {"status": "failed", "failure_kind": "conversion_error"}]) == 1
    assert exit_code([{"status": "published"}]) == 0


def test_mutation_csv_cell_taken_from_a_quarantined_row(converted):
    _, xlsx, rp = converted
    # the CSV's first CUSTOMER_NAME now claims to come from quarantined row 28
    _rewrite(rp, "Demo_Orders_20260201.sourcemap.csv", lambda b: b.replace(b",C5,", b",C28,", 1),
             ("output", "sourcemap_sha256"))
    cert = validate(xlsx, rp, write=False)
    c2e = next(c for c in cert["checks"] if c["name"] == "csv_to_excel")
    assert c2e["status"] == "fail" and any("quarantined row" in f["problem"] for f in c2e["failures"])


def test_results_page_shows_exceptions(tmp_path, monkeypatch):
    from tests.test_dashboard_transform import _text, page
    from tests.test_transform_status import _cli_clients
    # AppTest leaves sys.modules["__main__"] pointing at the page script; spawn workers of later tests would then
    # re-run the page (Python 3.11). Restore it at teardown.
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    demo, _ = _demo(tmp_path)
    _approve_in_place(demo)
    out = tmp_path / "out"
    run(_cfg(demo, out, "r1"))
    monkeypatch.setenv("TRANSFORM_CLIENTS", str(_cli_clients(demo)))
    monkeypatch.setenv("TRANSFORM_SPECS", str(demo / "config" / "specs"))
    monkeypatch.setenv("TRANSFORM_OUT", str(out))
    monkeypatch.setenv("TRANSFORM_SETTLE", "0")
    from streamlit import cache_data
    cache_data.clear()
    at = page("Results").run()
    at.selectbox(key="res_csv").select("demo_client_3/orders/Demo_Orders_20260201.csv").run()
    assert not at.exception, at.exception
    assert "Published with exceptions: 2 row(s) were quarantined" in _text(at)
    frames = [d.value for d in at.dataframe]
    exc = next(df for df in frames if "issue_kind" in df.columns)
    assert list(exc["issue_kind"]) == ["required_empty", "unmapped_value"]


def test_mutation_wrong_source_value_or_key(converted):
    _, xlsx, rp = converted
    ex_rows = _exc_rows(rp.parent / "Demo_Orders_20260201.exceptions.csv")
    name28, other = ex_rows[1]["key_CUSTOMER_NAME"].encode(), ex_rows[0]["key_CUSTOMER_NAME"].encode()
    # the actual value of the problem cell is changed
    _rewrite(rp, "Demo_Orders_20260201.exceptions.csv", lambda b: b.replace(b",C-099,", b",C-098,", 1),
             ("exceptions", "sha256"))
    cert = validate(xlsx, rp, write=False)
    ex = next(c for c in cert["checks"] if c["name"] == "exceptions")
    assert ex["status"] == "fail" and any("source_value" in f["problem"] for f in ex["failures"])
    assert "C-098" not in json.dumps(cert) and "C-099" not in json.dumps(cert)       # the certificate stays shape-only
    # a key field names another person
    _rewrite(rp, "Demo_Orders_20260201.exceptions.csv",
             lambda b: b.replace(b",C-098,", b",C-099,", 1).replace(name28, other, 1),
             ("exceptions", "sha256"))
    cert = validate(xlsx, rp, write=False)
    ex = next(c for c in cert["checks"] if c["name"] == "exceptions")
    assert ex["status"] == "fail" and [f.get("key") for f in ex["failures"]] == ["CUSTOMER_NAME"]


def test_mutation_exceptions_file_without_key_columns(converted):
    _, xlsx, rp = converted

    def drop_keys(b: bytes) -> bytes:
        rows = list(csv.reader(io.StringIO(b.decode("utf-8"), newline="")))
        buf = io.StringIO(newline="")
        csv.writer(buf, lineterminator="\n").writerows([r[:5] + r[7:] for r in rows])
        return buf.getvalue().encode("utf-8")

    _rewrite(rp, "Demo_Orders_20260201.exceptions.csv", drop_keys, ("exceptions", "sha256"))
    cert = validate(xlsx, rp, write=False)
    ex = next(c for c in cert["checks"] if c["name"] == "exceptions")
    assert ex["status"] == "fail" and any("columns differ" in f["problem"] for f in ex["failures"])


def test_record_keys_must_be_output_columns(tmp_path):
    demo, _ = _demo(tmp_path)
    p = demo / "config" / "specs" / "demo_order_export_q.yaml"
    p.write_text(p.read_text(encoding="utf-8").replace("record_keys: [CUSTOMER_NAME, ORDER_DATE]",
                                                       "record_keys: [AGENT_ID]"), encoding="utf-8")
    with pytest.raises(Exception, match="record_keys: 'AGENT_ID' is not an output column"):
        load_spec(p)


def test_exceptions_files_are_git_ignored_like_the_csv():
    """The exceptions file is client data: wherever a published CSV is ignored, its exceptions file is too."""
    import shutil
    import subprocess
    if not shutil.which("git") or subprocess.run(["git", "rev-parse"], cwd=ROOT, capture_output=True).returncode:
        pytest.skip("no git work tree")
    for folder in ("Processed/c/feed", "demo/output/c/feed", "output/c/feed"):
        names = [f"{folder}/X_20260101.csv", f"{folder}/X_20260101.exceptions.csv"]
        res = [subprocess.run(["git", "check-ignore", "-q", n], cwd=ROOT).returncode == 0 for n in names]
        assert res[0] == res[1], folder
    assert subprocess.run(["git", "check-ignore", "-q", "Processed/c/feed/X.exceptions.csv"], cwd=ROOT).returncode == 0
