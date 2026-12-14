"""
Layout Builder in the background (LB-5): draft a layout for every report family that needs one, without a person
starting it and without ever slowing a run.

When it runs
- After every `cli run` has finished and released the run lock, the CLI starts `cli layout-build --pending` as a
  detached process (never waited for). It can also be started by hand (`cli layout-build --pending`) or from the
  dashboard (Ready page).
- One builder at a time: its own lock, output_root/.builder.lock (the run lock is never taken). If a run is active
  when it starts, or starts while it works, the builder stops after the current family and leaves the rest queued:
  the run starts a builder again when it ends. It runs at a lower CPU priority (nice).

What it does, per family (client + fingerprint), oldest first
1. Samples: the needs_layout records of the family across runs (output_root/needs_layout/<client>/*.json), newest
   first, at most 5 distinct files whose content still has the recorded SHA-256. A family whose fingerprint an
   approved layout of the client matches is never built (its files belong to that layout): it is marked approved.
2. EDL: resolved for the first sample (LB-1). No EDL / ambiguous / unloadable -> state no_edl with the reason.
3. Build key = fingerprint + sorted sample hashes + EDL name@version + BUILDER_VERSION. A key is built once only
   (table builder_build); a new sample file or a new EDL version gives a new key, so the family is built again.
4. Rules path (LB-2/LB-3) in a temporary folder -> test run on every sample -> proposed: the draft is written into
   the layouts folder (LB-4, status draft, never approved) and appears on the Approve page. A family with the same
   client + feed + EDL as an existing layout is drafted as a layout change (a new version). A rebuild replaces the
   builder's own unapproved draft of the family in place.
   Not proposed -> state needs_engineer with the reasons (unresolved columns, unsupported structure, layout
   problems in the test run). The builder's result.json is kept under output_root/builder/families/.
5. State per family in transform.db (builder_family) with times and reasons; audit rows for start, result, write.

AI repair (LB-7) is not wired yet: ai_repair_hook() is where the unresolved items will go.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from src.batch.runner import RunLocked, acquire_lock, lock_holder
from src.batch.status_db import DB_NAME, connect, record_audit

BUILDER_VERSION = "lb5-1"
LOCK = ".builder.lock"
MAX_SAMPLES = 5
STATES = ("queued", "building", "proposed", "needs_engineer", "no_edl", "approved")
ROOT = Path(__file__).resolve().parents[2]


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Family:
    id: str                                   # <client>:<fingerprint id>
    client: str
    fingerprint: dict
    first_seen: str
    records: list[dict] = field(default_factory=list)

    @property
    def title(self) -> str:
        return str(self.fingerprint.get("title") or "")


def scan(out_root: Path) -> list[Family]:
    """Every family with needs_layout records, oldest first."""
    fams: dict[str, Family] = {}
    for p in sorted((Path(out_root) / "needs_layout").glob("*/*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fp, client = rec.get("fingerprint") or {}, rec.get("client")
        if not fp.get("id") or not client:
            continue
        fid = f"{client}:{fp['id']}"
        fam = fams.setdefault(fid, Family(fid, client, fp, rec.get("at") or ""))
        fam.records.append(rec)
        fam.first_seen = min(fam.first_seen, rec.get("at") or fam.first_seen)
    # oldest first; families first seen in the same run: the one with the earliest file name first (report files
    # are usually named by date), so an older shape is v1 and a newer shape its layout change
    return sorted(fams.values(), key=lambda f: (f.first_seen, min(r.get("source_name") or "" for r in f.records),
                                                f.id))


def _fp_ns(fp: dict) -> SimpleNamespace:
    return SimpleNamespace(title=fp.get("title"), header_labels=fp.get("header_labels"),
                           header_cols=fp.get("header_cols"))


def matching_layouts(specs, fam: Family) -> list:
    """Layouts of the family's client (any status but retired) whose fingerprint the family has."""
    from src.converter.engine import _fingerprint_matches
    ns = _fp_ns(fam.fingerprint)
    return [s for s in specs.all if s.status != "retired" and fam.client in s.clients and _fingerprint_matches(s, ns)]


def samples_of(fam: Family) -> tuple[list[tuple[Path, str]], list[str]]:
    """([(path, sha256)] newest first, at most MAX_SAMPLES, distinct content), [why a record was skipped]."""
    out: list[tuple[Path, str]] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for rec in sorted(fam.records, key=lambda r: r.get("at") or "", reverse=True):
        sha, ptr = rec.get("sha256"), rec.get("pointer")
        if not sha or sha in seen or not ptr:
            continue
        p = Path(ptr)
        if not p.is_file():
            skipped.append(f"{rec.get('source_name') or p.name}: the file is no longer there")
            continue
        if _sha256(p) != sha:
            skipped.append(f"{p.name}: the file changed since the run recorded it")
            continue
        seen.add(sha)
        out.append((p, sha))
        if len(out) == MAX_SAMPLES:
            break
    return out, skipped


def build_key(fp_id: str, shas: list[str], edl: str | None, edl_version: int | None) -> str:
    raw = json.dumps({"fp": fp_id, "samples": sorted(shas), "edl": f"{edl}@{edl_version}" if edl else None,
                      "builder": BUILDER_VERSION}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def ai_repair_hook(family: Family, result: dict) -> dict | None:
    """LB-7 goes here: the unresolved items of a rules draft (result['unresolved'] / ['unsupported'] and the test
    run's layout problems) will be sent to the AI repair step, whose answer is drafted and test-run again. Until
    then nothing is sent anywhere: the family stays needs_engineer."""
    return None


def reasons_of(result: dict) -> list[str]:
    """Why a rules draft is not proposed, one line each (for the family row and the status page)."""
    out: list[str] = []
    if result.get("status") == "no_edl":
        out.append(str(result.get("reason") or "no EDL"))
    for u in result.get("unresolved") or []:
        what = u.get("what", "item")
        name = u.get("column") or u.get("name") or ""
        out.append(f"unresolved {what}{' ' + name if name else ''}: {u.get('reason', '')}")
    for u in result.get("unsupported") or []:
        out.append(f"unsupported structure: {u}")
    for x in result.get("files_left_out") or []:
        out.append(f"{x['file']} left out of the basis: {'; '.join(map(str, x.get('problems') or []))}")
    tr = result.get("test_run")
    if tr and not tr.get("proposed"):
        out.append(f"test run: {tr.get('why')}")
        for e in tr.get("files") or []:
            for p in e.get("problems") or []:
                if p.get("class") == "layout":
                    out.append(f"layout problem in {e['file']}: {p.get('what')}")
    return [r[:500] for r in out]


# --------------------------------------------------------------------------- state (transform.db)

class State:
    def __init__(self, out_root: Path):
        self.out_root = Path(out_root)
        self.con = connect(self.out_root / DB_NAME)
        have = {r[1] for r in self.con.execute("PRAGMA table_info(builder_family)")}
        for col, typ in (("revision", "INTEGER"), ("revision_reason", "TEXT")):       # tables from LB-5
            if col not in have:
                self.con.execute(f"ALTER TABLE builder_family ADD COLUMN {col} {typ}")

    def close(self) -> None:
        self.con.close()

    def row(self, fid: str) -> dict | None:
        r = self.con.execute("SELECT * FROM builder_family WHERE family = ?", (fid,)).fetchone()
        return dict(r) if r else None

    def built(self, key: str) -> bool:
        return self.con.execute("SELECT 1 FROM builder_build WHERE build_key = ?", (key,)).fetchone() is not None

    def put(self, fam: Family, state: str, **kw) -> None:
        assert state in STATES
        now = _now()
        cols = {"client": fam.client, "fingerprint": fam.fingerprint["id"], "title": fam.title, "state": state,
                "updated_at": now, **kw}
        for k in ("samples", "reasons"):
            if k in cols and not isinstance(cols[k], str) and cols[k] is not None:
                cols[k] = json.dumps(cols[k], ensure_ascii=False)
        if self.row(fam.id) is None:
            cols.setdefault("first_seen", fam.first_seen or now)
            names = ["family", *cols]
            self.con.execute(f"INSERT INTO builder_family ({', '.join(names)}) VALUES "
                             f"({', '.join('?' * len(names))})", (fam.id, *cols.values()))
        else:
            self.con.execute(f"UPDATE builder_family SET {', '.join(f'{k} = ?' for k in cols)} WHERE family = ?",
                             (*cols.values(), fam.id))

    def record_build(self, key: str, fid: str, state: str) -> None:
        self.con.execute("INSERT OR REPLACE INTO builder_build (build_key, family, at, state) VALUES (?, ?, ?, ?)",
                         (key, fid, _now(), state))
        self.con.execute("UPDATE builder_family SET builds = builds + 1 WHERE family = ?", (fid,))

    def history(self, fid: str, event: str, state: str | None = None, layout: str | None = None,
                layout_version: int | None = None, revision: int | None = None, reasons: list | None = None,
                samples: list | None = None, who: str | None = None) -> None:
        self.con.execute("INSERT INTO builder_history (family, at, event, state, layout, layout_version, revision, "
                         "reasons, samples, who) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (fid, _now(), event, state, layout, layout_version, revision,
                          json.dumps(reasons or [], ensure_ascii=False), json.dumps(samples or [], ensure_ascii=False),
                          who))

    def revision_files(self, fid: str) -> list[tuple[Path, str]]:
        """Held files that made the builder revise the family's draft: samples of every later build."""
        out = []
        for r in self.con.execute("SELECT DISTINCT pointer, sha256 FROM builder_held WHERE family = ? AND triggered = 1",
                                  (fid,)):
            p = Path(r["pointer"] or "")
            if p.is_file() and _sha256(p) == r["sha256"]:
                out.append((p, r["sha256"]))
        return out


# --------------------------------------------------------------------------- one family

@dataclass
class Plan:
    fam: Family
    samples: list[tuple[Path, str]]
    resolution: object
    key: str
    replace: Path | None = None
    why: str = "new family"                  # build | rebuild reason (new sample file, new EDL version, forced)
    event: str = "build"


def _merge(a: list[tuple[Path, str]], b: list[tuple[Path, str]]) -> list[tuple[Path, str]]:
    seen, out = set(), []
    for p, s in [*a, *b]:
        if s not in seen:
            seen.add(s)
            out.append((p, s))
    return out


def _draft_and_test(files: list[Path], work: Path, clients_path: Path, client: str, specs_dir: Path):
    from src.builder.testrun import attach, test_run
    from src.builder.to_form import draft
    r = draft(files, work / "draft", clients_path=clients_path, client=client, compare_with=[Path(specs_dir)],
              compare_only=True)
    if r.status == "drafted":
        attach(r.out, test_run(r.spec_path, files, r.out / "testrun", [], r.result.get("files_left_out")))
        r.result = json.loads((r.out / "result.json").read_text(encoding="utf-8"))
    return r


def _keep(r, out_root: Path, fam: Family, tag: str) -> str:
    """The builder's result (+ rows, form) for the Layout Builder page; no cell values."""
    kept = out_root / "builder" / "families" / fam.client / fam.fingerprint["id"] / tag
    kept.mkdir(parents=True, exist_ok=True)
    for f in ("result.json", "rows.json", "form.json"):
        if (r.out / f).is_file():
            shutil.copy2(r.out / f, kept / f)
    return (kept / "result.json").relative_to(out_root).as_posix()


def _build(st: State, plan: Plan, specs_dir: Path, clients_path: Path, by: str, who: str | None = None) -> dict:
    from src.builder.write_draft import WriteRefused, write_draft

    fam, res, out_root = plan.fam, plan.resolution, st.out_root
    names = [p.name for p, _ in plan.samples]
    samples = [{"file": p.name, "sha256": s} for p, s in plan.samples]
    st.put(fam, "building", started_at=_now(), finished_at=None, build_key=plan.key, samples=samples,
           edl=res.edl, edl_version=res.edl_version)
    record_audit(out_root, who or by, "layout_build", None, fam.id,
                 {"samples": names, "edl": res.edl, "edl_version": res.edl_version, "key": plan.key[:16],
                  "builder": BUILDER_VERSION, "why": plan.why}, "started")
    outcome: dict = {"family": fam.id, "samples": names, "why": plan.why}
    kw: dict = {"layout": None, "layout_version": None, "layout_change": None, "result": None}
    rev = None
    if not res.ok:
        state, reasons = "no_edl", [f"{res.outcome}: {res.reason}" if res.reason else res.outcome]
    else:
        work = Path(tempfile.mkdtemp(prefix="layout-builder-"))
        try:
            files = [p for p, _ in plan.samples]
            try:
                r = _draft_and_test(files, work, clients_path, fam.client, specs_dir)
                kw["result"] = _keep(r, out_root, fam, plan.key[:16])
                lc = r.result.get("layout_change")
                kw["layout_change"] = lc["label"] if lc else None
                if r.status == "drafted" and r.result.get("proposed"):
                    w = write_draft(r, files, specs_dir=Path(specs_dir), out_root=out_root, by=by,
                                    replace=plan.replace, revision_reason=plan.why if plan.replace else None)
                    state, reasons, rev = "proposed", [], w["revision"]
                    kw.update(layout=w["name"], layout_version=w["version"], revision=rev,
                              revision_reason=plan.why if plan.replace else None)
                    outcome["written"] = Path(w["spec"]).name
                    record_audit(out_root, who or by, "layout_build_write", None, f"{w['name']} v{w['version']}",
                                 {"family": fam.id, "file": Path(w["spec"]).name, "status": "draft",
                                  "revision": rev, "why": plan.why, "layout_change": kw["layout_change"],
                                  "replaced": w["replaced"], "dry_run": (w.get("dry_run") or {}).get("run_id")},
                                 "replaced" if w["replaced"] else "written")
                else:
                    ai_repair_hook(fam, r.result)                 # LB-7: None for now, nothing is sent
                    state = "no_edl" if r.status == "no_edl" else "needs_engineer"
                    reasons = reasons_of(r.result) or [f"the rules path ended {r.status}"]
            except WriteRefused as exc:
                state, reasons = "needs_engineer", [f"draft not written: {exc}"]
            except Exception as exc:                              # noqa: BLE001 - recorded, next family goes on
                state, reasons = "needs_engineer", [f"builder error: {type(exc).__name__}: {exc}"[:500]]
        finally:
            shutil.rmtree(work, ignore_errors=True)
    st.put(fam, state, reasons=reasons, finished_at=_now(), **kw)
    st.record_build(plan.key, fam.id, state)
    st.history(fam.id, plan.event, state, kw["layout"], kw["layout_version"], rev,
               ([plan.why] if plan.event != "build" else []) + reasons, samples, who or by)
    record_audit(out_root, who or by, "layout_build", None, fam.id,
                 {"state": state, "reasons": reasons[:5], "layout": kw["layout"],
                  "layout_version": kw["layout_version"], "key": plan.key[:16]}, state)
    outcome.update(state=state, reasons=reasons, layout=kw["layout"], layout_version=kw["layout_version"],
                   layout_change=kw["layout_change"], revision=rev)
    return outcome


# --------------------------------------------------------------------------- held files (LB-5 decision 2)

REVISE_KINDS = ("unparseable_value",)          # record exceptions a better chain could convert


def _trigger(e: dict) -> str | None:
    """Why a held file's trial run asks for a revision: values the chains cannot convert, or a layout problem."""
    probs = e.get("problems") or []
    n = sum((p.get("by_kind") or {}).get(k, 0) for p in probs for k in REVISE_KINDS)
    if n:
        cols = sorted({m.group(1) for p in probs if p.get("what") == "engine error"
                       for m in [re.search(r"column '?([A-Za-z0-9_ ]+?)'?:", str(p.get("detail") or ""))] if m})
        return f"held file {e['file']}: {n} value(s) the chains cannot convert" + \
            (f" (column {', '.join(cols)})" if cols else "")
    if e["outcome"] == "layout problem":
        lay = []
        for p in probs:
            if p.get("class") == "layout":
                w = str(p.get("what")) + (f": {str(p['detail'])[:120]}" if p.get("detail") else "")
                if w not in lay:
                    lay.append(w)
        return f"layout problem in held file {e['file']}: {'; '.join(lay[:2])}"
    return None


def held_records(out_root: Path, client: str, layout: str, version: int) -> list[dict]:
    out = []
    for p in sorted((Path(out_root) / "held" / client).glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if rec.get("spec") == layout and int(rec.get("spec_version") or 0) == int(version):
            out.append(rec)
    return sorted(out, key=lambda r: r.get("at") or "", reverse=True)


def _layout_doc(spec) -> dict:
    """What a revision must change for it to be one: everything but identity, notes and provenance."""
    return {k: v for k, v in spec.items() if k not in ("name", "version", "status", "approval", "drafted_by",
                                                         "notes", "description", "references")}


def _review_held(st: State, specs, fams: dict[str, Family], specs_dir: Path, clients_path: Path, by: str,
                 summary: dict) -> None:
    """Every file held for a builder draft is trial-run once against the CURRENT draft (with certificates: it
    joins the approver's per-file review). A passing (or data-problem) file never changes the draft. A layout
    problem or values the chains cannot convert -> the family is drafted again with that file; only a re-draft
    that is proposed AND differs is written, as the next revision, with the reason recorded (the earlier review
    no longer counts). Otherwise the draft stays as it is and the reason is recorded."""
    import yaml

    from src.builder.testrun import test_run
    from src.builder.write_draft import WriteRefused, write_draft

    out_root = st.out_root
    for row in st.con.execute("SELECT * FROM builder_family WHERE state = 'proposed' AND layout IS NOT NULL")\
            .fetchall():
        fam = fams.get(row["family"])
        spec = specs.of(row["layout"], row["layout_version"])
        if fam is None or spec is None or spec.version != row["layout_version"] or spec.status != "draft" \
                or (spec.raw.get("drafted_by") or {}).get("path") != "rules":
            continue
        draft_sha = _sha256(Path(spec.path))
        own = {s["sha256"] for s in json.loads(row["samples"] or "[]")}
        done = {r[0] for r in st.con.execute("SELECT sha256 FROM builder_held WHERE family = ? AND draft_sha = ?",
                                             (fam.id, draft_sha))}
        pending: list[tuple[Path, dict]] = []
        for rec in held_records(out_root, fam.client, spec.name, spec.version):
            sha, ptr = rec.get("sha256"), Path(rec.get("pointer") or "")
            if not sha or sha in own or sha in done or sha in {r.get("sha256") for _, r in pending}:
                continue
            if ptr.is_file() and _sha256(ptr) == sha:
                pending.append((ptr, rec))
        if not pending:
            continue
        rid = f"builder-held-{spec.name}-v{spec.version}-{dt.datetime.now():%Y%m%d-%H%M%S-%f}"
        tr = test_run(Path(spec.path), [p for p, _ in pending], out_root, [], None, run_id=rid,
                      write_certificates=True)
        triggers = []
        rev_now = int((spec.raw.get("drafted_by") or {}).get("revision") or 1)
        entries = []
        for (ptr, rec), e in zip(pending, tr["files"]):
            why = _trigger(e)
            st.con.execute("INSERT OR REPLACE INTO builder_held (family, layout, layout_version, draft_sha, sha256, "
                           "file, pointer, outcome, problems, triggered, run_id, at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                           (fam.id, spec.name, spec.version, draft_sha, rec["sha256"], ptr.name, str(ptr),
                            e["outcome"], json.dumps(e.get("problems") or [], ensure_ascii=False, default=str),
                            rid, _now()))
            entries.append({"file": ptr.name, "sha256": rec["sha256"], "outcome": e["outcome"],
                            "problems": e.get("problems") or [], "revision": rev_now, "run_id": rid, "at": _now(),
                            "asks_for_revision": why})
            if why:
                triggers.append((ptr, rec["sha256"], why))
        _add_to_review(spec, entries)
        st.history(fam.id, "held_trial", "proposed", spec.name, spec.version, rev_now,
                   [f"{x['file']}: {x['outcome']}" for x in entries], [{"file": x["file"], "sha256": x["sha256"]}
                                                                       for x in entries], by)
        record_audit(out_root, by, "layout_build_held", None, f"{spec.name} v{spec.version}",
                     {"family": fam.id, "files": {x["file"]: x["outcome"] for x in entries}, "dry_run": rid},
                     "revision needed" if triggers else "no change")
        summary.setdefault("held", []).append({"family": fam.id, "layout": f"{spec.name} v{spec.version}",
                                               "files": {x["file"]: x["outcome"] for x in entries},
                                               "revision_needed": [t[2] for t in triggers]})
        if not triggers:
            continue
        # a revision: the family again, with the held file(s) that showed the problem
        reason = "; ".join(t[2] for t in triggers)
        samples, _ = samples_of(fam)
        files = _merge(_merge(samples, st.revision_files(fam.id)), [(p, s) for p, s, _ in triggers])
        work = Path(tempfile.mkdtemp(prefix="layout-builder-"))
        try:
            try:
                r = _draft_and_test([p for p, _ in files], work, clients_path, fam.client, specs_dir)
                new = yaml.safe_load(r.spec_path.read_text(encoding="utf-8")) if r.spec_path else None
                if r.status == "drafted" and r.result.get("proposed") and new is not None \
                        and _layout_doc(new) != _layout_doc(yaml.safe_load(Path(spec.path).read_text(encoding="utf-8"))):
                    for p, s, _ in triggers:
                        st.con.execute("UPDATE builder_held SET triggered = 1 WHERE family = ? AND draft_sha = ? "
                                       "AND sha256 = ?", (fam.id, draft_sha, s))
                    result_rel = _keep(r, out_root, fam, f"rev-{dt.datetime.now():%Y%m%d-%H%M%S-%f}")
                    w = write_draft(r, [p for p, _ in files], specs_dir=Path(specs_dir), out_root=out_root, by=by,
                                    replace=Path(spec.path), revision_reason=reason)
                    smp = [{"file": p.name, "sha256": s} for p, s in files]
                    key = build_key(fam.fingerprint["id"], [s for _, s in files], row["edl"], row["edl_version"])
                    st.put(fam, "proposed", samples=smp, revision=w["revision"], revision_reason=reason,
                           reasons=[f"revision {w['revision']}: {reason}"], result=result_rel, finished_at=_now(),
                           build_key=key)
                    st.record_build(key, fam.id, "proposed")      # these samples are built: no rebuild for them
                    st.history(fam.id, "revision", "proposed", w["name"], w["version"], w["revision"], [reason],
                               smp, by)
                    record_audit(out_root, by, "layout_build_write", None, f"{w['name']} v{w['version']}",
                                 {"family": fam.id, "revision": w["revision"], "why": reason,
                                  "replaced": True}, "revised")
                    summary["held"][-1]["revised"] = w["revision"]
                    continue
                if r.status == "drafted" and r.result.get("proposed"):
                    note = f"{reason}; drafting again with it gives the same layout, so the draft is unchanged"
                    state = "proposed" if not any("layout problem" in t[2] for t in triggers) else "needs_engineer"
                else:
                    ai_repair_hook(fam, r.result)
                    note = f"{reason}; the rules path cannot revise the draft: " + \
                        "; ".join(reasons_of(r.result)[:4] or [r.status])
                    state = "needs_engineer"
            except (WriteRefused, Exception) as exc:              # noqa: BLE001 - recorded
                note, state = f"{reason}; revision not written: {type(exc).__name__}: {exc}"[:500], "needs_engineer"
            st.put(fam, state, reasons=[note], finished_at=_now())
            st.history(fam.id, "revision", state, spec.name, spec.version, rev_now, [note], None, by)
            record_audit(out_root, by, "layout_build", None, fam.id, {"held": reason, "state": state}, state)
            summary["held"][-1]["unchanged"] = note
        finally:
            shutil.rmtree(work, ignore_errors=True)


def _add_to_review(spec, entries: list[dict]) -> None:
    """Held files join the builder result the Approve page shows (config/builder/<layout>/v<N>/result.json)."""
    res = (spec.raw.get("drafted_by") or {}).get("result")
    if not res:
        return
    p = Path(res) if Path(res).is_absolute() else ROOT / res
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    doc.setdefault("held_files", []).extend(entries)
    p.write_text(json.dumps(doc, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- the pass

class BuildRefused(Exception):
    pass


def build_pending(out_root: Path, specs_dir: Path | None = None, clients_path: Path | None = None,
                  by: str = "layout-builder", defer_to_runs: bool = True, family: str | None = None,
                  force: bool = False, requested_by: str | None = None, reason: str = "") -> dict:
    """One builder pass over every family that needs a layout (or only `family`). force: build the family again
    although its key was built (a person's request: requested_by is required and audited). Returns a summary
    {built: [...], skipped: [...], held: [...], queued_left: [...], refused | deferred: str}."""
    from src.builder.edl_resolve import resolve
    from src.converter.spec import SPECS_DIR, SpecError, index_all

    out_root = Path(out_root)
    specs_dir = Path(specs_dir or SPECS_DIR)
    clients_path = Path(clients_path or ROOT / "config" / "clients.yaml")
    summary: dict = {"built": [], "skipped": [], "queued_left": []}
    if force and not (family and (requested_by or "").strip()):
        summary["refused"] = "a forced rebuild names one family and the person who asks for it"
        return summary
    if defer_to_runs and lock_holder(out_root):
        summary["deferred"] = "a run is active; the run starts the builder again when it ends"
        return summary
    try:
        lock = acquire_lock(out_root, f"layout-build-{dt.datetime.now():%Y%m%d-%H%M%S}", name=LOCK)
    except RunLocked as exc:
        summary["refused"] = f"another builder is working: {exc}"
        return summary
    st = State(out_root)
    try:
        try:
            specs = index_all(specs_dir, tolerate_edl_mismatch=True)
        except SpecError as exc:
            summary["refused"] = f"the layouts folder does not load: {exc}"
            return summary
        # families whose drafted layout a person has approved since
        for r in st.con.execute("SELECT * FROM builder_family WHERE state = 'proposed' AND layout IS NOT NULL")\
                .fetchall():
            s = specs.of(r["layout"], r["layout_version"])
            if s is not None and s.status == "approved" and s.version == r["layout_version"]:
                st.con.execute("UPDATE builder_family SET state = 'approved', updated_at = ? WHERE family = ?",
                               (_now(), r["family"]))
                st.history(r["family"], "approved", "approved", s.name, s.version, None,
                           [f"approved by {s.raw['approval'].get('approved_by')}"], None, by)
        fams = {f.id: f for f in scan(out_root)}
        if family and family not in fams:
            summary["refused"] = f"no family {family!r} with needs_layout records"
            return summary
        plans: list[Plan] = []
        for fam in fams.values():
            if family and fam.id != family:
                continue
            row = st.row(fam.id)
            hits = matching_layouts(specs, fam)
            approved = [s for s in hits if s.status == "approved"]
            if approved:
                if row is None or row["state"] != "approved":
                    st.put(fam, "approved", layout=approved[0].name, layout_version=approved[0].version,
                           reasons=[f"an approved layout matches: {approved[0].name} v{approved[0].version}"])
                why = f"approved layout {approved[0].name}"
                summary["skipped"].append({"family": fam.id, "why": why})
                if force:
                    summary["refused"] = f"{fam.id}: {why} matches it; an approved layout is never rebuilt"
                continue
            replace = None
            if hits:
                own = [s for s in hits if (s.raw.get("drafted_by") or {}).get("path") == "rules"]
                if len(hits) > 1 or not own:
                    why = (f"an existing draft already matches: {hits[0].name} v{hits[0].version} (not written by "
                           "the builder)" if not own else f"{len(hits)} layouts match this fingerprint")
                    if row is None or json.loads(row["reasons"] or "[]") != [why]:
                        st.put(fam, "proposed" if len(hits) == 1 else "needs_engineer",
                               layout=hits[0].name, layout_version=hits[0].version, reasons=[why])
                    summary["skipped"].append({"family": fam.id, "why": why})
                    if force:
                        summary["refused"] = f"{fam.id}: {why}"
                    continue
                replace = Path(own[0].path)
            samples, skipped = samples_of(fam)
            samples = _merge(samples, st.revision_files(fam.id))
            if not samples:
                why = "no sample file is still readable: " + "; ".join(skipped[:3])
                if row is None or json.loads(row["reasons"] or "[]") != [why]:
                    st.put(fam, "needs_engineer", reasons=[why])
                summary["skipped"].append({"family": fam.id, "why": why})
                continue
            res = resolve(samples[0][0], clients_path, client=fam.client)
            key = build_key(fam.fingerprint["id"], [s for _, s in samples],
                            res.edl if res.ok else None, res.edl_version if res.ok else None)
            if force:
                why, event = f"forced rebuild by {requested_by.strip()}" + (f": {reason}" if reason else ""), \
                    "forced_rebuild"
            elif st.built(key):
                summary["skipped"].append({"family": fam.id, "why": "already built (same samples, EDL, builder)"})
                continue
            elif row is None or not row.get("build_key"):
                why, event = "new family", "build"
            else:
                before = {s["sha256"] for s in json.loads(row["samples"] or "[]")}
                now_ = {s for _, s in samples}
                parts = []
                if now_ - before:
                    parts.append(f"{len(now_ - before)} new sample file(s)")
                if res.ok and (row.get("edl_version") != res.edl_version or row.get("edl") != res.edl):
                    parts.append(f"EDL {res.edl} v{res.edl_version} (was v{row.get('edl_version')})")
                why, event = "rebuild: " + (", ".join(parts) or "builder or sample set changed"), "rebuild"
            st.put(fam, "queued", queued_at=_now(), build_key=key)
            plans.append(Plan(fam, samples, res, key, replace, why, event))
        for i, plan in enumerate(plans):
            if defer_to_runs and lock_holder(out_root):
                summary["deferred"] = "a run started; the rest stays queued for the next builder"
                summary["queued_left"] = [p.fam.id for p in plans[i:]]
                break
            summary["built"].append(_build(st, plan, specs_dir, clients_path, by,
                                           who=requested_by if force else None))
            specs = index_all(specs_dir, tolerate_edl_mismatch=True)      # the next family sees the new draft
        if not summary.get("deferred") and not (defer_to_runs and lock_holder(out_root)):
            _review_held(st, specs, fams, specs_dir, clients_path, by, summary)
        return summary
    finally:
        st.close()
        lock.unlink(missing_ok=True)


# --------------------------------------------------------------------------- read side (CLI JSON, page)

def status(out_root: Path) -> dict:
    """Counts per state, the families, and whether a builder is working (for the CLI and tests)."""
    p = Path(out_root) / DB_NAME
    out = {"working": lock_holder(out_root, LOCK), "counts": {}, "families": []}
    if not p.exists():
        return out
    con = connect(p)
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM builder_family ORDER BY first_seen, family")]
    finally:
        con.close()
    for r in rows:
        out["counts"][r["state"]] = out["counts"].get(r["state"], 0) + 1
        r["reasons"] = json.loads(r["reasons"] or "[]")
        r["samples"] = json.loads(r["samples"] or "[]")
        r["feed"] = r["edl_status"] = None
        if r.get("result"):
            try:
                res = json.loads((Path(out_root) / r["result"]).read_text(encoding="utf-8"))
                r["feed"] = (res.get("edl_resolution") or {}).get("feed")
                r["edl_status"] = (res.get("edl") or {}).get("status") or \
                    (res.get("edl_resolution") or {}).get("edl_status")
            except (OSError, ValueError):
                pass
    out["families"] = rows
    return out


FMT = (("%Y", "YYYY"), ("%y", "YY"), ("%m", "MM"), ("%d", "DD"), ("%b", "Mon"), ("%B", "Month"), ("%H", "HH"),
       ("%I", "hh"), ("%M", "MI"), ("%S", "SS"), ("%p", "AM/PM"))


def fmt_words(f: str) -> str:
    for a, b in FMT:
        f = f.replace(a, b)
    return f


def chain_words(chain) -> str:
    """A conversion chain in plain words, e.g. 'date: DD-Mon-YYYY, MM/DD/YYYY → YYYY-MM-DD'."""
    if chain in (None, ""):
        return "no rule reads every sample value"
    if chain == "passthrough":
        return "as written"
    if isinstance(chain, dict) and "use" in chain:
        return f"named rule {chain['use']}"
    steps = chain if isinstance(chain, list) else [chain]
    out = []
    for s in steps:
        if isinstance(s, str):
            out.append({"trim": "trim spaces", "collapse_spaces": "single spaces", "upper": "UPPER CASE",
                        "lower": "lower case", "title": "Title Case"}.get(s, s))
            continue
        k, v = next(iter(s.items()))
        if k == "date":
            ins = ", ".join(fmt_words(f) for f in v.get("input") or [])
            ins = ", ".join(x for x in (ins, "Excel dates" if v.get("excel_date") else "") if x)
            out.append(f"date: {ins} → {fmt_words(v.get('output', ''))}")
        elif k == "number":
            bits = [f"{v.get('decimals')} decimals"]
            if v.get("currency"):
                bits.append(f"without {' '.join(v['currency'])}")
            if v.get("thousands"):
                bits.append(f"without '{v['thousands']}' thousands")
            if v.get("parentheses_negative"):
                bits.append("(x) = negative")
            out.append("number: " + ", ".join(bits))
        elif k == "map":
            out.append(f"mapping table {v.get('table')} v{v.get('version')}"
                       + (f" (key {'+'.join(v['key'])})" if v.get("key") else "") + ", unknown code fails")
        elif k == "excel_general":
            out.append(f"number as Excel shows it (max {v.get('max_chars')} characters)")
        else:
            out.append(f"{k}: {json.dumps(v, default=str)}")
    return " → ".join(out) if len(out) > 1 and all(not o.startswith("date") for o in out) else "; ".join(out)


def source_words(m: dict) -> str:
    item = str(m.get("item") or "")
    if m.get("kind") == "span":
        lab, _, occ = item.partition("#")
        return f"column '{lab}'" + (f" (occurrence {occ})" if occ and occ != "1" else "")
    if m.get("kind") == "field":
        lab, _, n = item.partition("#")
        return f"line '{lab}' field {n or 1}"
    return item or "—"


ORIGIN = {"default_safety_check": "default safety check", "edl_business_check": "EDL", "layout": "layout"}


def _rel(out_root: Path, p: Path | str | None) -> str | None:
    if not p:
        return None
    p = Path(p)
    try:
        return p.relative_to(out_root).as_posix()
    except ValueError:
        return str(p)


def _preview(path: Path, rows_of: dict, evidence: list, limit: int) -> dict:
    """The first rows of a sample file with each row's proposed type (values: shown on this machine only)."""
    from src.converter.reader import iter_rows
    out, cols = [], set()
    for r, cells in iter_rows(path, 0, data_only=True):
        if r > limit:
            break
        vals = {}
        for c in cells:
            v = c.value
            if v is None or v == "":
                continue
            col = str(c.col)
            vals[col] = v.isoformat(sep=" ") if hasattr(v, "isoformat") else str(v)
            cols.add(col)
        t = rows_of.get(r)
        out.append({"row": r, "type": t[0] if t else "blank", "confidence": t[1] if t else "",
                    "evidence": evidence[t[2]] if t and t[2] < len(evidence) else "", "cells": vals})
    order = sorted(cols, key=lambda c: (len(c), c))
    return {"file": path.name, "columns": order, "rows": out}


def detail(out_root: Path, fid: str, specs_dir: Path | None = None, preview_rows: int = 80) -> dict:
    """Everything the Layout Builder page shows for one family (read-only). Cell values appear only in the
    preview, which is read from the sample file on this machine."""
    from src.converter.spec import SPECS_DIR, SpecError, index_all
    out_root = Path(out_root)
    con = connect(out_root / DB_NAME)
    try:
        row = con.execute("SELECT * FROM builder_family WHERE family = ?", (fid,)).fetchone()
        if row is None:
            return {"error": f"no family {fid!r}"}
        row = dict(row)
        hist = [dict(r) for r in con.execute("SELECT * FROM builder_history WHERE family = ? ORDER BY id", (fid,))]
        held = [dict(r) for r in con.execute("SELECT * FROM builder_held WHERE family = ? ORDER BY at", (fid,))]
    finally:
        con.close()
    for r in (row, *hist):
        r["reasons"] = json.loads(r.get("reasons") or "[]")
        r["samples"] = json.loads(r.get("samples") or "[]")
    for h in held:
        h["problems"] = json.loads(h.get("problems") or "[]")
        h.pop("pointer", None)
    res, rows_json = {}, {}
    if row.get("result"):
        rp = out_root / row["result"]
        try:
            res = json.loads(rp.read_text(encoding="utf-8"))
            if (rp.parent / "rows.json").is_file():
                rows_json = json.loads((rp.parent / "rows.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            res = {}
    fam = next((f for f in scan(out_root) if f.id == fid), None)
    feed = ((res.get("edl_resolution") or {}).get("feed"))
    out = {"family": row, "feed": feed, "edl": res.get("edl") or ({"name": row.get("edl"),
                                                                    "version": row.get("edl_version")}),
           "path": "rules", "history": hist, "held": held, "status": res.get("status")}
    # mapping, dropped, checks, unresolved (from the builder's result; no values)
    out["mapping"] = [{"column": m["column"], "source": source_words(m), "rule": chain_words(m.get("chain")),
                       "fill_down": m.get("fill_down") or "", "confidence": m.get("confidence"),
                       "evidence": m.get("evidence"), "chain_evidence": m.get("chain_evidence")}
                      for m in res.get("mapping") or []]
    out["dropped"] = [{"item": d.get("item"), "reason": d.get("reason")} for d in res.get("dropped") or []] + \
        [{"item": e.get("name") or e.get("label") or "rows", "reason": e.get("reason")} for e in res.get("excludes") or []]
    out["checks"] = [{"kind": c.get("kind"), "on": c.get("level") or ", ".join(c.get("columns") or []) or
                      " / ".join(x for x in (c.get("start"), c.get("end")) if x),
                      "source": ORIGIN.get(c.get("origin"), c.get("origin") or "layout"),
                      "tolerance": c.get("tolerance")} for c in res.get("checks") or []]
    unresolved = [{"what": u.get("what"), "item": u.get("column") or u.get("name") or "", "reason": u.get("reason")}
                  for u in res.get("unresolved") or []]
    unresolved += [{"what": "structure", "item": "", "reason": str(u)} for u in res.get("unsupported") or []]
    unresolved += [{"what": "file left out", "item": x["file"], "reason": "; ".join(map(str, x.get("problems") or []))}
                   for x in res.get("files_left_out") or []]
    out["unresolved"] = unresolved
    out["ai"] = {"active": False, "note": "AI repair (LB-7) is not active: nothing is sent anywhere.",
                 "would_ask": [f"{u['what']} {u['item']}: {u['reason']}".strip() for u in unresolved]}
    lc = res.get("layout_change")
    out["layout_change"] = {"label": lc["label"], **(lc.get("header") or {})} if lc else None
    # trial run per sample file, with the dry-run certificate of the written layout when there is one
    certs = {}
    if row.get("layout") and row.get("state") in ("proposed", "approved"):
        from src.batch.approve import latest_dry_run_certificates
        for src_name, (p, c) in latest_dry_run_certificates(out_root, row["layout"], row["layout_version"]).items():
            rp = p.with_name(p.name[: -len(".certificate.json")] + ".convert_report.json")
            certs[src_name] = {"certificate": _rel(out_root, p), "result": c.get("result"),
                               "report": _rel(out_root, rp) if rp.is_file() else None}
    trial = []
    for e in (res.get("test_run") or {}).get("files") or []:
        trial.append({"file": e["file"], "outcome": e["outcome"], "held": False,
                      "problems": [p.get("what") for p in e.get("problems") or []], **certs.get(e["file"], {})})
    seen = {t["file"] for t in trial}
    for h in held:
        if h["file"] not in seen:
            trial.append({"file": h["file"], "outcome": h["outcome"], "held": True,
                          "problems": [p.get("what") for p in h["problems"]], **certs.get(h["file"], {})})
            seen.add(h["file"])
    out["trial"] = trial
    out["revision"] = row.get("revision")
    out["revision_reason"] = row.get("revision_reason")
    if row.get("layout"):
        try:
            sp = index_all(Path(specs_dir or SPECS_DIR), tolerate_edl_mismatch=True).of(row["layout"],
                                                                                         row["layout_version"])
        except SpecError:
            sp = None
        if sp is not None:
            out["layout"] = {"name": sp.name, "version": sp.version, "status": sp.status,
                             "file": Path(sp.path).name, "ref": Path(sp.path).stem,
                             "revision": (sp.raw.get("drafted_by") or {}).get("revision"),
                             "revision_reason": (sp.raw.get("drafted_by") or {}).get("revision_reason")}
    # preview of the first sample file with each row's proposed type
    out["preview"] = None
    rows_by_file = rows_json.get("rows") or {}
    if fam is not None and rows_by_file:
        for rec in sorted(fam.records, key=lambda r: r.get("at") or ""):
            p = Path(rec.get("pointer") or "")
            if p.name in rows_by_file and p.is_file():
                rows_of = {x[0]: (x[1], x[2], x[3]) for x in rows_by_file[p.name]}
                out["preview"] = _preview(p, rows_of, rows_json.get("evidence") or [], preview_rows)
                break
    return out
