"""The converter and the validator must stay independent: neither may import the other."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"


def imports(pkg: str) -> list[tuple[str, str]]:
    out = []
    for p in (SRC / pkg).rglob("*.py"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                out += [(p.name, a.name) for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                out.append((p.name, node.module or ""))
    return out


@pytest.mark.parametrize("pkg, forbidden", [("validator", "converter"), ("converter", "validator")])
def test_no_cross_imports(pkg, forbidden):
    bad = [(f, m) for f, m in imports(pkg) if m.startswith(f"src.{forbidden}") or m == forbidden
           or m.startswith(f"{forbidden}.")]
    assert bad == [], f"src/{pkg} imports src/{forbidden}: {bad}"


def test_validator_does_not_import_profiler_or_publish():
    bad = [(f, m) for f, m in imports("validator") if m.startswith(("src.profiler", "src.publish", "src.cli"))]
    assert bad == []


def test_dashboard_reads_files_and_starts_the_cli_only():
    """The dashboard (src/dashboard) never imports converter, validator or batch code: it reads transform.db,
    the manifest, certificates and _ready.json, and starts work with `python -m src.cli` subprocesses."""
    bad = [(f, m) for f, m in imports("dashboard")
           if m.startswith(("src.converter", "src.validator", "src.batch", "src.cli", "src.edl", "src.publish"))
           or m.split(".")[0] in ("converter", "validator", "batch")]
    assert bad == []


@pytest.mark.parametrize("pkg", ["batch", "converter", "validator", "edl"])
def test_layout_builder_is_import_isolated(pkg):
    """src/builder (Layout Builder, LB-1) is never imported by the daily run's packages (wiring comes in LB-5)."""
    bad = [(f, m) for f, m in imports(pkg) if m.startswith("src.builder") or m.split(".")[0] == "builder"]
    assert bad == [], f"src/{pkg} imports src/builder: {bad}"
