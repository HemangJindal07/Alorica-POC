"""Completed: files handed to the next stage (the _ready.json index of every report folder)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Completed", "Files ready for the next stage, from each report folder's _ready.json.")

idx = td.ready_indexes()
if not idx:
    st.info("No hand-off index yet (written after a run publishes).")
    st.stop()
client = ui.client_filter(sorted({i["client"] for i in idx}), "done_client")
for i in idx:
    if client and i["client"] != client:
        continue
    st.subheader(f"{i['client']} · {i['report']}")
    st.caption(f"{i['_path']} · updated {ui.when(i['updated_at'])} by run {i['run_id']}")
    st.dataframe([{"CSV": f["csv"], "Rows": f["rows"], "Certificate": f["certificate"],
                   "Layout": f"{f['spec']} v{f['spec_version']}", "EDL": f"{f['edl']} v{f['edl_version']}",
                   "Source": f["source_file"], "CSV sha256": f["csv_sha256"][:16] + "…",
                   "Published": ui.when(f["published_at"])} for f in i["files"]],
                 hide_index=True, use_container_width=True)
