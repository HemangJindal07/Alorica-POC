"""
Validator-side normalisers. This is a separate implementation, not imported from the converter.

- excel_general_v: Excel's General display at most 11 characters, by scaled-integer rounding
  (half-up) of the shortest decimal form. It has the same fail-safe: negatives,
  0 < |v| < 0.0001, |v| >= 1e10, and anything that would need scientific notation are refused.
- half_unit: half a unit of the last written digit (for the |csv - stored| bound).
- passthrough_v: the exact source string; an int becomes its digits; anything else is refused.
- time_value: a comparable time. Real datetimes and calamine's midnight-as-date become
  datetimes; 12-hour text ('9:00 AM') becomes a time of day.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal

from src.validator.xlsx_read import as_datetime


class Refused(Exception):
    pass


def unverified(x: float) -> str | None:
    if x < 0:
        return "negative"
    if 0 < x < 0.0001:
        return "below 0.0001"
    if x >= 1e10:
        return "1e10 or more"
    return None


def excel_general_v(v: object, width: int = 11) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise Refused(f"not a number ({type(v).__name__})")
    x = float(v)
    if x != x or abs(x) == float("inf"):
        raise Refused("not finite")
    if x == 0:
        return "0"
    why = unverified(x)
    if why:
        raise Refused(f"excel_general unverified branch ({why})")
    d = Decimal(repr(x))
    whole = int(d)                               # truncation toward zero; x > 0 here
    room = width - len(str(whole)) - 1           # decimals that fit
    if room <= 0 or d == whole:
        digits = int(d.to_integral_value(rounding=ROUND_HALF_UP))
        text = str(digits)
    else:
        scaled = (d * (Decimal(10) ** room)).to_integral_value(rounding=ROUND_HALF_UP)
        int_part, frac = divmod(int(scaled), 10 ** room)
        frac_s = str(frac).rjust(room, "0").rstrip("0")
        text = f"{int_part}.{frac_s}" if frac_s else str(int_part)
    if text == "0":
        raise Refused("would need scientific notation")
    if Decimal(text) >= Decimal("1e10") or len(text) > width:
        raise Refused("would need scientific notation (rounds to 1e10 or more)")
    return text


def half_unit(text: str) -> float:
    """Half a unit of the last written digit: '0.167777778' -> 5e-10, '1' -> 0.5."""
    decimals = len(text.split(".", 1)[1]) if "." in text else 0
    return 0.5 * 10 ** (-decimals)


def passthrough_v(v: object) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    raise Refused(f"passthrough cannot represent a {type(v).__name__}")


def expected_text(conversion: object, v: object) -> str:
    if conversion == "passthrough":
        return passthrough_v(v)
    if isinstance(conversion, dict) and "excel_general" in conversion:
        return excel_general_v(v, conversion["excel_general"]["max_chars"])
    if isinstance(conversion, dict) and "strftime" in conversion:
        d = as_datetime(v)
        if d is None:
            raise Refused(f"strftime needs a date/time ({type(v).__name__})")
        return d.strftime(conversion["strftime"])
    raise Refused(f"unknown conversion {conversion!r}")


_T12 = re.compile(r"^(\d{1,2}):(\d{2}) ([AP])M$")


def time_value(v: object) -> dt.datetime | dt.time:
    d = as_datetime(v)
    if d is not None:
        return d
    if isinstance(v, str):
        m = _T12.match(v)
        if m:
            h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
            if 1 <= h <= 12 and mi < 60:
                return dt.time((h % 12) + (12 if ap == "P" else 0), mi)
    raise Refused(f"not a time ({type(v).__name__})")
