"""
Strict CSV reading for the validator.

A small tokenizer of its own records, for every field, whether it was quoted, and, for every
record, the exact line ending used. This is what lets the validator check minimal quoting and
line endings byte for byte. The result is cross-checked against Python's csv.reader.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass

BOM = b"\xef\xbb\xbf"


class CsvSyntaxError(Exception):
    pass


@dataclass
class Record:
    fields: list[str]
    quoted: list[bool]
    ending: str            # "\r\n", "\n", "\r" or "" (last record without newline)
    line: int              # 1-based physical line where the record starts


def tokenize(text: str) -> list[Record]:
    recs: list[Record] = []
    i, n, line = 0, len(text), 1
    while i < n:
        start_line = line
        fields, quoted = [], []
        while True:
            if i < n and text[i] == '"':
                i += 1
                buf = []
                while True:
                    if i >= n:
                        raise CsvSyntaxError(f"line {start_line}: unterminated quoted field")
                    ch = text[i]
                    if ch == '"':
                        if i + 1 < n and text[i + 1] == '"':
                            buf.append('"'); i += 2; continue
                        i += 1
                        break
                    if ch == "\n":
                        line += 1
                    buf.append(ch); i += 1
                fields.append("".join(buf)); quoted.append(True)
                if i < n and text[i] not in ",\r\n":
                    raise CsvSyntaxError(f"line {line}: characters after a closing quote")
            else:
                j = i
                while j < n and text[j] not in ',\r\n':
                    if text[j] == '"':
                        raise CsvSyntaxError(f"line {line}: quote inside an unquoted field")
                    j += 1
                fields.append(text[i:j]); quoted.append(False)
                i = j
            if i < n and text[i] == ",":
                i += 1
                continue
            break
        if text.startswith("\r\n", i):
            ending, i = "\r\n", i + 2
        elif i < n and text[i] in "\r\n":
            ending, i = text[i], i + 1
        else:
            ending = ""
        line += 1
        recs.append(Record(fields, quoted, ending, start_line))
    return recs


def needs_quotes(value: str) -> bool:
    return any(ch in value for ch in ',"\r\n')


def parse(data: bytes, cfg: dict) -> tuple[list[Record], list[dict]]:
    """Parse and check the CSV bytes against the spec's csv block. Returns (records, problems)."""
    problems: list[dict] = []
    has_bom = data.startswith(BOM)
    if has_bom != cfg["bom"]:
        problems.append({"what": "bom", "expected": cfg["bom"], "found": has_bom})
    body = data[3:] if has_bom else data
    try:
        text = body.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return [], problems + [{"what": "utf-8", "byte": exc.start + (3 if has_bom else 0)}]
    try:
        recs = tokenize(text)
    except CsvSyntaxError as exc:
        return [], problems + [{"what": "syntax", "detail": str(exc)}]
    want = "\r\n" if cfg["line_ending"] == "crlf" else "\n"
    for k, r in enumerate(recs):
        last = k == len(recs) - 1
        if last and r.ending == "" and not cfg["final_newline"]:
            continue
        if r.ending != want:
            problems.append({"what": "line_ending", "line": r.line,
                             "expected": repr(want), "found": repr(r.ending) if r.ending else "none (no final newline)"})
            if len([p for p in problems if p["what"] == "line_ending"]) >= 20:
                break
    if cfg["final_newline"] is False and recs and recs[-1].ending:
        problems.append({"what": "final_newline", "expected": False, "found": True})
    # cross-check with csv.reader
    ref = list(csv.reader(io.StringIO(text, newline="")))
    own = [[] if (r.fields == [""] and not r.quoted[0]) else r.fields for r in recs]
    if own != ref:
        problems.append({"what": "parser_disagreement", "detail": "own tokenizer and csv.reader disagree"})
    return recs, problems
