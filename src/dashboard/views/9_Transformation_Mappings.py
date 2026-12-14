"""Mappings: values with no mapping in failed files; add rows (saved as a NEW table version); retry the files."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Value mappings", "Translate client values that are not known yet. Each change is saved as a new version.")

tables = td.mapping_tables()
if not tables:
    st.info("No conversion chain in this workspace uses a mapping table.")
    st.stop()

unmapped = td.unmapped_values()
st.subheader("Values with no mapping")
if unmapped:
    st.dataframe([{"Table": u["table"], "Client": u["client"], "Value": u["value"], "Column": u["column"],
                   "Table version": u["table_version"], "Cells": ", ".join(u["cells"][:6]),
                   "Files": ", ".join(Path(f).name for f in u["files"])} for u in unmapped],
                 hide_index=True, use_container_width=True)
else:
    st.success("No failed or held file is missing a mapping.")

st.subheader("Add mapping rows")
names = sorted(tables)
default = names.index(unmapped[0]["table"]) if unmapped and unmapped[0]["table"] in names else 0
table = st.selectbox("Mapping table", names, index=default, key="map_table")
info = tables[table]
st.caption(f"Version {info['version']} · {len(info['rows'])} rows · key normalisation "
           f"{info['key'] or 'none'} · used by {', '.join(info['used_by'])}")

todo = [u for u in unmapped if u["table"] == table]
filled, problems = [], []
for i, u in enumerate(todo):
    v = st.text_input(f"Mapped value for '{u['value']}' ({u['client']}, column {u['column']})", key=f"map_v_{i}")
    if v.strip():
        filled.append((u["value"], v.strip()))
c1, c2 = st.columns(2)
xk = c1.text_input("Other source value (optional)", key="map_xk")
xv = c2.text_input("Its mapped value", key="map_xv")
if xk.strip() and xv.strip():
    filled.append((xk.strip(), xv.strip()))
elif xk.strip() or xv.strip():
    problems.append("give both the other source value and its mapped value")

by = st.text_input("Your name", value=st.session_state.get("who", ""), key="map_by")
keys = [k for k, _ in filled]
if len(keys) != len(set(keys)):
    problems.append("the same source value is given twice")
for p in problems:
    st.warning(p)
st.caption("The CLI checks again: no empty values, no duplicate keys, and no key already in the table after "
           "the table's key normalisation.")
can = bool(filled) and bool(by.strip()) and not problems
if st.button(f"Save as {table} v{(info['version'] or 0) + 1}", type="primary", disabled=not can, key="map_save"):
    res = td.mapping_add(table, filled, by.strip())
    st.cache_data.clear()
    if res["code"] == 0:
        st.session_state["map_saved"] = res["info"]
        for i in range(len(todo)):
            st.session_state.pop(f"map_v_{i}", None)
        st.rerun()
    else:
        st.error("Refused by `cli mapping-add`:\n\n```\n" + res["out"][-1500:] + "\n```")

saved = st.session_state.get("map_saved")
if saved:
    st.success(f"Saved {saved['table']} v{saved['to_version']} ({saved['added']} row(s) added by {saved['by']}). "
               f"Version {saved['from_version']} is kept as `{saved['previous_file']}`.")
    ready = [f for f in ui.status().get("files", []) if f["state"] == "ready" and "conversion" in (f.get("why") or "")]
    if ready:
        st.markdown("**Affected files, ready again:**")
        st.dataframe([{"Client": f["client"], "File": f["name"], "Why": f["why"]} for f in ready], hide_index=True,
                     use_container_width=True)
        lk = td.lock()
        if st.button(f"Retry affected files ({len(ready)})", disabled=lk["held"], key="map_retry"):
            r = td.start_run(only=[f["rel"] for f in ready], who=ui.who(), action="retry")
            if r["started"]:
                st.session_state["last_run"] = r["run_id"]
                st.session_state.pop("map_saved", None)
                st.success(f"Run {r['run_id']} started for {len(ready)} file(s). Follow it on the Files page.")
            else:
                st.warning(r["reason"].capitalize() + ".")
    else:
        st.caption("No file is waiting on this table.")

if info["history"]:
    with st.expander(f"History of {table}"):
        st.dataframe([{"When": h["at"], "Who": h["by"], "From": f"v{h['from_version']}", "To": f"v{h['to_version']}",
                       "Rows added": h["added"], "Kept as": h["previous_file"]} for h in reversed(info["history"])],
                     hide_index=True, use_container_width=True)
