"""Layouts & EDL: read-only list of layouts and target formats per client, with approval, conversions and each
layout's rule book (per client; .md / .xlsx export without client values)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Report types", "How each client report is recognised and converted, and the output format it must meet.")



@st.cache_data(ttl=30, show_spinner="Building the rule book…")
def _rulebook(layout: str, client: str) -> dict:
    return td.rulebook(layout, client)


lays = td.layouts()
edls = td.edls()
names = sorted({c for lay in lays for c in lay["clients"]})
client = ui.client_filter(names, "lay_client")
STATUS = {"approved": "approved", "draft": "awaiting approval", "blocked": "blocked"}
for c in ([client] if client else names):
    st.subheader(c)
    mine = [lay for lay in lays if c in lay["clients"]]
    st.dataframe([{"Layout": lay["layout"], "Version": lay["version"],
                   "Status": STATUS.get(lay["status"], lay["status"]), "EDL": f"{lay['edl']} v{lay['edl_version']}",
                   "Approved by": lay["approved_by"] or "", "Approved on": lay["approved_on"] or "",
                   "Inherits": lay["inherits"] or ""} for lay in mine], hide_index=True, use_container_width=True)
    for lay in mine:
        with st.expander(f"{lay['layout']}: columns and conversions"):
            st.dataframe(lay["columns"], hide_index=True, use_container_width=True)
            for col in lay["columns"]:
                if col["conversion"].startswith("chain ") and ":" not in col["conversion"]:
                    st.caption(f"{col['conversion']}: {td.chain_steps(col['conversion'][6:])}")
        with st.expander(f"{lay['layout']}: rule book for {c}"):
            st.caption("Everything the converter and validator do with this report, in plain words: recognition, "
                       "row rules, Excel → EDL columns, conversions, dropped columns and rows with reasons, checks. "
                       "No client values (reference files, examples, value lists and mapping contents are left out).")
            book = _rulebook(lay["layout"], c)
            if book.get("error"):
                st.error(book["error"])
            else:
                st.markdown(f"**{book['title']}**")
                for sec, rows in book["sections"].items():
                    if len(rows) > 1:
                        st.markdown(f"**{sec}**")
                        st.dataframe([dict(zip(rows[0], r)) for r in rows[1:]], hide_index=True,
                                     use_container_width=True)
                if st.button("Prepare .md / .xlsx", key=f"rb_{lay['layout']}_{c}"):
                    st.session_state[f"rbf_{lay['layout']}_{c}"] = td.rulebook_files(lay["layout"], c)
                got = st.session_state.get(f"rbf_{lay['layout']}_{c}")
                if got and got.get("error"):
                    st.error(got["error"])
                for fname, data in sorted((got or {}).get("files", {}).items()):
                    st.download_button(f"Download {fname}", data, file_name=fname, key=f"dl_{fname}")
    for name, e in sorted(edls.items()):
        ident = e.get("identity") or {}
        if c in (ident.get("clients") or [ident.get("client")]):
            with st.expander(f"EDL {name} v{ident.get('version')} ({ident.get('status')})"):
                st.dataframe([{"Column": col["name"], "Type": col.get("type"), "Format": col.get("format", ""),
                               "Decimals": col.get("decimals", ""), "Rounding": col.get("rounding", ""),
                               "Case": col.get("case", ""), "Required": col.get("required", "")}
                              for col in e.get("columns", [])], hide_index=True, use_container_width=True)
