"""
Output writers: CSV bytes exactly per the spec's csv block, the source map, and atomic writes.

Nothing is written in place. Each file is written to a temporary name in the target folder
and renamed on success, so a failed run never leaves a partial CSV behind.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path

BOM = b"\xef\xbb\xbf"
SOURCEMAP_HEADER = ["csv_row", "csv_col", "excel_cell", "origin", "rule", "capture_group"]
LEDGER_HEADER = ["excel_row", "rule_name", "rule_kind", "level", "block_key", "subtype", "cells_consumed"]


def render_csv(header: list[str], rows: list[list[str]], cfg: dict) -> bytes:
    if cfg["encoding"] != "utf-8" or cfg["quoting"] != "minimal":
        raise ValueError(f"unsupported csv settings: {cfg}")
    eol = "\r\n" if cfg["line_ending"] == "crlf" else "\n"
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator=eol, quoting=csv.QUOTE_MINIMAL)
    w.writerow(header)
    w.writerows(rows)
    pad = cfg.get("pad_to_lines")
    if pad:
        lines = 1 + len(rows)
        if lines > pad:
            raise ValueError(f"{lines} lines exceed pad_to_lines={pad}")
        buf.write(("," * (len(header) - 1) + eol) * (pad - lines))
    text = buf.getvalue()
    if not cfg["final_newline"] and text.endswith(eol):
        text = text[: -len(eol)]
    data = text.encode("utf-8")          # strict: raises on unencodable characters
    return (BOM + data) if cfg["bom"] else data


def render_sourcemap(entries: list[tuple]) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(SOURCEMAP_HEADER)
    w.writerows(entries)
    return buf.getvalue().encode("utf-8")


EXCEPTIONS_HEAD = ["excel_row", "column", "cell", "issue_kind", "source_value"]
EXCEPTIONS_TAIL = ["reason", "suggested_action"]


def exceptions_header(record_keys: list[str]) -> list[str]:
    """excel_row, column, cell, issue_kind, source_value, key_<COLUMN>... (the layout's record_keys), reason,
    suggested_action."""
    return EXCEPTIONS_HEAD + [f"key_{k}" for k in record_keys] + EXCEPTIONS_TAIL


def render_exceptions(entries: list[dict], record_keys: list[str]) -> bytes:
    """<csv stem>.exceptions.csv: one line per record-level issue of a quarantined row. It holds the ACTUAL source
    values (the problem cell and the row's key fields), so it is client data like the CSV."""
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=exceptions_header(record_keys), lineterminator="\n",
                       quoting=csv.QUOTE_MINIMAL)
    w.writeheader()
    w.writerows(entries)
    return buf.getvalue().encode("utf-8")


def render_ledger(entries: list[dict]) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=LEDGER_HEADER, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writeheader()
    w.writerows(entries)
    return buf.getvalue().encode("utf-8")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write_json(path: Path, obj: dict) -> None:
    atomic_write(path, (json.dumps(obj, indent=2, default=str) + "\n").encode("utf-8"))
