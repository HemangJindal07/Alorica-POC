"""
CLI on synthetic files (Step 7): convert, validate, compare, run (with the approval prompt), approve, edl-export,
profile. Everything is written under tmp_path (PROJECT_ROOT is pointed there); no client data, no Ollama.
"""

from __future__ import annotations

import builtins
import io
import sys

import pytest

from src import cli
from tests.spec_util import draft_copies
from tests.test_batch import copy_specs, f3_file
from tests.test_engine_synthetic import happy_f3


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)          # default output/ and docs/ go to tmp
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "clients.yaml").write_text(
        (cli.SETTINGS_PATH.parent / "clients.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path


def _spec(name="nice_agent_schedules"):
    return str(draft_copies() / f"{name}.yaml")


def test_convert_validate_compare(proj, capsys):
    x = happy_f3(proj / "Centene_Schedules_20260101.xlsx")
    assert cli.main(["convert", str(x), "--spec", _spec(), "--dry-run", "--run-id", "c"]) == 0
    csv = next((proj / "output" / "dryrun" / "c").rglob("Centene_Schedules_20260101.csv"))
    assert "OK" in capsys.readouterr().out
    assert cli.main(["validate", str(x), str(csv)]) == 0
    assert "certificate: PASSED" in capsys.readouterr().out
    assert cli.main(["validate", str(x)]) == 2
    assert cli.main(["compare", str(csv), str(csv)]) == 0 and "IDENTICAL" in capsys.readouterr().out
    other = proj / "other.csv"; other.write_bytes(csv.read_bytes() + b"x\r\n")
    assert cli.main(["compare", str(csv), str(other)]) == 1
    assert cli.main(["convert", str(x), "--spec", _spec(), "--dry-run", "--validate", "--run-id", "v"]) == 0
    assert "certificate: PASSED" in capsys.readouterr().out


def test_convert_refuses_draft_without_dry_run(proj, capsys):
    x = happy_f3(proj / "Centene_Schedules_20260101.xlsx")
    assert cli.main(["convert", str(x), "--spec", _spec()]) == 2
    assert "REFUSED" in capsys.readouterr().out


def test_run_prompt_refusal_and_no(proj, tmp_path, monkeypatch, capsys):
    root = tmp_path / "in" / "Centene_Schedules_Raw_20260101"
    root.mkdir(parents=True)
    f3_file(root / "Centene_Schedules_20260101.xlsx", 101)
    specs = copy_specs(tmp_path)
    answers = iter(["y", "Test Approver"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    code = cli.main(["run", str(tmp_path / "in"), "--specs", str(specs), "--out", str(tmp_path / "out"),
                     "--settle", "0", "--workers", "1"])
    out = capsys.readouterr().out
    assert "Specs awaiting approval" in out and "EDL: centene_agent_schedules v2" in out
    assert "REFUSED: approval refused" in out                  # synthetic files are not the golden references
    assert code == 3
    assert "status: draft" in (specs / "nice_agent_schedules.yaml").read_text()


def test_run_refuses_output_inside_input(proj, tmp_path, capsys):
    (tmp_path / "in").mkdir()
    assert cli.main(["run", str(tmp_path / "in"), "--out", str(tmp_path / "in" / "out"), "--settle", "0"]) == 2
    assert "REFUSED" in capsys.readouterr().out


def test_approve_and_edl_export(proj, tmp_path, capsys):
    specs = copy_specs(tmp_path)
    assert cli.main(["approve", "nice_agent_schedules", "--by", "X", "--specs", str(specs),
                     "--out", str(tmp_path / "out")]) == 1
    assert "no dry-run certificate" in capsys.readouterr().out
    assert cli.main(["edl-export", "centene_agent_schedules", "--out", str(tmp_path / "edl")]) == 0
    assert (tmp_path / "edl" / "centene_agent_schedules.md").exists()
    assert cli.main(["edl-export", "no_such_template"]) == 1


def test_profile_synthetic(proj, tmp_path, capsys):
    d = tmp_path / "in"; d.mkdir()
    happy_f3(d / "Centene_Schedules_20260101.xlsx")
    assert cli.main(["profile", str(d), "--out", str(tmp_path / "prof"), "--workers", "1"]) == 0
    assert "Profiled 1 file(s)" in capsys.readouterr().out and (tmp_path / "prof" / "profile.md").exists()
    assert cli.main(["profile", str(tmp_path / "missing")]) == 1
