"""
Test organisation (Step 7).

Markers (registered in pytest.ini, assigned here so no test can be left unmarked):
- real_data : reads the local client files (Raw/, reference/, output/). Auto-skipped when they are absent.
              Set explicitly on the test or module; any test with a "client data ..." skip reason gets it too.
- synthetic : builds its own synthetic workbooks/CSVs/specs on disk (uses tmp_path); needs no client data.
- unit      : pure in-memory logic, no files written.
- slow      : takes more than a few seconds (see SLOW below; measured with --durations).

CI-safe suite (a machine with NO client data):  pytest -m "not real_data"
"""

from __future__ import annotations

import os

import pytest

# no background Layout Builder after the `cli run`s of the suite (subprocesses inherit it); the LB-5 tests turn it
# on explicitly where they test it
os.environ["LAYOUT_BUILDER_AFTER_RUN"] = "0"

from tests.data import has_raw

# test functions (name prefix) measured > ~3 s on the reference machine (pytest --durations=0)
SLOW = {
    "test_real_lifecycle", "test_real_parallel_equals_serial", "test_run_asks_for_approval_then_publishes",
    "test_run_without_terminal_or_with_no_prompt_never_asks", "test_run_prompt_no_answer_approves_nothing",
    "test_real_edl_version_bump_needs_reapproval_and_reprocesses_that_family",
    "test_timing_targets_and_inputs_unchanged", "test_f2_blocked_dry_run_parses_fully",
    "test_interrupted_run_recovers", "test_scale_", "test_redacted_report_has_no_names_or_ids",
    "test_real_files_pass_with_edl_conformance_and_identical_outputs", "test_convert_and_validate",
}
REAL_HINTS = ("client data", "certified outputs", "F2 files")


def pytest_collection_modifyitems(config, items):
    for item in items:
        reasons = " ".join(str(m.kwargs.get("reason", "")) for m in item.iter_markers("skipif"))
        if any(h in reasons for h in REAL_HINTS):
            item.add_marker(pytest.mark.real_data)
        if item.get_closest_marker("real_data"):
            if not has_raw():
                item.add_marker(pytest.mark.skip(reason="client data not present (real_data)"))
        elif "tmp_path" in getattr(item, "fixturenames", ()) or "tmp_path_factory" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.synthetic)
        else:
            item.add_marker(pytest.mark.unit)
        if getattr(item, "originalname", item.name).startswith(tuple(SLOW)) or item.get_closest_marker("slow"):
            item.add_marker(pytest.mark.slow)
