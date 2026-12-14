"""
Approve a draft spec.

Approval is allowed only when, for EVERY golden reference listed in the spec, the latest dry-run
certificate (under output_root/dryrun/) is PASSED and its reference_match check passed (IDENTICAL,
or identical apart from the reference's declared trailing empty rows), produced with this exact spec
version while it was still a draft.

On approval:
- only the `status:` and `approval:` lines of the spec file change (approval records the EDL version it
  covers); nothing else is edited and the version is not bumped;
- the golden sample is frozen in output_root/golden/<spec>/v<version>-edl<edl version>/: the CSV, source map,
  row ledger, convert report and certificate of each golden reference, plus approval.json.

A spec must be linked to an EDL template to be approved. Re-approval is the same command: it is allowed when
the approval is stale (the EDL version changed, or the approval predates the EDL link).

Approval by SAMPLE (role sample; LB-4) when the layout lists no golden reference - the same rule for Layout Builder
drafts and hand-written layouts. Over the latest dry run of THIS layout version (while a draft) of every sample file:
  - at least one sample file fully PASSED (certificate PASSED, no problem of any class, EDL conformance pass);
  - no layout problem on any sample file (classes as in src/builder/testrun.py);
  - data and file problems are allowed and listed in approval.json (and file problems from the builder's result);
  - the approver is named and confirmed "I have reviewed the output" (--reviewed / the dashboard tick);
  - an EDL with status inferred is allowed for the POC with a clear warning (production: confirmed EDL required).
The passing sample files are frozen as the golden sample, as for golden references.

The spec is named by its file stem (<name> or <name>.v<N> for a later version of the same layout), or by its name
when exactly one version of that name awaits approval.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
from pathlib import Path

import yaml

from src.converter.spec import load_spec


class ApprovalRefused(Exception):
    pass


def latest_dry_run_certificates(out_root: Path, spec_name: str, version: int | None = None
                                ) -> dict[str, tuple[Path, dict]]:
    """source file name -> (certificate path, certificate) of the most recent dry run (of that version, if given)."""
    best: dict[str, tuple[float, Path, dict]] = {}
    for p in (out_root / "dryrun").rglob("*.certificate.json"):
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if c.get("spec", {}).get("name") != spec_name:
            continue
        if version is not None and c.get("spec", {}).get("version") != version:
            continue
        key = c["source"]["file"]
        m = p.stat().st_mtime
        if key not in best or m > best[key][0]:
            best[key] = (m, p, c)
    return {k: (v[1], v[2]) for k, v in best.items()}


def resolve_spec_file(ref: str, specs_dir: Path) -> Path:
    """<ref>.yaml, else the one version named <ref> that awaits approval (draft)."""
    p = specs_dir / f"{ref}.yaml"
    if p.is_file():
        return p
    hits = []
    for q in sorted(specs_dir.glob("*.yaml")):
        try:
            d = yaml.safe_load(q.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if d.get("name") == ref and d.get("status") in ("draft", "approved"):
            hits.append((q, d))
    drafts = [q for q, d in hits if d.get("status") == "draft"]
    if len(drafts) == 1:
        return drafts[0]
    if not hits:
        raise ApprovalRefused(f"no layout {ref!r} in {specs_dir}")
    raise ApprovalRefused(f"several versions of {ref!r}: name the file ({', '.join(q.stem for q, _ in hits)})")


def sample_review(spec, out_root: Path) -> dict:
    """The approval-by-sample evidence: one entry per sample file of the latest dry run of this version."""
    from src.batch.classify import classify, outcome_of
    kinds = {c["name"]: c["kind"] for c in spec.raw.get("checks") or []}
    files, problems, warnings = [], [], []
    for src_name, (p, c) in sorted(latest_dry_run_certificates(out_root, spec.name, spec.version).items()):
        if c["spec"].get("status") != "draft":
            continue
        rp = p.with_name(p.name[: -len(".certificate.json")] + ".convert_report.json")
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rep = {}
        _, probs = classify(rep, c, rp, kinds)
        edl_ok = any(x["name"] == "edl_conformance" and x["status"] in ("pass", "warn") for x in c["checks"])
        edl_v = c["spec"].get("edl_version") == (spec.edl.version if spec.edl else None)
        outcome = outcome_of(probs)
        full = outcome == "pass" and c["result"] == "PASSED" and edl_ok and edl_v
        files.append({"source": src_name, "certificate": p, "cert": c, "outcome": outcome, "passed": full,
                      "problems": probs, "edl_conformance": "pass" if edl_ok else "fail",
                      "edl_version_current": edl_v})
    result = (spec.raw.get("drafted_by") or {}).get("result")
    left_out = []
    if result:
        try:
            tr = json.loads((Path(__file__).resolve().parents[2] / result).read_text(encoding="utf-8")).get("test_run")
            left_out = [e["file"] for e in (tr or {}).get("files", []) if e.get("outcome") == "file problem"]
        except (OSError, ValueError):
            warnings.append(f"the builder result {result} is missing")
    if not files:
        problems.append("no dry run of this layout version yet (run the transformation, or draft it with "
                        "layout-draft --write, which dry-runs every sample)")
    lay = [f["source"] for f in files if f["outcome"] == "layout problem"]
    if lay:
        problems.append(f"layout problem(s) on {lay}: the layout must be fixed first")
    if files and not any(f["passed"] for f in files):
        problems.append("no sample file fully PASSED (certificate PASSED, no problem, EDL conformance pass, current "
                        "EDL version)")
    if spec.edl is not None and (spec.edl.doc.get("identity") or {}).get("status") != "confirmed":
        warnings.append(f"EDL {spec.edl.name} v{spec.edl.version} is {spec.edl.doc['identity'].get('status')} "
                        "(not confirmed by the client): allowed for the POC; production needs a confirmed EDL")
    return {"files": files, "problems": problems, "warnings": warnings, "left_out": left_out}


def approve(spec_name: str, by: str, specs_dir: Path, out_root: Path, today: str | None = None,
            via: str | None = None, reviewed: bool = False) -> dict:
    path = resolve_spec_file(spec_name, specs_dir)
    spec = load_spec(path)                              # strict: a spec that does not match its EDL is invalid
    spec_name = spec.name
    if spec.status != "draft":
        raise ApprovalRefused(f"{spec_name} is {spec.status}; only a draft spec (or one whose approval is stale) "
                              "can be approved")
    if spec.edl is None:
        raise ApprovalRefused(f"{spec_name} is not linked to an EDL template (add `edl: <name>`); approval covers "
                              "the spec together with the client's target CSV contract")
    if not by.strip():
        raise ApprovalRefused("--by must name the approver")
    golden = [f for f in spec.raw["references"]["files"] if f["role"] == "golden"]
    if not golden:
        return _approve_by_sample(spec, path, by, out_root, today, via, reviewed)
    certs = latest_dry_run_certificates(out_root, spec_name, spec.version)
    problems, chosen = [], []
    for g in golden:
        hit = certs.get(g["source"])
        if hit is None:
            problems.append(f"{g['source']}: no dry-run certificate found under {out_root / 'dryrun'}")
            continue
        p, c = hit
        rm = next((x for x in c["checks"] if x["name"] == "reference_match"), {})
        if c["result"] != "PASSED":
            problems.append(f"{g['source']}: latest certificate is {c['result']} ({p})")
        elif rm.get("status") != "pass" or not str(rm.get("details", {}).get("summary", "")).startswith("IDENTICAL"):
            problems.append(f"{g['source']}: reference_match is not IDENTICAL ({rm.get('status')})")
        elif c["spec"].get("edl_version") != spec.edl.version or not any(
                x["name"] == "edl_conformance" and x["status"] in ("pass", "warn") for x in c["checks"]):
            problems.append(f"{g['source']}: certificate has no passing edl_conformance for EDL {spec.edl.name} "
                            f"v{spec.edl.version}; run a dry run first ({p})")
        elif (c["spec"]["version"], c["spec"]["status"]) != (spec.version, "draft"):
            problems.append(f"{g['source']}: certificate is for v{c['spec']['version']} ({c['spec']['status']}), "
                            f"spec is v{spec.version}")
        else:
            chosen.append((g, p, c))
    if problems:
        raise ApprovalRefused("approval refused:\n  - " + "\n  - ".join(problems))

    today = today or dt.date.today().isoformat()
    text = path.read_text(encoding="utf-8")
    new, n1 = re.subn(r"(?m)^status: (draft|approved)\b", "status: approved", text, count=1)
    new, n2 = re.subn(r"(?m)^approval: \{[^\n]*\}$",
                      f"approval: {{approved_by: {json.dumps(by)}, approved_on: '{today}', "
                      f"edl_version: {spec.edl.version}" + (f", via: {json.dumps(via)}" if via else "") + "}",
                      new, count=1)
    if (n1, n2) != (1, 1):
        raise ApprovalRefused("could not find the one-line 'status:' and 'approval: {...}' lines; edit refused")
    golden_dir = out_root / "golden" / spec_name / f"v{spec.version}-edl{spec.edl.version}"
    if golden_dir.exists():
        raise ApprovalRefused(f"{golden_dir} already exists; golden samples are never overwritten")
    golden_dir.mkdir(parents=True)
    frozen = []
    for g, p, c in chosen:
        d = p.parent
        stem = p.name[: -len(".certificate.json")]
        for name in (f"{stem}.csv", f"{stem}.sourcemap.csv", f"{stem}.rowledger.csv",
                     f"{stem}.convert_report.json", p.name):
            if (d / name).exists():
                shutil.copy2(d / name, golden_dir / name)
        frozen.append({"source": g["source"], "reference": g["reference"], "certificate": p.name,
                       "csv_sha256": c["artifacts"]["csv"]["sha256"]})
    path.write_text(new, encoding="utf-8")
    load_spec(path)                                     # must still validate
    info = {"spec": spec_name, "version": spec.version, "approved_by": by, "approved_on": today,
            "edl": spec.edl.name, "edl_version": spec.edl.version, "via": via, "replaces_approval": spec.status_note or None,
            "golden_dir": golden_dir.relative_to(out_root).as_posix(),
            "spec_sha256": hashlib.sha256(new.encode()).hexdigest(), "golden": frozen}
    (golden_dir / "approval.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return info


def _set_approval(path: Path, by: str, today: str, edl_version: int, via: str | None, extra: str = "") -> str:
    text = path.read_text(encoding="utf-8")
    new, n1 = re.subn(r"(?m)^status: (draft|approved)\b", "status: approved", text, count=1)
    new, n2 = re.subn(r"(?m)^approval: \{[^\n]*\}$",
                      f"approval: {{approved_by: {json.dumps(by)}, approved_on: '{today}', edl_version: {edl_version}"
                      + (f", via: {json.dumps(via)}" if via else "") + extra + "}", new, count=1)
    if (n1, n2) != (1, 1):
        raise ApprovalRefused("could not find the one-line 'status:' and 'approval: {...}' lines; edit refused")
    return new


def _approve_by_sample(spec, path: Path, by: str, out_root: Path, today: str | None, via: str | None,
                       reviewed: bool) -> dict:
    if not reviewed:
        raise ApprovalRefused("approval by sample (no golden reference): confirm 'I have reviewed the output' "
                              "(--reviewed, or the tick on the dashboard)")
    rv = sample_review(spec, out_root)
    if rv["problems"]:
        raise ApprovalRefused("approval refused:\n  - " + "\n  - ".join(rv["problems"]))
    today = today or dt.date.today().isoformat()
    new = _set_approval(path, by, today, spec.edl.version, via, ", role: sample, reviewed: true")
    golden_dir = out_root / "golden" / spec.name / f"v{spec.version}-edl{spec.edl.version}"
    if golden_dir.exists():
        raise ApprovalRefused(f"{golden_dir} already exists; golden samples are never overwritten")
    golden_dir.mkdir(parents=True)
    frozen = []
    for f in rv["files"]:
        if not f["passed"]:
            continue
        p, c = f["certificate"], f["cert"]
        stem = p.name[: -len(".certificate.json")]
        for name in (f"{stem}.csv", f"{stem}.sourcemap.csv", f"{stem}.rowledger.csv", f"{stem}.exceptions.csv",
                     f"{stem}.convert_report.json", p.name):
            if (p.parent / name).exists():
                shutil.copy2(p.parent / name, golden_dir / name)
        frozen.append({"source": f["source"], "reference": None, "certificate": p.name,
                       "csv_sha256": c["artifacts"]["csv"]["sha256"]})
    path.write_text(new, encoding="utf-8")
    load_spec(path)                                     # must still validate
    info = {"spec": spec.name, "version": spec.version, "file": path.name, "role": "sample", "reviewed": True,
            "approved_by": by, "approved_on": today, "edl": spec.edl.name, "edl_version": spec.edl.version,
            "edl_status": (spec.edl.doc.get("identity") or {}).get("status"), "via": via,
            "replaces_approval": spec.status_note or None,
            "golden_dir": golden_dir.relative_to(out_root).as_posix(),
            "spec_sha256": hashlib.sha256(new.encode()).hexdigest(), "golden": frozen,
            "samples": [{"source": f["source"], "outcome": f["outcome"], "passed": f["passed"],
                         "problems": f["problems"]} for f in rv["files"]],
            "files_left_out": rv["left_out"], "warnings": rv["warnings"]}
    (golden_dir / "approval.json").write_text(json.dumps(info, indent=2, default=str) + "\n", encoding="utf-8")
    return info


class RetireRefused(Exception):
    pass


def retire(ref: str, by: str, specs_dir: Path, reason: str = "", today: str | None = None) -> dict:
    """A person retires one version of a layout (a layout change left two versions side by side): it then matches
    no file and never runs. Only a version with another, newer version of the same layout that is not retired.
    Only the `status:` line changes and a `retired: {...}` line is added; the caller records the audit row."""
    if not by.strip():
        raise RetireRefused("--by must name the person who retires the layout version")
    path = specs_dir / f"{ref}.yaml"
    if not path.is_file():
        raise RetireRefused(f"no layout file {ref}.yaml in {specs_dir} (name the file, e.g. <layout> or <layout>.v2)")
    spec = load_spec(path, tolerate_edl_mismatch=True)
    if spec.status == "retired":
        raise RetireRefused(f"{ref} is already retired")
    newer = []
    for q in sorted(specs_dir.glob("*.yaml")):
        d = yaml.safe_load(q.read_text(encoding="utf-8")) or {}
        if q != path and d.get("name") == spec.name and int(d.get("version") or 0) > spec.version \
                and d.get("status") != "retired":
            newer.append(int(d["version"]))
    if not newer:
        raise RetireRefused(f"{spec.name} v{spec.version} has no newer version; retiring it would leave its files "
                            "without a layout")
    today = today or dt.date.today().isoformat()
    text = path.read_text(encoding="utf-8")
    new, n1 = re.subn(r"(?m)^status: (draft|approved|blocked)\b.*$", "status: retired", text, count=1)
    line = (f"retired: {{by: {json.dumps(by)}, \"on\": '{today}'" + (f", reason: {json.dumps(reason)}" if reason else "")
            + f", replaced_by_version: {max(newer)}}}")
    new, n2 = re.subn(r"(?m)^(approval: \{[^\n]*\})$", lambda m: m.group(1) + "\n" + line, new, count=1)
    if (n1, n2) != (1, 1):
        raise RetireRefused("could not find the one-line 'status:' and 'approval: {...}' lines; edit refused")
    path.write_text(new, encoding="utf-8")
    try:
        load_spec(path, tolerate_edl_mismatch=True)
    except Exception:
        path.write_text(text, encoding="utf-8")
        raise
    return {"layout": spec.name, "version": spec.version, "file": path.name, "was": spec.file_status,
            "retired_by": by, "retired_on": today, "reason": reason, "replaced_by_version": max(newer)}
