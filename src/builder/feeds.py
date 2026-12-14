"""
Client feeds: which EDL a client's file is converted into, chosen by its file name.

In clients.yaml (config/clients.yaml, demo/config/clients.yaml), per client:

    feeds:
      - {name: schedules, file_regex: '^Report_\\d{8}\\.xlsx$', edl: some_edl}

`file_regex` must FULLY match the source file name. `edl` names <clients.yaml folder>/edl/<edl>.yaml.
Schema: config/clients.schema.json.

validate() reports, never fixes:
- the file breaks the schema;
- a regex does not compile;
- a feed's EDL does not exist, does not load, or does not list the client (identity.client / identity.clients);
- two feeds of one client match the same file names (overlap). Overlap is checked on generated example names of
  each regex (one per branch and repeat count, see examples()) and on any known file names given; regexes cannot
  be compared exactly in general, so a test with real names is the final word.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

try:                                                    # Python 3.11+: re._parser (sre_parse is deprecated)
    from re import _parser as _sre                      # type: ignore[attr-defined]
except ImportError:                                     # pragma: no cover
    import sre_parse as _sre                            # type: ignore[no-redef]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CLIENTS_YAML = PROJECT_ROOT / "config" / "clients.yaml"
SCHEMA = PROJECT_ROOT / "config" / "clients.schema.json"


class FeedsError(Exception):
    def __init__(self, where: str, problems: list[str]):
        self.problems = problems
        super().__init__(f"{where}: {len(problems)} problem(s):\n  - " + "\n  - ".join(problems))


@dataclass
class Feed:
    client: str
    name: str
    file_regex: str
    edl: str

    def matches(self, file_name: str) -> bool:
        try:
            return re.fullmatch(self.file_regex, file_name) is not None
        except re.error:
            return False


@dataclass
class Client:
    name: str
    folder_regex: str | None
    display_name: str | None
    landing_folder: str | None
    feeds: list[Feed] = field(default_factory=list)


@dataclass
class ClientsConfig:
    path: Path
    clients: list[Client]

    @property
    def edl_dir(self) -> Path:
        return edl_dir_for(self.path)

    def client(self, name: str) -> Client | None:
        return next((c for c in self.clients if c.name == name), None)


def edl_dir_for(clients_path: Path) -> Path:
    """config/clients.yaml -> config/edl; demo/config/clients.yaml -> demo/config/edl."""
    return Path(clients_path).resolve().parent / "edl"


def _schema_problems(doc) -> list[str]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    return [f"schema: at /{'/'.join(map(str, e.absolute_path))}: {e.message}"
            for e in sorted(Draft202012Validator(schema).iter_errors(doc), key=lambda e: list(e.absolute_path))]


def load(path: Path | str | None = None) -> ClientsConfig:
    """Parse clients.yaml (schema-checked). Regexes and EDLs are checked by validate(), not here."""
    p = Path(path) if path else CLIENTS_YAML
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise FeedsError(str(p), [f"cannot read: {exc}"]) from exc
    probs = _schema_problems(doc)
    if probs:
        raise FeedsError(str(p), probs)
    clients = []
    for c in doc["clients"]:
        feeds = [Feed(c["name"], f["name"], f["file_regex"], f["edl"]) for f in c.get("feeds") or []]
        clients.append(Client(c["name"], c.get("folder_regex"), c.get("display_name"), c.get("landing_folder"), feeds))
    return ClientsConfig(p, clients)


# --------------------------------------------------------------------------- EDL catalogue

@dataclass
class EdlInfo:
    name: str
    version: int
    status: str
    clients: list[str]
    path: Path


def edl_catalog(edl_dir: Path) -> tuple[dict[str, EdlInfo], dict[str, str]]:
    """({name: EdlInfo} of every EDL in the folder that loads, {file name: why it was skipped})."""
    from src.edl.template import EdlError, load_edl

    ok: dict[str, EdlInfo] = {}
    bad: dict[str, str] = {}
    for p in sorted(Path(edl_dir).glob("*.yaml")):
        try:
            e = load_edl(p)
        except EdlError as exc:
            bad[p.name] = exc.problems[0] if exc.problems else "does not load"
            continue
        i = e.doc["identity"]
        ok[e.name] = EdlInfo(e.name, e.version, i["status"], list(i.get("clients") or [i["client"]]), p)
    return ok, bad


def edls_of(client: str, catalog: dict[str, EdlInfo]) -> list[EdlInfo]:
    return [e for e in catalog.values() if client in e.clients]


# --------------------------------------------------------------------------- overlap

_DIGIT, _WORD, _SPACE = "7", "a", " "
_CAT = {"CATEGORY_DIGIT": _DIGIT, "CATEGORY_WORD": _WORD, "CATEGORY_SPACE": _SPACE,
        "CATEGORY_NOT_DIGIT": "a", "CATEGORY_NOT_WORD": "-", "CATEGORY_NOT_SPACE": "a"}


def _gen(items, limit: int) -> list[str]:
    """Strings matched by a parsed regex: one per branch alternative and for the minimum and minimum+1 repeats."""
    outs = [""]
    for op, av in items:
        op = str(op)
        if op == "LITERAL":
            alts = [chr(av)]
        elif op == "NOT_LITERAL":
            alts = ["a" if chr(av) != "a" else "b"]
        elif op == "ANY":
            alts = ["a"]
        elif op == "IN":
            alts = []
            for iop, iav in av:
                iop = str(iop)
                if iop == "LITERAL":
                    alts.append(chr(iav))
                elif iop == "RANGE":
                    alts.append(chr(iav[0]))
                elif iop == "CATEGORY":
                    alts.append(_CAT.get(str(iav), "a"))
                elif iop == "NEGATE":
                    alts = ["\x01"]
                    break
                if alts:
                    break
            alts = alts or ["a"]
        elif op == "CATEGORY":
            alts = [_CAT.get(str(av), "a")]
        elif op in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            lo, hi, sub = av
            inner = _gen(sub, limit)
            counts = [lo] + ([lo + 1] if (hi == _sre.MAXREPEAT or hi > lo) else [])
            alts = list(dict.fromkeys(x * n for x in inner for n in counts))
        elif op == "SUBPATTERN":
            alts = _gen(av[-1], limit)
        elif op == "ATOMIC_GROUP":
            alts = _gen(av, limit)
        elif op == "BRANCH":
            alts = list(dict.fromkeys(s for b in av[1] for s in _gen(b, limit)))
        elif op in ("AT", "ASSERT", "ASSERT_NOT"):
            alts = [""]
        elif op == "GROUPREF":
            alts = [""]
        else:
            alts = [""]
        outs = list(dict.fromkeys(a + b for a, b in itertools.product(outs, alts)))[:limit]
    return outs


def examples(regex: str, limit: int = 32) -> list[str]:
    """Example strings for a regex (best effort; only those the regex really fully matches are returned)."""
    try:
        parsed = _sre.parse(regex)
        rx = re.compile(regex)
    except (re.error, Exception):                                       # noqa: BLE001 - parser internals
        return []
    return [s for s in _gen(list(parsed), limit) if rx.fullmatch(s)]


def overlaps(feeds: list[Feed], known_names: list[str] = ()) -> list[tuple[Feed, Feed, str]]:
    """(feed a, feed b, a file name both match) for every pair of feeds that match a common name."""
    out = []
    for a, b in itertools.combinations(feeds, 2):
        probe = list(known_names) + examples(a.file_regex) + examples(b.file_regex)
        hit = next((n for n in probe if a.matches(n) and b.matches(n)), None)
        if hit is not None or a.file_regex == b.file_regex:
            out.append((a, b, hit if hit is not None else "(identical patterns)"))
    return out


# --------------------------------------------------------------------------- validate

def validate(path: Path | str | None = None, known_names: list[str] = ()) -> list[str]:
    """Every problem of the feeds in a clients.yaml (empty list: valid)."""
    try:
        cfg = load(path)
    except FeedsError as exc:
        return exc.problems
    catalog, skipped = edl_catalog(cfg.edl_dir)
    probs: list[str] = []
    names = [c.name for c in cfg.clients]
    for n in sorted({n for n in names if names.count(n) > 1}):
        probs.append(f"client {n!r} is listed more than once")
    for c in cfg.clients:
        fnames = [f.name for f in c.feeds]
        for n in sorted({n for n in fnames if fnames.count(n) > 1}):
            probs.append(f"{c.name}: feed name {n!r} is used more than once")
        good = []
        for f in c.feeds:
            where = f"{c.name}/{f.name}"
            try:
                re.compile(f.file_regex)
                good.append(f)
            except re.error as exc:
                probs.append(f"{where}: file_regex {f.file_regex!r} does not compile: {exc}")
            e = catalog.get(f.edl)
            if e is None:
                why = skipped.get(f"{f.edl}.yaml")
                probs.append(f"{where}: EDL {f.edl!r} " + (f"does not load ({why})" if why else
                                                          f"not found in {cfg.edl_dir}"))
            elif c.name not in e.clients:
                probs.append(f"{where}: EDL {f.edl!r} does not list client {c.name!r} (identity.client/clients: "
                             f"{e.clients})")
        for a, b, name in overlaps(good, known_names):
            probs.append(f"{c.name}: feeds {a.name!r} and {b.name!r} both match the same file names (e.g. {name!r})")
    return probs
