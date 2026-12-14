"""
Mutation tests: change one thing in a correct conversion, and the validator must FAIL, naming
the exact cell or row.

Synthetic outputs (built at test time) carry all 16 mutations. A copy of one real F3 output (in
pytest's tmp dir; skipped without Raw/) carries the artifact-level mutations.
"""

import csv
import io
import json
import shutil
from pathlib import Path

import openpyxl
import pytest

from src.converter.engine import convert_file
from src.validator.checks import validate
from tests.test_engine_synthetic import F1, F3, ROWS, f1_book, happy_f3

ROOT = Path(__file__).resolve().parent.parent
from tests.data import F3_DIR  # noqa: E402

REAL = F3_DIR / "Centene_Schedules_20261123.xlsx"
TABLE: list[tuple] = []


# --------------------------------------------------------------------------- fixtures

class Out:
    def __init__(self, xlsx: Path, res):
        self.xlsx = xlsx
        self.report = res.report_path
        self.csv = res.csv_path
        self.sm = res.sourcemap_path
        self.led = res.report_path.with_name(res.csv_path.stem + ".rowledger.csv")

    def first_entry(self, column: str) -> dict:
        sm = list(csv.DictReader(io.StringIO(self.sm.read_text(encoding="utf-8"), newline="")))
        return next(m for m in sm if m["csv_row"] == "1" and m["csv_col"] == column)

    def first_data_row(self) -> int:
        return int(self.first_entry("Activity")["excel_cell"][1:])


def make(kind: str, tmp: Path) -> Out:
    tmp.mkdir(parents=True, exist_ok=True)
    if kind == "f3":
        x = happy_f3(tmp / "Centene_Schedules_20260101.xlsx"); spec = F3
    elif kind == "f1":
        x = f1_book(tmp / "Ally Verint Activities 010126.xlsx", ROWS); spec = F1
    else:
        x = REAL; spec = F3
    res = convert_file(x, spec=spec, dry_run=True, out_root=tmp / "out", run_id="m")
    assert res.status == "ok", res.report["errors"][:3]
    return Out(x, res)


# --------------------------------------------------------------------------- helpers

def rewrite_csv(o: Out, fn) -> None:
    raw = o.csv.read_bytes()
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    rows = fn(rows)
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    o.csv.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode())


def rewrite_dict_csv(path: Path, fn) -> None:
    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"), newline="")))
    fields = list(rows[0].keys())
    rows = fn(rows)
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    w.writeheader(); w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")


def edit_xlsx(o: Out, fn) -> None:
    wb = openpyxl.load_workbook(o.xlsx)
    fn(wb)
    wb.save(o.xlsx)


def find_row(o: Out, text: str) -> int:
    ws = openpyxl.load_workbook(o.xlsx).active
    return next(c.row for row in ws.iter_rows() for c in row if c.value == text)


def matches(f: dict, exp: dict) -> bool:
    for k, v in exp.items():
        got = f.get(k)
        if k == "problem":
            if v not in str(got):
                return False
        elif got != v:
            return False
    return True


# --------------------------------------------------------------------------- mutations
# each: (fixture kind, mutate(o) -> expectation list [(check, subset)])

def m_change_value(o):
    e = o.first_entry("Activity")
    rewrite_csv(o, lambda rows: [rows[0], [*rows[1][:5], rows[1][5] + "X", *rows[1][6:]], *rows[2:]])
    return [("csv_to_excel", {"csv_row": 1, "column": "Activity", "cell": e["excel_cell"]})]


def m_delete_row(o):
    rewrite_csv(o, lambda rows: [rows[0], rows[1], *rows[3:]])
    return [("csv_to_excel", {"csv_row": 2}), ("control_totals", {"problem": "CSV rows"})]


def m_add_row(o):
    n = []
    def fn(rows):
        n.append(len(rows))
        return rows + [rows[-1]]
    rewrite_csv(o, fn)
    return [("csv_to_excel", {"csv_row": n[0], "problem": "no source-map entry"})]


def m_swap_columns(o):
    def fn(rows):
        return [[*r[:6], r[7], r[6]] for r in rows]
    rewrite_csv(o, fn)
    return [("csv_format", {"what": "header"}), ("csv_to_excel", {"csv_row": 1, "column": "Actual Start"})]


def m_map_wrong_cell(o):
    e = o.first_entry("Activity")
    wrong = f"G{int(e['excel_cell'][1:]) + 1}"
    rewrite_dict_csv(o.sm, lambda rows: [dict(r, excel_cell=wrong) if (r["csv_row"], r["csv_col"]) == ("1", "Activity") else r
                                         for r in rows])
    return [("csv_to_excel", {"csv_row": 1, "column": "Activity", "cell": wrong})]


def m_delete_map_entry(o):
    e = o.first_entry("Activity")
    rewrite_dict_csv(o.sm, lambda rows: [r for r in rows if (r["csv_row"], r["csv_col"]) != ("1", "Activity")])
    return [("csv_to_excel", {"csv_row": 1, "column": "Activity", "problem": "no source-map entry"}),
            ("excel_to_csv", {"cell": e["excel_cell"]})]


def m_relabel_ledger(o):
    d = o.first_data_row()
    rewrite_dict_csv(o.led, lambda rows: [dict(r, rule_name="section_footer", rule_kind="noise")
                                          if r["excel_row"] == str(d) else r for r in rows])
    return [("ledger_claims", {"row": d})]


def m_drop_ledger_row(o):
    d = o.first_data_row()
    rewrite_dict_csv(o.led, lambda rows: [r for r in rows if r["excel_row"] != str(d)])
    return [("ledger_claims", {"row": d, "problem": "missing from the ledger"})]


def m_stray_footer_value(o):
    r = find_row(o, "Sort: Agent Name Asc")
    edit_xlsx(o, lambda wb: wb.active.__setitem__(f"K{r}", "stray"))
    return [("excel_to_csv", {"cell": f"K{r}"})]


def m_hidden_data_row(o):
    d = o.first_data_row()
    edit_xlsx(o, lambda wb: setattr(wb.active.row_dimensions[d], "hidden", True))
    return [("excel_traps", {"row": d, "problem": "hidden row WITH data"})]


def m_remove_bom(o):
    o.csv.write_bytes(o.csv.read_bytes()[3:])
    return [("csv_format", {"what": "bom"})]


def m_lf_endings(o):
    o.csv.write_bytes(o.csv.read_bytes().replace(b"\r\n", b"\n"))
    return [("csv_format", {"what": "line_ending", "line": 1})]


def m_duration_digit(o):
    def fn(rows):
        v = rows[1][4]
        rows[1][4] = v[:-1] + str((int(v[-1]) + 1) % 10)
        return rows
    rewrite_csv(o, fn)
    return [("csv_to_excel", {"csv_row": 1, "column": "Duration", "cell": "I10"})]


def m_formula_no_cache(o):
    edit_xlsx(o, lambda wb: wb.active.__setitem__("Z50", "=1+1"))
    return [("excel_traps", {"cell": "Z50", "problem": "formula without a cached value"})]


def m_error_cell(o):
    edit_xlsx(o, lambda wb: wb.active.__setitem__("Z51", "#N/A"))
    return [("excel_traps", {"cell": "Z51", "problem": "error cell"})]


def m_second_sheet(o):
    def fn(wb):
        wb.create_sheet("Extra")["A1"] = "x"
    edit_xlsx(o, fn)
    return [("excel_traps", {"sheet_index": 1, "problem": "another sheet has data"})]


SYNTHETIC = [
    ("change one CSV value", "f3", m_change_value),
    ("delete a CSV row", "f3", m_delete_row),
    ("add a CSV row", "f3", m_add_row),
    ("swap two CSV columns", "f3", m_swap_columns),
    ("source-map entry -> wrong cell", "f3", m_map_wrong_cell),
    ("delete one source-map entry", "f3", m_delete_map_entry),
    ("relabel a data row as noise (ledger)", "f3", m_relabel_ledger),
    ("drop a row from the ledger", "f3", m_drop_ledger_row),
    ("stray value in a footer row (K)", "f3", m_stray_footer_value),
    ("hidden row with data", "f3", m_hidden_data_row),
    ("remove the BOM", "f3", m_remove_bom),
    ("LF instead of CRLF", "f3", m_lf_endings),
    ("change one Duration digit", "f1", m_duration_digit),
    ("formula without cached value", "f3", m_formula_no_cache),
    ("error cell", "f3", m_error_cell),
    ("second sheet with data", "f3", m_second_sheet),
]
REAL_MUTATIONS = [m for m in SYNTHETIC if m[2] in (m_change_value, m_delete_row, m_add_row, m_swap_columns,
                                                   m_map_wrong_cell, m_delete_map_entry, m_relabel_ledger,
                                                   m_drop_ledger_row, m_remove_bom, m_lf_endings)]


def run_mutation(label, kind, fn, tmp_path):
    o = make(kind, tmp_path)
    base = validate(o.xlsx if kind != "real" else REAL, o.report, write=False)
    assert base["result"] == "PASSED", [c for c in base["checks"] if c["status"] == "fail"]
    if kind == "real":                      # never touch Raw/: artifacts are in tmp; the source is read only
        pass
    expectations = fn(o)
    cert = validate(o.xlsx, o.report, write=False)
    assert cert["result"] == "FAILED", label
    by = {c["name"]: c for c in cert["checks"]}
    shown = []
    for check, exp in expectations:
        c = by[check]
        assert c["status"] == "fail", (label, check, c)
        hit = next((f for f in c["failures"] if matches(f, exp)), None)
        assert hit is not None, (label, check, exp, c["failures"][:5])
        shown.append(f"{check}: " + ", ".join(f"{k}={hit[k]}" for k in hit if k in ("cell", "row", "csv_row", "column", "line", "what", "sheet_index") ))
    failing = sorted(c["name"] for c in cert["checks"] if c["status"] == "fail")
    TABLE.append((label, kind, " | ".join(shown), ", ".join(failing)))


@pytest.mark.parametrize("label, kind, fn", SYNTHETIC, ids=[m[0] for m in SYNTHETIC])
def test_synthetic_mutation_fails_with_location(label, kind, fn, tmp_path):
    run_mutation(label, kind, fn, tmp_path)


@pytest.mark.real_data
@pytest.mark.skipif(not REAL.exists(), reason="client data not present")
@pytest.mark.parametrize("label, kind, fn", REAL_MUTATIONS, ids=[m[0] for m in REAL_MUTATIONS])
def test_real_copy_mutation_fails_with_location(label, kind, fn, tmp_path):
    run_mutation(label, "real", fn, tmp_path)


def test_zz_print_table():
    print("\nMUTATION TABLE (mutation | data | located by | checks failing)")
    for row in TABLE:
        print("  " + " | ".join(row))


def test_removing_a_dropped_entry_makes_leftovers_in_column_D(tmp_path):
    """Remove the Paid Time `dropped` entry from a spec COPY: the validator must fail with leftovers in column D."""
    import yaml
    from src.converter.spec import SPECS_DIR
    o = make("f1", tmp_path)
    d = yaml.safe_load((SPECS_DIR / "verint_activity_rollup.yaml").read_text(encoding="utf-8"))
    d["dropped"] = [x for x in d["dropped"] if x["name"] != "paid_time"]
    spec_copy = tmp_path / "verint_activity_rollup.yaml"
    spec_copy.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    cert = validate(o.xlsx, o.report, spec_name=str(spec_copy), write=False)
    assert cert["result"] == "FAILED"
    e2c = next(c for c in cert["checks"] if c["name"] == "excel_to_csv")
    cells = sorted(f["cell"] for f in e2c["failures"])
    assert cells and all(c.startswith("D") for c in cells), cells
    assert all("Paid Time (Hours)#1" in f["problem"] for f in e2c["failures"])
    TABLE.append(("remove the paid_time dropped entry (spec copy)", "f1", f"excel_to_csv: leftovers {cells}", "excel_to_csv"))
