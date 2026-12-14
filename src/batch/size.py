"""
How big is a workbook, cheaply, before converting it (for the large-file lane).

Reads the first sheet's <dimension ref="A1:K200000"> element (the first few KB of the sheet XML). Some writers
leave it out; then the sheet XML is streamed once and the last <row r="N"> wins (no cell is parsed; ~0.1 s per
100k rows). An unreadable workbook gives rows=None (the byte limit still applies; reading it fails later).
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from src.converter.reader import _sheet_parts

_DIM = re.compile(rb'<(?:\w+:)?dimension\s+ref="[A-Z]+(\d+)(?::[A-Z]+(\d+))?"')
_ROW = re.compile(rb'<(?:\w+:)?row\b[^>]*?\br="(\d+)"')


def sheet_rows(path: Path, sheet_index: int = 0) -> int | None:
    """Last used row of the sheet as recorded in the workbook (None if not recorded or unreadable)."""
    try:
        with zipfile.ZipFile(path) as z:
            _, _, sheets = _sheet_parts(z)
            part = sheets[sheet_index][2]
            with z.open(part) as fh:
                head = fh.read(65536)
                m = _DIM.search(head)
                if m:
                    return int(m.group(2) or m.group(1))
                last, buf = None, head
                while buf:
                    hits = _ROW.findall(buf)
                    if hits:
                        last = int(hits[-1])
                    tail = buf[-256:]                  # a tag cut by the chunk boundary is seen again
                    chunk = fh.read(1 << 20)
                    buf = tail + chunk if chunk else b""
                return last
    except (zipfile.BadZipFile, KeyError, IndexError, OSError):
        return None


def classify(path: Path, size: int, large_rows: int, large_bytes: int, hard_rows: int) -> tuple[str, int | None]:
    """('normal' | 'large' | 'too_large', rows)."""
    rows = sheet_rows(path)
    if rows is not None and rows > hard_rows:
        return "too_large", rows
    if (rows is not None and rows > large_rows) or size > large_bytes:
        return "large", rows
    return "normal", rows
