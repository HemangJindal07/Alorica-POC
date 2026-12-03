"""
Landing-zone folders.

Every client gets its own folder, named after the client (see
database.slugify), e.g. "northwind-traders":

    landing/
    └── northwind-traders/
        ├── raw/         files exactly as acquired from SharePoint
        ├── processed/   files that were processed successfully
        └── failed/      files that failed processing
"""

from pathlib import Path

from .database import PROJECT_ROOT

LANDING_DIR = PROJECT_ROOT / "landing"
SUBFOLDERS = ("raw", "processed", "failed")


def client_dir(folder_name: str) -> Path:
    return LANDING_DIR / folder_name


def subfolder(folder_name: str, name: str) -> Path:
    """landing/<folder_name>/<name>, where name is raw, processed or failed."""
    return client_dir(folder_name) / name


def raw_dir(folder_name: str) -> Path:
    return subfolder(folder_name, "raw")


def create_client_folders(folder_name: str) -> Path:
    """Create landing/<folder_name>/{raw,processed,failed}. Safe to call repeatedly."""
    base = client_dir(folder_name)
    for name in SUBFOLDERS:
        (base / name).mkdir(parents=True, exist_ok=True)
    return base