"""Run: start `cli run` for a client or selected files, as a separate process (the run lock still applies)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Run", "Start a transformation run. It runs in its own process with --no-prompt: approvals are "
                "never given from here.")

data = ui.status()
lk = td.lock()
if lk["held"]:
    st.warning(f"A run is already active (run {lk.get('run_id')}). Its progress is shown below.")

client = ui.client_filter(sorted(data.get("sources", {})), "run_client")
ready = [f for f in data.get("files", []) if f["state"] == "ready" and (client is None or f["client"] == client)]
labels = {f"{f['client']} · {f['name']}": f["rel"] for f in ready}
picked = st.multiselect("Files (leave empty for every ready file)", list(labels), key="run_files")
dry = st.checkbox("Dry run (convert and validate, never publish)", key="run_dry")
st.caption(f"{len(ready)} ready file(s)" + (f" for {client}" if client else ""))

if st.button("Run transformation", type="primary", disabled=lk["held"], key="run_go"):
    res = td.start_run(client=client, only=[labels[p] for p in picked], dry_run=dry, who=ui.who())
    if res["started"]:
        st.session_state["last_run"] = res["run_id"]
        st.success(f"Run {res['run_id']} started.")
    else:
        st.warning(res["reason"].capitalize() + ".")



@st.fragment(run_every=2)
def live() -> None:
    """Progress of the run started here, on this page (every 2 s); the page refreshes once when it ends."""
    st.subheader("Progress")
    state = ui.progress_panel(show_log=True)
    if state == "running":
        st.session_state["run_live"] = True
    elif st.session_state.pop("run_live", False):
        st.cache_data.clear()
        st.rerun()                      # re-enable the Run button, refresh the ready list


if st.session_state.get("last_run") or lk["held"]:      # a run started here, or one already active
    st.divider()
    live()
