"""
Files page (home), navigation, display names and the no-emoji rule, on the synthetic demo generated into tmp.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.test_dashboard_transform import _frames, _text, _wait_for_run, env, page  # noqa: F401 (env: fixture)
from tests.test_transform_status import _approve_in_place, _make_demo

DASH = Path(__file__).resolve().parent.parent / "src" / "dashboard"
sys.path.insert(0, str(DASH))
EMOJI = re.compile("[⌀-⏿☀-➿\U0001F000-\U0001FAFF⬀-⯿ℹ▶️]")


@pytest.fixture(autouse=True)
def _keep_main(monkeypatch):
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])     # AppTest leaves __main__ changed


def _clear():
    from streamlit import cache_data
    cache_data.clear()


def _process(out: Path) -> AppTest:
    """Press the Process button, wait for the run, return the page after it."""
    _clear()
    at = page("Files").run()
    assert not at.exception, at.exception
    at.button(key="files_go").click().run()
    run_id = at.session_state["last_run"]
    _wait_for_run(out, run_id)
    _clear()
    at.run()
    assert not at.exception, at.exception
    return at


def _rows(at: AppTest) -> dict[str, dict]:
    return {r["File"]: r for r in _frames(at)[0].to_dict("records")}


def test_no_emoji_in_the_dashboard():
    bad = [f"{p.name}:{i}" for p in DASH.rglob("*.py")
           for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if EMOJI.search(line)]
    assert bad == []


def test_no_outside_resources_in_the_dashboard():
    """Fonts and styles are served from this machine."""
    bad = [p.name for p in DASH.rglob("*.py") if re.search(r"url\(['\"]?https?:", p.read_text(encoding="utf-8"))]
    assert bad == []


@pytest.mark.synthetic
def test_files_from_ready_to_held_to_published(env):  # noqa: F811
    demo, out = env
    _clear()
    at = page("Files").run()
    assert not at.exception, at.exception
    rows = _rows(at)
    assert {r["Status"] for r in rows.values()} == {"Ready"} and len(rows) == 2
    assert {r["Detail"] for r in rows.values()} == {"Report type awaits approval: it will be checked, not published"}
    assert at.button(key="files_go").label == "Process 2 ready files"
    at = _process(out)                                                         # draft layouts: held
    assert {(r["Status"], r["Detail"]) for r in _rows(at).values()} == {
        ("On hold", "Checks done, report type awaits approval")}
    assert "2 on hold" in _text(at) and "2 need attention" in _text(at)
    assert at.button(key="files_go").disabled
    _approve_in_place(demo)
    at = _process(out)
    assert {(r["Status"], r["Detail"]) for r in _rows(at).values()} == {("Published", "All checks passed")}
    assert "2 published" in _text(at)


@pytest.mark.synthetic
def test_a_failed_file_names_the_real_problem(env):  # noqa: F811
    demo, out = env
    _approve_in_place(demo)
    _make_demo(demo.parent, "--unmapped")
    _approve_in_place(demo)
    at = _process(out)
    row = _rows(at)["Demo_Orders_Report_20260116.xlsx"]
    assert row["Status"] == "Not published" and row["Detail"].startswith("1 value has no mapping")
    assert _frames(at)[0].iloc[0]["File"] == "Demo_Orders_Report_20260116.xlsx"       # needs a person: first
    import transform_data as td
    f = next(f for f in td.file_rows(td.status()["files"]) if f["state"] == "failed")
    steps = dict(td.journey(f, f["rec"]))
    assert steps["Recognised"] == "done" and "stopped" in (steps["Converted"], steps["Checked"])
    assert steps["Published"] == "todo"
    [p] = [p for p in td.problems(f["rec"]) if "mapping" in p["title"]]
    assert p["action"]
    assert td.reason_json({**f["rec"], "run_id": "another-run"}) is None       # never another run's reason
    # the filter shows only that file
    at.segmented_control(key="files_view").set_value("attention").run()
    assert list(_rows(at)) == ["Demo_Orders_Report_20260116.xlsx"]


@pytest.mark.synthetic
def test_files_page_waits_while_another_run_is_active(env):  # noqa: F811
    import os
    import time
    _, out = env
    out.mkdir(parents=True, exist_ok=True)
    (out / ".run.lock").write_text(json.dumps({"host": os.uname().nodename, "pid": os.getpid(),
                                               "run_id": "other-run", "started": time.time()}))
    _clear()
    at = page("Files").run()
    assert not at.exception, at.exception
    assert at.button(key="files_go").disabled and not _frames(at)


def test_display_names():
    import transform_data as td
    assert td.layout_label("nice_agent_schedules") == "Agent schedules (NICE)"
    assert td.layout_label("demo_orders_report") == "Demo orders report"       # not listed: made from the identifier
    assert td.client_label("centene") == "Centene" and td.layout_label(None) == "Not recognised"


@pytest.mark.synthetic
def test_navigation_opens_on_files(env):  # noqa: F811
    _clear()
    at = AppTest.from_file(str(DASH / "app.py"), default_timeout=120).run()
    assert not at.exception, at.exception
    assert at.button(key="files_go").label == "Process 2 ready files"
