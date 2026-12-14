"""The sidebar: only the navigation entries in app.py, with clear labels, in the agreed order; no auto-listed pages."""

import ast
from pathlib import Path

DASH = Path(__file__).resolve().parent.parent / "src" / "dashboard"

ORDER = {
    "Ingestion": ["Data acquisition"],
    "Transformation": ["Ready", "Run", "Progress", "QA", "Results", "Cleansing", "Failures", "Mappings", "Completed",
                       "Approve", "Layout Builder", "Layouts & EDL", "Issue scan", "Audit", "Demo controls", "Reset"],
}


def _nav() -> dict[str, list[tuple[str, str]]]:
    """{section: [(script, label)]} from the `pages = {...}` literal in app.py."""
    tree = ast.parse((DASH / "app.py").read_text(encoding="utf-8"))
    pages = next(n.value for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "pages")
    out = {}
    for k, v in zip(pages.keys, pages.values):
        rows = []
        for call in v.elts:
            name = call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id
            kw = {x.arg: x.value for x in call.keywords}
            if name == "page":
                rows.append((f"views/{call.args[0].value}.py", call.args[1].value))
            else:
                rows.append((call.args[0].value, kw["title"].value))
        out[k.value] = rows
    return out


def test_sections_labels_and_order():
    nav = _nav()
    assert {s: [lab for _, lab in rows] for s, rows in nav.items()} == ORDER


def test_no_auto_listed_pages_and_every_script_listed_once():
    assert not (DASH / "pages").exists(), "a pages/ folder makes Streamlit list its scripts as stray entries"
    listed = [p for rows in _nav().values() for p, _ in rows]
    assert len(listed) == len(set(listed))
    views = {f"views/{p.name}" for p in (DASH / "views").glob("*.py")}
    assert views == {p for p in listed if p.startswith("views/")}
    for p in listed:
        assert (DASH / p).is_file(), p
