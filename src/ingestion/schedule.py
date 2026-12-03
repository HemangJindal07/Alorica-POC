"""
Schedule rules: when is a client due to run?

Pure functions with no database or I/O, so they are easy to test.

A client's schedule is  frequency + run_time (+ run_day):
    Daily    every day at run_time
    Weekly   on run_day (0=Monday ... 6=Sunday) at run_time
    Monthly  on day-of-month run_day at run_time (short months use their last day)

run_time is interpreted in SCHEDULE_TIMEZONE (default UTC, as in the design doc).
Set the environment variable SCHEDULE_TIMEZONE (e.g. "Asia/Kolkata") to change it.
"""

import calendar
import os
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_LOOKBACK_DAYS = 62   # enough to cover monthly schedules


def timezone_name() -> str:
    return os.environ.get("SCHEDULE_TIMEZONE", "UTC").strip() or "UTC"


def schedule_tz() -> tzinfo:
    name = timezone_name()
    return timezone.utc if name.upper() == "UTC" else ZoneInfo(name)


def _kind(client: dict) -> str:
    frequency = (client.get("frequency") or "").lower()
    if frequency.startswith("weekly"):
        return "weekly"
    if frequency.startswith("monthly"):
        return "monthly"
    return "daily"


def occurs_on(client: dict, day: date) -> bool:
    """Does the client's schedule fire on this calendar day?"""
    kind = _kind(client)
    run_day = client.get("run_day")
    if kind == "weekly":
        return day.weekday() == (0 if run_day is None else run_day)
    if kind == "monthly":
        wanted = 1 if run_day is None else run_day
        return day.day == min(wanted, calendar.monthrange(day.year, day.month)[1])
    return True


def _slot_on(client: dict, day: date) -> datetime:
    hour, minute = (int(p) for p in client["run_time"].split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=schedule_tz()).astimezone(timezone.utc)


def latest_slot(client: dict, now: datetime) -> "datetime | None":
    """The most recent scheduled moment at or before `now` (UTC), or None."""
    today = now.astimezone(schedule_tz()).date()
    for back in range(_LOOKBACK_DAYS + 1):
        day = today - timedelta(days=back)
        if occurs_on(client, day):
            slot = _slot_on(client, day)
            if slot <= now:
                return slot
    return None


def next_slot(client: dict, now: datetime) -> "datetime | None":
    """The next scheduled moment after `now` (UTC), or None."""
    today = now.astimezone(schedule_tz()).date()
    for ahead in range(_LOOKBACK_DAYS + 1):
        day = today + timedelta(days=ahead)
        if occurs_on(client, day):
            slot = _slot_on(client, day)
            if slot > now:
                return slot
    return None


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def frequency_label(client: dict) -> str:
    """'Daily', 'Weekly · Mon' or 'Monthly · 1st' for display."""
    kind = _kind(client)
    run_day = client.get("run_day")
    if kind == "weekly":
        return f"Weekly · {WEEKDAYS[0 if run_day is None else run_day][:3]}"
    if kind == "monthly":
        return f"Monthly · {_ordinal(1 if run_day is None else run_day)}"
    return "Daily"