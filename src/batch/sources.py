"""
Input sources: where the batch runner (and `cli status`) look for client workbooks. All sources are READ-ONLY:
nothing here writes, moves or renames a file, and the ingestion code (src/dashboard) is not imported or changed.

Kinds (clients.yaml `input:` section, global `source:` with an optional per-client `source:` override):

- raw_folder           <raw root>/<folder matching the client's folder_regex>/...   (the original layout, Raw/)
- landing_raw          <landing root>/<client landing folder>/raw/...   files that passed ingestion's checks
                       (name pattern, not empty, valid xlsx). DEFAULT. Ingestion's own failed/ and processed/
                       folders are never read.
- ingestion_processed  placeholder for a future ingestion "processed" marker. Not active unless
                       `ingestion_processed: {enabled: true}`. Markers:
                         marker: folder  -> files in <landing root>/<client landing folder>/processed/
                         marker: sqlite  -> rows of `table` in the SQLite file `db` whose `status_column`
                                            equals `processed_value`; `path_column` holds the file path
                                            (absolute, or relative to the landing root). Opened read-only.

A client's landing folder is the folder ingestion created at onboarding, landing/<slug>, where the slug is
derived from the client's onboarding name (`display_name:`, default the client `name`) with the SAME rule as the
dashboard (src/dashboard/database.py slugify; re-implemented here, tested to agree). `landing_folder:` overrides
it, e.g. when the dashboard had to add -<id> because two names gave the same slug.

    input:
      source: landing_raw
      raw_folder: {root: Raw}
      landing_raw: {root: landing}
      ingestion_processed: {enabled: false, root: landing, marker: folder}
    clients:
      - name: demo_client_1
        folder_regex: '^Demo Client 1$'     # raw_folder
        landing_folder: demo_client_1       # landing_raw / ingestion_processed
        source: raw_folder                  # optional override for this client
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.batch.discover import EXCEL, ConfigError, Found, discover

KINDS = ("raw_folder", "landing_raw", "ingestion_processed")
DEFAULT_KIND = "landing_raw"
_ANY = re.compile(r".*")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def landing_slug(name: str) -> str:
    """The dashboard's folder-name rule: "Northwind Traders" -> "northwind-traders" (ASCII, lower case,
    a-z 0-9 and hyphens, at most 60 characters, Windows-reserved names get "-client")."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:60].strip("-") or "client"
    return f"{slug}-client" if slug in _RESERVED else slug


@dataclass
class ClientEntry:
    name: str
    folder_regex: re.Pattern | None
    landing_folder: str
    source: str | None = None           # per-client override


@dataclass
class InputConfig:
    """The `input:` section of clients.yaml, with paths resolved against `base`."""
    source: str = DEFAULT_KIND
    raw_root: Path = Path("Raw")
    landing_root: Path = Path("landing")
    processed: dict = field(default_factory=lambda: {"enabled": False, "marker": "folder"})
    processed_root: Path = Path("landing")
    clients: list[ClientEntry] = field(default_factory=list)
    output_root: str = "output"

    def kind_for(self, client: str, override: str | None = None) -> str:
        if override:
            return override
        entry = next((c for c in self.clients if c.name == client), None)
        return (entry.source if entry and entry.source else None) or self.source

    @property
    def entries(self) -> list[tuple[re.Pattern, str]]:
        """(folder regex, client) pairs, the format `discover` uses for raw_folder."""
        return [(c.folder_regex, c.name) for c in self.clients if c.folder_regex is not None]

    def roots(self) -> list[Path]:
        return [self.raw_root, self.landing_root, self.processed_root]


def load_input_config(path: Path, base: Path) -> InputConfig:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        inp = doc.get("input") or {}
        clients = []
        for c in doc["clients"]:
            clients.append(ClientEntry(c["name"], re.compile(c["folder_regex"]) if c.get("folder_regex") else None,
                                       c.get("landing_folder") or landing_slug(c.get("display_name") or c["name"]),
                                       c.get("source")))
    except (OSError, KeyError, TypeError, re.error, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read client mapping {path}: {exc}") from exc

    def rp(p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else base / q

    cfg = InputConfig(
        source=inp.get("source", DEFAULT_KIND),
        raw_root=rp((inp.get("raw_folder") or {}).get("root", "Raw")),
        landing_root=rp((inp.get("landing_raw") or {}).get("root", "landing")),
        processed={"enabled": False, "marker": "folder", **(inp.get("ingestion_processed") or {})},
        clients=clients, output_root=doc.get("output_root", "output"))
    cfg.processed_root = rp(cfg.processed.get("root") or (inp.get("landing_raw") or {}).get("root", "landing"))
    if cfg.processed.get("db"):
        cfg.processed["db"] = str(rp(cfg.processed["db"]))
    for k in [cfg.source] + [c.source for c in clients if c.source]:
        if k not in KINDS:
            raise ConfigError(f"{path}: unknown input source {k!r}; allowed {list(KINDS)}")
    return cfg


def _relabel(found: list[Found], prefix: str) -> list[Found]:
    for f in found:
        f.rel = f"{prefix}/{f.rel}"
    return found


def collect(cfg: InputConfig, settle_seconds: float, override: str | None = None,
            client_filter: str | None = None) -> tuple[list[Found], list[str]]:
    """Every file of the active source(s), as `discover` reports them (candidate / ignored / deferred /
    unsupported), with `rel` = the file's path relative to its source root (the manifest key), and notes
    (e.g. a landing folder that does not exist yet). Read-only."""
    if override and override not in KINDS:
        raise ConfigError(f"unknown input source {override!r}; allowed {list(KINDS)}")
    found: list[Found] = []
    notes: list[str] = []
    by_kind: dict[str, list[ClientEntry]] = {}
    for c in cfg.clients:
        if client_filter and c.name != client_filter:
            continue
        by_kind.setdefault(cfg.kind_for(c.name, override), []).append(c)

    if "raw_folder" in by_kind:
        if not cfg.raw_root.is_dir():
            raise ConfigError(f"input root {cfg.raw_root} is not a folder")
        wanted = {c.name for c in by_kind["raw_folder"]}
        others = {c.name for c in cfg.clients} - wanted
        for f in discover(cfg.raw_root, cfg.entries, settle_seconds):
            if f.client in others:
                continue                          # this client reads another source
            if client_filter and f.client != client_filter:
                continue
            found.append(f)

    for c in by_kind.get("landing_raw", []):
        folder = cfg.landing_root / c.landing_folder / "raw"
        if not folder.is_dir():
            notes.append(f"{c.name}: landing folder {folder} does not exist (not onboarded, or nothing acquired yet)")
            continue
        found += _relabel(discover(folder, [(_ANY, c.name)], settle_seconds), f"{c.landing_folder}/raw")

    if by_kind.get("ingestion_processed"):
        if not cfg.processed.get("enabled"):
            raise ConfigError("input source ingestion_processed is a placeholder: ingestion does not mark files "
                              "processed yet; set input.ingestion_processed.enabled: true once it does")
        for c in by_kind["ingestion_processed"]:
            found += _processed_marker(cfg, c, settle_seconds, notes)
    return found, notes


def _processed_marker(cfg: InputConfig, c: ClientEntry, settle_seconds: float, notes: list[str]) -> list[Found]:
    marker = cfg.processed.get("marker", "folder")
    if marker == "folder":
        folder = cfg.processed_root / c.landing_folder / "processed"
        if not folder.is_dir():
            notes.append(f"{c.name}: no ingestion processed folder {folder}")
            return []
        return _relabel(discover(folder, [(_ANY, c.name)], settle_seconds), f"{c.landing_folder}/processed")
    if marker == "sqlite":
        p = cfg.processed
        db = Path(p["db"])
        if not db.is_file():
            notes.append(f"{c.name}: ingestion marker database {db} not found")
            return []
        ident = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
        cols = [p.get("table", ""), p.get("path_column", ""), p.get("status_column", ""), p.get("client_column", "")]
        if not all(ident.match(x) for x in cols):
            raise ConfigError("ingestion_processed (sqlite): table and column names must be plain identifiers")
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            q = (f"SELECT {cols[1]} FROM {cols[0]} WHERE {cols[2]} = ? AND {cols[3]} = ?")
            paths = [r[0] for r in con.execute(q, (p.get("processed_value", "processed"), c.landing_folder))]
        finally:
            con.close()
        out = []
        now = time.time()
        for raw in sorted(paths):
            path = Path(raw) if Path(raw).is_absolute() else cfg.processed_root / raw
            rel = f"{c.landing_folder}/marked/{path.name}"
            if not path.is_file() or path.suffix.lower() not in EXCEL:
                notes.append(f"{c.name}: marked file {path.name} not found or not a workbook")
                continue
            st = path.stat()
            if settle_seconds and now - st.st_mtime < settle_seconds:
                out.append(Found(path, rel, c.name, "deferred", "modified recently"))
                continue
            out.append(Found(path, rel, c.name, "candidate", "", hashlib.sha256(path.read_bytes()).hexdigest(),
                             st.st_size))
        return out
    raise ConfigError(f"ingestion_processed: unknown marker {marker!r} (folder | sqlite)")


def describe(cfg: InputConfig, override: str | None = None) -> dict[str, str]:
    """Client -> 'kind (folder)', for summaries and `cli status`."""
    out = {}
    for c in cfg.clients:
        k = cfg.kind_for(c.name, override)
        where = {"raw_folder": cfg.raw_root / f"<{c.folder_regex.pattern if c.folder_regex else '?'}>",
                 "landing_raw": cfg.landing_root / c.landing_folder / "raw",
                 "ingestion_processed": cfg.processed_root / c.landing_folder / "processed"}[k]
        try:
            where = where.resolve().relative_to(Path.cwd().resolve())
        except ValueError:
            pass
        out[c.name] = f"{k} ({where})"
    return out
