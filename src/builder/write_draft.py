"""
Write a PROPOSED Layout Builder draft into the layouts folder (Layout Builder LB-4). Never approves.

A draft is proposed when its test run found no layout problem on any sample file (src/builder/testrun.py). It is
written as

    config/specs/<client>_<feed>.yaml            the layout, status draft, approval empty, drafted_by {path: rules...}
    config/builder/<name>/v<N>/                  the builder's result.json (+ form.json, rows.json): row types,
                                                 mapping, chains, checks, test run per sample file (no cell values)

A layout change (same client, feed and EDL as an existing layout, other fingerprint; to_form.find_layout_change)
becomes a NEW VERSION of the same layout: <name>.v<N>.yaml next to the earlier version(s). The versions coexist,
each matched by its own fingerprint, until a person retires the old one (cli layout-retire / dashboard).

After writing, the layout is dry-run on every sample file into the output folder (output_root/dryrun/<run>/), with
certificates, so that the approver can review it and approve it by sample (src/batch/approve.py) at once.

The builder can never write an approved layout: the document is checked to be status draft with an empty approval
before and after it is written (WriteRefused otherwise).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

import yaml

from src.ai.compile_spec import slug, to_yaml
from src.batch.status_db import os_user

ROOT = Path(__file__).resolve().parents[2]


class WriteRefused(Exception):
    pass


def ensure_never_approved(doc: dict) -> None:
    """The one guard every builder write goes through."""
    appr = doc.get("approval") or {}
    if doc.get("status") != "draft" or appr.get("approved_by") or appr.get("approved_on") or \
            set(appr) - {"approved_by", "approved_on"}:
        raise WriteRefused("the Layout Builder writes drafts only (status draft, empty approval); approval is a "
                           "person's action (cli approve / dashboard)")


def _text(doc: dict) -> str:
    text = to_yaml(doc)
    # the approval as ONE line, the form `cli approve` edits
    text, n = re.subn(r"(?m)^approval:\n  approved_by: null\n  approved_on: null\n",
                      "approval: {approved_by: null, approved_on: null}\n", text, count=1)
    if n != 1:
        raise WriteRefused("could not write the approval line")
    return text


def _existing(specs_dir: Path, name: str) -> list[tuple[Path, dict]]:
    out = []
    for p in sorted(specs_dir.glob("*.yaml")):
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if d.get("name") == name:
            out.append((p, d))
    return out


def replaceable(path: Path, fingerprint: dict) -> dict:
    """The builder's own earlier draft of the same family, which a rebuild may replace: status draft, empty
    approval, drafted by the rules path, same fingerprint. Anything else -> WriteRefused."""
    try:
        old = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise WriteRefused(f"{path}: cannot read the earlier draft ({exc})") from exc
    ensure_never_approved(old)
    if (old.get("drafted_by") or {}).get("path") != "rules":
        raise WriteRefused(f"{Path(path).name} was not drafted by the Layout Builder; never replaced")
    if old.get("fingerprint") != fingerprint:
        raise WriteRefused(f"{Path(path).name} is another family (other fingerprint); never replaced")
    return old


def _atomic_write(path: Path, text: str) -> None:
    """Write next to the target under a name no layout glob matches, then rename: a run reading the layouts
    folder sees the old file or the new one, never half of one."""
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_draft(r, files: list[Path], *, specs_dir: Path | None = None, builder_dir: Path | None = None,
                out_root: Path | None = None, by: str | None = None, run_id: str | None = None,
                replace: Path | None = None, revision_reason: str | None = None) -> dict:
    """r: a to_form.DraftResult with its test run attached (result['proposed']). Returns what was written.
    replace: the builder's own unapproved draft of the same family (background rebuild after a new sample file or
    a new EDL version, or a held file that showed a layout problem): rewritten in place, same name and version, as
    the next revision (drafted_by.revision, revision_reason); its earlier builder result is kept aside."""
    from src.builder.testrun import test_run
    from src.converter.spec import SpecError, load_spec

    specs_dir = Path(specs_dir or ROOT / "config" / "specs")
    builder_dir = Path(builder_dir or specs_dir.parent / "builder")
    res = r.result
    if r.status != "drafted" or r.spec_path is None:
        raise WriteRefused(f"nothing to write: the draft is {r.status}")
    if not res.get("test_run"):
        raise WriteRefused("the draft has no test run; it is proposed only after a test run on all sample files")
    if not res.get("proposed"):
        raise WriteRefused(f"the draft is not proposed: {res['test_run']['why']}")
    doc = yaml.safe_load(r.spec_path.read_text(encoding="utf-8"))
    client, feed = doc["clients"][0], doc["feeds"][0]["name"]
    lc = res.get("layout_change")
    old_doc = replaceable(replace, doc.get("fingerprint")) if replace else None
    if old_doc is not None:
        name, version = old_doc["name"], int(old_doc.get("version") or 1)
        if lc and lc["vs"] == name and int(lc["vs_version"]) >= version:
            raise WriteRefused(f"{lc['label']}: cannot replace {name} v{version} with a change of a later version")
    elif lc and Path(lc["vs_file"]).resolve().parent == specs_dir.resolve():
        name, version = lc["vs"], int(lc["vs_version"]) + 1
        others = _existing(specs_dir, name)
        if any(int(d.get("version") or 0) >= version for _, d in others):
            raise WriteRefused(f"{name} already has a version {version} or later; draft again against it")
    else:
        if lc:
            raise WriteRefused(f"{lc['label']}: the earlier version is not in {specs_dir}; write that one first")
        name, version = slug(f"{client}_{feed}"), 1
        if _existing(specs_dir, name):
            raise WriteRefused(f"a layout {name} exists already in {specs_dir}, and this family is not a layout "
                               "change of it (same fingerprint)")
    if old_doc is not None:
        path = Path(replace)
    else:
        path = specs_dir / (f"{name}.yaml" if version == 1 and not (specs_dir / f"{name}.yaml").exists()
                            else f"{name}.v{version}.yaml")
        if path.exists():
            raise WriteRefused(f"{path} exists; never overwritten")
    bdir = builder_dir / name / f"v{version}"
    if bdir.exists():
        if old_doc is None:
            raise WriteRefused(f"{bdir} exists; never overwritten")
        bdir.rename(bdir.with_name(f"v{version}.replaced-{dt.datetime.now():%Y%m%d-%H%M%S-%f}"))
    result_rel = (bdir / "result.json").resolve()
    result_rel = result_rel.relative_to(ROOT).as_posix() if ROOT in result_rel.parents else str(result_rel)
    doc.update(name=name, version=version, status="draft", approval={"approved_by": None, "approved_on": None})
    tr = res["test_run"]
    doc["drafted_by"] = {
        "path": "rules", "by": by or os_user(), "at": dt.datetime.now().isoformat(timespec="seconds"),
        "edl": doc["edl"], "edl_version": int(res["edl"]["version"]),
        "samples": list(res.get("basis_files") or res.get("files") or []),
        "left_out": [x["file"] for x in res.get("files_left_out") or []],
        "result": result_rel, "layout_change": lc["label"] if lc else None,
        "test_run": {e["file"]: e["outcome"] for e in tr["files"]},
        "revision": int((old_doc.get("drafted_by") or {}).get("revision") or 1) + 1 if old_doc is not None else 1,
        "revision_reason": (revision_reason or "rebuilt") if old_doc is not None else None}
    if lc:
        h = lc["header"]
        doc["notes"] = [n for n in doc.get("notes", []) if not n.startswith("layout change vs")]
        doc["notes"].append(f"{lc['label']}: headings added {[x['label'] for x in h['added']]}, removed "
                            f"{[x['label'] for x in h['removed']]}, renamed "
                            f"{[(x['from'], x['to']) for x in h['renamed']]}.")
    ensure_never_approved(doc)
    text = "# Drafted by the Layout Builder rules path (status draft): review and approve on the dashboard.\n" + \
        _text(doc)
    # check the text as a layout BEFORE it is in the layouts folder, then put it there in one rename
    check = path.with_name(f".{path.name}.check-{os.getpid()}")
    check.write_text(text, encoding="utf-8")
    try:
        spec = load_spec(check)
        ensure_never_approved(spec.raw)
    except (SpecError, WriteRefused) as exc:
        raise WriteRefused(f"the written layout does not load: {exc}") from exc
    finally:
        check.unlink(missing_ok=True)
    if old_doc is not None:
        ensure_never_approved(replaceable(path, doc.get("fingerprint")))     # still the builder's draft
    _atomic_write(path, text)
    bdir.mkdir(parents=True)
    for f in ("result.json", "form.json", "rows.json"):
        if (r.out / f).is_file():
            shutil.copy2(r.out / f, bdir / f)
    # dry run of the written layout on every sample file, with certificates, for the approver
    written = {"spec": path, "name": name, "version": version, "builder_dir": bdir, "replaced": old_doc is not None,
               "revision": doc["drafted_by"]["revision"]}
    if out_root is not None:
        rid = run_id or f"builder-{name}-v{version}-{dt.datetime.now():%Y%m%d-%H%M%S}"
        tr2 = test_run(path, files, Path(out_root), [], res.get("files_left_out"), run_id=rid,
                       write_certificates=True)
        written["dry_run"] = {"run_id": rid, "outcomes": {e["file"]: e["outcome"] for e in tr2["files"]}}
        full = json.loads((bdir / "result.json").read_text(encoding="utf-8"))
        full["written"] = {"spec": path.name, "name": name, "version": version, "dry_run": written["dry_run"]}
        (bdir / "result.json").write_text(json.dumps(full, indent=1, ensure_ascii=False, default=str) + "\n",
                                          encoding="utf-8")
    return written
