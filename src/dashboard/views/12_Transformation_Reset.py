"""Reset: delete the transformation outputs of this workspace, so every input file is processed again."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Reset outputs", "Delete published output and run history, so that every file is processed again.")

if st.session_state.get("reset_done"):
    st.success(st.session_state.pop("reset_done"))

ws = td.workspace()
names = td.client_names()
scope = st.selectbox("What to reset", ["All clients", *names], key="reset_scope")
client = None if scope == "All clients" else scope
prev = td.reset_preview(client)
if prev.get("error"):
    st.error(prev["error"])
    st.stop()

with st.container(border=True):
    st.markdown(f"**Will be deleted** from `{ui.short(td.out_root())}` ({prev.get('files', 0)} file(s)):")
    if prev.get("paths"):
        st.markdown("\n".join(f"- `{p}`" for p in prev["paths"])
                    + (f"\n- {prev['manifest_lines']} line(s) of `manifest.jsonl`" if prev.get("manifest_lines")
                       else "") + "\n- run status rows in `transform.db`")
    else:
        st.caption("Nothing to delete: no outputs for this scope.")
    st.markdown("**Kept:** input files (Raw/, landing/), layouts, EDLs, mapping tables, `golden/` (the frozen "
                "samples of approvals) and the Audit history. Approved layouts stay approved.")

if not ws.get("demo"):
    st.warning(f"This is the **{ws.get('label', ws['name'])}** workspace: its published CSVs will be deleted and "
               "re-created by the next run.")
lk = td.lock()
if lk["held"]:
    st.warning(f"A run is active (run {lk.get('run_id')}); reset is possible when it has finished.")
by = st.text_input("Your name", value=st.session_state.get("who", ""), key="reset_by")
n = st.session_state.setdefault("reset_n", 0)          # new confirm box after each reset
confirm = st.text_input("Type RESET to confirm", key=f"reset_confirm_{n}")
ok = bool(prev.get("paths")) and bool(by.strip()) and confirm.strip() == "RESET" and not lk["held"]
if st.button(f"Reset {scope.lower() if client is None else client}", type="primary", disabled=not ok,
             key="reset_go"):
    res = td.reset(client, by.strip())
    st.cache_data.clear()
    if res["done"]:
        st.session_state["reset_done"] = (f"Reset done ({scope}). Every file of this scope is ready again: "
                                          "start it from Files.")
        st.session_state["reset_n"] = n + 1
        st.session_state.pop("last_run", None)
        st.rerun()
    else:
        st.error("Refused by `cli reset`:\n\n```\n" + res["out"][-1500:] + "\n```")
