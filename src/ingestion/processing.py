"""
Step 2 of a run: take the files that landed in raw/ and finish them.

For every file waiting in raw/:

    1. Format check   (checks.format_check: is the content really what its extension says?)
    2. passed  -> rename to  <client>_<source>_<yyyymmdd>[_<hhmmss>]<ext>, move to processed/
       failed  -> move to failed/
    3. the `files` record is updated with the new status, name and reason.

Naming: <client>_<source>_<date>, where <source> is "source" for the shared folder and
"sharepoint" for SharePoint. A single file that day is  centrene_source_20261204.xlsx . When more than one
file comes (several in the same run, or one already processed earlier today) the time
is added:  centrene_source_20261204_103015.xlsx . If that name is taken, the time moves on
to the next free second, so every name stays unique and keeps the same format.
"""

import shutil
from datetime import datetime, timedelta, timezone

from . import checks, database, landing
from .acquisition import FAILED, PROCESSED, RAW, AcquisitionResult, FileResult, unique_path
from .sources import NAME_TOKEN, SHARED_FOLDER


def _move_to_failed(f: FileResult, source, failed_dir, reason: str) -> None:
    target = unique_path(failed_dir / f.stored_name)
    shutil.move(str(source), str(target))
    database.update_file(f.file_id, FAILED, stored_name=target.name, stage="format_check", reason=reason)
    f.status, f.stored_name, f.detail = FAILED, target.name, f"Format check failed: {reason}"


def process(client: dict, result: AcquisitionResult) -> None:
    """Run the format check on every file waiting in raw/ and move it to processed/ or failed/.

    Updates the FileResult objects in `result` in place.
    """
    folder = client["folder_name"]
    raw_dir = landing.subfolder(folder, "raw")
    processed_dir = landing.subfolder(folder, "processed")
    failed_dir = landing.subfolder(folder, "failed")

    waiting = sorted((f for f in result.files if f.status == RAW), key=lambda f: f.name)

    # 1. Format check
    passed = []
    for f in waiting:
        path = raw_dir / f.stored_name
        try:
            reason = checks.format_check(path, f.file_type)
            if reason:
                _move_to_failed(f, path, failed_dir, reason)
            else:
                passed.append((f, path))
        except OSError as exc:   # the record stays "raw", so the next run picks it up again
            f.status, f.detail = FAILED, f"Couldn't process the file yet ({exc.strerror or exc.__class__.__name__})"

    # 2. Rename + move to processed/. Files from different sources are named (and counted) separately.
    now = datetime.now(timezone.utc)
    one_second = timedelta(seconds=1)
    by_source = {}
    for f, path in passed:
        by_source.setdefault(NAME_TOKEN.get(f.source or SHARED_FOLDER, "source"), []).append((f, path))

    for token, group in by_source.items():
        prefix = f"{folder}_{token}"
        already_today = any(processed_dir.glob(f"{prefix}_{now:%Y%m%d}*"))
        with_time = len(group) > 1 or already_today

        stamp = None
        for f, path in group:
            suffix = path.suffix.lower()
            if with_time:
                stamp = now if stamp is None else stamp + one_second
                while (processed_dir / f"{prefix}_{stamp:%Y%m%d_%H%M%S}{suffix}").exists():
                    stamp += one_second   # keep the name format; just move to the next free second
                stem = f"{prefix}_{stamp:%Y%m%d_%H%M%S}"
            else:
                stem = f"{prefix}_{now:%Y%m%d}"
            target = unique_path(processed_dir / f"{stem}{suffix}")
            try:
                shutil.move(str(path), str(target))
            except OSError as exc:
                f.status, f.detail = FAILED, f"Couldn't move the file to processed ({exc.strerror or exc.__class__.__name__})"
                continue
            database.update_file(f.file_id, PROCESSED, stored_name=target.name)
            f.status, f.stored_name, f.detail = PROCESSED, target.name, f"Renamed to {target.name}"