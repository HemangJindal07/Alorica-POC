"""Issue scan (read-only): per output column, what in a file needs cleansing and which conversion step fixes it."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Source scan", "What needs correcting in a source file, and which rule corrects it. Nothing is changed.")

files = [f for f in ui.status().get("files", []) if f.get("layout") and f.get("path")]
if not files:
    st.info("No input file with a recognised layout in this workspace.")
    st.stop()
client = ui.client_filter(sorted({f["client"] for f in files if f.get("client")}), "scan_client")
files = [f for f in files if client is None or f["client"] == client]
labels = {f"{f['client']} · {f['name']} · {f['state']}": f for f in files}
pick = st.selectbox("File", list(labels), key="scan_file")
f = labels[pick]
st.caption(f"Layout {f['layout']} ({f.get('layout_status')}) · `{f['rel']}`")

rep = ui.scan_report(f, again_key="scan_again")
if rep.get("error"):
    st.error("The scan could not run:\n\n```\n" + rep["error"] + "\n```")
    st.stop()
if rep.get("problem"):
    st.warning(rep["problem"].capitalize() + ".")
    st.stop()

tot = rep.get("totals") or {}
st.markdown(f"**{rep['data_rows']} data rows** · conversion as it stands: **{rep.get('conversion')}**")
ui.scan_status_metrics(rep)
if tot:
    cols = st.columns(min(len(tot), 4))
    names = {i["kind"]: i["label"] for c in rep["columns"] for i in c["issues"]}
    for n, (k, v) in enumerate(tot.items()):
        cols[n % len(cols)].metric(names.get(k, k), v)
else:
    st.success("No issues found in this file.")

rows = ui.scan_issue_rows(rep)
if rows:
    st.subheader("Issues per column")
    st.dataframe(rows, hide_index=True, use_container_width=True, column_config=ui.SCAN_COLUMNS)

dates = [(c["column"], c["date_formats"]) for c in rep["columns"] if c.get("date_formats")]
if dates:
    st.subheader("Date formats found")
    st.dataframe([{"Column": col, "Format": k, "Values": n} for col, fm in dates for k, n in fm.items()],
                 hide_index=True, use_container_width=True)

with st.expander("Conversion chain per column"):
    st.dataframe([{"Column": c["column"], "Required": "yes" if c["required"] else "",
                   "Chain": " → ".join(c["chain"]) if c["chain"] else "none (written as is)",
                   "Non-empty": f"{c['non_empty']}/{c['rows']}"} for c in rep["columns"]],
                 hide_index=True, use_container_width=True)
if rep.get("conversion_errors"):
    st.info(f"As it stands the conversion reports {rep['conversion_errors']} error(s); first: "
            f"{rep['first_errors'][0]}")
