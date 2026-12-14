"""Publish gate: an approved spec publishes only when the certificate is PASSED; staging is left empty."""

import yaml

import src.publish as publish
from src.converter.spec import SPECS_DIR, load_spec
from tests.test_engine_synthetic import happy_f3


def approved_f3(tmp_path):
    d = yaml.safe_load((SPECS_DIR / "nice_agent_schedules.yaml").read_text(encoding="utf-8"))
    d["status"] = "approved"
    edl = yaml.safe_load((SPECS_DIR.parent / "edl" / f"{d['edl']}.yaml").read_text(encoding="utf-8"))
    d["approval"] = {"approved_by": "Test Approver", "approved_on": "2026-12-02",
                     "edl_version": edl["identity"]["version"]}
    p = tmp_path / "specs" / "nice_agent_schedules.yaml"
    p.parent.mkdir()
    p.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    return load_spec(p)


def test_publishes_when_passed(tmp_path):
    spec = approved_f3(tmp_path)
    x = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    out = publish.convert_and_validate(x, spec=spec, dry_run=False, out_root=tmp_path / "out", run_id="p")
    assert out.certificate["result"] == "PASSED" and out.certificate["spec"]["status"] == "approved"
    names = sorted(p.name for p in out.published_dir.iterdir())
    assert names == ["Centene_Schedules_20260101.certificate.json", "Centene_Schedules_20260101.convert_report.json",
                     "Centene_Schedules_20260101.csv", "Centene_Schedules_20260101.rowledger.csv",
                     "Centene_Schedules_20260101.scan.json", "Centene_Schedules_20260101.sourcemap.csv"]
    assert not [p for p in (tmp_path / "out" / ".staging").rglob("*") if p.is_file()]


def test_not_published_when_failed(tmp_path, monkeypatch):
    spec = approved_f3(tmp_path)
    x = happy_f3(tmp_path / "Centene_Schedules_20260101.xlsx")
    real = publish.validate

    def failing(*a, **kw):
        cert = real(*a, **kw)
        cert["result"] = "FAILED"
        return cert
    monkeypatch.setattr(publish, "validate", failing)
    out = publish.convert_and_validate(x, spec=spec, dry_run=False, out_root=tmp_path / "out", run_id="p")
    assert out.published_dir is None and out.failed_dir.parts[-4] == "failed"
    published = tmp_path / "out" / out.failed_dir.parts[-3] / out.failed_dir.parts[-2]
    assert not published.exists() or not any(published.iterdir())
    assert (out.failed_dir / "Centene_Schedules_20260101.csv").exists()
