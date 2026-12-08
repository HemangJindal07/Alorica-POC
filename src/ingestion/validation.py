"""
Automated data validation.

Every file that arrives is put through five checks. ALL of them are evaluated and recorded
(expected value, actual value, PASS / FAIL), so an analyst can see exactly which checks
passed and which failed. A file with any FAIL is kept out of the next stage (moved to failed/).

    type       the file type is one the client accepts
    duplicate  no earlier file of this client has the same content (whatever its name or source;
               for Office files the document content is compared, not the metadata around it)
    size       within the client's minimum / maximum size (only if configured)
    arrival    arrived by the client's expected arrival time plus its grace period (only if configured)
    format     the content really is what the extension says (see checks.py)

Record-level completeness, schema and business-rule validation are later extensions.
"""

from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from . import checks, database

PASS, FAIL, NA = "pass", "fail", "na"

LABELS = {"type": "Type", "duplicate": "Duplicate", "size": "Size", "arrival": "Arrival", "format": "Format"}
ORDER = list(LABELS)

MB = 1024 * 1024


@dataclass
class CheckResult:
    name: str                       # type | duplicate | size | arrival | format
    status: str                     # PASS | FAIL | NA
    expected: "str | None" = None
    actual: "str | None" = None
    detail: "str | None" = None     # why it failed, or why it wasn't evaluated

    def to_dict(self) -> dict:
        return asdict(self)


def _mb(size_bytes: float) -> str:
    """12582912 -> '12 MB'; small files are shown in KB / bytes so they never read '0 MB'."""
    if size_bytes >= MB / 10:
        return f"{size_bytes / MB:.2f}".rstrip("0").rstrip(".") + " MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f}".rstrip("0").rstrip(".") + " KB"
    return f"{int(size_bytes)} bytes"


def _num(value: float) -> str:
    return f"{value:g}"


# --------------------------------------------------------------------------
# The checks
# --------------------------------------------------------------------------
def check_type(file_type: "str | None", accepted: list, suffix: str = "") -> CheckResult:
    expected = ", ".join(accepted) or "none set"
    if file_type in accepted:
        return CheckResult("type", PASS, expected, file_type)
    if file_type is None:
        return CheckResult("type", FAIL, expected, suffix or "unknown",
                           f"Unrecognised file type ({suffix or 'no extension'}). Accepted: {expected}")
    return CheckResult("type", FAIL, expected, file_type,
                       f"{file_type} files are not accepted for this client. Accepted: {expected}")


def check_duplicate(client_id: int, file_id: "int | None", content_hash: str) -> CheckResult:
    earlier = database.find_earlier_copy(client_id, content_hash, file_id) if file_id else None
    if earlier is None:
        return CheckResult("duplicate", PASS, "No earlier file with the same content", "No duplicate detected")
    received = datetime.fromisoformat(earlier["received_at"]).strftime("%d %b %Y")
    return CheckResult(
        "duplicate", FAIL, "No earlier file with the same content", f"Duplicate of {earlier['original_name']}",
        f"Same content as {earlier['original_name']}, already received on {received}",
    )


def check_size(client: dict, size_bytes: int) -> CheckResult:
    low, high = client.get("min_size_mb"), client.get("max_size_mb")
    if not low and not high:
        return CheckResult("size", NA, None, _mb(size_bytes), "No size limits set for this client")
    if low and high:
        expected = f"{_num(low)}–{_num(high)} MB"
    elif high:
        expected = f"up to {_num(high)} MB"
    else:
        expected = f"at least {_num(low)} MB"
    actual = _mb(size_bytes)
    if low and size_bytes < low * MB:
        return CheckResult("size", FAIL, expected, actual, f"Size {actual} is below the minimum of {_num(low)} MB")
    if high and size_bytes > high * MB:
        return CheckResult("size", FAIL, expected, actual, f"Size {actual} is above the maximum of {_num(high)} MB")
    return CheckResult("size", PASS, expected, actual)


def check_arrival(client: dict, received_at: datetime) -> CheckResult:
    """The file must have reached us by expected_arrival (+ grace) on the day it arrived. Early is fine."""
    expected_at = client.get("expected_arrival")
    if not expected_at:
        return CheckResult("arrival", NA, None, received_at.strftime("%H:%M UTC"), "Arrival time isn't checked for this client")
    hour, minute = (int(part) for part in expected_at.split(":"))
    grace = int(client.get("arrival_tolerance_min") or 0)
    deadline = datetime.combine(received_at.date(), time(hour, minute), tzinfo=timezone.utc) + timedelta(minutes=grace)
    expected = f"by {expected_at} UTC" + (f" (+{grace} min)" if grace else "")
    actual = received_at.strftime("%H:%M UTC")
    if received_at > deadline:
        return CheckResult("arrival", FAIL, expected, actual,
                           f"Arrived at {actual}, expected {expected.replace('by ', 'by ', 1)}")
    return CheckResult("arrival", PASS, expected, actual)


def check_format(path: Path, file_type: "str | None") -> CheckResult:
    if file_type is None:
        return CheckResult("format", NA, None, None, "Unknown file type, so the content can't be checked")
    reason = checks.format_check(path, file_type)
    if reason:
        return CheckResult("format", FAIL, f"A valid {file_type} file", "Invalid content", reason)
    return CheckResult("format", PASS, f"A valid {file_type} file", f"Valid {file_type} content")


# --------------------------------------------------------------------------
# Putting them together
# --------------------------------------------------------------------------
def run_checks(client: dict, file_type, suffix: str, file_id, content_hash: str, size_bytes: int,
               received_at: datetime, path: Path) -> list:
    """Evaluate every check for a file waiting in raw/. Returns the CheckResults in display order."""
    return [
        check_type(file_type, client["file_types"], suffix),
        check_duplicate(client["id"], file_id, content_hash),
        check_size(client, size_bytes),
        check_arrival(client, received_at),
        check_format(path, file_type),
    ]


def rejected_by_type(file_type, accepted: list, suffix: str) -> list:
    """The checks recorded for a file refused at the door because of its type (nothing else is evaluated)."""
    results = [check_type(file_type, accepted, suffix)]
    results += [CheckResult(name, NA, None, None, "Not checked: the file type isn't accepted")
                for name in ORDER if name != "type"]
    return results


def failure_summary(results: list) -> str:
    """'Format: Not a valid Excel workbook; Size: Size 25 MB is above the maximum of 20 MB'"""
    return "; ".join(f"{LABELS[c.name]}: {c.detail}" for c in results if c.status == FAIL)