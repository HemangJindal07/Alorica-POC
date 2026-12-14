"""
Import a client EDL workbook (docs/edl/workbook_format.md) into an EDL template YAML (`cli edl-import`).

    import_workbook(xlsx, client=, name=, out=None, confirmed_by=None, confirmed_on=None, replace=False)

- Reads the workbook with src/edl/workbook.py. Identity comes from the arguments: name and client; status
  `inferred`, or `confirmed` with confirmed_by / confirmed_on (default today) when confirmed_by is given.
- Never guesses. Errors (missing sheet or header, unknown column type, duplicate column, an EDL that breaks the
  schema) write nothing. What cannot be translated (free text, unknown check kinds, missing required fields) goes to
  `open_items`, printed and written into the YAML; such an EDL does not load (src/edl/template.py) and so cannot be
  linked to a layout until every item is resolved and the list removed.
- Mapping tables named in the Columns sheet are copied from the workbook's folder (<table>.csv, header
  source,target; a two-column table with another header is read positionally and noted) into the mappings folder; a changed table keeps the old one as history/<table>.v<N>.csv. A table
  that is not there is listed as missing (and is an open item).
- Output: `out`, by default a new temporary folder (<tmp>/edl/<name>.yaml), so a trial import never touches config/.
  An existing file is never overwritten unless replace=True; then the new file is a NEW version (at least the old
  version + 1) and the old file is kept as <folder>/history/<name>.v<old>.yaml.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from src.edl import workbook
from src.edl.template import EDL_SCHEMA, EdlError, build_edl

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_IDENT_ORDER = ("name", "client", "clients", "report", "version", "status", "source_of_truth", "confirmed_by",
                "confirmed_on")
_DOC_ORDER = ("edl_schema_version", "identity", "output", "file", "columns", "rows", "checks", "records", "cleansing",
              "derivation", "open_items")


@dataclass
class ImportResult:
    workbook: str
    out: Path | None = None
    written: bool = False
    version: int | None = None
    errors: list[str] = field(default_factory=list)
    open_items: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    mappings: dict[str, list[str]] = field(default_factory=lambda: {"imported": [], "unchanged": [], "missing": []})
    doc: dict | None = None


def _mappings_dir(out: Path) -> Path:
    return out.parent.parent / "mappings" if out.parent.name == "edl" else out.parent / "mappings"


def _schema_errors(doc: dict, covered: set[str]) -> list[str]:
    """Schema errors not explained by an open item (a required field the item leaves unset)."""
    schema = json.loads(EDL_SCHEMA.read_text(encoding="utf-8"))
    out = []
    for e in sorted(Draft202012Validator(schema).iter_errors(doc), key=lambda e: list(e.absolute_path)):
        path = "/".join(map(str, e.absolute_path))
        if e.validator == "required":
            miss = [m for m in e.validator_value if isinstance(e.instance, dict) and m not in e.instance]
            if miss and all(f"{path}/{m}".lstrip("/") in covered for m in miss):
                continue
        if path in covered or any(path.startswith(c + "/") for c in covered):
            continue
        out.append(f"schema: at /{path}: {e.message}")
    return out


def _check_table(p: Path) -> tuple[bytes | None, str | None, str | None]:
    """(table bytes in the project format, note, problem). The project format is a CSV with the header
    source,target. A client table with exactly two columns and another header (e.g. 'code,status') is read
    positionally: first column = source, second = target; its header is replaced and the change is noted."""
    try:
        text = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return None, None, f"unreadable ({type(exc).__name__})"
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return None, None, "the table is empty (needs a header source,target)"
    head = [x.strip() for x in rows[0]]
    if head == ["source", "target"]:
        return p.read_bytes(), None, None
    if len(head) != 2 or any(len(r) not in (0, 2) for r in rows[1:]):
        return None, None, f"the table must have two columns (source, target); its header has {len(head)}"
    nl = "\r\n" if "\r\n" in text else "\n"
    body = text.split(nl, 1)[1] if nl in text else ""
    return (("source,target" + nl + body).encode("utf-8"),
            f"header {','.join(head)} read as source,target (first column = source code, second = target value)",
            None)


def import_workbook(xlsx: Path | str, client: str, name: str, out: Path | str | None = None,
                    confirmed_by: str | None = None, confirmed_on: str | None = None, replace: bool = False,
                    mappings_dir: Path | str | None = None, today: dt.date | None = None) -> ImportResult:
    xlsx = Path(xlsx)
    res = ImportResult(workbook=xlsx.name)
    if not _NAME.match(name or ""):
        res.errors.append(f"--name {name!r}: lower case letters, digits and _ (starting with a letter)")
    if not (client or "").strip():
        res.errors.append("--client is required")
    if confirmed_on and not confirmed_by:
        res.errors.append("--confirmed-on needs --confirmed-by")
    if confirmed_on and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", confirmed_on):
        res.errors.append(f"--confirmed-on {confirmed_on!r}: YYYY-MM-DD")
    if not xlsx.is_file():
        res.errors.append(f"workbook {xlsx} not found")
    if res.errors:
        return res

    doc, errors, open_items = workbook.read(xlsx)
    res.errors += errors
    if not doc:
        return res
    ident = doc["identity"]
    if ident.get("name") and ident["name"] != name:
        res.warnings.append(f"the workbook says EDL name {ident['name']!r}; imported as {name!r} (--name)")
    if ident.get("client") and ident["client"] != client:
        res.warnings.append(f"the workbook says client {ident['client']!r}; imported for {client!r} (--client)")
    wb_status = ident.get("status")
    ident.update(name=name, client=client)
    if confirmed_by:
        ident.update(status="confirmed", confirmed_by=confirmed_by,
                     confirmed_on=confirmed_on or (today or dt.date.today()).isoformat())
        for i, c in enumerate(doc["columns"]):
            for k, r in (c.get("observed") or {}).items():
                if r.get("on_violation") is None:
                    open_items.append({"where": f"Columns!{c['name']}", "field": f"columns/{i}/observed/{k}/on_violation",
                                       "item": f"confirmed template: observed rule {k!r} needs on violation warn or "
                                               "fail (the client's decision)"})
    else:
        ident.update(status="inferred", confirmed_by=None, confirmed_on=None)
        if wb_status == "confirmed":
            res.warnings.append("the workbook says confirmed; imported as inferred (give --confirmed-by to confirm)")
    doc["identity"] = {k: ident[k] for k in _IDENT_ORDER if k in ident}

    # mapping tables named in the workbook
    tables: list[tuple[str, Path]] = []
    for t in doc.pop("_mapping_tables", []):
        src = xlsx.parent / f"{t}.csv"
        if not src.is_file():
            res.mappings["missing"].append(t)
            open_items.append({"where": "Mapping table", "item": f"mapping table {t}.csv is not next to the "
                                                                 "workbook; add it there and import again"})
            continue
        data, note, why = _check_table(src)
        if why:
            open_items.append({"where": "Mapping table", "item": f"mapping table {t}.csv: {why}"})
            continue
        if note:
            res.warnings.append(f"mapping table {t}.csv: {note}")
        tables.append((t, data))

    res.open_items = open_items
    if open_items:
        doc["open_items"] = open_items
    doc = {k: doc[k] for k in _DOC_ORDER if k in doc}
    res.doc = doc
    if res.errors:
        return res

    covered = {x["field"] for x in open_items if x.get("field")}
    if open_items:
        res.errors += _schema_errors(doc, covered)
    else:
        try:
            build_edl(doc, f"{xlsx.name} (imported)")
        except EdlError as exc:
            res.errors += exc.problems
    if res.errors:
        return res

    out = Path(out) if out else Path(tempfile.mkdtemp(prefix="edl_import_")) / "edl" / f"{name}.yaml"
    res.out = out
    old_history = None
    if out.exists():
        if not replace:
            res.errors.append(f"{out} exists; nothing written (give --replace to save a NEW version of it)")
            return res
        try:
            old = yaml.safe_load(out.read_text(encoding="utf-8")) or {}
            old_v = int(((old.get("identity") or {}).get("version")) or old.get("edl_version") or 0)
        except (OSError, yaml.YAMLError, ValueError, TypeError, AttributeError):
            old_v = 0
        new_v = max(doc["identity"].get("version") or 1, old_v + 1)
        if doc["identity"].get("version") != new_v:
            res.warnings.append(f"--replace: version {doc['identity'].get('version')} -> {new_v} (the existing file "
                                f"is v{old_v})")
            doc["identity"]["version"] = new_v
        old_history = out.parent / "history" / f"{name}.v{old_v}.yaml"
    res.version = doc["identity"].get("version")

    if old_history is not None:
        old_history.parent.mkdir(parents=True, exist_ok=True)
        if not old_history.exists():
            shutil.copy2(out, old_history)
        else:
            res.warnings.append(f"{old_history.name} already in history/; kept as it is")
    mdir = Path(mappings_dir) if mappings_dir else _mappings_dir(out)
    for t, data in tables:
        dst = mdir / f"{t}.csv"
        if dst.exists() and dst.read_bytes() == data:
            res.mappings["unchanged"].append(t)
            continue
        if dst.exists():
            hist = mdir / "history"
            hist.mkdir(parents=True, exist_ok=True)
            n = 1 + max([int(m.group(1)) for p in hist.glob(f"{t}.v*.csv")
                         if (m := re.fullmatch(rf"{re.escape(t)}\.v(\d+)\.csv", p.name))] or [0])
            shutil.copy2(dst, hist / f"{t}.v{n}.csv")
        mdir.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        res.mappings["imported"].append(t)

    head = [f"# EDL template {name}: imported from the client EDL workbook {xlsx.name} by cli edl-import.",
            f"# status {doc['identity']['status']}" + (f", confirmed by {confirmed_by}" if confirmed_by else
                                                       " until the client confirms (cli edl-import --confirmed-by)."),
            ]
    if open_items:
        head.append(f"# {len(open_items)} OPEN ITEM(S) need manual input (open_items at the end); this EDL cannot be "
                    "loaded or linked to a layout until they are resolved and the list is removed.")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(head) + "\n" + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120),
                   encoding="utf-8")
    res.written = True
    return res


def equivalent(a: dict, b: dict) -> list[str]:
    """Paths where two EDL documents differ (empty: equivalent). open_items are not compared."""
    out: list[str] = []

    def walk(x, y, path):
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y), key=str):
                if k == "open_items" and not path:
                    continue
                if k not in x or k not in y:
                    out.append(f"{path}/{k}: only in {'imported' if k in y else 'original'}")
                else:
                    walk(x[k], y[k], f"{path}/{k}")
        elif isinstance(x, list) and isinstance(y, list):
            if len(x) != len(y):
                out.append(f"{path}: {len(x)} vs {len(y)} items")
            for i, (p, q) in enumerate(zip(x, y)):
                walk(p, q, f"{path}/{i}")
        elif x != y or type(x) is not type(y) and not (isinstance(x, (int, float)) and isinstance(y, (int, float))):
            out.append(f"{path}: {x!r} vs {y!r}")

    walk(a, b, "")
    return out
