"""
Step 1 of a run: receive files from the client's sources into its landing zone.

A client can have several sources (see sources.py): a shared folder, a SharePoint library.
Every file found at any of them is checked against the file types the client accepts:

    accepted type   -> landing/<client>/raw/     (then see processing.py)
    other type      -> landing/<client>/failed/  and recorded as failed

Every file is recorded in the `files` table. A file that was already received (same
name and same content) is skipped, so running a client twice is harmless. Files are
only downloaded or copied when they are new or have changed at the source.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import checks, database, landing
from .database import PROJECT_ROOT
from .sources import SourceError, SourceFile, list_source

# File / run outcomes
RAW = "raw"              # landed in raw/, waiting for the format check
PROCESSED = "processed"  # passed every check, renamed and moved to processed/
FAILED = "failed"        # moved to failed/
SKIPPED = "skipped"      # already received earlier, nothing to do


class AcquisitionError(Exception):
    """The acquisition couldn't run at all (e.g. no source could be read)."""


@dataclass
class FileResult:
    name: str                       # original name, as received
    status: str                     # RAW | PROCESSED | FAILED | SKIPPED
    detail: str = ""                # what happened / why
    file_type: "str | None" = None
    file_id: "int | None" = None    # row in the files table
    stored_name: "str | None" = None
    source: "str | None" = None     # "Shared folder" | "SharePoint"


@dataclass
class AcquisitionResult:
    source: str = ""                 # where the files were read from, for display
    ran_at: datetime = field(default_factory=datetime.now)
    files: list = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for f in self.files if f.status == status)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def unique_path(path: Path) -> Path:
    """path, or 'name_2.ext', 'name_3.ext'... if something with that name already exists."""
    candidate, n = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def _from_previous(previous: "dict | None", sf: SourceFile, file_type, type_ok: bool, raw: Path) -> "FileResult | None":
    """If this file was seen before, say what to do with it: a result to return, or None to carry on."""
    if not previous:
        return None
    if previous["status"] == PROCESSED:
        return FileResult(sf.name, SKIPPED, f"Already processed as {previous['stored_name']}", file_type, source=sf.source)
    if previous["status"] == FAILED and not (previous["stage"] == "type_check" and type_ok):
        return FileResult(
            sf.name, SKIPPED, f"Failed earlier (file unchanged): {previous['reason']}", file_type, source=sf.source
        )
    if previous["status"] == RAW and (raw / previous["stored_name"]).exists():
        # A run was interrupted after the file reached raw/: carry on from there.
        return FileResult(sf.name, RAW, "", file_type, previous["id"], previous["stored_name"], sf.source)
    return None


# --------------------------------------------------------------------------
# One file
# --------------------------------------------------------------------------
def _receive(client: dict, run_id: "int | None", sf: SourceFile, raw: Path, failed: Path) -> FileResult:
    accepted = client["file_types"]
    file_type = checks.type_for_name(sf.name)
    type_ok = file_type in accepted

    # 1. Already seen this exact version at the source? Then there is nothing to fetch.
    if sf.key:
        result = _from_previous(database.find_file_by_key(client["id"], sf.source, sf.key), sf, file_type, type_ok, raw)
        if result:
            return result

    # 2. Fetch it to a temporary file (computing its SHA-256 on the way).
    temp = raw / f".incoming_{uuid.uuid4().hex}.part"
    try:
        digest = sf.fetch(temp)

        # Same name and content received before (e.g. an older record without a source key)?
        previous = database.find_file(client["id"], sf.name, digest)
        result = _from_previous(previous, sf, file_type, type_ok, raw)
        if result:
            if previous and sf.key and result.status == SKIPPED:
                database.set_file_source_key(previous["id"], sf.source, sf.key)
            return result

        base = dict(
            client_id=client["id"], run_id=run_id, original_name=sf.name, file_type=file_type,
            extension=Path(sf.name).suffix.lower(), size_bytes=temp.stat().st_size, sha256=digest,
            source=sf.source, source_key=sf.key,
        )

        # 3. Accepted type -> raw/, anything else -> failed/
        if type_ok:
            target = unique_path(raw / sf.name)
            temp.replace(target)
            file_id = database.add_file(stored_name=target.name, status=RAW, **base)
            return FileResult(sf.name, RAW, "", file_type, file_id, target.name, sf.source)

        if file_type is None:
            suffix = Path(sf.name).suffix.lower() or "no extension"
            reason = f"Unrecognised file type ({suffix}). Accepted: {', '.join(accepted)}"
        else:
            reason = f"{file_type} files are not accepted for this client. Accepted: {', '.join(accepted)}"
        target = unique_path(failed / sf.name)
        temp.replace(target)
        file_id = database.add_file(stored_name=target.name, status=FAILED, stage="type_check", reason=reason, **base)
        return FileResult(sf.name, FAILED, reason, file_type, file_id, target.name, sf.source)
    finally:
        temp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------
def acquire(client: dict, run_id: "int | None" = None) -> AcquisitionResult:
    """Receive every file waiting at the client's sources into raw/ (accepted types) or failed/ (others)."""
    if not client["file_types"]:
        raise AcquisitionError("No file types are set for this client, so no file can be accepted.")
    if not client["sources"]:
        raise AcquisitionError("No source is set for this client.")

    folder = client["folder_name"]
    landing.create_client_folders(folder)
    raw, failed = landing.subfolder(folder, "raw"), landing.subfolder(folder, "failed")

    # Read every source. One source being unavailable doesn't stop the others.
    listings, problems = [], []
    for source in client["sources"]:
        try:
            listings.append(list_source(client, source))
        except SourceError as exc:
            problems.append((source, str(exc)))

    if not any(listing.files for listing in listings):
        if problems:
            raise AcquisitionError(
                "  ".join(m if m.startswith(src) else f"{src}: {m}" for src, m in problems)
            )
        raise AcquisitionError("No files found in " + ", ".join(listing.label for listing in listings) + ".")

    result = AcquisitionResult(source=", ".join(listing.label for listing in listings))
    for source, message in problems:   # shown in the results next to the files that did arrive
        result.files.append(FileResult(f"{source} source", FAILED, message, source=source))

    for listing in listings:
        for sf in listing.files:
            try:
                result.files.append(_receive(client, run_id, sf, raw, failed))
            except (OSError, SourceError) as exc:
                problem = getattr(exc, "strerror", None) or str(exc) or exc.__class__.__name__
                result.files.append(FileResult(sf.name, FAILED, f"Couldn't fetch the file ({problem})", source=sf.source))
    return result