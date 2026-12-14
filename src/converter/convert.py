"""
Value conversions and validations (engine side).

Every output column declares its conversion in the spec. Available conversions:

- ``passthrough``: the source text exactly as stored. An int becomes its decimal digits.
  Floats, booleans and dates are refused, because writing them needs an explicit,
  declared format.
- ``excel_general``: Excel's General display format (at most 11 characters), with a
  fail-safe for the branches that could not be verified against real Excel.

The independent validator (Step 4) has its OWN implementation of these rules and
must not import this module.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal


class ConvertError(Exception):
    """A value cannot be converted or fails validation. The message names the reason."""


class UnverifiedBranch(ConvertError):
    """excel_general would use a branch not verified against real Excel (fail-safe)."""


# --------------------------------------------------------------------------- passthrough

def passthrough(v: object) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        raise ConvertError(f"passthrough of a boolean ({v!r}) needs an explicit conversion")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        raise ConvertError(f"passthrough of a number with decimals ({v!r}) needs an explicit conversion")
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        raise ConvertError(f"passthrough of a date/time value ({v!r}) needs an explicit conversion")
    raise ConvertError(f"passthrough of {type(v).__name__} is not supported")


# --------------------------------------------------------------------------- excel_general

UNVERIFIED_SMALL = 1e-4
UNVERIFIED_LARGE = 1e10


def unverified_reason(x: float) -> str | None:
    """Why `x` falls in an excel_general branch not verified against real Excel, or None."""
    if x < 0:
        return "negative value"
    if 0 < x < UNVERIFIED_SMALL:
        return "0 < |value| < 0.0001 (Excel may use scientific notation)"
    if x >= UNVERIFIED_LARGE:
        return "|value| >= 1e10 (Excel may use scientific notation)"
    return None


def excel_general(v: object, max_chars: int = 11, fail_on_unverified_branch: bool = True) -> str:
    """Excel's General display of a number, at most `max_chars` characters.

    Verified branch (0 and 1e-4 <= v < 1e10): integers are written without decimals. Other
    values are rounded half-up on their shortest round-trip decimal form, to as many decimals
    as fit in `max_chars` characters, and trailing zeros are dropped.
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ConvertError(f"excel_general needs a number, got {type(v).__name__} {v!r}")
    x = float(v)
    if x != x or x in (float("inf"), float("-inf")):
        raise ConvertError(f"excel_general cannot format {v!r}")
    if x == 0:
        return "0"
    reason = unverified_reason(x)
    if reason and fail_on_unverified_branch:
        raise UnverifiedBranch(f"excel_general unverified branch: {reason}: {v!r}")
    if x.is_integer() and abs(x) < 10 ** max_chars:
        return str(int(x))
    sign = "-" if x < 0 else ""
    int_digits = len(str(int(abs(x))))
    decimals = max(0, max_chars - int_digits - 1)
    q = Decimal(repr(abs(x))).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    s = format(q, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s in ("0", ""):
        raise UnverifiedBranch(f"excel_general would need scientific notation for {v!r}")
    if Decimal(s) >= Decimal(UNVERIFIED_LARGE):
        raise UnverifiedBranch(f"excel_general: {v!r} rounds up to >= 1e10 (Excel may use scientific notation)")
    out = sign + s
    if len(out) > max_chars + len(sign):
        raise UnverifiedBranch(f"excel_general cannot fit {v!r} in {max_chars} characters without scientific notation")
    return out


# --------------------------------------------------------------------------- dispatch

def apply(conversion: object, v: object) -> str:
    if conversion == "passthrough":
        return passthrough(v)
    if isinstance(conversion, dict) and "excel_general" in conversion:
        o = conversion["excel_general"]
        return excel_general(v, o["max_chars"], o["fail_on_unverified_branch"])
    if isinstance(conversion, dict) and "strftime" in conversion:
        if isinstance(v, dt.datetime):
            return v.strftime(conversion["strftime"])
        if isinstance(v, dt.date):
            return dt.datetime(v.year, v.month, v.day).strftime(conversion["strftime"])
        raise ConvertError(f"strftime needs a real date/time, got {type(v).__name__}")
    raise ConvertError(f"unknown conversion {conversion!r}")


def validate(s: str, rules: dict) -> str | None:
    """Return a problem description, or None if the written value passes."""
    if s == "":
        return "required value is empty" if rules.get("required") else None
    if "strptime" in rules:
        try:
            dt.datetime.strptime(s, rules["strptime"])
        except ValueError:
            return f"{s!r} does not match format {rules['strptime']!r}"
    if "regex" in rules and not re.fullmatch(rules["regex"], s):
        return f"{s!r} does not match {rules['regex']!r}"
    return None


# --------------------------------------------------------------------------- times (for checks)

_TIME12 = re.compile(r"^\d{1,2}:\d{2} [AP]M$")


def as_time_point(v: object) -> dt.datetime | dt.time:
    """A comparable time for time_order / duration checks.

    Real datetimes stay datetimes; a date without a time is midnight (spec parsing option);
    12-hour text such as '9:00 AM' becomes a time of day. Anything else raises ConvertError.
    """
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime.combine(v, dt.time())
    if isinstance(v, str) and _TIME12.match(v):
        try:
            return dt.datetime.strptime(v, "%I:%M %p").time()
        except ValueError:
            pass
    raise ConvertError(f"not a time: {v!r}")
