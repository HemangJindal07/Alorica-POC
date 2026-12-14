"""Demo controls (Demo workspace only): generate the synthetic demo, add files, via demo/make_demo.py."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Demo data", "Create and extend the synthetic demo. No client data is used.")

if not td.is_demo():
    st.info("Demo controls are available only in the Demo workspace (switch it in the sidebar).")
    st.stop()

ACTIONS = [
    ("demo_generate", "Generate / reset demo data",
     "Writes the demo clients, layouts (draft), EDL, chains, mapping table v1, workbooks and landing folders, and "
     "deletes demo/output (runs, approvals' golden samples, audit) and the mapping history."),
    ("demo_unmapped", "Add a file with an unknown Customer ID",
     "Adds a later Demo Client 1 file whose customer code is not in the mapping table: it fails until the "
     "code is mapped (Mappings page)."),
    ("demo_new_file", "Add a new valid file",
     "Adds a later Demo Client 2 file whose codes are all mapped: it shows up as ready on the Files page."),
    ("demo_exceptions", "Add Client 3 (quarantine exceptions)",
     "Adds Demo Client 3, whose EDL quarantines bad rows instead of failing the file (max 5 %): a clean golden "
     "file and a 40-row file with one blank and one unmapped customer ID. After its layout is approved, that "
     "file is published with 2 exceptions."),
    ("demo_formats", "Add Client 4 (own formats, per-file approval)",
     "Adds Demo Client 4, whose EDL wants whole amounts ($1,250.00 → 1250) and MM/DD/YYYY dates (11/25/2026 stays "
     "11/25/2026), while the other clients keep 2 decimals and YYYY-MM-DD: the format follows each client's EDL. Its "
     "EDL also asks for per-file cleansing approval: after its layout is approved, a run holds the file until an "
     "analyst approves its cleansing on the Cleansing page."),
]
lk = td.lock()
if lk["held"]:
    st.warning(f"A run is active (run {lk.get('run_id')}); wait for it before resetting.")
for key, label, what in ACTIONS:
    with st.container(border=True):
        c1, c2 = st.columns([1, 3])
        go = c1.button(label, key=key, type="primary" if key == "demo_generate" else "secondary",
                       disabled=lk["held"] and key == "demo_generate")
        c2.caption(what)
        if go:
            res = td.demo_action(key, ui.who())
            st.cache_data.clear()
            (st.success if res["code"] == 0 else st.error)(res["out"] or f"exit {res['code']}")
