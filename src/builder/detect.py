"""
Structure detector (Layout Builder LB-2, rules path; no AI). Reads sample workbooks of one report family and says,
for every Excel row, what it is, with a confidence and the evidence:

    title | report_field | header | repeated_header | block_start | block_field | data | totals | exclusion |
    noise | blank

It also finds the column header (labels, columns, spans, the column each span's values are in), the block levels
(start label, key field, continuation and orphan headers), the report/block lines and the shape of their fields, and
the data-row conditions. Totals rows are confirmed only by sums (or by a row count), never by their label alone.
Exclusion candidates come from the EDL's excluded rows (apply_excludes(), given by the EDL mapper) and from cells
whose kind differs from the rest of their column (reported).

Unsupported shapes (two-row headings, dates across columns, several sheets with data, form-style sheets without a
column header) are reported and no draft is made. Anything odd (an empty block, an unconfirmed totals row, a row that
fits no type) is an anomaly: the drafting stops there, it never guesses.

Evidence never holds cell values: only labels of lines and header columns, counts and shapes.
"""

from __future__ import annotations

import collections
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl.utils import column_index_from_string as ci, get_column_letter

from src.ai.compile_spec import COND_RX, TYPE_RX
from src.converter.fingerprint import detect as detect_fingerprint
from src.converter.fingerprint import norm_label
from src.converter.reader import iter_rows, scan_structure

LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 ()/#.&'-]{0,40}?:)(?=\s|$)")
TOTAL = re.compile(r"\btotals?\b", re.I)
COUNT_TEXT = re.compile(r"^\s*(\d+)\s+[A-Za-z]+\s*$")
DATEISH = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$|^\d{4}-\d{2}-\d{2}$|^\d{1,2}-[A-Za-z]{3}-\d{4}$|^\d{4}/\d{2}/\d{2}$")
_TOKEN = {"date": re.compile(rf"^({TYPE_RX['date']})(?=\s|$)"), "time": re.compile(rf"^({TYPE_RX['time']})(?=\s|$)")}
_SEP = re.compile(r"^(-|–|to)(?=\s)", re.I)
SCAN_ROWS = 60


@dataclass
class RowInfo:
    row: int
    type: str
    confidence: str                      # high | medium | low
    evidence: str
    col: str | None = None               # first non-empty column
    label: str | None = None             # line label of label lines ('Agent:')


@dataclass
class LineCell:
    col: str
    label: str
    fields: list[dict]                   # draft-form fields (type, label_before, in_parentheses, trim)
    values: list[str] = field(default_factory=list)       # text after the label, one per occurrence (all files)
    date_formats: dict[int, str] = field(default_factory=dict)  # field number -> strptime format, if all are dates


@dataclass
class Level:
    label: str                           # start label of its first cell ('Agent:')
    col: str
    cells: list[LineCell]                # all label cells of the start line
    key: str                             # item of the key field ('Agent:#1')
    continuation: str = "none"           # none | adjacent_same_key
    orphans: int = 0
    continuations: int = 0
    empty_blocks: int = 0
    blocks: int = 0
    context: list[list[LineCell]] = field(default_factory=list)     # block_field lines


@dataclass
class Totals:
    level: str                           # start label of the level the totals line closes
    col: str
    text: str                            # the totals label as written ('Totals:', 'Region total')
    numeric_spans: list[str]             # 'Label#n' confirmed by sums
    count_confirmed: bool
    rows: int
    sum_in_totals: bool | None           # excluded rows needed for the sums (None: no excluded rows involved)
    count_col: str | None = None         # the column of the row-count text ('3 orders'), if any
    mismatches: list[tuple[str, int]] = field(default_factory=list)   # (file, row) whose sums differ: data problems


@dataclass
class FileScan:
    path: Path
    rows: dict[int, RowInfo]
    cells: dict[int, dict[str, object]]  # non-empty cells per row
    blocks: list[tuple[int, int, str, list[int]]] = field(default_factory=list)  # (start row, level idx, key, rows)


@dataclass
class Structure:
    files: list[FileScan]
    title: str | None
    title_col: str
    title_repeats: bool
    header_labels: list[str]
    header_cols: list[str]
    last_col: str
    spans: list[tuple[str, int, int]]                 # ('Label#n', lo col idx, hi col idx)
    value_col: dict[str, str]                         # 'Label#n' -> the column its data values are in
    report_lines: list[list[LineCell]] = field(default_factory=list)
    levels: list[Level] = field(default_factory=list)
    noise: list[tuple[str, str]] = field(default_factory=list)     # (col, prefix)
    totals: list[Totals] = field(default_factory=list)
    data_conditions: list[dict] = field(default_factory=list)
    excludes: list[dict] = field(default_factory=list)              # from apply_excludes
    deviations: list[dict] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    anomalies: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    file_problems: dict[str, list[str]] = field(default_factory=dict)   # file name -> structure it cannot explain
    tolerance: float = 1e-6                                            # totals confirmation (EDL may widen it)

    def file_problem(self, f: "FileScan", what: str) -> None:
        self.file_problems.setdefault(f.path.name, []).append(what)

    # --------------------------------------------------------------- helpers
    def span_of_col(self, col: str) -> str | None:
        i = ci(col)
        return next((k for k, lo, hi in self.spans if lo <= i <= hi), None)

    def span_values(self, key: str, kinds=("data",)) -> list[tuple[FileScan, int, object]]:
        """(file, row, value) of the span's value column on rows of these types (empty cells skipped)."""
        lo, hi = next((lo, hi) for k, lo, hi in self.spans if k == key)
        out = []
        for f in self.files:
            for r, info in f.rows.items():
                if info.type in kinds:
                    for c, v in f.cells[r].items():
                        if lo <= ci(c) <= hi:
                            out.append((f, r, v))
                            break
        return out

    def counts(self) -> dict[str, dict[str, int]]:
        return {f.path.name: dict(collections.Counter(i.type for i in f.rows.values())) for f in self.files}

    def line_cells(self) -> list[tuple[str, LineCell]]:
        """(line kind, cell) of every report and block line cell."""
        out = [("report_field", c) for ln in self.report_lines for c in ln]
        for lv in self.levels:
            out += [("block_start", c) for c in lv.cells]
            out += [("block_field", c) for ln in lv.context for c in ln]
        return out


# --------------------------------------------------------------------------- small helpers

def vkind(v: object) -> str:
    """Shape of a cell value: dt | num | time | date | text."""
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return "dt"
    if isinstance(v, bool):
        return "text"
    if isinstance(v, (int, float)):
        return "num"
    s = str(v).strip()
    if re.fullmatch(COND_RX["time_text"], s):
        return "time"
    if DATEISH.match(s):
        return "date"
    return "text"


def cond_kind(values: list[object]) -> str | None:
    """The strictest draft-form condition kind every value meets (None: mixed)."""
    if not values:
        return None
    if all(isinstance(v, str) for v in values):
        if all(re.fullmatch(COND_RX["time_text"], v) for v in values):
            return "time_text"
        if all(re.fullmatch(COND_RX["date_text"], v) for v in values):
            return "date_text"
        return "text"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        return "number"
    if all(isinstance(v, (dt.datetime, dt.date)) for v in values):
        return "datetime"
    return None


def cond_ok(kind: str, value: str, v: object) -> bool:
    """Does a cell value meet a draft-form condition (as the engine reads it)?"""
    if kind == "empty":
        return v is None
    if v is None:
        return False
    if kind == "equals":
        return v == value
    if kind == "text":
        return isinstance(v, str)
    if kind == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if kind == "datetime":
        return isinstance(v, (dt.datetime, dt.date))
    return isinstance(v, str) and re.fullmatch(COND_RX[kind], v) is not None


def _label(v: object) -> str | None:
    m = LABEL.match(v) if isinstance(v, str) else None
    return m.group(1).strip() if m else None


def tokenize(rest: str) -> list[tuple[str, str]] | None:
    """'11/23/26 - 11/29/26' -> [('date', ''), ('date', '-')]; None unless the text is only dates/times."""
    s, out, sep = rest, [], ""
    while True:
        s = s.lstrip()
        if not s:
            break
        m = _SEP.match(s)
        if m and out and not sep:
            sep = m.group(1)
            s = s[m.end():]
            continue
        for kind, rx in _TOKEN.items():
            m = rx.match(s)
            if m:
                out.append((kind, sep))
                s, sep = s[m.end():], ""
                break
        else:
            return None
    return out or None


def field_shapes(values: list[str]) -> list[dict]:
    """The fields of a line cell from every text after its label (all occurrences)."""
    def fld(t, lb="", trim=False):
        return {"type": t, "label_before": lb, "in_parentheses": False, "trim": trim}

    vals = [v for v in values]
    if not vals or all(not v.strip() for v in vals):
        return []
    toks = [tokenize(v) for v in vals]
    if all(t is not None for t in toks) and len({tuple(t) for t in toks}) == 1:
        return [fld(k, sep) for k, sep in toks[0]]
    parts = [v.split() for v in vals]
    if all(len(p) == 1 for p in parts):
        return [fld("id_token")]
    if all(len(p) >= 2 and any(ch.isdigit() for ch in p[0]) for p in parts):
        return [fld("id_token"), fld("rest_of_text", trim=True)]
    return [fld("rest_of_text", trim=True)]


def after_label(v: object, label: str) -> str:
    s = str(v)
    i = s.find(label)
    return s[i + len(label):] if i >= 0 else ""


def field_values(cell: LineCell) -> list[list[str]]:
    """Per field of the cell: the captured texts (raw, as the compiled regex would read them, untrimmed)."""
    from src.ai.compile_spec import cell_capture_rx
    names = [f"f{i}" for i in range(len(cell.fields))]
    rx = re.compile(cell_capture_rx({"col": cell.col, "label": cell.label, "fields": cell.fields}, names))
    out: list[list[str]] = [[] for _ in names]
    for v in cell.values:
        m = rx.fullmatch(cell.label + v)
        if m:
            for i, n in enumerate(names):
                out[i].append(m.group(n) or "")
    return out


# --------------------------------------------------------------------------- one file

def _read(path: Path) -> tuple[list[tuple[int, dict[str, object]]], list]:
    raw, first = [], []
    for r, cells in iter_rows(path, 0, data_only=True):
        if len(first) < SCAN_ROWS:
            first.append((r, cells))
        raw.append((r, {c.col: c.value for c in cells if c.value not in (None, "")}))
    return raw, first


def _unsupported(path: Path, raw, fp) -> list[str]:
    out = []
    try:
        st = scan_structure(path)
        with_data = [s.name for s in st.sheets if s.cell_count > 0]
        if len(with_data) > 1:
            out.append(f"several sheets with data ({len(with_data)}); one report per sheet is supported")
    except Exception:                                                    # noqa: BLE001 - not a zip workbook
        pass
    for r, cells in raw[:SCAN_ROWS]:
        dates = [c for c, v in cells.items() if isinstance(v, (dt.datetime, dt.date)) or
                 (isinstance(v, str) and DATEISH.match(v.strip()))]
        texts = [c for c, v in cells.items() if isinstance(v, str) and not DATEISH.match(v.strip())]
        if len(dates) >= 3 and texts and (fp.header_row is None or r <= fp.header_row):
            out.append(f"dates across columns (row {r}: {len(dates)} date headings)")
            break
    if fp.header_row is None:
        out.append("no column header row found (a form-style sheet, or an unknown layout)")
        return out
    order = [r for r, c in raw if c]
    i = order.index(fp.header_row)
    cells = dict(raw)
    for j in (i - 1, i + 1):
        if 0 <= j < len(order) and abs(order[j] - fp.header_row) == 1:
            other = cells[order[j]]
            if len(other) >= 2 and all(isinstance(v, str) and not _label(v) and vkind(v) == "text" and len(v) <= 40
                                       for v in other.values()):
                out.append(f"two-row heading (rows {min(order[j], fp.header_row)}-{max(order[j], fp.header_row)})")
    return out


def _classify(path: Path, raw, fp, sections_hint: int | None = None) -> FileScan:
    cells = {r: c for r, c in raw}
    hdr = list(zip(fp.header_cols, fp.header_labels))
    hdr_lo = min(ci(c) for c in fp.header_cols)
    title = norm_label(fp.title) if fp.title else None
    rows: dict[int, RowInfo] = {}
    nonblank = [r for r, c in raw if c]
    title_rows = [r for r in nonblank if len(cells[r]) == 1 and isinstance(next(iter(cells[r].values())), str)
                  and norm_label(next(iter(cells[r].values()))) == title]
    sections = max(1, len(title_rows))
    seen_header = False
    label_rows: dict[int, tuple[str, str]] = {}
    for r, c in raw:
        if not c:
            rows[r] = RowInfo(r, "blank", "high", "no values")
            continue
        first_col = min(c, key=ci)
        v0 = c[first_col]
        if set(c) == set(fp.header_cols) and all(isinstance(c[col], str) and norm_label(c[col]) == lab
                                                 for col, lab in hdr):
            rows[r] = RowInfo(r, "repeated_header" if seen_header else "header", "high",
                              "equals the column header", first_col)
            seen_header = True
        elif r in title_rows:
            rows[r] = RowInfo(r, "title", "high", "the report title", first_col)
        elif isinstance(v0, str) and TOTAL.search(_label(v0) or v0) and len(c) >= 2:
            rows[r] = RowInfo(r, "totals", "low", "a 'total' label with values (to be confirmed by sums)", first_col)
        elif _label(v0) and len(c) <= 3 and not any(isinstance(v, (int, float)) and not isinstance(v, bool)
                                                    for v in c.values()):
            label_rows[r] = (first_col, _label(v0))
            rows[r] = RowInfo(r, "label", "low", "label line", first_col, _label(v0))
        elif sum(1 for col in c if ci(col) >= hdr_lo) >= 2:
            rows[r] = RowInfo(r, "data", "medium", "values in at least two header columns", first_col)
        else:
            rows[r] = RowInfo(r, "noise", "medium", "a single value outside the table", first_col)
    # label lines: report lines (once per report/section), block starts and block fields
    count = collections.Counter(label_rows.values())
    data_rows = [r for r in nonblank if rows[r].type == "data"]
    first_data = min(data_rows) if data_rows else 10 ** 9
    for r, key in label_rows.items():
        info = rows[r]
        rest = after_label(cells[r][key[0]], key[1])
        if count[key] <= sections:
            if r < first_data:
                info.type, info.confidence = "report_field", "high"
                info.evidence = f"label {key[1]!r} once per report/section, before the data"
            elif tokenize(rest):
                info.type, info.confidence = "report_field", "medium"
                info.evidence = f"label {key[1]!r} once per report/section, a date/time value"
            else:
                info.type, info.confidence = "noise", "medium"
                info.evidence = f"label {key[1]!r} once per report/section after the data, free text (footer)"
    order = nonblank
    pos = {r: i for i, r in enumerate(order)}
    start_votes, field_votes = collections.Counter(), collections.Counter()
    for r, key in label_rows.items():
        if count[key] <= sections:
            continue
        prev = next((order[j] for j in range(pos[r] - 1, -1, -1)
                     if rows[order[j]].type not in ("header", "repeated_header")), None)
        if prev is not None and prev in label_rows and count[label_rows[prev]] > sections:
            field_votes[key] += 1
        else:
            start_votes[key] += 1
    for r, key in label_rows.items():
        if count[key] > sections:
            info = rows[r]
            if start_votes[key] >= field_votes[key]:
                info.type, info.confidence = "block_start", "high"
                info.evidence = f"label {key[1]!r} repeats ({count[key]}x) and opens a group of rows"
            else:
                info.type, info.confidence = "block_field", "high"
                info.evidence = f"label {key[1]!r} repeats ({count[key]}x) right after a block start"
    return FileScan(path, rows, cells)


# --------------------------------------------------------------------------- family

def analyse(files: list[Path]) -> Structure:
    """Detect the structure of a report family (one or more sample files of the same layout)."""
    files = [Path(f) for f in files]
    scans, fps, unsupported = [], [], []
    for p in files:
        raw, first = _read(p)
        fp = detect_fingerprint(first)
        unsupported += [f"{p.name}: {u}" for u in _unsupported(p, raw, fp)]
        fps.append(fp)
        if fp.header_row is not None:
            scans.append(_classify(p, raw, fp))
    fp = fps[0]
    if unsupported or not scans:
        return Structure([], fp.title, "B", False, fp.header_labels, fp.header_cols, "A", [], {},
                         unsupported=unsupported or ["no file"])
    keys = {(f.title, tuple(f.header_labels), tuple(f.header_cols)) for f in fps}
    if len(keys) > 1:
        return Structure([], fp.title, "B", False, fp.header_labels, fp.header_cols, "A", [], {},
                         unsupported=[f"the files are not one layout: {len(keys)} different titles/column headers"])
    last = max(ci(c) for s in scans for cs in s.cells.values() for c in cs)
    last_col = get_column_letter(max(last, max(ci(c) for c in fp.header_cols)))
    idx = [ci(c) for c in fp.header_cols]
    spans, cnt = [], collections.Counter()
    for i, lab in enumerate(fp.header_labels):
        cnt[lab] += 1
        spans.append((f"{lab}#{cnt[lab]}", idx[i], idx[i + 1] - 1 if i + 1 < len(idx) else ci(last_col)))
    tcol = re.match(r"[A-Z]+", fp.title_cell).group() if fp.title_cell else "B"
    title_repeats = any(sum(1 for i in s.rows.values() if i.type == "title") > 1 for s in scans)
    st = Structure(scans, fp.title, tcol, title_repeats, fp.header_labels, fp.header_cols, last_col, spans, {})
    _value_columns(st)
    _lines(st)
    _levels(st)
    _noise(st)
    _deviations(st)
    _totals(st)
    _data_conditions(st)
    return st


def _value_columns(st: Structure) -> None:
    for key, lo, hi in st.spans:
        cols = collections.Counter()
        for f in st.files:
            for r, info in f.rows.items():
                if info.type == "data":
                    hit = [c for c in f.cells[r] if lo <= ci(c) <= hi]
                    if len(hit) > 1:
                        st.file_problem(f, f"row {r}: two values in the span of {key!r}")
                    cols.update(hit[:1])
        if cols:
            col = cols.most_common(1)[0][0]
            st.value_col[key] = col
            if len(cols) > 1:
                st.anomalies.append(f"span {key!r}: values in {len(cols)} different columns")
            if col != get_column_letter(lo):
                st.notes.append(f"span {key!r}: heading in {get_column_letter(lo)}, values in {col} (offset "
                                f"{ci(col) - lo})")
        else:
            st.value_col[key] = get_column_letter(lo)


def _cells_of(st: Structure, kind: str) -> dict[tuple, list[tuple[FileScan, int]]]:
    """Label rows of one type, grouped by the tuple of (col, label) of all their label cells."""
    out = collections.defaultdict(list)
    for f in st.files:
        for r, info in f.rows.items():
            if info.type == kind:
                key = tuple((c, _label(v)) for c, v in sorted(f.cells[r].items(), key=lambda kv: ci(kv[0]))
                            if _label(v))
                out[key].append((f, r))
    return out


DATE_FORMATS = ["%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%d/%m/%Y"]


def date_format_of(values: list[str]) -> str | None:
    """The one strptime format that reads every value as a date (None: none, or several give different dates)."""
    vals = [v.strip() for v in values if v and v.strip()]
    if not vals:
        return None
    fits = []
    for fmt in DATE_FORMATS:
        try:
            days = [dt.datetime.strptime(v, fmt).date() for v in vals]
        except ValueError:
            continue
        fits.append((fmt, days))
    if not fits:
        return None
    if len({tuple(d) for _, d in fits}) > 1:
        return None                                        # day/month order cannot be told apart
    return fits[0][0]


def _make_cells(key: tuple, occ: list[tuple[FileScan, int]]) -> list[LineCell]:
    cells = []
    for col, lab in key:
        vals = [after_label(f.cells[r][col], lab) for f, r in occ]
        shapes = field_shapes(vals)
        if len(shapes) == 2 and shapes[0]["type"] == "id_token" and date_format_of([v.strip() for v in vals]):
            shapes = [{"type": "rest_of_text", "label_before": "", "in_parentheses": False, "trim": True}]
        c = LineCell(col, lab, shapes, vals)
        for n, fv in enumerate(field_values(c), 1):
            fmt = date_format_of(fv)
            if fmt:
                c.date_formats[n] = fmt
        cells.append(c)
    return cells


def _lines(st: Structure) -> None:
    for key, occ in sorted(_cells_of(st, "report_field").items(), key=lambda kv: min(r for _, r in kv[1])):
        st.report_lines.append(_make_cells(key, occ))


def _key_of(f: FileScan, r: int, lv: Level) -> str:
    c = lv.cells[[x.label for x in lv.cells].index(lv.key.split("#")[0])]
    vals = field_values(LineCell(c.col, c.label, c.fields, [after_label(f.cells[r].get(c.col, ""), c.label)]))
    n = int(lv.key.split("#")[1]) - 1
    return vals[n][0].strip() if vals and vals[n] else ""


def _levels(st: Structure) -> None:
    starts = _cells_of(st, "block_start")
    fields = _cells_of(st, "block_field")
    for key, occ in sorted(starts.items(), key=lambda kv: min(r for _, r in kv[1])):
        cells = _make_cells(key, occ)
        ids = [(c.label, i) for c in cells for i, fd in enumerate(c.fields, 1) if fd["type"] == "id_token"]
        allf = [(c.label, i) for c in cells for i, _ in enumerate(c.fields, 1)]
        pick = ids[0] if ids else (allf[0] if len(allf) == 1 else None)
        if pick is None:
            st.anomalies.append(f"block {key[0][1]!r}: no field identifies a block (no id-like field)")
            pick = allf[0] if allf else (key[0][1], 1)
        st.levels.append(Level(key[0][1], key[0][0], cells, f"{pick[0]}#{pick[1]}"))
    if len(st.levels) > 1:
        st.anomalies.append(f"{len(st.levels)} block levels ({[lv.label for lv in st.levels]}); nested blocks are "
                            "not drafted by the rules path yet")
    for key, occ in sorted(fields.items(), key=lambda kv: min(r for _, r in kv[1])):
        if st.levels:
            st.levels[0].context.append(_make_cells(key, occ))
    _count_blocks(st)


def _count_blocks(st: Structure) -> None:
    """Blocks of the first level per file, with continuation, orphan and empty-block counts (as F3's rules)."""
    for f in st.files:
        f.blocks = []
        st.file_problems[f.path.name] = [p for p in st.file_problems.get(f.path.name, []) if "an empty block" not in p]
        if not st.file_problems[f.path.name]:
            del st.file_problems[f.path.name]
    if not st.levels:
        return
    lv = st.levels[0]
    lv.orphans = lv.continuations = lv.empty_blocks = lv.blocks = 0
    labels = {c.label for c in lv.cells}
    for f in st.files:
        cur = None
        for r in sorted(f.rows):
            info = f.rows[r]
            if info.type == "block_start" and info.label in labels:
                cur = [r, 0, _key_of(f, r, lv), []]
                f.blocks.append(cur)
            elif info.type == "title" and st.title_repeats:
                cur = None
            elif info.type in ("data", "exclusion") and cur is not None:
                cur[3].append(r)
        f.blocks = [tuple(b) for b in f.blocks]
        prev_real = None
        empty = []
        for i, (r, _, k, rr) in enumerate(f.blocks):
            nxt = f.blocks[i + 1][2] if i + 1 < len(f.blocks) else None
            if not rr:
                if k and (k == nxt or (prev_real is not None and k == prev_real)):
                    lv.orphans += 1
                else:
                    lv.empty_blocks += 1
                    empty.append(r)
                continue
            lv.blocks += 1
            if prev_real is not None and k == prev_real:
                lv.continuations += 1
            prev_real = k
        if empty:
            st.file_problem(f, f"{len(empty)} {lv.label!r} header(s) with no rows under them whose key differs from "
                               f"both neighbours (an empty block, not a page-break repeat); rows "
                               f"{empty[:5]}{' ...' if len(empty) > 5 else ''}")
    lv.continuation = "adjacent_same_key" if (lv.continuations or lv.orphans) else "none"


def _noise(st: Structure) -> None:
    seen = []
    for f in st.files:
        for r, info in sorted(f.rows.items()):
            if info.type != "noise":
                continue
            col = min(f.cells[r], key=ci)
            v = f.cells[r][col]
            prefix = _label(v) or (str(v).strip() if isinstance(v, str) else None)
            if prefix is None:
                st.file_problem(f, f"row {r}: a non-text value outside the table")
                continue
            if (col, prefix) not in seen:
                seen.append((col, prefix))
    st.noise = seen


def _deviations(st: Structure) -> None:
    for key, lo, hi in st.spans:
        vals = st.span_values(key)
        kinds = collections.Counter(vkind(v) for _, _, v in vals)
        if len(vals) < 20 or len(kinds) < 2:
            continue
        maj, n = kinds.most_common(1)[0]
        for k, m in kinds.items():
            if k != maj and m / len(vals) < 0.05 and {k, maj} not in ({"dt", "date"}, {"num", "text"}):
                rows = [(f.path.name, r) for f, r, v in vals if vkind(v) == k]
                st.deviations.append({"span": key, "kind": k, "usual": maj, "rows": len(rows)})


def apply_excludes(st: Structure, excludes: list[dict]) -> None:
    """Mark the EDL's excluded rows (from the EDL mapper: {name, reason, span, equals}) and build their conditions.
    Conditions: the EDL's value, plus every column whose kind is the same on all excluded rows, plus 'empty' where
    the excluded rows are empty but data rows never are. Verified: they match every excluded row and no data row."""
    for ex in excludes:
        col = st.value_col[ex["span"]]
        hit = [(f, r) for f in st.files for r, i in f.rows.items()
               if i.type == "data" and f.cells[r].get(col) == ex["equals"]]
        if not hit:
            st.notes.append(f"EDL excluded row {ex['name']!r}: no such rows in the samples")
            continue
        conds = [{"col": col, "kind": "equals", "value": ex["equals"]}]
        data = [(f, r) for f in st.files for r, i in f.rows.items() if i.type == "data" and (f, r) not in hit]
        for key, vc in st.value_col.items():
            if vc == col:
                continue
            ev = [f.cells[r].get(vc) for f, r in hit]
            if all(v is None for v in ev):
                if data and all(f.cells[r].get(vc) is not None for f, r in data):
                    conds.append({"col": vc, "kind": "empty", "value": ""})
            else:
                k = cond_kind([v for v in ev if v is not None]) if all(v is not None for v in ev) else None
                if k:
                    conds.append({"col": vc, "kind": k, "value": ""})
        bad = [(f.path.name, r) for f, r in data if all(cond_ok(c["kind"], c["value"], f.cells[r].get(c["col"]))
                                                        for c in conds)]
        if bad:
            st.anomalies.append(f"EDL excluded row {ex['name']!r}: its conditions also match {len(bad)} data row(s)")
        for f, r in hit:
            f.rows[r] = RowInfo(r, "exclusion", "high", f"the EDL's excluded row {ex['name']!r} "
                                f"({ex['span']} = the EDL's value)", col)
        st.excludes.append({**ex, "conditions": conds, "rows": len(hit), "sum_in_totals": False})
    _count_blocks(st)                                   # blocks now hold exclusion rows too
    _totals(st)
    _data_conditions(st)


_TEXT_NUMBER = {"currency": ["$", "€", "£", "USD", "EUR", "GBP"], "thousands": ",", "decimal_point": ".",
                "parentheses_negative": True}
CONFIRM_SHARE = 0.75          # a totals line is confirmed when at least this share of its rows add up


def num_of(v: object) -> float | None:
    """A number cell, or a number written as text as the conversion rules read it (currency, thousands
    separators, parentheses or minus for negatives)."""
    from src.converter.chain import parse_number_text
    from src.converter.convert import ConvertError
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and v.strip():
        try:
            return float(parse_number_text(v, _TEXT_NUMBER))
        except ConvertError:
            return None
    return None


def _totals(st: Structure) -> None:
    """Totals lines, confirmed by sums (block rows, or all rows of the report for a report-level line) within
    st.tolerance, or by a stated row count. A line is confirmed when most of its rows add up; the rows that do not
    are kept as data-problem candidates (the totals check will report them)."""
    st.totals = []
    st.anomalies = [a for a in st.anomalies if not a.startswith("totals row")]
    if not any(i.type in ("totals", "totals_unconfirmed") for f in st.files for i in f.rows.values()):
        return
    lv = st.levels[0] if st.levels else None
    tol = st.tolerance
    found: dict[tuple, dict] = {}
    for f in st.files:
        order = sorted(f.rows)
        for i, r in enumerate(order):                   # a 'total' word inside a block, followed by more rows: data
            if f.rows[r].type in ("totals", "totals_unconfirmed"):
                nxt = next((x for x in order[i + 1:] if f.rows[x].type not in ("blank", "noise")), None)
                if nxt is not None and f.rows[nxt].type in ("data", "exclusion"):
                    f.rows[r] = RowInfo(r, "data", "medium", "a 'total' word, but more rows of the block follow",
                                        f.rows[r].col)
        cur_rows, all_rows = [], []
        for r in order:
            info = f.rows[r]
            if info.type == "block_start":
                cur_rows = []
            elif info.type in ("data", "exclusion"):
                cur_rows.append(r)
                all_rows.append(r)
            elif info.type in ("totals", "totals_unconfirmed"):
                c = f.cells[r]
                col = min(c, key=ci)
                text = str(c[col]).strip()
                m = TOTAL.search(text)
                label = _label(text) or text[: m.end()]
                k = (col, label)
                e = found.setdefault(k, {"rows": 0, "ok": 0, "scope": collections.Counter(), "spans": None,
                                         "count": True, "excl": False, "count_cols": set(), "bad": []})
                e["rows"] += 1
                res = None
                for scope, rows in (("block", cur_rows), ("report", all_rows)):
                    got = _sums_ok(st, f, c, col, rows, tol)
                    if got is not None:
                        res = (scope, *got)
                        break
                if res is None:
                    e["bad"].append((f, r))
                    info.type, info.confidence = "totals_unconfirmed", "low"
                    info.evidence = "a 'total' label, but its values are not the sums (or count) of the rows above"
                else:
                    scope, spans_ok, need_excl, count_col = res
                    e["ok"] += 1
                    e["scope"][scope] += 1
                    e["spans"] = spans_ok if e["spans"] is None else [x for x in e["spans"] if x in spans_ok]
                    e["count"] = e["count"] and bool(count_col) and not spans_ok
                    e["excl"] = e["excl"] or need_excl
                    if count_col:
                        e["count_cols"].add(count_col)
                    info.type, info.confidence = "totals", "high"
                    info.evidence = (("values equal the sums of the " + ("block's" if scope == "block" else
                                      "report's") + " rows" + (" including the excluded rows" if need_excl else ""))
                                     if spans_ok else "its count equals the block's number of rows")
                if not st.levels or res is None or res[0] == "block":
                    cur_rows = []
    for (col, label), e in found.items():
        if e["ok"] < max(1, CONFIRM_SHARE * e["rows"]) or len(e["scope"]) > 1:
            st.anomalies.append(f"totals row {label!r}: {e['rows'] - e['ok']} of {e['rows']} not confirmed by sums "
                                "or a count" + (" (block and report sums mixed)" if len(e["scope"]) > 1 else ""))
            continue
        cc = sorted(e["count_cols"])
        if len(cc) > 1:
            st.anomalies.append(f"totals row {label!r}: the row count is in {len(cc)} different columns")
        scope = e["scope"].most_common(1)[0][0]
        level = lv.label if (lv and scope == "block") else "(report)"
        for f, r in e["bad"]:                           # most rows add up: the others are data problems
            f.rows[r].type, f.rows[r].confidence = "totals", "medium"
            f.rows[r].evidence = "a totals line whose values do not add up (a data problem for the totals check)"
        st.totals.append(Totals(level, col, label, e["spans"] or [], bool(e["count"]), e["rows"],
                                e["excl"] if st.excludes else None, cc[0] if len(cc) == 1 else None,
                                [(f.path.name, r) for f, r in e["bad"]]))
        if e["excl"]:
            for ex in st.excludes:
                ex["sum_in_totals"] = True


def _sums_ok(st: Structure, f: FileScan, c: dict, col: str, rows: list[int], tol: float):
    """(spans that add up, excluded rows needed, row-count column) or None."""
    if not rows:
        return None
    data = [x for x in rows if f.rows[x].type == "data"]
    excl = [x for x in rows if f.rows[x].type == "exclusion"]
    spans_ok, need_excl, count_col = [], False, None
    for key, vc in st.value_col.items():
        tv = c.get(vc)
        if vc == col or tv is None:
            continue
        if isinstance(tv, str) and COUNT_TEXT.match(tv):
            if int(COUNT_TEXT.match(tv).group(1)) != len(data):
                return None
            count_col = vc
            continue
        t = num_of(tv)
        if t is None:
            return None

        def total(rs):
            return sum(n for x in rs if (n := num_of(f.cells[x].get(vc))) is not None)
        if abs(total(data) - t) <= tol:
            spans_ok.append(key)
        elif excl and abs(total(data + excl) - t) <= tol:
            spans_ok.append(key)
            need_excl = True
        else:
            return None
    if not spans_ok and not count_col:
        return None
    return spans_ok, need_excl, count_col


def _data_conditions(st: Structure) -> None:
    rows = [(f, r) for f in st.files for r, i in f.rows.items() if i.type == "data"]
    st.anomalies = [a for a in st.anomalies if not a.startswith("no condition holds")]
    st.notes = [n for n in st.notes if "non-empty' condition" not in n]
    conds = []
    for key, col in st.value_col.items():
        vals = [f.cells[r].get(col) for f, r in rows]
        if not vals or any(v is None for v in vals):
            continue
        k = cond_kind(vals)
        if k:
            conds.append({"col": col, "kind": k, "value": ""})
        else:
            st.notes.append(f"span {key!r}: always filled on data rows but with mixed kinds (a 'non-empty' "
                            "condition is not in the draft form yet: LB-3)")
    st.data_conditions = conds
    if rows and not conds:
        st.anomalies.append("no condition holds on every data row (the draft form needs at least one)")
