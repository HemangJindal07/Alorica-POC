"""
Before/after view of converted rows: each CSV value next to the Excel cell it came from (via the source map).
Prints real values, so use it on the synthetic demo or locally only.

Usage: python demo/before_after.py <folder with the CSV, its .sourcemap.csv> [--rows 5]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path

from openpyxl import load_workbook


def show(csv_path: Path, rows: int) -> None:
    report = json.loads(csv_path.with_name(csv_path.stem + ".convert_report.json").read_text(encoding="utf-8"))
    src = Path(report["source"].get("path") or "")
    if not src.is_file():
        src = next(Path("demo/input").rglob(report["source"]["file"]))
    ws = load_workbook(src, data_only=True).worksheets[0]
    body = list(csv.reader(io.StringIO(csv_path.read_bytes().decode("utf-8-sig"), newline="")))
    header, data = body[0], body[1:]
    sm = {(int(r["csv_row"]), r["csv_col"]): r["excel_cell"]
          for r in csv.DictReader(io.StringIO(csv_path.with_name(csv_path.stem + ".sourcemap.csv")
                                              .read_bytes().decode("utf-8-sig"), newline=""))}
    print(f"\n{report['source']['file']}  ->  {csv_path.name}   (layout {report['spec']['name']})")
    w = [16, 6, 24, 18]
    print(f"  {'row':<4}{'column':<{w[0]}}{'cell':<{w[1]}}{'before (Excel)':<{w[2]}}after (CSV)")
    for i, rec in enumerate(data[:rows], start=1):
        for name, after in zip(header, rec):
            cell = sm.get((i, name), "")
            before = ws[cell].value if cell else None
            b = (f"'{before}'" if isinstance(before, str) else f"date cell {before:%Y-%m-%d}"
                 if hasattr(before, "year") else f"number {before!r}")
            print(f"  {i:<4}{name:<{w[0]}}{cell:<{w[1]}}{b:<{w[2]}}{after}")
        print()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="+")
    ap.add_argument("--rows", type=int, default=5)
    a = ap.parse_args()
    for f in a.folder:
        for p in sorted(Path(f).rglob("*.csv")):
            if not p.name.endswith((".sourcemap.csv", ".rowledger.csv")):
                show(p, a.rows)


if __name__ == "__main__":
    main()
