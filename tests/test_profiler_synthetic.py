"""
CI-safe profiler tests. Builds small SYNTHETIC workbooks and CSVs at test time;
no client data is involved.
"""

import datetime as dt
import json
from pathlib import Path

import openpyxl
import pytest

from src.converter.fingerprint import detect
from src.converter.reader import iter_rows, scan_structure
from src.profiler.profile import char_shape, kind, profile_csv, run

SECRET_NAMES = ["Zebulon, Quintessa", "Marlowe, Thaddeus"]
SECRET_IDS = ["QX7ZK9", "WV3PL2"]


def make_report(path: Path, title="SYNTHETIC ACTIVITY REPORT", hidden_data=False, extra_label=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Unmanaged report 2026-01-01_10-"
    ws["B1"] = title
    ws["C3"] = "From:  01/01/2026 12:00 AM"
    labels = ["Activity", "Paid Time (Hours)", "Unpaid Time (Hours)", extra_label or "Total Time (Hours)"]
    for col, lab in zip("BDHI", labels):
        ws[f"{col}7"] = lab
    r = 8
    for name, emp_id in zip(SECRET_NAMES, SECRET_IDS):
        ws[f"B{r}"] = f"Employee: {name}  "    # padded string
        ws[f"H{r}"] = f"ID: {emp_id}"
        r += 1
        for act, paid in (("X-Break", 0.498333333333333), ("X-Phone", 4.25)):
            ws[f"B{r}"] = act
            ws[f"D{r}"] = paid
            ws[f"H{r}"] = 0
            ws[f"I{r}"] = paid
            for c in "DHI":
                ws[f"{c}{r}"].number_format = "#,##0.00"
            r += 1
        ws[f"B{r}"] = "Totals:"
        ws[f"D{r}"] = f"=SUM(D{r-2}:D{r-1})"  # formula without a cached value
        r += 1
    ws[f"B{r}"] = "Stamp"
    ws[f"E{r}"] = dt.datetime(2026, 1, 1, 18, 5, 41)  # hidden seconds
    ws[f"E{r}"].number_format = "m/d/yyyy h:mm AM/PM"
    ws.merge_cells("D20:G20")
    ws["B30"] = "secret hidden value" if hidden_data else None
    ws.row_dimensions[30].hidden = True
    ws.row_dimensions[31].hidden = True        # hidden and empty
    wb.save(path)


def test_kind_and_shape_redact():
    assert kind("Employee: Zebulon, Quintessa") == "'Employee:'"
    assert kind("Zebulon, Quintessa") == "TXT"
    assert kind("11/23/26") == "DATE_TXT"
    assert kind("9:00 AM") == "TIME12_TXT"
    assert kind(3.5) == "NUM"
    assert kind("") == "EMPTYSTR"
    assert char_shape("Zebulon, Quintessa") == "a, a"
    assert char_shape("QX7ZK9") == "a9a9"


def test_structure_and_fingerprint(tmp_path):
    f = tmp_path / "a.xlsx"
    make_report(f, hidden_data=True)
    s = scan_structure(f)
    sh = s.sheets[0]
    assert s.date1904 is False
    assert sh.hidden_rows_with_data == [30]
    assert sh.hidden_rows_empty == [31]
    assert sh.merged_count == 1
    assert sh.formula_count == 2 and len(sh.formulas_without_cached) == 2
    fp = detect(list(iter_rows(f))[:60])
    assert fp.title == "SYNTHETIC ACTIVITY REPORT" and fp.title_cell == "B1"
    assert fp.header_row == 7 and fp.header_cols == ["B", "D", "H", "I"]


def test_fingerprint_ignores_sheet_name_and_values(tmp_path):
    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    make_report(a)
    make_report(b)
    wb = openpyxl.load_workbook(b)
    wb.active.title = "Unmanaged report 2027-12-31_23-"
    wb.active["C3"] = "From:  12/31/2027 12:00 AM"
    wb.save(b)
    fa = detect(list(iter_rows(a))[:60])
    fb = detect(list(iter_rows(b))[:60])
    assert fa.id == fb.id


def test_fingerprint_changes_with_layout(tmp_path):
    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    make_report(a)
    make_report(b, extra_label="Total (Hours)")
    assert detect(list(iter_rows(a))[:60]).id != detect(list(iter_rows(b))[:60]).id


def test_csv_profile(tmp_path):
    f = tmp_path / "ref.csv"
    body = 'Date,Name,Agent ID\r\n01/01/2026,"Zebulon, Quintessa",QX7ZK9\r\n,,\r\n,,\r\n'
    f.write_bytes(b"\xef\xbb\xbf" + body.encode())
    p = profile_csv(str(f))
    assert p["bom"] is True
    assert p["line_endings"] == {"crlf": 4, "lf_only": 0, "cr_only": 0}
    assert p["header"] == ["Date", "Name", "Agent ID"]
    assert p["data_rows"] == 1 and p["trailing_empty_rows"] == 2
    assert p["quoting"]["style"] == "minimal"


def test_run_redacts_and_groups(tmp_path):
    root = tmp_path / "in"
    (root / "c1").mkdir(parents=True)
    make_report(root / "c1" / "day1.xlsx", hidden_data=True)
    make_report(root / "c1" / "day2.xlsx")
    (root / "c1" / "ref.csv").write_bytes(
        b"\xef\xbb\xbfName,Agent ID\r\n" + f'"{SECRET_NAMES[0]}",{SECRET_IDS[0]}\r\n'.encode())
    out = tmp_path / "out"
    rep = run([root], out, workers=2, show_values=False, rel_to=tmp_path)
    assert len(rep["families"]) == 1 and len(rep["families"][0]["files"]) == 2
    text = (out / "profile.md").read_text() + (out / "profile.json").read_text()
    for secret in SECRET_NAMES + SECRET_IDS + ["Zebulon", "Quintessa", "secret hidden value"]:
        assert secret not in text, secret
    assert "FAIL-FOR-REVIEW" in text            # hidden row with data is flagged
    data = json.loads((out / "profile.json").read_text())
    wb = next(f for f in data["files"] if f["path"].endswith("day1.xlsx"))
    t = wb["sheets"][0]["traps"]
    assert t["padded_strings"] == 3            # 2 names + the double-spaced "From:" cell
    assert t["precision_beyond_display"] == 4   # 0.498333... in D and I, for 2 employees
    assert t["datetime_hidden_seconds"] == 1


def test_run_refuses_output_inside_input(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    with pytest.raises(SystemExit):
        run([root], root / "out", workers=1, show_values=False, rel_to=tmp_path)
