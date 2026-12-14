"""
Validator-side conversion chains: a SEPARATE implementation of the chain steps (not imported from
src/converter/chain.py). Used to recompute every converted CSV cell from its source value, to recount how
many values each step changed, and to re-hash the mapping tables and named chains.

Definitions shared with the engine only through the spec format (docs/conversions.md):
- a step "changes" a value when its output text differs from its input text, where the input text of a
  non-text value is: whole number (int, or a float with no fraction) -> digits, other float -> Python's
  shortest repr, date or midnight datetime -> 'YYYY-MM-DD', other datetime -> 'YYYY-MM-DD HH:MM:SS';
- text and map steps accept text or whole numbers (as digits) only;
- dates: strict parsing with every declared input format; two formats giving different dates -> refused;
- numbers: plain decimal with exactly N decimals, never "-0"; rounded on the decimal value as written (from the
  text, or the float's shortest repr), with the EDL column's mode (half_up = ties away from zero, half_even,
  half_ceiling = ties toward +infinity), computed here by floor(x * 10^N + 1/2) rather than a library mode;
- maps: key normalised with the declared text steps; unmapped -> refused (fail) or kept as written.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import re
import unicodedata
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from pathlib import Path

import yaml

from src.validator.normalise import Refused

_RUNS = re.compile(r"\s+")
_LEAD = re.compile(r"^\s+")
_TRAIL = re.compile(r"\s+$")


def text_of(v: object) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return f"{v:d}"
    if isinstance(v, float):
        return f"{int(v):d}" if v == int(v) else repr(v)
    if isinstance(v, dt.datetime):
        if (v.hour, v.minute, v.second, v.microsecond) == (0, 0, 0, 0):
            return f"{v.year:04d}-{v.month:02d}-{v.day:02d}"
        return v.strftime("%Y-%m-%d %H:%M:%S") + (f".{v.microsecond:06d}" if v.microsecond else "")
    if isinstance(v, dt.date):
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d}"
    return repr(v)


def shape_of(s: str, limit: int = 40) -> str:
    def one(ch: str) -> str:
        if ch.isdigit():
            return "9"
        cat = unicodedata.category(ch)
        return "A" if cat == "Lu" or (ch.isupper()) else "a" if ch.islower() else ch
    return "".join(one(c) for c in s[:limit]) + ("…" if len(s) > limit else "")


def _text(v: object, what: str) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:d}"
    if isinstance(v, float) and v == int(v):
        return f"{int(v):d}"
    raise Refused(f"{what} on a {type(v).__name__}")


def _txt(op: str, s: str) -> str:
    if op == "trim":
        return _TRAIL.sub("", _LEAD.sub("", s))
    if op == "collapse_spaces":
        return _RUNS.sub(" ", s)
    if op == "upper":
        return s.upper()
    if op == "lower":
        return s.lower()
    if op == "title":
        return s.title()
    raise Refused(f"unknown text step {op}")


def _date(v: object, o: dict) -> str:
    if isinstance(v, dt.datetime) or (isinstance(v, dt.date) and not isinstance(v, bool)):
        if not o.get("excel_date"):
            raise Refused("Excel date cell not allowed by the date step")
        when = v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time())
        return when.strftime(o["output"])
    if not isinstance(v, str):
        raise Refused(f"date step on a {type(v).__name__}")
    found = set()
    for fmt in o.get("input", []):
        try:
            found.add(dt.datetime.strptime(v, fmt))
        except ValueError:
            pass
    if len(found) != 1:
        raise Refused("date unparseable" if not found else "date ambiguous between input formats")
    return found.pop().strftime(o["output"])


def _amount_text(v: str, o: dict) -> Decimal:
    t = v.strip()
    negative = 0
    if o.get("parentheses_negative") and re.fullmatch(r"\(.+\)", t):
        negative, t = 1, t[1:-1].strip()
    if t.startswith("-"):
        negative, t = negative + 1, t[1:].lstrip()
    for cur in sorted(o.get("currency", []), key=len, reverse=True):
        if t.startswith(cur):
            t = t[len(cur):].lstrip()
            break
        if t.endswith(cur):
            t = t[: len(t) - len(cur)].rstrip()
            break
    if t.startswith("-"):
        negative, t = negative + 1, t[1:].lstrip()
    if negative > 1:
        raise Refused("two negative signs")
    sep, point = o.get("thousands"), o.get("decimal_point", ".")
    grp = re.escape(sep) if sep else None
    pt = re.escape(point)
    pat = rf"(\d{{1,3}}(?:{grp}\d{{3}})+|\d+)(?:{pt}(\d+))?" if grp else rf"(\d+)(?:{pt}(\d+))?"
    m = re.fullmatch(pat, t)
    if not m:
        raise Refused("not a plain amount")
    whole = m.group(1).replace(sep, "") if sep else m.group(1)
    d = Decimal(whole + ("." + m.group(2) if m.group(2) else ""))
    return -d if negative else d


def _number(v: object, o: dict) -> str:
    if isinstance(v, bool):
        raise Refused("number step on a boolean")
    if isinstance(v, int):
        d = Decimal(v)
    elif isinstance(v, float):
        if v != v or abs(v) == float("inf"):
            raise Refused("not finite")
        d = Decimal(repr(v))
    elif isinstance(v, str):
        d = _amount_text(v, o)
    else:
        raise Refused(f"number step on a {type(v).__name__}")
    q = _round(d, o["decimals"], o.get("rounding"))
    text = f"{q:f}"
    if text.startswith("-") and set(text[1:]) <= set("0."):
        text = text[1:]
    return text


def _round(d: Decimal, n: int, mode: object) -> Decimal:
    unit = Decimal(1).scaleb(-n)
    if mode == "half_even":
        return d.quantize(unit, rounding=ROUND_HALF_EVEN)
    scaled = d.scaleb(n)
    if mode == "half_ceiling":
        r = (scaled + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR)
    elif mode == "half_up":
        r = (abs(scaled) + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR)
        r = -r if d < 0 else r
    else:
        raise Refused("number step without a rounding mode")
    return r.scaleb(-n).quantize(unit)


class VTable:
    def __init__(self, path: Path, name: str, version: int, key: list[str]):
        self.name, self.version, self.key, self.file = name, version, key, path.name
        if not path.is_file():
            raise Refused(f"mapping table {name} not found ({path.name})")
        raw = path.read_bytes()
        self.sha256 = hashlib.sha256(raw).hexdigest()
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
        if not rows or rows[0] != ["source", "target"]:
            raise Refused(f"mapping table {name}: bad header")
        self.map: dict[str, str] = {}
        for r in rows[1:]:
            if not r:
                continue
            k = self.norm(r[0])
            if k in self.map or len(r) != 2:
                raise Refused(f"mapping table {name}: repeated key or bad line")
            self.map[k] = r[1]
        self.rows = len(self.map)

    def norm(self, s: str) -> str:
        for op in self.key:
            s = _txt(op, s)
        return s


class VChain:
    """A resolved chain: steps, where they came from, and the tables they use."""

    def __init__(self, convert: object, spec_path: Path):
        base = spec_path.resolve().parent.parent
        self.library_sha256 = None
        if isinstance(convert, dict):
            p = base / "conversions" / f"{convert['use']}.yaml"
            if not p.is_file():
                raise Refused(f"named chain {convert['use']} not found")
            raw = p.read_bytes()
            self.library_sha256 = hashlib.sha256(raw).hexdigest()
            self.steps = yaml.safe_load(raw.decode("utf-8"))["chain"]
            self.source = f"library {convert['use']}"
        else:
            self.steps, self.source = list(convert), "inline"
        self.tables: dict[str, VTable] = {}
        for st in self.steps:
            if isinstance(st, dict) and "map" in st:
                m = st["map"]
                self.tables[m["table"]] = VTable(base / "mappings" / f"{m['table']}.csv", m["table"], m["version"],
                                                 m.get("key", []))
        self.labels = []
        for i, st in enumerate(self.steps, start=1):
            if isinstance(st, str):
                self.labels.append(f"{i}:{st}")
            elif "map" in st:
                self.labels.append(f"{i}:map:{st['map']['table']}")
            else:
                self.labels.append(f"{i}:{next(iter(st))}")

    def set_rounding(self, mode: str) -> None:
        self.steps = [{"number": dict(st["number"], rounding=mode)} if isinstance(st, dict) and "number" in st
                      else st for st in self.steps]

    def number_modes(self) -> list[object]:
        return [st["number"].get("rounding") for st in self.steps if isinstance(st, dict) and "number" in st]

    def apply(self, v: object) -> tuple[str, list[tuple[str, str, bool]]]:
        steps_out = []
        cur = v
        for st in self.steps:
            before, missing = text_of(cur), False
            if isinstance(st, str):
                cur = _txt(st, _text(cur, st))
            elif "date" in st:
                cur = _date(cur, st["date"])
            elif "number" in st:
                cur = _number(cur, st["number"])
            else:
                m = st["map"]
                tab = self.tables[m["table"]]
                key = _text(cur, "map")
                hit = tab.map.get(tab.norm(key))
                if hit is not None:
                    cur = hit
                elif m["on_unmapped"] == "fail":
                    raise Refused(f"value not in mapping table {tab.name}")
                else:
                    cur, missing = key, True
            steps_out.append((before, text_of(cur), missing))
        if not isinstance(cur, str):
            raise Refused("chain did not end with text")
        return cur, steps_out


def is_chain(convert: object) -> bool:
    return isinstance(convert, list) or (isinstance(convert, dict) and "use" in convert)
