"""
Engine-side workbook reader.

Two read-only passes over an .xlsx/.xlsm file:

1. ``scan_structure``: a raw XML pass (zipfile + iterparse) that collects what
   openpyxl's streaming mode does not expose: the date system, sheet
   visibility, defined names, hidden rows and columns (and whether they hold
   data), merged ranges, formulas with or without cached values, error cells,
   freeze panes, and the used-range dimension.
2. ``iter_rows``: streams typed cell values with openpyxl ``read_only`` mode.
   Full mode is avoided because large merge counts make it ~8x slower.

The independent validator (Step 4) must NOT import this module. It has its
own reader (python-calamine + its own XML scan).
"""

from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
from xml.etree.ElementTree import iterparse

import openpyxl
from openpyxl.cell.read_only import EmptyCell
from openpyxl.utils import column_index_from_string, get_column_letter

_CELL_REF = re.compile(r"^([A-Z]+)(\d+)$")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _attr(elem, name: str) -> str | None:
    """Attribute lookup ignoring namespaces (r:id etc.)."""
    for k, v in elem.attrib.items():
        if _local(k) == name:
            return v
    return None


def _truthy(v: str | None) -> bool:
    return v in ("1", "true", "True")


@dataclass
class SheetStructure:
    name: str
    state: str                      # visible | hidden | veryHidden
    part: str                       # zip path of the sheet XML
    dimension: str | None = None
    max_row: int = 0                # highest row holding a cell element
    max_col: int = 0
    cell_count: int = 0             # cells with a value
    freeze_top_left: str | None = None
    hidden_rows_empty: list[int] = field(default_factory=list)
    hidden_rows_with_data: list[int] = field(default_factory=list)
    hidden_cols_empty: list[str] = field(default_factory=list)
    hidden_cols_with_data: list[str] = field(default_factory=list)
    merged_count: int = 0
    merged_sample: list[str] = field(default_factory=list)
    formula_count: int = 0
    formulas_without_cached: list[str] = field(default_factory=list)
    error_cells: list[str] = field(default_factory=list)
    row_breaks: list[int] = field(default_factory=list)   # manual page break AFTER these rows


@dataclass
class WorkbookStructure:
    path: str
    date1904: bool
    defined_names: list[dict]
    sheets: list[SheetStructure]


def _sheet_parts(z: zipfile.ZipFile) -> tuple[bool, list[dict], list[tuple[str, str, str]]]:
    wb_xml = "xl/workbook.xml"
    rels_xml = "xl/_rels/workbook.xml.rels"
    rels = {}
    with z.open(rels_xml) as fh:
        for _, el in iterparse(fh):
            if _local(el.tag) == "Relationship":
                target = el.get("Target", "")
                if target.startswith("/"):
                    target = target.lstrip("/")
                else:
                    target = posixpath.normpath(posixpath.join("xl", target))
                rels[el.get("Id")] = target
    date1904 = False
    names: list[dict] = []
    sheets: list[tuple[str, str, str]] = []
    with z.open(wb_xml) as fh:
        for _, el in iterparse(fh):
            tag = _local(el.tag)
            if tag == "workbookPr":
                date1904 = _truthy(el.get("date1904"))
            elif tag == "sheet":
                sheets.append((el.get("name"), el.get("state") or "visible", rels.get(_attr(el, "id"), "")))
            elif tag == "definedName":
                text = el.text or ""
                names.append({
                    "name": el.get("name"),
                    "local_sheet_id": el.get("localSheetId"),
                    "value": text,
                    "broken_ref": "#REF!" in text,
                })
    return date1904, names, sheets


def _scan_sheet(z: zipfile.ZipFile, s: SheetStructure) -> None:
    hidden_rows: set[int] = set()
    rows_with_data: set[int] = set()
    hidden_col_ranges: list[tuple[int, int]] = []
    cols_with_data: set[int] = set()
    with z.open(s.part) as fh:
        for _, el in iterparse(fh, events=("end",)):
            tag = _local(el.tag)
            if tag == "c":
                ref = el.get("r") or ""
                m = _CELL_REF.match(ref)
                f = v = isv = None
                for ch in el:
                    t = _local(ch.tag)
                    if t == "f":
                        f = ch
                    elif t == "v":
                        v = ch
                    elif t == "is":
                        isv = ch
                has_value = (v is not None and (v.text or "") != "") or isv is not None
                if f is not None:
                    s.formula_count += 1
                    if not has_value and len(s.formulas_without_cached) < 50:
                        s.formulas_without_cached.append(ref)
                if el.get("t") == "e" and len(s.error_cells) < 50:
                    s.error_cells.append(ref)
                if m and has_value:
                    col = column_index_from_string(m.group(1))
                    row = int(m.group(2))
                    rows_with_data.add(row)
                    cols_with_data.add(col)
                    s.cell_count += 1
                    s.max_row = max(s.max_row, row)
                    s.max_col = max(s.max_col, col)
            elif tag == "row":
                if _truthy(el.get("hidden")):
                    hidden_rows.add(int(el.get("r")))
                el.clear()
            elif tag == "col":
                if _truthy(el.get("hidden")):
                    hidden_col_ranges.append((int(el.get("min")), int(el.get("max"))))
            elif tag == "mergeCell":
                s.merged_count += 1
                if len(s.merged_sample) < 10:
                    s.merged_sample.append(el.get("ref"))
                el.clear()
            elif tag == "rowBreaks":
                s.row_breaks = sorted(int(b.get("id")) for b in el if _local(b.tag) == "brk" and b.get("id"))
                el.clear()
            elif tag == "dimension":
                s.dimension = el.get("ref")
            elif tag == "pane":
                if el.get("state") in ("frozen", "frozenSplit"):
                    s.freeze_top_left = el.get("topLeftCell")
    for r in sorted(hidden_rows):
        (s.hidden_rows_with_data if r in rows_with_data else s.hidden_rows_empty).append(r)
    for lo, hi in hidden_col_ranges:
        for c in range(lo, min(hi, 16384) + 1):
            letter = get_column_letter(c)
            if c in cols_with_data:
                s.hidden_cols_with_data.append(letter)
            elif c <= max(s.max_col, 1):
                s.hidden_cols_empty.append(letter)


def scan_structure(path: str | Path) -> WorkbookStructure:
    """Raw-XML structural scan. Read-only; never modifies the file."""
    with zipfile.ZipFile(path) as z:
        date1904, names, sheet_list = _sheet_parts(z)
        sheets = []
        for name, state, part in sheet_list:
            s = SheetStructure(name=name, state=state, part=part)
            if part and part in z.namelist():
                _scan_sheet(z, s)
            sheets.append(s)
    return WorkbookStructure(path=str(path), date1904=date1904, defined_names=names, sheets=sheets)


@dataclass
class Cell:
    col: str            # column letter
    value: object       # str | int | float | bool | datetime | date | time
    number_format: str


def iter_rows(path: str | Path, sheet: str | int = 0, data_only: bool = False) -> Iterator[tuple[int, list[Cell]]]:
    """Stream (row_number, [non-empty cells]) with typed values.

    data_only=True returns cached formula results (the engine uses this); False returns formula text.

    Empty-string cells are yielded (value ``""``) so callers can count them;
    cells whose value is ``None`` are skipped.
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=data_only)
    try:
        ws = wb.worksheets[sheet] if isinstance(sheet, int) else wb[sheet]
        ws.reset_dimensions()  # do not trust the stored <dimension>
        r_idx = 0
        for row in ws.iter_rows():
            r_idx += 1
            cells = []
            for c in row:
                if isinstance(c, EmptyCell):
                    continue
                r_idx = c.row  # trust the cell's own address over our counter
                if c.value is None:
                    continue
                cells.append(Cell(get_column_letter(c.column), c.value, c.number_format or "General"))
            yield r_idx, cells
    finally:
        wb.close()
