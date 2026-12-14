"""
Conversion chains (engine side): reusable, named value transformations applied per output column.

A chain is an ordered list of steps, declared on an output column of a layout spec:

    convert:                              # inline chain
      - trim
      - collapse_spaces
      - upper
    convert: {use: customer_name_std}     # a named chain from the specs folder's sibling conversions/ folder

Step types
- text:   trim | collapse_spaces | upper | lower | title
- date:   {date: {input: [strptime formats], excel_date: true|false, output: strftime format}}
          Text is parsed strictly with every declared input format; a value that parses with two formats to
          different dates is refused (no guessing between day/month order). A real Excel date cell is accepted
          only with excel_date: true.
- number: {number: {decimals: N, rounding: half_up|half_even, currency: ["$", ...], thousands: ",",
          decimal_point: ".", parentheses_negative: true|false}} -> a plain decimal with exactly N decimals.
- map:    {map: {table: name, version: N, key: [text steps], on_unmapped: fail|warn|keep}} -> the table's value.
          Tables are CSV files (header: source,target) in the specs folder's sibling mappings/ folder.

Every refusal raises ConvertError naming the reason; the engine reports it with the Excel cell.
The independent validator has its OWN implementation (src/validator/conversions.py) and must not import this.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP
from pathlib import Path

import yaml

from src.converter.convert import ConvertError  # noqa: F401  (one error type for the engine)

TEXT_STEPS = ("trim", "collapse_spaces", "upper", "lower", "title")
ROUNDING = ("half_up", "half_even", "half_ceiling")   # half_up: ties away from zero; half_ceiling: ties toward +inf
_WS = re.compile(r"\s+")
_PLAIN = re.compile(r"^\d+(\.\d+)?$")
EXAMPLES = 3




class ChainError(Exception):
    """The chain declaration itself is invalid (reported as a spec problem)."""


# --------------------------------------------------------------------------- shared helpers

def as_text(v: object) -> str:
    """How a step input is compared with its output ('changed' vs 'unchanged')."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time() else v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    return repr(v)


def shape(s: str, limit: int = 40) -> str:
    """A value described by its shape only: A = capital letter, a = small letter, 9 = digit; others kept."""
    out = []
    for ch in s[:limit]:
        out.append("9" if ch.isdigit() else "A" if ch.isupper() else "a" if ch.islower() else ch)
    return "".join(out) + ("…" if len(s) > limit else "")


def _text_in(v: object, step: str) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, float) and v.is_integer():      # a whole number stored as a number cell
        return str(int(v))
    raise ConvertError(f"{step} needs text (add a number or date step first), got {type(v).__name__} {v!r}")


def text_op(op: str, s: str) -> str:
    if op == "trim":
        return s.strip()
    if op == "collapse_spaces":
        return _WS.sub(" ", s)
    if op == "upper":
        return s.upper()
    if op == "lower":
        return s.lower()
    if op == "title":
        return s.title()
    raise ConvertError(f"unknown text step {op!r}")


# --------------------------------------------------------------------------- step implementations

def date_step(v: object, o: dict) -> str:
    out = o["output"]
    if isinstance(v, (dt.datetime, dt.date)) and not isinstance(v, bool):
        if not o.get("excel_date", False):
            raise ConvertError(f"date step: excel_date is not allowed, got {type(v).__name__} {v!r}")
        d = v if isinstance(v, dt.datetime) else dt.datetime(v.year, v.month, v.day)
        return d.strftime(out)
    if not isinstance(v, str):
        raise ConvertError(f"date step needs text or an Excel date, got {type(v).__name__} {v!r}")
    hits: dict[dt.datetime, str] = {}
    for fmt in o.get("input", []):
        try:
            hits.setdefault(dt.datetime.strptime(v, fmt), fmt)
        except ValueError:
            continue
    if not hits:
        raise ConvertError(f"date {v!r} matches none of the input formats {o.get('input', [])}")
    if len(hits) > 1:
        raise ConvertError(f"date {v!r} is ambiguous: formats {sorted(hits.values())} give different dates")
    return next(iter(hits)).strftime(out)


def number_step(v: object, o: dict) -> str:
    if isinstance(v, bool):
        raise ConvertError(f"number step needs a number or text, got bool {v!r}")
    if isinstance(v, int):
        d = Decimal(v)
    elif isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise ConvertError(f"number step cannot use {v!r}")
        d = Decimal(repr(v))
    elif isinstance(v, str):
        d = parse_number_text(v, o)
    else:
        raise ConvertError(f"number step needs a number or text, got {type(v).__name__} {v!r}")
    mode = o.get("rounding")
    if mode not in ROUNDING:
        raise ConvertError(f"number step has no rounding mode (declare it in the EDL column), got str {mode!r}")
    # rounding is done on the decimal value as written (Decimal from text or from the float's shortest repr),
    # never on the binary float: 2.675 -> 2.68 half_up
    rm = {"half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN,
          "half_ceiling": ROUND_HALF_UP if d >= 0 else ROUND_HALF_DOWN}[mode]
    q = d.quantize(Decimal(1).scaleb(-o["decimals"]), rounding=rm)
    if q == 0:
        q = abs(q)                                     # never write "-0.00"
    return format(q, "f")


def parse_number_text(v: str, o: dict) -> Decimal:
    s = v.strip()
    neg = False
    if o.get("parentheses_negative") and len(s) > 2 and s[0] == "(" and s[-1] == ")":
        neg, s = True, s[1:-1].strip()

    def sign(s: str, neg: bool) -> tuple[str, bool]:
        if s[:1] == "-":
            if neg:
                raise ConvertError(f"number {v!r} has two negative signs")
            return s[1:].strip(), True
        return s, neg

    s, neg = sign(s, neg)
    for sym in sorted(o.get("currency", []), key=len, reverse=True):
        if s.startswith(sym):
            s = s[len(sym):].strip()
            break
        if s.endswith(sym):
            s = s[:-len(sym)].strip()
            break
    s, neg = sign(s, neg)
    th, dp = o.get("thousands"), o.get("decimal_point", ".")
    if dp != ".":
        if th == ".":
            s = s.replace(".", "\x00")
        s = s.replace(dp, ".")
        th = "\x00" if th == "." else th
    if th and th in s:
        whole, _, frac = s.partition(".")
        groups = whole.split(th)
        if not (1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:]) and all(g.isdigit() for g in groups)):
            raise ConvertError(f"number {v!r} has misplaced thousands separators")
        s = "".join(groups) + ("." + frac if "." in s else "")
    if not _PLAIN.match(s):
        raise ConvertError(f"number {v!r} is not a plain amount after removing currency and separators")
    try:
        d = Decimal(s)
    except InvalidOperation as exc:
        raise ConvertError(f"number {v!r} cannot be read") from exc
    return -d if neg else d


# --------------------------------------------------------------------------- mapping tables

@dataclass
class Table:
    name: str
    version: int
    file: str
    sha256: str
    rows: int
    key_steps: list[str]
    lookup: dict[str, str]


def load_table(path: Path, name: str, version: int, key_steps: list[str]) -> Table:
    if not path.is_file():
        raise ChainError(f"mapping table {name!r} not found at {path}")
    data = path.read_bytes()
    text = data.decode("utf-8-sig")
    rd = csv.reader(io.StringIO(text, newline=""))
    head = next(rd, None)
    if head != ["source", "target"]:
        raise ChainError(f"mapping table {path.name}: header must be 'source,target', found {head}")
    lookup: dict[str, str] = {}
    n = 0
    for i, row in enumerate(rd, start=2):
        if not row:
            continue
        if len(row) != 2:
            raise ChainError(f"mapping table {path.name} line {i}: expected 2 fields, found {len(row)}")
        k = row[0]
        for st in key_steps:
            k = text_op(st, k)
        if k in lookup:
            raise ChainError(f"mapping table {path.name} line {i}: key repeats after key normalisation {key_steps}")
        lookup[k] = row[1]
        n += 1
    return Table(name, version, path.name, hashlib.sha256(data).hexdigest(), n, key_steps, lookup)


# --------------------------------------------------------------------------- compiled chains

@dataclass
class StepStats:
    label: str
    changed: int = 0
    unchanged: int = 0
    unmapped: int = 0
    rounding: str | None = None

    def as_dict(self) -> dict:
        d = {"step": self.label, "changed": self.changed, "unchanged": self.unchanged}
        if self.rounding:
            d["rounding"] = self.rounding
        if self.label.split(":")[1] == "map":
            d["unmapped"] = self.unmapped
        return d


@dataclass
class Chain:
    steps: list                     # as declared (strings and one-key dicts)
    source: str                     # "inline" or "library <name>"
    library_sha256: str | None
    tables: dict[str, Table]
    labels: list[str]

    def run(self, v: object) -> tuple[str, list[tuple[str, str, bool]]]:
        """(output text, per step (input text, output text, unmapped))."""
        trace = []
        cur: object = v
        for st in self.steps:
            before = as_text(cur)
            unm = False
            if isinstance(st, str):
                cur = text_op(st, _text_in(cur, st))
            elif "date" in st:
                cur = date_step(cur, st["date"])
            elif "number" in st:
                cur = number_step(cur, st["number"])
            else:
                o = st["map"]
                t = self.tables[o["table"]]
                key = _text_in(cur, "map")
                k = key
                for ks in t.key_steps:
                    k = text_op(ks, k)
                if k in t.lookup:
                    cur = t.lookup[k]
                elif o["on_unmapped"] == "fail":
                    raise ConvertError(f"no mapping for {key!r} in table {t.name} v{t.version}")
                else:
                    cur, unm = key, True
            trace.append((before, as_text(cur), unm))
        if not isinstance(cur, str):
            raise ConvertError(f"chain ended with a {type(cur).__name__}, not text")
        return cur, trace


def step_label(i: int, st: object) -> str:
    if isinstance(st, str):
        return f"{i}:{st}"
    kind = next(iter(st))
    return f"{i}:map:{st['map']['table']}" if kind == "map" else f"{i}:{kind}"


_DIRECTIVES = set("aAbBdHIjmMpSyYfzZ%")


def _check_steps(steps: list, where: str) -> list[str]:
    p = []
    for i, st in enumerate(steps, start=1):
        if isinstance(st, str):
            if st not in TEXT_STEPS:
                p.append(f"{where} step {i}: unknown text step {st!r}; allowed {list(TEXT_STEPS)}")
            continue
        if "date" in st:
            o = st["date"]
            if not o.get("input") and not o.get("excel_date"):
                p.append(f"{where} step {i}: date step needs input formats or excel_date: true")
            for f in o.get("input", []) + [o["output"]]:
                bad = [d for d in re.findall(r"%(.)", f) if d not in _DIRECTIVES]
                if bad:
                    p.append(f"{where} step {i}: date format {f!r} uses unsupported directive(s) {bad}")
        if "map" in st:
            bad = [k for k in st["map"].get("key", []) if k not in TEXT_STEPS or k == "title"]
            if bad:
                p.append(f"{where} step {i}: key normalisation {bad} not allowed (use trim, collapse_spaces, upper, lower)")
    return p


def compile_chain(convert: object, spec_path: str | Path | None, where: str) -> Chain:
    """Resolve a chain declaration (list, or {use: name}) and load its mapping tables. Raises ChainError."""
    base = Path(spec_path).resolve().parent.parent if spec_path and str(spec_path) != "<memory>" else None
    lib_sha = None
    if isinstance(convert, dict) and "use" in convert:
        if base is None:
            raise ChainError(f"{where}: named chain {convert['use']!r} needs a spec file location")
        p = base / "conversions" / f"{convert['use']}.yaml"
        if not p.is_file():
            raise ChainError(f"{where}: named chain {convert['use']!r} not found at {p}")
        raw = p.read_bytes()
        try:
            doc = yaml.safe_load(raw.decode("utf-8"))
        except yaml.YAMLError as exc:
            raise ChainError(f"{where}: named chain file {p.name} is not valid YAML: {exc}") from exc
        if not isinstance(doc, dict) or doc.get("name") != convert["use"] or not isinstance(doc.get("chain"), list) \
                or not doc["chain"]:
            raise ChainError(f"{where}: {p.name} must hold name: {convert['use']} and a non-empty chain list")
        steps, source, lib_sha = doc["chain"], f"library {convert['use']}", hashlib.sha256(raw).hexdigest()
    else:
        steps, source = convert, "inline"
    probs = _check_steps(steps, where)
    if probs:
        raise ChainError("; ".join(probs))
    tables: dict[str, Table] = {}
    for st in steps:
        if isinstance(st, dict) and "map" in st:
            o = st["map"]
            if base is None:
                raise ChainError(f"{where}: mapping table {o['table']!r} needs a spec file location")
            t = load_table(base / "mappings" / f"{o['table']}.csv", o["table"], o["version"], o.get("key", []))
            if o["table"] in tables and tables[o["table"]].key_steps != t.key_steps:
                raise ChainError(f"{where}: table {o['table']!r} used twice with different key normalisation")
            tables[o["table"]] = t
    return Chain(steps, source, lib_sha, tables, [step_label(i, s) for i, s in enumerate(steps, start=1)])


def with_rounding(ch: Chain, mode: str) -> Chain:
    """A copy of the chain whose number steps use the EDL column's rounding mode."""
    steps = [{"number": {**st["number"], "rounding": mode}} if isinstance(st, dict) and "number" in st else st
             for st in ch.steps]
    return Chain(steps, ch.source, ch.library_sha256, ch.tables, ch.labels)


def is_chain(convert: object) -> bool:
    return isinstance(convert, list) or (isinstance(convert, dict) and "use" in convert)
