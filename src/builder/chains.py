"""
Conversion chains (Layout Builder LB-2, rules path; no AI). For every mapped EDL column, chooses the conversion from
the EDL column (type, format, decimals, rounding, case, mapping table, observed pattern) and ALL sample values of the
family:

1. an existing named chain (<config>/conversions/*.yaml) that accepts every observed value and writes values that
   meet the EDL column; when several do, they must give identical outputs, or the EDL's mapping table decides;
2. otherwise a chain derived by rule:
     date/time   passthrough if every value is already in the EDL format, else a date step (strict input formats
                 that read every value, Excel dates allowed only if seen);
     number      a number step (EDL decimals; currency, thousands and parentheses as seen) or, with no decimals in
                 the EDL, Excel's General display (excel_general, max_chars from the EDL's observed rule);
     text / id   passthrough, or trim / collapse_spaces / the EDL case, the first that meets the EDL;
     mapped id   only through a named chain that uses the EDL's mapping table.
Values that no rule handles make the column unresolved, with the reason (never a guess).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.converter.chain import ChainError, compile_chain, with_rounding
from src.converter.convert import ConvertError, apply

DATE_IN = ["%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%Y%m%d"]
TIME_IN = ["%I:%M %p", "%I:%M:%S %p", "%H:%M", "%H:%M:%S"]
EXAMPLES = 3


@dataclass
class ChainChoice:
    column: str
    convert: object | None               # spec 'convert' value; None if unresolved
    how: str                             # named | derived | unresolved
    evidence: str
    values: int = 0
    alternatives: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def conform(col: dict, s: str) -> str | None:
    """Why a written value does not meet the EDL column (None: it does). Mirrors the validator's structural rules
    and the observed pattern / number rule."""
    if s == "":
        return "empty" if col.get("required") else None
    t = col.get("type")
    if t in ("date", "time") and col.get("format"):
        try:
            dt.datetime.strptime(s, col["format"])
        except ValueError:
            return f"not in the EDL {t} format"
    if t == "number":
        try:
            float(s)
        except ValueError:
            return "not a number"
        dp = col.get("decimals")
        if dp is not None and not re.fullmatch(r"-?\d+" + (r"\.\d{%d}" % dp if dp else ""), s):
            return f"not {dp} decimal(s)"
    case = col.get("case")
    if case and s != (s.upper() if case == "upper" else s.lower()):
        return f"not {case} case"
    obs = col.get("observed") or {}
    pat = (obs.get("pattern") or {}).get("rule")
    if pat and not re.fullmatch(pat, s, re.S):
        return "differs from the EDL's observed pattern"
    nr = (obs.get("number") or {}).get("rule")
    if nr and t == "number":
        x = float(s)
        if ("min" in nr and x < nr["min"]) or ("max" in nr and x > nr["max"]) or \
                ("max_chars" in nr and len(s) > nr["max_chars"]) or \
                ("max_decimals" in nr and "." in s and len(s.split(".")[1]) > nr["max_decimals"]):
            return "outside the EDL's observed number rule"
    return None


def _shape(v: object) -> str:
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return type(v).__name__
    return re.sub(r"[A-Za-z]", "x", re.sub(r"\d", "9", str(v)))[:30]


def run(col: dict, convert: object, values: list, base: Path | None) -> tuple[list[str] | None, str]:
    """Outputs for every value, or (None, why)."""
    out, fails, why = run_detail(col, convert, values, base)
    if why:
        return None, why
    if fails:
        bad: dict[str, list] = {}
        for i, w in fails:
            bad.setdefault(w, []).append(values[i])
        return None, "; ".join(f"{len(xs)} value(s) {k} (shapes {sorted({_shape(x) for x in xs})[:EXAMPLES]})"
                               for k, xs in bad.items())
    return out, ""


def run_detail(col: dict, convert: object, values: list, base: Path | None
               ) -> tuple[list[str | None], list[tuple[int, str]], str]:
    """(output per value or None, [(index, why)] of values it cannot write, why the chain cannot load at all)."""
    try:
        if isinstance(convert, (list, dict)) and not (isinstance(convert, dict) and "excel_general" in convert):
            spec_path = (base / "specs" / "_draft.yaml") if base else None
            ch = compile_chain(convert, spec_path, col["name"])
            if any(isinstance(s, dict) and "number" in s for s in ch.steps):
                if not col.get("rounding"):
                    return [], [], "a number step needs the EDL column's rounding mode"
                ch = with_rounding(ch, col["rounding"])
            fn = lambda v: ch.run(v)[0]                                     # noqa: E731
        else:
            fn = lambda v: apply(convert, v)                                # noqa: E731
    except ChainError as exc:
        return [], [], f"chain cannot be loaded: {exc}"
    out: list[str | None] = []
    fails: list[tuple[int, str]] = []
    for i, v in enumerate(values):
        try:
            s = fn(v)
        except (ConvertError, KeyError, ValueError, TypeError) as exc:
            fails.append((i, "refused" + (" (not in the mapping table)" if "no mapping for" in str(exc) else "")))
            out.append(None)
            continue
        why = conform(col, s)
        if why:
            fails.append((i, why))
            out.append(None)
            continue
        out.append(s)
    return out, fails, ""


def named_chains(base: Path | None) -> dict[str, dict]:
    d = (base / "conversions") if base else None
    if not d or not d.is_dir():
        return {}
    out = {}
    for p in sorted(d.glob("*.yaml")):
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(doc, dict) and doc.get("name") == p.stem and isinstance(doc.get("chain"), list):
            out[p.stem] = doc
    return out


def _tables(doc: dict) -> set[str]:
    return {s["map"]["table"] for s in doc["chain"] if isinstance(s, dict) and "map" in s}


def mapping_table(col: dict) -> str | None:
    if col.get("mapping_table"):
        return col["mapping_table"]
    m = re.search(r"mapped with the (\w+) table", str(col.get("source") or "") + " " + str(col.get("description") or ""))
    return m.group(1) if m else None


def _derived(col: dict, values: list) -> list[object]:
    """Candidate conversions by rule, strictest first."""
    t = col.get("type")
    strs = [v for v in values if isinstance(v, str)]
    has_dt = any(isinstance(v, (dt.datetime, dt.date)) for v in values)
    if t in ("date", "time") and col.get("format"):
        cands: list[object] = []
        if not has_dt:
            cands.append("passthrough")
        pool = DATE_IN if t == "date" else TIME_IN

        def ok(f, s):
            try:
                dt.datetime.strptime(s, f)
                return True
            except ValueError:
                return False
        used = [f for f in pool if any(ok(f, s) for s in strs)]
        # drop a 2-digit-year format when the 4-digit one reads the same values
        if "%m/%d/%y" in used and "%m/%d/%Y" in used and not any(ok("%m/%d/%y", s) and not ok("%m/%d/%Y", s)
                                                                   for s in strs):
            used.remove("%m/%d/%y")
        if used or has_dt:
            step = {"input": used, "output": col["format"]}
            if has_dt:
                step["excel_date"] = True
            cands.append([{"date": step}])
        return cands
    if t == "number":
        if col.get("decimals") is not None:
            st: dict = {"decimals": col["decimals"]}
            cur = sorted({c for s in strs for c in ("$", "€", "£", "USD", "EUR", "GBP") if c in s})
            if cur:
                st["currency"] = cur
            if any(re.search(r"\d,\d{3}", s) for s in strs):
                st["thousands"] = ","
                st["decimal_point"] = "."
            if any(s.strip().startswith("(") and s.strip().endswith(")") for s in strs):
                st["parentheses_negative"] = True
            return [[{"number": st}]]
        mc = (((col.get("observed") or {}).get("number") or {}).get("rule") or {}).get("max_chars", 11)
        return ["passthrough", {"excel_general": {"max_chars": mc, "fail_on_unverified_branch": True}}]
    case = col.get("case")
    if case:
        return [["trim", "collapse_spaces", case]]
    return ["passthrough", ["trim"], ["trim", "collapse_spaces"]]


def table_version(base: Path | None, table: str) -> int | None:
    """The mapping table's current version (saved history versions + 1); None if the table is not there."""
    if not base or not (base / "mappings" / f"{table}.csv").is_file():
        return None
    hist = base / "mappings" / "history"
    return 1 + (len(list(hist.glob(f"{table}.v*.csv"))) if hist.is_dir() else 0)


def _map_chains(table: str, version: int) -> list[object]:
    """Inline chains through the EDL's mapping table, strictest key normalisation first; an unknown code fails."""
    return [[{"map": {"table": table, "version": version, "key": key, "on_unmapped": "fail"}}]
            for key in ([], ["trim"], ["trim", "upper"])]


def choose(col: dict, values: list, base: Path | None, where: list[tuple[str, int]] | None = None,
           max_share: float | None = None, rows_per_file: dict[str, int] | None = None) -> ChainChoice:
    """The conversion for one EDL column. First a chain that writes EVERY sample value; else, when the EDL quarantines
    bad records (max_share), a chain whose failing values stay within max_share of the data rows of every file: those
    values are listed as expected record exceptions (problems), never silently accepted."""
    name = col["name"]
    if not values:
        return ChainChoice(name, None, "unresolved", "no sample values for this column")
    table = mapping_table(col)
    named = named_chains(base)
    ok, tried = {}, []
    usable = [nm for nm, doc in named.items() if not ((table and table not in _tables(doc)) or (not table and _tables(doc)))]
    for nm in usable:
        out, why = run(col, {"use": nm}, values, base)
        if out is not None:
            ok[nm] = out
        else:
            tried.append(f"{nm}: {why}")
    if ok:
        outs = {tuple(o) for o in ok.values()}
        names = sorted(ok)
        if len(outs) == 1:
            return ChainChoice(name, {"use": names[0]}, "named",
                               f"named chain {names[0]!r} reads all {len(values)} sample values and writes values that "
                               "meet the EDL column" + (f" (also: {names[1:]}, same outputs)" if len(names) > 1 else ""),
                               len(values), names[1:])
        return ChainChoice(name, None, "unresolved", f"named chains {names} all fit but give different outputs",
                           len(values), names)
    if table:
        ver = table_version(base, table)
        derived = _map_chains(table, ver) if ver else []
        if not derived and not usable:
            return ChainChoice(name, None, "unresolved",
                               f"the EDL maps this column with the {table!r} table, which is not in the mappings "
                               "folder, and no named chain uses it", len(values))
    else:
        derived = _derived(col, values)
    why_all = list(tried)
    for cand in derived:
        out, why = run(col, cand, values, base)
        if out is not None:
            how = f"the EDL's {table!r} mapping table" if table else f"the EDL {col.get('type')} column"
            return ChainChoice(name, cand, "derived", f"derived from {how}; reads all {len(values)} sample values",
                               len(values))
        why_all.append(f"{_label(cand)}: {why}")
    # within the EDL's record exception limit
    if max_share and where and rows_per_file:
        cands = [({"use": nm}, "named") for nm in usable] + [(c, "derived") for c in derived]
        for cand, how in cands:
            _, fails, err = run_detail(col, cand, values, base)
            if err or not fails:
                continue
            per: dict[str, int] = {}
            for k, _w in fails:
                per[where[k][0]] = per.get(where[k][0], 0) + 1
            if all(n <= max_share * rows_per_file.get(f, 0) + 1e-12 for f, n in per.items()):
                probs = [{"file": where[k][0], "row": where[k][1], "issue": w} for k, w in fails]
                return ChainChoice(name, cand, how,
                                   f"{_label(cand)} reads {len(values) - len(fails)} of {len(values)} sample values; "
                                   f"the other {len(fails)} are record exceptions within the EDL limit "
                                   f"({max_share:.0%} of a file's data rows)", len(values), [], probs)
    return ChainChoice(name, None, "unresolved", "no rule reads every sample value: " + " | ".join(why_all)
                       if why_all else f"no rule for EDL type {col.get('type')!r}", len(values))


def _label(c: object) -> str:
    if c == "passthrough":
        return "passthrough"
    if isinstance(c, dict):
        return c["use"] if "use" in c else next(iter(c))
    return "[" + ", ".join(s if isinstance(s, str) else next(iter(s)) for s in c) + "]"
