"""
File acquisition from the source folder into a client's landing zone.

For now the "source" is a shared folder in the project:

    source/<Client name>/*.xlsx

(later this will be SharePoint). Acquiring a client copies each file to
landing/<client>/raw/, or to landing/<client>/failed/ when the file doesn't
pass the checks below. Files already acquired earlier are skipped, so
clicking the button twice is harmless.

Checks, in order:
  1. the file name matches the client's expected-file pattern
  2. the file isn't empty
  3. an .xlsx / .xlsm file is a genuine Excel workbook (not corrupted or renamed)
"""

import re
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import landing
from .database import PROJECT_ROOT, slugify

SOURCE_DIR = PROJECT_ROOT / "source"

TRANSFERRED, FAILED, SKIPPED = "transferred", "failed", "skipped"


class AcquisitionError(Exception):
    """The acquisition couldn't run at all (e.g. the source folder is missing)."""


@dataclass
class FileResult:
    name: str
    status: str   # TRANSFERRED | FAILED | SKIPPED
    detail: str   # why (for failed / skipped) or where it went


@dataclass
class AcquisitionResult:
    source: str                      # e.g. "source/Centrene"
    ran_at: datetime = field(default_factory=datetime.now)
    files: list[FileResult] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for f in self.files if f.status == status)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _relative(path: Path) -> str:
    return path.relative_to(PROJECT_ROOT).as_posix()


def find_source_dir(client_name: str) -> Path:
    """Find source/<client>, ignoring case, spaces and punctuation in the folder name."""
    if not SOURCE_DIR.is_dir():
        raise AcquisitionError("The source folder (source/) doesn't exist.")
    wanted = slugify(client_name)
    for folder in sorted(SOURCE_DIR.iterdir()):
        if folder.is_dir() and slugify(folder.name) == wanted:
            return folder
    raise AcquisitionError(f"No source folder found for “{client_name}” (expected source/{client_name}).")


def expected_name_regex(pattern: str) -> re.Pattern:
    """Turn 'Centrene_Schedules_YYYYMMDD.xlsx' into a regex (YYYYMMDD -> 8 digits, etc.)."""
    parts = re.split(r"(YYYYMMDD|YYYYMM|YYYY)", pattern)
    digits = {"YYYYMMDD": r"\d{8}", "YYYYMM": r"\d{6}", "YYYY": r"\d{4}"}
    body = "".join(digits.get(p, re.escape(p)) for p in parts)
    return re.compile(body, re.IGNORECASE)


def _check_file(path: Path, name_regex: re.Pattern, pattern: str) -> str | None:
    """Return the reason a file is rejected, or None if it's fine."""
    if not name_regex.fullmatch(path.name):
        return f"File name doesn't match the expected pattern {pattern}"
    try:
        if path.stat().st_size == 0:
            return "File is empty (0 bytes)"
        if path.suffix.lower() in {".xlsx", ".xlsm"}:
            if not zipfile.is_zipfile(path):
                return "Not a valid Excel workbook (corrupted or wrong format)"
            with zipfile.ZipFile(path) as z:
                if "xl/workbook.xml" not in z.namelist():
                    return "Not a valid Excel workbook (corrupted or wrong format)"
    except OSError as exc:
        return f"Couldn't read the file ({exc.strerror or exc.__class__.__name__})"
    return None


def _copy(src: Path, dst: Path) -> None:
    """Copy via a .part file so a half-copied file never shows up in the destination."""
    partial = dst.with_name(dst.name + ".part")
    try:
        shutil.copy2(src, partial)
        partial.replace(dst)
    finally:
        partial.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------
def acquire(client: dict) -> AcquisitionResult:
    """Copy a client's files from source/ into its landing zone (raw/ or failed/)."""
    source_dir = find_source_dir(client["name"])
    folder = client["folder_name"]
    landing.create_client_folders(folder)
    raw, processed, failed = (landing.subfolder(folder, s) for s in ("raw", "processed", "failed"))

    files = sorted(
        p for p in source_dir.iterdir()
        if p.is_file() and not p.name.startswith((".", "~$"))   # ignore hidden files / Excel lock files
    )
    if not files:
        raise AcquisitionError(f"No files found in {_relative(source_dir)}/.")

    pattern = client["file"]
    name_regex = expected_name_regex(pattern)
    result = AcquisitionResult(source=_relative(source_dir))

    for path in files:
        if (raw / path.name).exists():
            result.files.append(FileResult(path.name, SKIPPED, "Already in raw"))
            continue
        if (processed / path.name).exists():
            result.files.append(FileResult(path.name, SKIPPED, "Already processed"))
            continue

        reason = _check_file(path, name_regex, pattern)
        try:
            if reason is None:
                _copy(path, raw / path.name)
                (failed / path.name).unlink(missing_ok=True)   # it failed before but is fine now
                result.files.append(FileResult(path.name, TRANSFERRED, "Copied to raw"))
            else:
                _copy(path, failed / path.name)
                result.files.append(FileResult(path.name, FAILED, reason))
        except OSError as exc:
            problem = exc.strerror or exc.__class__.__name__
            result.files.append(FileResult(path.name, FAILED, reason or f"Couldn't copy the file ({problem})"))

    return result