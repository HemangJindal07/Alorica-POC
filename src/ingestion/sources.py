"""
Where a client's files come from.

A client can have several sources. Each one is turned into a listing of files that the
rest of the pipeline treats the same way (type check -> raw -> format check -> processed):

    Shared folder   source/<Client name>/          (a folder inside the project)
    SharePoint      <site> / <Library / folder>    (a SharePoint document library)
"""

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import sharepoint
from .database import PROJECT_ROOT, slugify

SHARED_FOLDER = "Shared folder"
SHAREPOINT = "SharePoint"
ALL_SOURCES = [SHARED_FOLDER, SHAREPOINT]

# The <source> part of a processed file name: <client>_<source>_<yyyymmdd>
NAME_TOKEN = {SHARED_FOLDER: "source", SHAREPOINT: "sharepoint"}

SOURCE_DIR = PROJECT_ROOT / "source"


class SourceError(Exception):
    """A source couldn't be read (folder missing, SharePoint unreachable, ...).

    kind is "auth" for sign-in / access problems, "unavailable" otherwise.
    """

    def __init__(self, message: str, kind: str = "unavailable") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class SourceFile:
    name: str
    source: str                          # SHARED_FOLDER | SHAREPOINT
    key: "str | None"                    # identifies this exact version of the file at the source
    fetch: Callable[[Path], str]         # copies / downloads the file to a path and returns its SHA-256


@dataclass
class SourceListing:
    source: str                          # SHARED_FOLDER | SHAREPOINT
    label: str                           # for messages, e.g. "source/Centene"
    files: list = field(default_factory=list)


def _ignored(name: str) -> bool:
    return name.startswith((".", "~$"))   # hidden files and Excel lock files


# --------------------------------------------------------------------------
# Shared folder
# --------------------------------------------------------------------------
def find_source_dir(client_name: str) -> Path:
    """Find source/<client>, ignoring case, spaces and punctuation in the folder name."""
    if not SOURCE_DIR.is_dir():
        raise SourceError("The source folder (source/) doesn't exist.")
    wanted = slugify(client_name)
    for folder in sorted(SOURCE_DIR.iterdir()):
        if folder.is_dir() and slugify(folder.name) == wanted:
            return folder
    raise SourceError(f"No source folder found for “{client_name}” (expected source/{client_name}).")


def _copy_with_hash(source_path: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    with open(source_path, "rb") as src, open(destination, "wb") as dst:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
            dst.write(chunk)
    return digest.hexdigest()


def _list_shared_folder(client: dict) -> SourceListing:
    folder = find_source_dir(client["name"])
    listing = SourceListing(SHARED_FOLDER, label=folder.relative_to(PROJECT_ROOT).as_posix())
    for path in sorted(folder.iterdir()):
        if not path.is_file() or _ignored(path.name):
            continue
        stat = path.stat()
        listing.files.append(
            SourceFile(
                name=path.name,
                source=SHARED_FOLDER,
                key=f"{stat.st_size}-{stat.st_mtime_ns}",
                fetch=lambda dest, p=path: _copy_with_hash(p, dest),
            )
        )
    return listing


# --------------------------------------------------------------------------
# SharePoint
# --------------------------------------------------------------------------
def _list_sharepoint(client: dict) -> SourceListing:
    site, folder_path = client["site"], client["folder"]
    if not site or not folder_path:
        raise SourceError("The SharePoint site or folder path is not set for this client.")
    try:
        sp = sharepoint.SharePointClient()
        items = sp.list_files(site, folder_path)
    except sharepoint.SharePointError as exc:
        raise SourceError(str(exc), exc.kind) from exc

    def fetcher(item: dict) -> Callable[[Path], str]:
        def fetch(destination: Path) -> str:
            try:
                return sp.download(item["drive_id"], item["id"], destination)
            except sharepoint.SharePointError as exc:
                raise SourceError(str(exc), exc.kind) from exc

        return fetch

    listing = SourceListing(SHAREPOINT, label=f"SharePoint: {site} / {folder_path}")
    for item in sorted(items, key=lambda i: i["name"]):
        if not _ignored(item["name"]):
            listing.files.append(SourceFile(item["name"], SHAREPOINT, item["key"], fetcher(item)))
    return listing


def list_source(client: dict, source: str) -> SourceListing:
    """List the files a client has waiting at one of its sources. Raises SourceError."""
    if source == SHARED_FOLDER:
        return _list_shared_folder(client)
    if source == SHAREPOINT:
        return _list_sharepoint(client)
    raise SourceError(f"Unknown source “{source}”.")