"""Cleansing (use case 6): one page from the issues of a file to a reviewed, cleaned CSV.

1 files with issues · 2 issue scan · 3 proposed corrections · 4 apply · 5 before -> after · 6 exceptions ·
7 confirm cleansing complete (audited) and downloads. Values are shown on this machine only.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Cleansing", "Review the corrections made to a file, value by value, and confirm them.")

PUBLISHED = ("published", "published_with_exceptions")
OUTCOME = {"published": "published", "published_with_exceptions": "published with exceptions",
           "failed": "failed", "awaiting_approval": "awaiting approval (dry run)", "blocked": "blocked",
           "awaiting_cleansing_approval": "awaiting cleansing approval",
           "needs_layout": "needs layout"}


# --------------------------------------------------------------------------- 1. files with issues

st.subheader("1. Files with issues")
files = [f for f in ui.status().get("files", []) if f.get("layout") and f.get("path")]
if not files:
    st.info("No input file with a recognised layout in this workspace.")
    st.stop()
client = ui.client_filter(sorted({f["client"] for f in files if f.get("client")}), "cl_client")
files = [f for f in files if client is None or f["client"] == client]
reviews = td.cleansing_reviews()
if st.button(f"Scan all {len(files)} file(s)" + (f" of {client}" if client else ""), key="cl_scan_all"):
    for f in files:
        if not ui.stored_scan_for(f, td.latest_record(f["rel"])):      # stored by a run: no need to scan
            ui.scan_report(f)


def summary(f: dict) -> dict:
    rec = td.latest_record(f["rel"]) or {}
    current_run = rec.get("sha256") == f.get("sha256") and rec.get("scan")
    b = rec["scan"]["by_status"] if current_run else (ui.cached_scan(f) or {}).get("by_status")
    rv = reviews.get(f["rel"])
    current = bool(rv and rv["details"].get("sha256") == f.get("sha256"))
    exc = (rec.get("exceptions") or {}).get("rows") or 0
    issues = None if b is None else b.get("fixed", 0) + b.get("needs review", 0)
    has = (exc or rec.get("status") in ("failed", "awaiting_cleansing_approval") or (b or {}).get("needs review") or issues
           or (issues is None and not current))
    return {"f": f, "rec": rec, "has": bool(has), "row": {
        "Client": f["client"], "File": f["name"], "State": f["state"],
        "Last run": OUTCOME.get(rec.get("status"), rec.get("status") or "not run"), "Exceptions": exc,
        "To fix": "not scanned" if b is None else str(b.get("fixed", 0)),
        "Needs review": "not scanned" if b is None else str(b.get("needs review", 0)),
        "Scan": f"stored (run {rec.get('run_id')})" if current_run else "this session" if b is not None else "",
        "Reviewed": f"{rv['who']} · {ui.when(rv['at'])}" if current else
                    ("file changed since review" if rv else "")}}


items = [summary(f) for f in files]
only = st.checkbox("Only files with issues (or not scanned yet)", value=True, key="cl_only")
shown = [i for i in items if i["has"] or not only]
if not shown:
    st.success("No file with issues" + (f" for {client}" if client else "") + ".")
    st.stop()
st.dataframe([i["row"] for i in shown], hide_index=True, use_container_width=True)
labels = {f"{i['f']['client']} · {i['f']['name']}": i for i in shown}
item = labels[st.selectbox("File", list(labels), key="cl_file")]
f, rec = item["f"], item["rec"]
st.caption(f"Layout {f['layout']} ({f.get('layout_status')}) · state {f['state']} · `{f['rel']}`")

# --------------------------------------------------------------------------- 2. issue scan

HELD = "awaiting_cleansing_approval"
current = rec.get("sha256") == f.get("sha256")
pub = rec.get("status") in PUBLISHED and current
held = rec.get("status") == HELD and current                 # converted and validated, waits for approval
in_csv = td.csv_by_cell(rec) if pub or held else {}

st.subheader("2. Issue scan")
stored = ui.stored_scan_for(f, rec)
fresh = st.session_state.setdefault("cl_fresh", set())
if stored and (td.current_name(), f["rel"], f.get("sha256")) not in fresh:
    rep = ui.fill_values(stored, f.get("path"), in_csv)
    st.caption(f"Stored scan of run {rec.get('run_id')}, made during the conversion (saved shape-only; the values "
               "are read from the source file on this machine).")
    if st.button("Scan again now", key="cl_scan_again"):
        fresh.add((td.current_name(), f["rel"], f.get("sha256")))
        st.rerun()
else:
    rep = ui.scan_report(f, again_key="cl_scan_again")
if rep.get("error") or rep.get("problem"):
    st.error("The scan could not run: " + (rep.get("problem") or rep["error"][-800:]))
    st.stop()
st.markdown(f"**{rep['data_rows']} data rows** · conversion as it stands: **{rep.get('conversion')}**")
ui.scan_status_metrics(rep)
issue_rows = ui.scan_issue_rows(rep)
if issue_rows:
    st.dataframe(issue_rows, hide_index=True, use_container_width=True, column_config=ui.SCAN_COLUMNS)
else:
    st.success("No issues found in this file.")

# --------------------------------------------------------------------------- 3. proposed corrections

st.subheader("3. Proposed corrections")
st.caption("Each step of each column's conversion chain, how many values it will change in this file, and "
           "examples (before → after). Values the chain refuses are listed as needing review.")
corr = []
for c in rep["columns"]:
    for s in c.get("corrections", []):
        corr.append({"Column": c["column"], "Step": s["step"], "Will change": s["changes"],
                     "Of non-empty": c["non_empty"],
                     "Examples (before → after)": " · ".join(f"{e['before']!r} → {e['after']!r}"
                                                            for e in s["examples"])})
    r = c.get("refused") or {}
    if r.get("count"):
        corr.append({"Column": c["column"], "Step": "refused (needs review)", "Will change": r["count"],
                     "Of non-empty": c["non_empty"],
                     "Examples (before → after)": " · ".join(f"{e['cell']}: {e['before']!r} → exception"
                                                            for e in r["examples"])})
    if not c.get("corrections") and not c.get("chain"):
        corr.append({"Column": c["column"], "Step": "none (written as is)", "Will change": 0,
                     "Of non-empty": c["non_empty"], "Examples (before → after)": ""})
st.dataframe(corr, hide_index=True, use_container_width=True)
st.caption(f"In all: {rep.get('changes', 0)} value change(s) proposed.")

# --------------------------------------------------------------------------- 4. apply

st.subheader("4. Apply")
lk = td.lock()
changed = f["state"] == "ready"
if f.get("layout_status") != "approved":
    st.warning(f"Layout {f['layout']} is {f.get('layout_status')}: a run converts and validates (dry run) but "
               "publishes nothing until the layout is approved.")
mode = td.cleansing_mode(f.get("layout"))
st.caption(("Per-file cleansing approval is configured (EDL / layout `cleansing.approval: per_file`): Apply converts "
            "and validates the file, which then waits here for **Approve cleansing**; nothing is published before. "
            if mode == "per_file" else
            "Cleansing is approved automatically for this layout: Apply runs the file and publishes it if it passes. ")
           + (f"The file is ready ({f.get('why')})." if changed else
              "Nothing changed since the last run: tick Run again to process it anyway."))
again = st.checkbox("Run again (nothing changed)", disabled=changed, key="cl_force")


def apply(action: str) -> None:
    res = td.start_run(client=f["client"], only=[f["rel"]], force=again and not changed, who=ui.who(),
                       action=action)
    if res["started"]:
        st.session_state["last_run"] = res["run_id"]
        st.success(f"Run {res['run_id']} started for this file.")
    else:
        st.warning(res["reason"].capitalize() + ".")


if lk["held"]:
    st.warning(f"A run is already active (run {lk.get('run_id')}).")
if st.button("Apply: run this file", type="primary", disabled=lk["held"] or not (changed or again), key="cl_apply"):
    apply("cleansing_apply")


@st.fragment(run_every=2)
def live() -> None:
    state = ui.progress_panel()
    run_id = st.session_state.get("last_run")
    if state in ("finished", "interrupted") and st.session_state.get("cl_done") != run_id:
        st.session_state["cl_done"] = run_id
        st.cache_data.clear()
        st.rerun()                      # once per run: refresh the outcome, the CSV and the exceptions below


if st.session_state.get("last_run"):
    with st.expander("Progress of the run started here", expanded=lk["held"]):
        live()
if rec.get("status"):
    note = "" if rec.get("sha256") == f.get("sha256") else " (an earlier version of this file)"
    st.markdown(f"Last outcome: **{OUTCOME.get(rec['status'], rec['status'])}** · run {rec.get('run_id')} · "
                f"{ui.when(rec.get('at'))}{note}")
    if rec.get("status") not in PUBLISHED and rec.get("reason"):
        st.caption(rec["reason"][:300])
    ap = rec.get("cleansing_approval")
    if ap and pub:
        st.caption(f"Cleansing approved by {ap['by']} on {ui.when(ap['at'])} (held by run {ap['held_run']}).")
if held:
    with st.container(border=True):
        st.markdown("**Approve cleansing.** The converted file passed its checks and waits for your approval. Check "
                    "the proposed corrections (3), the before → after values (5) and the exceptions (6); approving "
                    "publishes exactly these outputs.")
        a_name = st.text_input("Your name", value=ui.who(), key="cl_approve_name")
        a_tick = st.checkbox("I have reviewed the proposed corrections, the before → after values and the "
                             "exceptions of this file", key="cl_approve_tick")
        if st.button("Approve cleansing", type="primary", disabled=lk["held"] or not (a_tick and a_name.strip()),
                     key="cl_approve"):
            res = td.approve_cleansing(f["rel"], a_name.strip())
            if res["approved"]:
                st.cache_data.clear()
                st.rerun()
            st.error("Not approved:\n\n```\n" + res["out"][-800:] + "\n```")

# --------------------------------------------------------------------------- 5. before -> after

st.subheader("5. Before → after")
st.caption(f"{len(rep.get('samples', []))} sample row(s), rows that become exceptions first. Before: the Excel "
           "cell; after: the value the conversion writes" + (
               "; In the CSV: the published CSV (through its source map)." if pub else
               "; In the CSV: the converted CSV waiting for approval (through its source map)." if held else
               ". Apply to compare with the CSV."))
cols = [c["column"] for c in rep["columns"]]
for tab, col in zip(st.tabs(cols), cols):
    with tab:
        rows = []
        for s in rep.get("samples", []):
            v = s["cells"][col]
            row = {"Excel row": s["row"], "Cell": v.get("cell", ""), "Before": v["before"],
                   "After": "— refused" if v["after"] is None else v["after"],
                   "Change": "exception (row)" if s.get("exception") else "changed" if v["changed"] else ""}
            if pub or held:
                row["In the CSV"] = ("— not in the CSV" if s.get("exception") else
                                     in_csv.get((col, v.get("cell")), "— not found"))
            rows.append(row)
        st.dataframe(rows, hide_index=True, use_container_width=True)

# --------------------------------------------------------------------------- 6. exceptions

st.subheader("6. Exceptions")
exc_rel = (rec.get("outputs") or {}).get("exceptions") if pub or held else None
exc = td.csv_rows(exc_rel) if exc_rel else []
if not (pub or held):
    st.info("Apply first: the exceptions come from the run.")
elif not exc:
    st.success("No exceptions: every row is in the CSV.")
else:
    st.warning(f"{len(exc)} row(s) quarantined: left out of the CSV, with the actual value, the reason and the "
               "suggested action.")
    st.dataframe(exc, hide_index=True, use_container_width=True)
    if any("unmapped" in (e.get("issue_kind") or "") for e in exc):
        ui.open_page("views/9_Transformation_Mappings.py", "Add the missing values in Mappings")
    st.caption("After fixing the source or the mapping table, Retry runs this file again.")
    if st.button("Retry this file", disabled=lk["held"] or not (changed or again), key="cl_retry"):
        apply("retry")

# --------------------------------------------------------------------------- 7. confirm

st.subheader("7. Confirm cleansing complete")
rv = reviews.get(f["rel"])
if rv and rv["details"].get("sha256") == f.get("sha256"):
    st.success(f"Reviewed by {rv['who']} on {ui.when(rv['at'])} (run {rv['details'].get('run_id')}).")
if not pub:
    st.info("Approve the cleansing first (step 4)." if held else
            "Available once this version of the file is published.")
else:
    name = st.text_input("Your name", value=ui.who(), key="cl_name")
    tick = st.checkbox("I have checked the corrections, the before → after values and the exceptions of this file",
                       key="cl_tick")
    if st.button("Confirm cleansing complete", type="primary", disabled=not (tick and name.strip()),
                 key="cl_confirm"):
        res = td.confirm_cleansing(f["rel"], name.strip(), {
            "sha256": f.get("sha256"), "run_id": rec.get("run_id"), "csv": rec["outputs"].get("csv"),
            "rows": rec.get("rows"), "exceptions": len(exc), "scan": rep.get("by_status")})
        if res["confirmed"]:
            st.rerun()
        st.error("Could not record the confirmation:\n\n```\n" + res["out"][-800:] + "\n```")
    csv_rel = rec["outputs"]["csv"]
    d1, d2 = st.columns(2)
    d1.download_button("Download cleaned CSV", td.file_bytes(csv_rel), file_name=Path(csv_rel).name,
                       mime="text/csv", key="cl_dl_csv")
    if exc_rel:
        d2.download_button("Download exceptions", td.file_bytes(exc_rel), file_name=Path(exc_rel).name,
                           mime="text/csv", key="cl_dl_exc")
