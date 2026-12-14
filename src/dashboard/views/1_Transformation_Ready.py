"""Ready: files in the configured input source that are ready for transformation, per client."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # flat imports, as app.py

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Ready", "Files in the configured input source, with the report type recognised and whether a run "
                  "would process them. Read-only.")

data = ui.status()
if data.get("error"):
    st.error(f"Could not read the status: {data['error']}")
client = ui.client_filter(sorted(data.get("sources", {})), "ready_client")
files = [f for f in data.get("files", []) if client is None or f["client"] == client]

STATE = {"ready": "ready", "running": "running", "done": "done", "failed": "failed",
         "held": "held", "copying": "copying"}
c1, c2, c3, c4 = st.columns(4)
c1.metric("Ready", sum(f["state"] == "ready" for f in files))
c2.metric("Done", sum(f["state"] == "done" for f in files))
c3.metric("Held", sum(f["state"] == "held" for f in files))
c4.metric("Failed", sum(f["state"] == "failed" for f in files))

# Layout Builder (LB-5): one status line until its own page (LB-6)
bs = td.builder_status()
LABEL = {"queued": "queued", "building": "building", "proposed": "proposed (see Approve)",
         "needs_engineer": "need an engineer", "no_edl": "no EDL", "approved": "approved"}
parts = [f"{bs['counts'][k]} {LABEL[k]}" for k in td.BUILDER_STATES if bs["counts"].get(k)]
line = ("working now" if bs["working"] else "idle") + (" · " + ", ".join(parts) if parts else
                                                       " · no report family needs a layout")
if bs["last"]:
    line += f" · last build {ui.when(bs['last'])}"
b1, b2 = st.columns([5, 1])
b1.caption(f"Layout Builder: {line}")
ui.open_page("views/15_Transformation_Layout_Builder.py", "Open the Layout Builder")
if b2.button("Build now", key="builder_start", disabled=bs["working"],
             help="Draft layouts for report families that need one (also starts after every run)"):
    r = td.start_builder(ui.who())
    (st.success if r["started"] else st.warning)("Layout Builder started" if r["started"] else r["reason"])
waiting = [f for f in bs["families"] if f["state"] in ("needs_engineer", "no_edl")]
if waiting:
    with st.expander(f"Report families the builder could not draft ({len(waiting)})"):
        for f in waiting:
            st.markdown(f"**{f['client']}** · {f.get('title') or f['fingerprint']} · {LABEL[f['state']]}")
            for r in f["reasons"][:6]:
                st.caption(f"- {r}")

show_all = st.toggle("Show files that are not ready too", value=True, key="ready_all")
for name, src in sorted(data.get("sources", {}).items()):
    if client and name != client:
        continue
    mine = [f for f in files if f["client"] == name and (show_all or f["state"] == "ready")]
    st.subheader(name)
    st.caption(f"Source: {src}")
    if not mine:
        st.info("No files.")
        continue
    st.dataframe(
        [{"File": f["name"], "State": STATE.get(f["state"], f["state"]), "Why": f["why"],
          "Report type (layout)": f.get("layout") or "—", "Layout status": f.get("layout_status") or "—",
          "Size": ui.size(f.get("size")), "Received": ui.when(f.get("received"))} for f in mine],
        hide_index=True, use_container_width=True)
for n in data.get("notes", []):
    st.caption(f"Note: {n}")
