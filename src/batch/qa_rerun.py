"""
Re-run QA (use case 7, UC7-2): validate a processed file again on its EXISTING outputs, without converting it again.

The validator runs on the source workbook and the outputs already written (CSV, source map, row ledger, convert
report, exceptions), wherever they are (published folder, failed/, awaiting_cleansing/). The result is a new
certificate version: `<stem>.certificate.v<N>.json` (the first re-run also keeps the original as v1), and
`<stem>.certificate.json` is always the latest. The manifest is not changed: it records runs, not QA re-runs.

Refused (nothing is validated, the refusal is audited) when:
- the file has no processed outcome, or an output the convert report names is missing;
- the source file is missing or its SHA-256 differs from the one the outputs were made from (run the file again);
- the layout, its EDL or a conversion chain / mapping table changed since (run the file again);
- a run holds the lock.
Every re-run is audited `qa_rerun` (who, file, certificate version, result, previous result).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import shutil
from pathlib import Path

from src.batch import qa
from src.batch.runner import RunLocked, acquire_lock
from src.batch.status_db import record_audit


class QaRerunRefused(Exception):
    pass


def check(out_root: Path, source_rel: str, source_path: Path | None, specs: dict | None) -> tuple[dict | None, list[str]]:
    """(record, reasons the re-run is refused); no reasons = it may run. Read-only (the lock is checked by `rerun`)."""
    rec = qa.record(out_root, source_rel)
    if rec is None:
        return None, [f"{source_rel} has no processed outcome"]
    why = []
    p = qa.paths(out_root, rec)
    rep = qa._json(p["report"])
    if rep is None:
        why.append("the convert report is missing")
    else:
        adir = p["report"].parent
        need = [(rep.get("rowledger") or {}).get("file")]
        if rep.get("output"):
            need += [rep["output"].get("csv"), rep["output"].get("sourcemap")]
        need.append((rep.get("exceptions") or {}).get("file"))
        missing = [n for n in need if n and not (adir / n).is_file()]
        if missing:
            why.append(f"output(s) missing: {', '.join(missing)}")
    if source_path is None or not Path(source_path).is_file():
        why.append("the source file is no longer in the input folder")
    else:
        if hashlib.sha256(Path(source_path).read_bytes()).hexdigest() != rec.get("sha256"):
            why.append("the source file changed since its outputs were made; run the file again")
    if specs is not None and rec.get("spec"):
        cur = specs.of(rec["spec"], rec.get("spec_version")) if hasattr(specs, "of") else specs.get(rec["spec"])
        now = (cur.version, cur.edl.version if cur.edl else None, cur.conversion_fingerprint) if cur else None
        then = (rec.get("spec_version"), rec.get("edl_version"), rec.get("conversions_sha"))
        if now != then:
            why.append(f"layout {rec['spec']} (or its EDL, chains or mapping tables) changed since; run the file again")
    return rec, why


def rerun(out_root: Path, source_rel: str, by: str, source_path: Path | None, specs: dict | None,
          workspace: str | None = None) -> dict:
    """Validate the file again on its existing outputs; returns {result, previous, version, certificate}."""
    from src.validator.checks import validate

    out = Path(out_root)
    by = (by or "").strip()
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-qa"
    try:
        rec, why = check(out, source_rel, source_path, specs)
        if why:
            raise QaRerunRefused("; ".join(why))
        try:
            lock = acquire_lock(out, run_id)
        except RunLocked as exc:
            raise QaRerunRefused(f"a run is active ({exc}); re-run QA when it has finished") from exc
    except QaRerunRefused as exc:
        record_audit(out, by, "qa_rerun", workspace, source_rel, {"reason": str(exc)}, "refused")
        raise
    try:
        p = qa.paths(out, rec)
        cert_path, report = p["certificate"], p["report"]
        old = qa._json(cert_path) if cert_path else None
        if cert_path and not qa.cert_versions(cert_path):          # keep the run's own certificate as v1
            shutil.copy2(cert_path, cert_path.with_name(cert_path.name.replace(".certificate.json",
                                                                               ".certificate.v1.json")))
        cert = validate(Path(source_path), report)
        new_path = Path(cert.pop("_path"))
        n = len(qa.cert_versions(new_path)) + 1
        ver = new_path.with_name(new_path.name.replace(".certificate.json", f".certificate.v{n}.json"))
        shutil.copy2(new_path, ver)
        res = {"result": cert["result"], "previous": (old or {}).get("result"), "version": n,
               "certificate": str(new_path.relative_to(out)), "version_file": str(ver.relative_to(out)),
               "failed_checks": [c["name"] for c in cert["checks"] if c["status"] == "fail"]}
        record_audit(out, by, "qa_rerun", workspace, source_rel,
                     {"version": n, "previous": res["previous"], "run_id": rec.get("run_id"),
                      "failed_checks": res["failed_checks"]}, cert["result"])
        return res
    finally:
        lock.unlink(missing_ok=True)

