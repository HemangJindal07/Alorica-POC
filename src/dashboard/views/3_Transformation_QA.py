"""QA: the quality-assurance result of every processed file (use case 7, UC7-1): PASS/FAIL, failed checks,
warnings, exceptions and release status; a QA summary in the use case's shape for any file, failed ones too."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Quality checks", "The result of every check made on a file before it is published.")

STATUS = {"pass": "pass", "fail": "fail", "warn": "warn", "not_applicable": "— n/a", "n/a": "— n/a",
          "info": "info", "not checked": "not checked"}
RESULT = {"PASSED": "PASSED", "FAILED": "FAILED", "NO CERTIFICATE": "no certificate"}
RELEASE = {"released": "released", "released with exceptions": "released with exceptions",
           "blocked (not released)": "blocked", "awaiting release": "awaiting release"}


@st.cache_data(ttl=3, show_spinner="Reading the QA results…")
def _list(out: str, specs: str) -> dict:
    return td.qa_list()


@st.cache_data(ttl=3, show_spinner="Building the QA summary…")
def _summary(rel: str, out: str, specs: str) -> dict:
    return td.qa_summary(rel)


key = (str(td.out_root()), str(td.specs_dir()))
data = _list(*key)
if data.get("error"):
    st.error(f"Could not read the QA results: {data['error']}")
rows = data["rows"]
if not rows:
    st.info("No processed file yet. Process files on the Files page first.")
    st.stop()

f1, f2 = st.columns(2)
with f1:
    client = ui.client_filter(sorted({r["client"] or "_unmapped" for r in rows}), "qa_client")
result = f2.selectbox("Result", ["All", "PASSED", "FAILED", "Awaiting release", "With exceptions"], key="qa_result")
keep = {"All": lambda r: True, "PASSED": lambda r: r["result"] == "PASSED",
        "FAILED": lambda r: r["result"] != "PASSED", "Awaiting release": lambda r: r["release"] == "awaiting release",
        "With exceptions": lambda r: r["exceptions"] > 0}[result]
rows = [r for r in rows if (client is None or (r["client"] or "_unmapped") == client) and keep(r)]

m = st.columns(5)
m[0].metric("Files", len(rows))
m[1].metric("PASSED", sum(r["result"] == "PASSED" for r in rows))
m[2].metric("FAILED", sum(r["result"] != "PASSED" for r in rows))
m[3].metric("Awaiting release", sum(r["release"] == "awaiting release" for r in rows))
m[4].metric("With exceptions", sum(r["exceptions"] > 0 for r in rows))
if not rows:
    st.info("No file matches the filter.")
    st.stop()

st.dataframe([{"Client": r["client"], "File": r["source_name"], "Run": r["run_id"], "QA": RESULT.get(r["result"],
               r["result"]), "Failed checks": ", ".join(r["failed_checks"]), "Warnings": r["warnings"],
               "Exceptions": r["exceptions"], "Release": RELEASE.get(r["release"], r["release"]),
               "Processed": ui.when(r["at"])} for r in rows], hide_index=True, use_container_width=True)

pick = st.selectbox("QA detail", [r["source_rel"] for r in rows], key="qa_pick",
                    format_func=lambda rel: next(f"{r['client']} · {r['source_name']} · "
                                                 f"{r['result']}" for r in rows if r["source_rel"] == rel))
s = _summary(pick, *key)
if s.get("error"):
    st.error(f"Could not build the QA summary: {s['error']}")
    st.stop()

st.subheader(f"QA summary · {s['source_name']}")
st.caption(f"Client {s['client']} · run {s['run_id']} ({ui.when(s['at'])}) · layout {s['spec']} v{s['spec_version']} · "
           f"EDL {s['edl']} v{s['edl_version']}")
box = {"PASSED": st.success, "FAILED": st.error}.get(s["result"], st.warning)
box(f"Validation status: {s['result']} · Release: {s['release']}"
    + (f" · failed checks: {', '.join(s['failed_checks'])}" if s["failed_checks"] else "")
    + (f" · {s['exceptions']} row(s) quarantined" if s["exceptions"] else ""))
st.dataframe([{"Validation rule": r["rule"], "Result": r["result"], "Status": STATUS.get(r["status"], r["status"])}
              for r in s["summary"]], hide_index=True, use_container_width=True)

d1, d2 = st.columns(2)
stem = Path(s["source_name"] or "file").stem
d1.download_button("Download QA summary (.md)", s.get("markdown", ""), file_name=f"{stem}.qa.md",
                   mime="text/markdown", key="qa_dl_md")
if d2.button("Prepare QA summary (.xlsx)", key="qa_xlsx_go"):
    st.session_state["qa_xlsx"] = (pick, td.qa_xlsx(pick))
xl = st.session_state.get("qa_xlsx")
if xl and xl[0] == pick and xl[1]:
    d2.download_button("Download QA summary (.xlsx)", xl[1], file_name=f"{stem}.qa.xlsx", key="qa_dl_xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
st.caption("The downloads are shape-only: counts, check names and positions, no source values.")

# ---- Re-run QA (UC7-2): validate again on the existing outputs, no conversion
st.subheader("Re-run QA")
done = st.session_state.pop("qa_rerun_done", None)
if done and done[0] == pick:
    r = done[1]
    if r.get("ok"):
        (st.success if r["result"] == "PASSED" else st.error)(
            f"QA re-run by {done[2]}: {r['result']} (was {r.get('previous') or 'no certificate'}). Certificate "
            f"version v{r['version']} written" + (f"; failed checks {', '.join(r['failed_checks'])}"
                                                  if r.get("failed_checks") else "") + ".")
    else:
        st.error("QA re-run refused: " + "; ".join(r.get("reasons") or ["unknown reason"]))
st.caption("Runs the validator again on this file's existing outputs (CSV, source map, row ledger, exceptions), "
           "without converting it again. Writes a new certificate version and an audit row.")
vers = s.get("certificate_versions") or []
if vers:
    st.dataframe([{"Version": f"v{v['version']}", "Result": RESULT.get(v["result"], v["result"]),
                   "Written": ui.when(v["at"]), "File": Path(v["file"]).name} for v in reversed(vers)],
                 hide_index=True, use_container_width=True)
lk = td.lock()
pre = td.qa_rerun_check(pick)
why = list(pre.get("reasons") or [])
if lk["held"]:
    why.append(f"a run is active (run {lk.get('run_id')})")
if why:
    st.warning("Re-run QA is not available: " + "; ".join(dict.fromkeys(why)))
if st.button("Re-run QA", key="qa_rerun", disabled=bool(why)):
    with st.spinner("Validating the existing outputs…"):
        res = td.qa_rerun(pick, ui.who())
    st.session_state["qa_rerun_done"] = (pick, res, ui.who())
    st.cache_data.clear()
    st.rerun()

if s["result"] != "PASSED":
    rec = td.latest_record(pick)
    reason = td.reason_md(rec) if rec else None
    if reason:
        with st.expander("Why it failed (reason)", expanded=True):
            st.markdown(re.sub(r"(?m)^(#{1,3}) ", lambda mm: "#" * (len(mm.group(1)) + 3) + " ", reason))

st.subheader("Certificate checks")
if s["checks"]:
    st.dataframe([{"Check": c["check"], "Status": STATUS.get(c["status"], c["status"]), "Failures": c["failures"],
                   "Warnings": c["warnings"]} for c in s["checks"]], hide_index=True, use_container_width=True,
                 height=36 * (len(s["checks"]) + 1) + 3)
else:
    st.info("No certificate: the file stopped before validation.")

if s["cells"]:
    st.subheader("Failing cells")
    st.caption("Where each failure is and what is wrong (row, column, cell). Values are shown as shapes.")
    st.dataframe(s["cells"], hide_index=True, use_container_width=True)

exc = (s.get("files") or {}).get("exceptions")
if exc:
    st.subheader(f"Exceptions ({s['exceptions']} quarantined row(s))")
    st.caption("Rows left out of the CSV, with the actual source value, the row's key fields and a suggested action. "
               "Client data: shown on this machine only.")
    st.dataframe(td.csv_rows(exc), hide_index=True, use_container_width=True)
    st.download_button("Download exceptions", td.file_bytes(exc), file_name=Path(exc).name, mime="text/csv",
                       key="qa_dl_exc")
