"""Failures: failed, held and needs-layout files with their plain-English reason; retry one file."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Problems", "Files that were not published, what is wrong with each, and what to do next.")

items = td.attention()
if not items:
    st.success("Nothing needs attention.")
    st.stop()
LABEL = {"failed": "failed", "needs_layout": "needs layout", "awaiting_approval": "awaiting approval",
         "blocked": "blocked", "awaiting_cleansing_approval": "awaiting cleansing approval"}
client = ui.client_filter(sorted({i.get("client") or "_unmapped" for i in items}), "fail_client")
items = [i for i in items if client is None or (i.get("client") or "_unmapped") == client]
st.dataframe([{"Client": i.get("client"), "File": i.get("source_name"), "Outcome": LABEL.get(i["status"], i["status"]),
               "Layout": i.get("spec") or "", "Reason": (i.get("reason") or "")[:140], "Run": i.get("run_id")}
              for i in items], hide_index=True, use_container_width=True)

pick = st.selectbox("Details", [i["source_rel"] for i in items], key="fail_pick",
                    format_func=lambda r: next(f"{i.get('client')} · {i.get('source_name')}" for i in items
                                               if i["source_rel"] == r))
item = next(i for i in items if i["source_rel"] == pick)
if item.get("reason_md"):
    with st.container(border=True):
        # reason.md headings one size down from page headings (# -> ####)
        st.markdown(re.sub(r"(?m)^(#{1,3}) ", lambda m: "#" * (len(m.group(1)) + 3) + " ", item["reason_md"]))
else:
    st.info(item.get("reason") or "No reason recorded.")

state = {f["rel"]: f for f in ui.status(item.get("client")).get("files", [])}.get(pick)
changed = bool(state and state["state"] == "ready")
st.caption("Retry runs only this file. " + (f"Something changed ({state['why']}), so it will be processed again."
                                            if changed else "Nothing changed since: tick Force to process it anyway."))
force = st.checkbox("Force (nothing changed)", disabled=changed, key="fail_force")
lk = td.lock()
if lk["held"]:
    st.warning(f"A run is already active (run {lk.get('run_id')}).")
if st.button("Retry", type="primary", disabled=lk["held"] or not (changed or force), key="fail_retry"):
    res = td.start_run(client=item.get("client"), only=[pick], force=force and not changed, who=ui.who(),
                       action="retry")
    if res["started"]:
        st.session_state["last_run"] = res["run_id"]
        st.success(f"Retry started: run {res['run_id']}. Follow it on the Files page.")
        ui.open_page("views/0_Transformation_Files.py", "Open Files (live progress)")
    else:
        st.warning(res["reason"].capitalize() + ".")
