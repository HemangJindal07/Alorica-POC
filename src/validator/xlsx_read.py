"""
Validator-side workbook reading. This module is independent of the converter.

- Cell values come from python-calamine, which returns cached values for formula cells.
- Structure comes from a zipfile + xml.etree scan written here: the date system, sheets,
  hidden rows and columns, merges, formulas with or without a cached value, error cells, and
  row breaks.
"""

from __future__ import annotations

import datetime as dt
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree.ElementTree import iterparse

from python_calamine import CalamineWorkbook

_REF = re.compile(r"^([A-Z]+)(\d+)$")


def col_letter(n: int) -> str:
    """1 -> A, 27 -> AA."""
    s = ""
    while n:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def col_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def split_ref(ref: str) -> tuple[str, int]:
    m = _REF.match(ref)
    if not m:
        raise ValueError(f"bad cell reference {ref!r}")
    return m.group(1), int(m.group(2))


def _tag(t: str) -> str:
    return t.rsplit("}", 1)[-1]


@dataclass
class SheetFacts:
    name: str
    state: str
    part: str
    hidden_rows: set[int] = field(default_factory=set)
    hidden_col_ranges: list[tuple[int, int]] = field(default_factory=list)
    merges: int = 0
    formulas: int = 0
    formulas_without_cache: list[str] = field(default_factory=list)
    error_cells: list[str] = field(default_factory=list)
    row_breaks: list[int] = field(default_factory=list)


@dataclass
class Workbook:
    date1904: bool
    sheets: list[SheetFacts]
    rows: dict[int, dict[str, object]]          # main sheet: row -> {col: value}, non-empty cells only
    other_sheet_cells: dict[str, int]           # other sheets: name -> number of non-empty cells


def _is_empty(v: object, empty_string_is_empty: bool) -> bool:
    return v is None or (isinstance(v, str) and v == "" and empty_string_is_empty)


def _structure(path: str) -> tuple[bool, list[SheetFacts]]:
    with zipfile.ZipFile(path) as z:
        rels = {}
        with z.open("xl/_rels/workbook.xml.rels") as fh:
            for _, el in iterparse(fh):
                if _tag(el.tag) == "Relationship":
                    tgt = el.get("Target", "")
                    rels[el.get("Id")] = tgt.lstrip("/") if tgt.startswith("/") else posixpath.normpath("xl/" + tgt)
        date1904, sheets = False, []
        with z.open("xl/workbook.xml") as fh:
            for _, el in iterparse(fh):
                t = _tag(el.tag)
                if t == "workbookPr":
                    date1904 = el.get("date1904") in ("1", "true")
                elif t == "sheet":
                    rid = next((v for k, v in el.attrib.items() if _tag(k) == "id"), None)
                    sheets.append(SheetFacts(el.get("name"), el.get("state") or "visible", rels.get(rid, "")))
        names = set(z.namelist())
        for sh in sheets:
            if sh.part not in names:
                continue
            with z.open(sh.part) as fh:
                for _, el in iterparse(fh):
                    t = _tag(el.tag)
                    if t == "c":
                        f = v = inline = None
                        for ch in el:
                            ct = _tag(ch.tag)
                            f = ch if ct == "f" else f
                            v = ch if ct == "v" else v
                            inline = ch if ct == "is" else inline
                        if f is not None:
                            sh.formulas += 1
                            if (v is None or not (v.text or "")) and inline is None:
                                sh.formulas_without_cache.append(el.get("r"))
                        if el.get("t") == "e":
                            sh.error_cells.append(el.get("r"))
                    elif t == "row":
                        if el.get("hidden") in ("1", "true"):
                            sh.hidden_rows.add(int(el.get("r")))
                        el.clear()
                    elif t == "col":
                        if el.get("hidden") in ("1", "true"):
                            sh.hidden_col_ranges.append((int(el.get("min")), int(el.get("max"))))
                    elif t == "mergeCell":
                        sh.merges += 1
                        el.clear()
                    elif t == "rowBreaks":
                        sh.row_breaks = sorted(int(b.get("id")) for b in el if b.get("id"))
    return date1904, sheets


def read_workbook(path: str, sheet_index: int, empty_string_is_empty: bool) -> Workbook:
    date1904, sheets = _structure(path)
    book = CalamineWorkbook.from_path(path)
    rows: dict[int, dict[str, object]] = {}
    sheet = book.get_sheet_by_index(sheet_index)
    # Row by row (no full 2-D list of the sheet). iter_rows yields rows from row 1 and columns from the first
    # used column (sheet.start[1], 0-based); tests/test_units.py pins this on a sparse workbook.
    c0 = sheet.start[1] if sheet.start else 0
    letters: list[str] = []
    for r_i, row in enumerate(sheet.iter_rows(), start=1):
        if len(letters) < len(row):
            letters = [col_letter(c0 + j + 1) for j in range(len(row))]
        cells = {letters[j]: v for j, v in enumerate(row) if not _is_empty(v, empty_string_is_empty)}
        if cells:
            rows[r_i] = cells
    others = {}
    for i, name in enumerate(book.sheet_names):
        if i == sheet_index:
            continue
        n = sum(1 for row in book.get_sheet_by_index(i).iter_rows() for v in row if not _is_empty(v, True))
        others[name] = n
    return Workbook(date1904, sheets, rows, others)


def as_datetime(v: object) -> dt.datetime | None:
    """calamine returns a bare date for a date-time of exactly midnight: treat it as 00:00."""
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    return None
