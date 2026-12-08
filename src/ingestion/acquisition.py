"""
Step 1 of a run: receive files from the client's sources into its landing zone.

A client can have several sources (see sources.py): a shared folder, a SharePoint library.
Every file found at any of them is checked against the file types the client accepts:

    accepted type   -> landing/<client>/raw/     (the rest of the validation: processing.py)
    other type      -> landing/<client>/failed/  and recorded as failed (validation.py)

Every file is recorded in the `files` table. A file that was already received (same
name and same content) is skipped, so running a client twice is harmless. Files are
only downloaded or copied when they are new or have changed at the source.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import checks, database, landing, validation
from .database import PROJECT_ROOT
from .sources import SourceError, SourceFile, list_source

# File / run outcomes
RAW = "raw"              # landed in raw/, waiting for the format check
PROCESSED = "processed"  # passed every check, renamed and moved to processed/
FAILED = "failed"        # moved to failed/
SKIPPED = "skipped"      # already received earlier, nothing to do


class AcquisitionError(Exception):
    """The acquisition couldn't run at all.

    kind: "auth" (sign-in / access problem), "unavailable" (source couldn't be read),
          "missing" (the sources were read but hold no files) or "config" (client set up wrongly).
    problems: [(source, kind, message)] for every source that couldn't be read.
    sources_ok: the sources that were read without a problem.
    """

    def __init__(self, message: str, kind: str = "unavailable", problems=(), sources_ok=()) -> None:
        super().__init__(message)
        self.kind = kind
        self.problems = list(problems)
        self.sources_ok = list(sources_ok)


@dataclass
class FileResult:
    name: str                       # original name, as received
    status: str                     # RAW | PROCESSED | FAILED | SKIPPED
    detail: str = ""                # what happened / why
    file_type: "str | None" = None
    file_id: "int | None" = None    # row in the files table
    stored_name: "str | None" = None
    source: "str | None" = None     # "Shared folder" | "SharePoint"
    kind: "str | None" = None       # "source_problem" for a row that stands for a whole source failing
    checks: list = field(default_factory=list)   # validation results (dicts), see validation.py
    sha256: "str | None" = None
    content_hash: "str | None" = None   # what the file contains; used to detect duplicates
    size_bytes: "int | None" = None
    received_at: "str | None" = None             # UTC ISO time the file reached us


@dataclass
class AcquisitionResult:
    source: str = ""                 # where the files were read from, for display
    ran_at: datetime = field(default_factory=datetime.now)
    files: list = field(default_factory=list)
    problems: list = field(default_factory=list)     # [(source, kind, message)] sources that couldn't be read
    sources_ok: list = field(default_factory=list)   # sources read without a problem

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
        return FileResult(
            sf.name, RAW, "", file_type, previous["id"], previous["stored_name"], sf.source,
            sha256=previous["sha256"], content_hash=previous["content_hash"] or previous["sha256"],
            size_bytes=previous["size_bytes"], received_at=previous["received_at"],
        )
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
        suffix = Path(sf.name).suffix.lower()
        fingerprint = checks.content_fingerprint(temp, suffix, digest)
        size = temp.stat().st_size
        received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        # Received before source keys existed (older records): same name and content means "already seen".
        previous = database.find_file(client["id"], sf.name, digest)
        if previous and previous["source_key"] is None:
            result = _from_previous(previous, sf, file_type, type_ok, raw)
            if result:
                if sf.key and result.status == SKIPPED:
                    database.set_file_source_key(previous["id"], sf.source, sf.key)
                return result

        base = dict(
            client_id=client["id"], run_id=run_id, original_name=sf.name, file_type=file_type,
            extension=suffix, size_bytes=size, sha256=digest, content_hash=fingerprint,
            source=sf.source, source_key=sf.key,
        )

        # Accepted type -> raw/ (the rest of the validation happens in processing.py)
        if type_ok:
            target = unique_path(raw / sf.name)
            temp.replace(target)
            file_id = database.add_file(stored_name=target.name, status=RAW, **base)
            return FileResult(
                sf.name, RAW, "", file_type, file_id, target.name, sf.source,
                sha256=digest, content_hash=fingerprint, size_bytes=size, received_at=received_at,
            )

        # Any other type is refused at the door -> failed/
        results = validation.rejected_by_type(file_type, accepted, suffix)
        reason = validation.failure_summary(results)
        target = unique_path(failed / sf.name)
        temp.replace(target)
        file_id = database.add_file(
            stored_name=target.name, status=FAILED, stage="type_check", reason=reason,
            checks=[c.to_dict() for c in results], **base,
        )
        return FileResult(
            sf.name, FAILED, reason, file_type, file_id, target.name, sf.source,
            checks=[c.to_dict() for c in results], sha256=digest, content_hash=fingerprint,
            size_bytes=size, received_at=received_at,
        )
    finally:
        temp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------
def acquire(client: dict, run_id: "int | None" = None) -> AcquisitionResult:
    """Receive every file waiting at the client's sources into raw/ (accepted types) or failed/ (others)."""
    if not client["file_types"]:
        raise AcquisitionError("No file types are set for this client, so no file can be accepted.", kind="config")
    if not client["sources"]:
        raise AcquisitionError("No source is set for this client.", kind="config")

    folder = client["folder_name"]
    landing.create_client_folders(folder)
    raw, failed = landing.subfolder(folder, "raw"), landing.subfolder(folder, "failed")

    # Read every source. One source being unavailable doesn't stop the others.
    listings, problems = [], []
    for source in client["sources"]:
        try:
            listings.append(list_source(client, source))
        except SourceError as exc:
            problems.append((source, exc.kind, str(exc)))
    sources_ok = [listing.source for listing in listings]

    if not any(listing.files for listing in listings):
        if problems:
            message = "  ".join(m if m.startswith(src) else f"{src}: {m}" for src, _, m in problems)
            kind = "auth" if any(k == "auth" for _, k, _ in problems) else "unavailable"
            raise AcquisitionError(message, kind=kind, problems=problems, sources_ok=sources_ok)
        raise AcquisitionError(
            "No files found in " + ", ".join(listing.label for listing in listings) + ".",
            kind="missing", sources_ok=sources_ok,
        )

    result = AcquisitionResult(
        source=", ".join(listing.label for listing in listings), problems=problems, sources_ok=sources_ok
    )
    for source, _, message in problems:   # shown in the results next to the files that did arrive
        result.files.append(FileResult(f"{source} source", FAILED, message, source=source, kind="source_problem"))

    for listing in listings:
        for sf in listing.files:
            try:
                result.files.append(_receive(client, run_id, sf, raw, failed))
            except (OSError, SourceError) as exc:
                problem = getattr(exc, "strerror", None) or str(exc) or exc.__class__.__name__
                result.files.append(FileResult(sf.name, FAILED, f"Couldn't fetch the file ({problem})", source=sf.source))
    return result