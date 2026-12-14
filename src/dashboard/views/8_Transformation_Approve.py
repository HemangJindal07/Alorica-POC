"""Approve: review one layout's dry-run output, then approve it with `cli approve` (one layout at a time)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Approvals", "Review the trial output of a new report type before it can publish anything.")

if st.session_state.get("appr_done"):
    st.success(st.session_state.pop("appr_done") + " Its held files are ready again: run them from the Files page.")

def _retire_section() -> None:
    vers = td.versions()
    if not vers:
        return
    st.divider()
    st.subheader("Layout versions")
    st.caption("A layout change keeps the earlier version in use for files of the old shape (each version matches "
               "its own column headings) until a person retires it here. Retiring is recorded in the audit log.")
    for name, vs in vers.items():
        st.dataframe([{"Version": f"v{v['version']}", "File": v["file"], "Status": v["status"],
                       "Approved by": v.get("approved_by") or "",
                       "Change": (v.get("drafted_by") or {}).get("layout_change") or ""} for v in vs],
                     hide_index=True, use_container_width=True)
        live = [v for v in vs if v["status"] != "retired"]
        older = [v for v in live if v["version"] < max(x["version"] for x in live)]
        if not older:
            continue
        ref = st.selectbox(f"Retire an older version of {name}", [v["ref"] for v in older], key=f"ret_pick_{name}",
                           format_func=lambda r: next(f"v{v['version']} ({v['status']})" for v in older if v["ref"] == r))
        who = st.text_input("Your name", value=st.session_state.get("who", ""), key=f"ret_who_{name}")
        why = st.text_input("Reason", key=f"ret_why_{name}")
        sure = st.checkbox("Files of this version's shape will need a layout from now on", key=f"ret_ok_{name}")
        if st.button(f"Retire {ref}", disabled=not (who.strip() and sure), key=f"ret_go_{name}"):
            res = td.retire(ref, who.strip(), why.strip())
            st.cache_data.clear()
            (st.success if res["retired"] else st.error)(res["out"][-800:])


cands = td.awaiting_approval()
if not cands:
    st.success("No layout is waiting for approval in this workspace. Blocked layouts are never listed here.")
    _retire_section()
    st.stop()

if st.session_state.get("appr_open") in [c["ref"] for c in cands]:        # "Open in Approve" (Layout Builder)
    st.session_state["appr_pick"] = st.session_state.pop("appr_open")
pick = st.selectbox("Layout awaiting approval", [c["ref"] for c in cands], key="appr_pick",
                    format_func=lambda n: next(f"{c['layout']} v{c['version']} · {', '.join(c['clients'])} · "
                                               f"{c['status']}" + (" · drafted by the Layout Builder"
                                                                   if (c.get("drafted_by") or {}).get("path") == "rules"
                                                                   else "")
                                               for c in cands if c["ref"] == n))
pack = td.review_pack(pick)

c1, c2, c3 = st.columns(3)
c1.metric("Layout", f"{pack['layout']} v{pack['version']}")
c2.metric("EDL (target format)", f"{pack['edl']} v{pack['edl_version']}")
c3.metric("Golden references", len(pack["golden"]) if pack["golden"] else "none (approval by sample)")
ui.open_page("views/7_Transformation_Layouts_and_EDL.py", "Open the report type and its output format")

b = pack.get("builder")
if b:
    st.subheader("Drafted by the Layout Builder")
    st.caption(f"Path: {b['path']} (rules, no AI) · by {b.get('by')} on {b.get('at')} · EDL {b['edl']} "
               f"v{b['edl_version']} · result `{b.get('result')}`")
    if b.get("layout_change"):
        h = b.get("header_change") or {}
        st.warning(f"**{b['layout_change']}**  \nHeadings added: {[x['label'] for x in h.get('added', [])] or 'none'}"
                   f" · removed: {[x['label'] for x in h.get('removed', [])] or 'none'}"
                   f" · renamed: {[(x['from'], x['to']) for x in h.get('renamed', [])] or 'none'}"
                   f" · moved: {[(x['label'], x['from'] + '→' + x['to']) for x in h.get('moved', [])] or 'none'}. "
                   "The earlier version stays in use for files of the old shape until it is retired.")
    if (b.get("revision") or 1) > 1:
        st.warning(f"**Revision {b['revision']}** of this draft: {b.get('revision_reason')}. An earlier review "
                   "of this draft no longer counts.")
    st.markdown("**Test run on every sample file**")
    st.dataframe([{"Sample file": x["file"], "Outcome": x["outcome"], "Problems": x["problems"]}
                  for x in b["samples"]], hide_index=True, use_container_width=True)
    if b["left_out"]:
        st.caption("Left out of the draft's basis (file problem): " + ", ".join(b["left_out"]))
    if b.get("held"):
        st.markdown("**Files held for this draft, trial-run against it**")
        st.dataframe([{"Held file": x["file"], "Against revision": x.get("revision"), "Outcome": x["outcome"],
                       "Asks for a revision": x.get("asks_for_revision") or ""} for x in b["held"]],
                     hide_index=True, use_container_width=True)
    st.markdown("**Checks** (default safety checks are added to every draft, whatever the EDL lists)")
    st.dataframe(b["checks"], hide_index=True, use_container_width=True)

if pack["role"] == "sample" and pack.get("sample"):
    st.markdown("**Approval by sample** (no golden reference): latest dry run of this version, per sample file")
    st.dataframe([{"Sample file": f["source"], "Certificate": f["certificate"], "Outcome": f["outcome"],
                   "Fully passed": "yes" if f["passed"] else "", "EDL conformance": f["edl_conformance"]}
                  for f in pack["sample"].get("files", [])], hide_index=True, use_container_width=True)
for w in pack.get("warnings") or []:
    st.warning(w)
if pack["approvable"]:
    st.success("Every golden reference: dry-run certificate PASSED and reference comparison IDENTICAL."
               if pack["role"] == "golden" else
               "At least one sample file fully PASSED and no sample file has a layout problem. Data and file "
               "problems are listed above and are recorded with the approval.")
else:
    st.error("Approval is not possible yet:\n\n" + "\n".join(f"- {p}" for p in pack["problems"]))

if not pack["files"]:
    st.info("No dry run of this layout yet. Run the transformation for its files first (layouts in draft are "
            "dry-run only).")

for f in pack["files"]:
    tag = "golden reference" if f["golden"] else "other file"
    with st.expander(f"{f['source']} ({tag}) · certificate {f['certificate']} · dry run {f['run']}",
                     expanded=f["golden"]):
        ref = f["reference"]
        if ref and ref.get("file"):
            (st.success if str(ref.get("summary", "")).startswith("IDENTICAL") else st.error)(
                f"Reference comparison with {ref['file']}: **{ref.get('summary') or ref.get('status')}**")
        else:
            st.caption("No reference for this file.")
        st.caption(f"Layout v{f['spec_version']} ({f['spec_status']}) · EDL {f['edl']} v{f['edl_version']} · "
                   f"certificate `{f['cert_path']}`")
        st.markdown("**Certificate checks**")
        st.dataframe([{"Check": c["check"], "Status": c["status"], "Failures": c["failures"],
                       "Warnings": c["warnings"]} for c in f["checks"]], hide_index=True, use_container_width=True)
        st.markdown("**Conversions (before → after, as shapes)**")
        rows = []
        for col, d in f["conversions"].items():
            ex = d.get("examples") or []
            rounding = next((s.get("rounding") for s in d.get("steps", []) if s.get("rounding")), "")
            rows.append({"Column": col, "Chain": d.get("from", ""), "Cells": d.get("cells"),
                         "Rounding": rounding,
                         "Examples": "  ·  ".join(f"{e['cell']}: '{e['before']}' → '{e['after']}'" for e in ex)})
        st.dataframe(rows, hide_index=True, use_container_width=True)
        st.markdown("**Dropped or excluded (with reason)**")
        if f["dropped"]:
            st.dataframe([{"Item": d["item"], "What": d["what"], "Count": d["count"], "Reason": d["reason"]}
                          for d in f["dropped"]], hide_index=True, use_container_width=True)
        else:
            st.caption("Nothing dropped or excluded.")
        st.markdown(f"**Sample output** (first {len(f['rows'])} of {f['total_rows']} rows)")
        st.dataframe([dict(zip(f["header"], r)) for r in f["rows"]], hide_index=True, use_container_width=True)

st.divider()
st.subheader("Approve")
name = st.text_input("Approver name", value=st.session_state.get("who", ""), key=f"appr_name_{pick}")
rev = (pack.get("builder") or {}).get("revision") or 1
tick = st.checkbox("I have reviewed the output", key=f"appr_tick_{pick}_r{rev}")     # a revision resets it
ready = pack["approvable"] and bool(name.strip()) and tick
if not pack["approvable"]:
    st.caption("Disabled: the dry-run certificates must pass (and match the golden reference) first."
               if pack["role"] == "golden" else "Disabled: see why above.")
elif not (name.strip() and tick):
    st.caption("Type your name and tick the box to enable approval.")
if st.button(f"Approve {pick}", type="primary", disabled=not ready, key="appr_go"):
    res = td.approve(pick, name.strip(), reviewed=tick)
    st.cache_data.clear()
    if res["approved"]:
        st.session_state["appr_done"] = f"{pick} approved by {name.strip()} (via dashboard)."
        st.rerun()
    else:
        st.error("Refused by `cli approve`:\n\n```\n" + res["out"][-2000:] + "\n```")

_retire_section()
