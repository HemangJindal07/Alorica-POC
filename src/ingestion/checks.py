"""
File types and the format check.

A client accepts a set of file types (PDF, Excel, ...). A file's type is decided by
its extension. The *format check* then looks inside the file to make sure the
content really is what the extension claims (for example an .xlsx that is a genuine
Excel workbook, or a .pdf that is a complete PDF).
"""

import csv
import hashlib
import io
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

# Label shown in the dashboard -> extensions that belong to it.
FILE_TYPES = {
    "PDF": (".pdf",),
    "Excel": (".xlsx", ".xlsm", ".xls"),
    "CSV": (".csv",),
    "Text": (".txt",),
    "Word": (".docx", ".doc"),
    "JSON": (".json",),
    "XML": (".xml",),
}
_EXTENSION_TO_TYPE = {ext: label for label, exts in FILE_TYPES.items() for ext in exts}

_OLE2_HEADER = bytes.fromhex("D0CF11E0A1B11AE1")   # legacy .xls / .doc files


# Office files (.xlsx, .xlsm, .docx) are zip packages. Storage systems such as SharePoint can add
# or rewrite metadata parts inside them, so identical documents may differ byte for byte.
_OOXML_SUFFIXES = {".xlsx", ".xlsm", ".docx"}
_METADATA_PREFIXES = ("docprops/", "customxml/", "_rels/")


def content_fingerprint(path: Path, suffix: str, raw_sha256: str) -> str:
    """An id for what a file *contains*, used to spot duplicates.

    For Office files it is a hash of the document parts only (sheets, strings, styles, ...),
    ignoring metadata (docProps, customXml, relationships, content types), the order of the parts
    and zip timestamps. So the same workbook is recognised even after SharePoint has tagged it.
    For every other file type it is simply the SHA-256 of the bytes.
    """
    if suffix.lower() not in _OOXML_SUFFIXES:
        return raw_sha256
    try:
        digest = hashlib.sha256()
        with zipfile.ZipFile(path) as package:
            for name in sorted(package.namelist()):
                lowered = name.lower()
                if name.endswith("/") or lowered.startswith(_METADATA_PREFIXES) \
                        or lowered.endswith(".rels") or lowered == "[content_types].xml":
                    continue
                part = hashlib.sha256()
                with package.open(name) as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        part.update(chunk)
                digest.update(name.encode("utf-8") + b"\0" + part.digest())
        return "ooxml:" + digest.hexdigest()
    except (zipfile.BadZipFile, OSError):
        return raw_sha256   # not a readable package: the format check will deal with it


def type_for_name(name: str) -> "str | None":
    """'report.XLSX' -> 'Excel'; None if the extension isn't a known type."""
    return _EXTENSION_TO_TYPE.get(Path(name).suffix.lower())


# --------------------------------------------------------------------------
# Content checks: each returns a reason string, or None if the file is fine
# --------------------------------------------------------------------------
def _read_text(path: Path) -> str:
    """Read a text file as UTF-8, UTF-16 (with BOM) or Windows-1252. Raises ValueError if it isn't text."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\x00" in data:
        raise ValueError("binary content")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("unsupported text encoding")


def _check_pdf(path: Path) -> "str | None":
    size = path.stat().st_size
    with open(path, "rb") as fh:
        head = fh.read(1024)
        fh.seek(max(0, size - 2048))
        tail = fh.read()
    if b"%PDF-" not in head:
        return "Not a valid PDF (missing PDF header)"
    if b"%%EOF" not in tail:
        return "PDF looks truncated (missing end-of-file marker)"
    return None


def _zip_with_member(path: Path, member: str, kind: str) -> "str | None":
    problem = f"Not a valid {kind} (corrupted or wrong format)"
    try:
        with zipfile.ZipFile(path) as archive:
            return None if member in archive.namelist() else problem
    except zipfile.BadZipFile:
        return problem


def _ole2(path: Path, kind: str) -> "str | None":
    with open(path, "rb") as fh:
        return None if fh.read(8) == _OLE2_HEADER else f"Not a valid {kind} (corrupted or wrong format)"


def _check_excel(path: Path) -> "str | None":
    if path.suffix.lower() == ".xls":
        return _ole2(path, "Excel workbook")
    return _zip_with_member(path, "xl/workbook.xml", "Excel workbook")


def _check_word(path: Path) -> "str | None":
    if path.suffix.lower() == ".doc":
        return _ole2(path, "Word document")
    return _zip_with_member(path, "word/document.xml", "Word document")


def _check_text(path: Path) -> "str | None":
    try:
        _read_text(path)
    except ValueError:
        return "Not a readable text file (binary content or unsupported encoding)"
    return None


def _check_csv(path: Path) -> "str | None":
    try:
        text = _read_text(path)
    except ValueError:
        return "Not a readable CSV file (binary content or unsupported encoding)"
    reader = csv.reader(io.StringIO(text, newline=""))
    width = None
    try:
        for row in reader:
            if not row:
                continue   # blank line
            if width is None:
                width = len(row)
            elif len(row) != width:
                return f"Inconsistent number of columns on line {reader.line_num} (expected {width}, found {len(row)})"
    except csv.Error as exc:
        return f"Not a valid CSV file ({exc})"
    return None if width is not None else "CSV file has no content"


def _check_json(path: Path) -> "str | None":
    try:
        json.loads(_read_text(path))
    except ValueError as exc:   # JSONDecodeError is a ValueError too
        return f"Not valid JSON ({exc})"
    return None


def _check_xml(path: Path) -> "str | None":
    try:
        ET.fromstring(path.read_bytes())
    except ET.ParseError as exc:
        return f"Not well-formed XML ({exc})"
    return None


_CHECKS = {
    "PDF": _check_pdf,
    "Excel": _check_excel,
    "CSV": _check_csv,
    "Text": _check_text,
    "Word": _check_word,
    "JSON": _check_json,
    "XML": _check_xml,
}


def format_check(path: Path, file_type: str) -> "str | None":
    """Why the file's content doesn't match its type, or None if it passes."""
    try:
        if path.stat().st_size == 0:
            return "File is empty (0 bytes)"
        return _CHECKS[file_type](path)
    except OSError as exc:
        return f"Couldn't read the file ({exc.strerror or exc.__class__.__name__})"