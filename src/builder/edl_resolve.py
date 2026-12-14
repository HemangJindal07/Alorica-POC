"""
EDL resolver: which EDL a source file is converted into. Pure (reads configuration only, never the file), no AI.

    resolve(file, clients_path=None, client=None) -> Resolution

1. The client: `client` if given; else every client whose folder_regex fully matches the file's folder name, or
   whose landing folder (landing/<folder>/raw/<file>) holds it; else every client (decided by the feeds alone).
2. The feeds of those clients whose file_regex fully matches the file name:
   - exactly one: its EDL, which must load (else `edl_unloadable`);
   - none: if the client is known (argument or location), has NO feeds and exactly one EDL lists it, that EDL
     with the warning `edl_by_elimination`; otherwise `no_edl_for_feed`;
   - several: `ambiguous_edl`, with the candidates.

Result: client, feed, EDL name, version and status (inferred/confirmed), or the reason. Nothing in the daily run
uses this yet (LB-5).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from src.builder.feeds import ClientsConfig, Feed, edl_catalog, edls_of, load

RESOLVED, NO_EDL, AMBIGUOUS, UNLOADABLE, UNKNOWN_CLIENT = (
    "resolved", "no_edl_for_feed", "ambiguous_edl", "edl_unloadable", "unknown_client")


@dataclass
class Resolution:
    file: str
    outcome: str                          # resolved | no_edl_for_feed | ambiguous_edl | edl_unloadable | unknown_client
    client: str | None = None
    feed: str | None = None
    edl: str | None = None
    edl_version: int | None = None
    edl_status: str | None = None         # inferred | confirmed
    client_by: str | None = None          # argument | folder | landing_folder | feeds
    reason: str = ""
    warnings: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == RESOLVED

    def to_dict(self) -> dict:
        return asdict(self)


def _landing_slug(name: str) -> str:
    from src.batch.sources import landing_slug      # the dashboard's folder-name rule (one implementation)
    return landing_slug(name)


def clients_for(path: Path, cfg: ClientsConfig) -> tuple[list[str], str]:
    """(client names the file's location points to, how). Empty: the location says nothing."""
    import re

    folder = path.parent.name
    by_folder = []
    for c in cfg.clients:
        try:
            if c.folder_regex and re.fullmatch(c.folder_regex, folder):
                by_folder.append(c.name)
        except re.error:
            continue
    if by_folder:
        return by_folder, "folder"
    if folder == "raw" and path.parent.parent.name:
        lf = path.parent.parent.name
        hits = [c.name for c in cfg.clients if lf == (c.landing_folder or _landing_slug(c.display_name or c.name))]
        if hits:
            return hits, "landing_folder"
    return [], ""


def resolve(file: str | Path, clients_path: Path | str | None = None, client: str | None = None,
            cfg: ClientsConfig | None = None) -> Resolution:
    from src.edl.template import EdlError, load_edl

    path = Path(file)
    cfg = cfg or load(clients_path)
    res = Resolution(file=path.name, outcome=NO_EDL)
    if client is not None:
        if cfg.client(client) is None:
            res.outcome, res.reason = UNKNOWN_CLIENT, f"client {client!r} is not in {cfg.path.name}"
            return res
        names, how = [client], "argument"
    else:
        names, how = clients_for(path, cfg)
        if not names:
            names, how = [c.name for c in cfg.clients], "feeds"
    res.client_by = how
    known = how != "feeds"                            # the client is known (argument or location), not guessed
    if known and len(names) == 1:
        res.client = names[0]

    hits: list[Feed] = [f for n in names for f in cfg.client(n).feeds if f.matches(path.name)]
    if len(hits) > 1:
        res.outcome = AMBIGUOUS
        res.candidates = [{"client": f.client, "feed": f.name, "edl": f.edl} for f in hits]
        res.reason = (f"{len(hits)} feeds match {path.name!r}: " +
                      ", ".join(f"{f.client}/{f.name} -> {f.edl}" for f in hits))
        return res
    if len(hits) == 1:
        f = hits[0]
        res.client, res.feed, res.edl = f.client, f.name, f.edl
        try:
            e = load_edl(f.edl, cfg.edl_dir)
        except EdlError as exc:
            res.outcome = UNLOADABLE
            res.reason = f"feed {f.client}/{f.name} names EDL {f.edl!r}, which does not load: " + \
                         "; ".join(exc.problems[:3])
            return res
        res.outcome, res.edl_version, res.edl_status = RESOLVED, e.version, e.doc["identity"]["status"]
        if f.client not in (e.doc["identity"].get("clients") or [e.doc["identity"]["client"]]):
            res.warnings.append(f"EDL {e.name} does not list client {f.client!r} (feeds validation fails)")
        return res

    # no feed matches
    if known and len(names) == 1:
        c = cfg.client(names[0])
        catalog, _ = edl_catalog(cfg.edl_dir)
        mine = edls_of(c.name, catalog)
        if not c.feeds and len(mine) == 1:
            e = mine[0]
            res.outcome, res.edl, res.edl_version, res.edl_status = RESOLVED, e.name, e.version, e.status
            res.warnings.append(f"edl_by_elimination: client {c.name!r} has no feeds and exactly one EDL ({e.name}); "
                                "add a feed to make the choice explicit")
            return res
        res.reason = (f"no feed of client {c.name!r} matches {path.name!r}" +
                      (f" (feeds: {', '.join(f.name for f in c.feeds)})" if c.feeds else
                       f" (the client has no feeds and {len(mine)} EDL(s))"))
    else:
        res.reason = (f"no client's feed matches {path.name!r}" +
                      ("" if known else " and its folder names no client"))
    return res
