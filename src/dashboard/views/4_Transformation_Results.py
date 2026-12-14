"""Results: published CSVs per client and report, preview, certificate summary, conversions, downloads."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Published output", "Files that passed every check, with their certificate and downloads.")

pub = td.published()
if not pub:
    st.info("Nothing published yet.")
    st.stop()
client = ui.client_filter(sorted({p["client"] for p in pub}), "res_client")
pub = [p for p in pub if client is None or p["client"] == client]
st.dataframe([{"Client": p["client"], "Report": p["report"], "CSV": Path(p["csv_rel"]).name, "Rows": p.get("rows"),
               "Exceptions": (p.get("exceptions") or {}).get("rows") or 0, "Certificate": p.get("certificate"), "Layout": f"{p.get('spec')} v{p.get('spec_version')}",
               "EDL": f"{p.get('edl')} v{p.get('edl_version')}", "Published": ui.when(p.get("at"))} for p in pub],
             hide_index=True, use_container_width=True)

choice = st.selectbox("Open a CSV", [p["csv_rel"] for p in pub], key="res_csv")
rec = next(p for p in pub if p["csv_rel"] == choice)
header, rows, total = td.csv_preview(choice, 50)
st.subheader(f"{Path(choice).name}")
st.caption(f"First {len(rows)} of {total} row(s) · from {rec.get('source_name')}")
st.dataframe([dict(zip(header, r)) for r in rows], hide_index=True, use_container_width=True)

scan = td.stored_scan(rec)
if scan and not scan.get("problem"):
    with st.expander(f"Issue scan (stored by run {rec.get('run_id')}): " + " · ".join(
            f"{k} {n}" for k, n in (scan.get("by_status") or {}).items())):
        src = {f["rel"]: f for f in ui.status().get("files", [])}.get(rec.get("source_rel"))
        same = src and src.get("sha256") == rec.get("sha256")
        shown = ui.fill_values(scan, src.get("path"), td.csv_by_cell(rec)) if same else scan
        st.caption("Made during the conversion and saved shape-only; " + (
            "the values are read from the source file on this machine." if same else
            "the source file is no longer as it was, so shapes are shown (A capital, a small letter, 9 digit)."))
        ui.scan_status_metrics(shown)
        rows = ui.scan_issue_rows(shown)
        if rows:
            st.dataframe(rows, hide_index=True, use_container_width=True, column_config=ui.SCAN_COLUMNS)
        else:
            st.success("No issues found in this file.")

cert = td.certificate_for(choice)
exc_rel = (rec.get("outputs") or {}).get("exceptions")
if exc_rel:
    n = (rec.get("exceptions") or {}).get("rows")
    st.warning(f"Published with exceptions: {n} row(s) were quarantined (left out of this CSV). The exceptions "
               "file lists each row, column, issue, the actual source value, the row's key fields and a suggested "
               "action. It is client data like the CSV and is shown here on this machine only.")
    st.dataframe(td.csv_rows(exc_rel), hide_index=True, use_container_width=True)
    st.download_button("Download exceptions", td.file_bytes(exc_rel), file_name=Path(exc_rel).name,
                       mime="text/csv", key="dl_exc")
d1, d2 = st.columns(2)
d1.download_button("Download CSV", td.file_bytes(choice), file_name=Path(choice).name, mime="text/csv",
                   key="dl_csv")
if cert:
    cert_rel = str(Path(choice).with_name(Path(choice).stem + ".certificate.json"))
    d2.download_button("Download certificate", td.file_bytes(cert_rel), file_name=Path(cert_rel).name,
                       mime="application/json", key="dl_cert")
    st.subheader(f"Certificate: {cert['result']}")
    st.dataframe([{"Check": c["name"], "Status": {"pass": "pass", "fail": "fail", "warn": "warn",
                                                  "not_applicable": "— n/a"}.get(c["status"], c["status"]),
                   "Failures": c.get("failure_count", 0), "Warnings": c.get("warning_count", 0)}
                  for c in cert["checks"]], hide_index=True, use_container_width=True)
    edl = next((c for c in cert["checks"] if c["name"] == "edl_conformance"), None)
    if edl and edl.get("details"):
        with st.expander("EDL check (output format)"):
            st.json(edl["details"], expanded=False)
    conv = next((c for c in cert["checks"] if c["name"] == "conversions"), None)
    if conv and conv["status"] != "not_applicable" and conv.get("details"):
        st.subheader("Conversions")
        st.caption("Per column: the Excel cell as it was → the value in the CSV, as shapes "
                   "(A capital, a small letter, 9 digit) unless the certificate shows values.")
        for col, d in conv["details"]["columns"].items():
            with st.expander(f"{col} · {d['from']} · {d['cells']} cell(s)"):
                st.dataframe([{"Step": s["step"], "Changed": s["changed"], "Unchanged": s["unchanged"],
                               "Unmapped": s.get("unmapped", ""), "Rounding": s.get("rounding", "")}
                              for s in d["steps"]], hide_index=True, use_container_width=True)
                st.dataframe([{"Cell": e["cell"], "Before (Excel)": e["before"], "After (CSV)": e["after"]}
                              for e in d.get("examples", [])], hide_index=True, use_container_width=True)
        for t, m in conv["details"].get("mappings", {}).items():
            st.caption(f"Mapping table {t} v{m['version']} · {m['rows']} rows · sha256 {m['sha256'][:12]}…")
