"""
Step 1 of a run: receive files from the source into the client's landing zone.

For now the "source" is a shared folder in the project:

    source/<Client name>/...

(later this will be SharePoint). Every file found there is checked against the
file types the client accepts:

    accepted type   -> copied to landing/<client>/raw/   (then see processing.py)
    other type      -> copied to landing/<client>/failed/ and recorded as failed

Every file is recorded in the `files` table. A file that was already received
(same name and same content) is skipped, so running a client twice is harmless.
"""

import hashlib
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import checks, database, landing
from .database import PROJECT_ROOT, slugify

SOURCE_DIR = PROJECT_ROOT / "source"
SOURCE_NAME = "source"   # used in processed file names; becomes "sharepoint" when SharePoint replaces the folder

# File / run outcomes
RAW = "raw"              # landed in raw/, waiting for the format check
PROCESSED = "processed"  # passed every check, renamed and moved to processed/
FAILED = "failed"        # moved to failed/
SKIPPED = "skipped"      # already received earlier, nothing to do


class AcquisitionError(Exception):
    """The acquisition couldn't run at all (e.g. the source folder is missing)."""


@dataclass
class FileResult:
    name: str                       # original name, as received
    status: str                     # RAW | PROCESSED | FAILED | SKIPPED
    detail: str = ""                # what happened / why
    file_type: "str | None" = None
    file_id: "int | None" = None    # row in the files table
    stored_name: "str | None" = None


@dataclass
class AcquisitionResult:
    source: str                      # e.g. "source/Centrene"
    ran_at: datetime = field(default_factory=datetime.now)
    files: list = field(default_factory=list)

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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def unique_path(path: Path) -> Path:
    """path, or 'name_2.ext', 'name_3.ext'... if something with that name already exists."""
    candidate, n = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def _copy(src: Path, dst: Path) -> None:
    """Copy via a .part file so a half-copied file never shows up in the destination."""
    partial = dst.with_name(dst.name + ".part")
    try:
        shutil.copy2(src, partial)
        partial.replace(dst)
    finally:
        partial.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# One file
# --------------------------------------------------------------------------
def _receive(client: dict, run_id: "int | None", path: Path, raw: Path, failed: Path) -> FileResult:
    accepted = client["file_types"]
    file_type = checks.type_for_name(path.name)
    type_ok = file_type in accepted
    digest = _sha256(path)

    # Already seen this exact file?
    previous = database.find_file(client["id"], path.name, digest)
    if previous:
        if previous["status"] == PROCESSED:
            return FileResult(path.name, SKIPPED, f"Already processed as {previous['stored_name']}", file_type)
        if previous["status"] == FAILED and not (previous["stage"] == "type_check" and type_ok):
            return FileResult(path.name, SKIPPED, f"Failed earlier (file unchanged): {previous['reason']}", file_type)
        if previous["status"] == RAW and (raw / previous["stored_name"]).exists():
            # A run was interrupted after the file reached raw/: carry on from there.
            return FileResult(path.name, RAW, "", file_type, previous["id"], previous["stored_name"])

    base = dict(
        client_id=client["id"], run_id=run_id, original_name=path.name, file_type=file_type,
        extension=path.suffix.lower(), size_bytes=path.stat().st_size, sha256=digest,
    )

    if not type_ok:
        if file_type is None:
            reason = f"Unrecognised file type ({path.suffix.lower() or 'no extension'}). Accepted: {', '.join(accepted)}"
        else:
            reason = f"{file_type} files are not accepted for this client. Accepted: {', '.join(accepted)}"
        target = unique_path(failed / path.name)
        _copy(path, target)
        file_id = database.add_file(stored_name=target.name, status=FAILED, stage="type_check", reason=reason, **base)
        return FileResult(path.name, FAILED, reason, file_type, file_id, target.name)

    target = unique_path(raw / path.name)
    _copy(path, target)
    file_id = database.add_file(stored_name=target.name, status=RAW, **base)
    return FileResult(path.name, RAW, "", file_type, file_id, target.name)


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------
def acquire(client: dict, run_id: "int | None" = None) -> AcquisitionResult:
    """Receive every file in source/<client>/ into raw/ (accepted types) or failed/ (other types)."""
    source_dir = find_source_dir(client["name"])
    if not client["file_types"]:
        raise AcquisitionError("No file types are set for this client, so no file can be accepted.")

    folder = client["folder_name"]
    landing.create_client_folders(folder)
    raw, failed = landing.subfolder(folder, "raw"), landing.subfolder(folder, "failed")

    paths = sorted(
        p for p in source_dir.iterdir()
        if p.is_file() and not p.name.startswith((".", "~$"))   # ignore hidden files / Excel lock files
    )
    if not paths:
        raise AcquisitionError(f"No files found in {_relative(source_dir)}/.")

    result = AcquisitionResult(source=_relative(source_dir))
    for path in paths:
        try:
            result.files.append(_receive(client, run_id, path, raw, failed))
        except OSError as exc:
            problem = exc.strerror or exc.__class__.__name__
            result.files.append(FileResult(path.name, FAILED, f"Couldn't copy the file ({problem})"))
    return result