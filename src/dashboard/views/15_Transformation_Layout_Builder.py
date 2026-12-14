"""Layout Builder (LB-6): what the background builder drafted, or why it could not. Read-only: nothing here edits a
layout. Actions: start the builder, rebuild one family (named, audited), open a draft on the Approve page.
Data comes from `cli layout-build --list/--show` (JSON); the preview shows cell values of a sample file on this
machine only."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Layout Builder", "Report families that had no layout: what the builder drafted from the client's EDL, "
                           "or why it could not. Read-only.")

STATE = {"queued": "queued", "building": "building", "proposed": "proposed (awaiting approval)",
         "needs_engineer": "needs an engineer", "no_edl": "no EDL", "approved": "approved"}
# row types of the preview (soft tints, one per kind; text stays dark)
TINT = {"title": "#dfe6f3", "report_field": "#e8edf7", "header": "#c9d6ee", "repeated_header": "#d6e0f1",
        "block_start": "#fbe7c6", "block_field": "#fdf1dc", "data": "#ffffff", "totals": "#d9eedf",
        "exclusion": "#f6d8d8", "noise": "#eeeeee", "blank": "#ffffff"}

data = td.builder_families()
if data.get("error"):
    st.error(f"Could not read the Layout Builder state: {data['error']}")
    st.stop()
fams = data.get("families") or []
counts = data.get("counts") or {}

c1, c2, c3, c4 = st.columns(4)
c1.metric("Proposed", counts.get("proposed", 0))
c2.metric("Needs an engineer", counts.get("needs_engineer", 0))
c3.metric("No EDL", counts.get("no_edl", 0))
c4.metric("Approved", counts.get("approved", 0))
b1, b2 = st.columns([5, 1])
b1.caption("Builder: " + ("working now" if data.get("working") else "idle") +
           " · it starts by itself after every run; a run always goes first.")
if b2.button("Build now", key="lb_build", disabled=bool(data.get("working"))):
    r = td.start_builder(ui.who())
    (st.success if r["started"] else st.warning)("Layout Builder started" if r["started"] else r["reason"])

if not fams:
    st.info("No report family needs a layout in this workspace.")
    st.stop()


def _version(f: dict) -> str:
    if not f.get("layout"):
        return "—"
    v = f"{f['layout']} v{f['layout_version']}"
    if f.get("revision") and int(f["revision"]) > 1:
        v += f" · revision {f['revision']}"
    return v + (f" · {f['layout_change']}" if f.get("layout_change") else "")


st.subheader("Report families")
st.dataframe([{"Client": f["client"], "Report": f.get("title") or "", "Feed": f.get("feed") or "—",
               "EDL": f"{f['edl']} v{f['edl_version']} ({f.get('edl_status') or '?'})" if f.get("edl") else "—",
               "State": STATE.get(f["state"], f["state"]), "Path": "rules",
               "Layout / version": _version(f), "Samples": len(f.get("samples") or []),
               "Last build": ui.when(f.get("finished_at"))} for f in fams],
             hide_index=True, use_container_width=True)

keys = [f["family"] for f in fams]
if "lb_family" not in st.session_state and st.query_params.get("family") in keys:      # a link to one family
    st.session_state["lb_family"] = st.query_params["family"]
pick = st.selectbox("Family", keys, key="lb_family",
                    format_func=lambda k: next(f"{f['client']} · {f.get('title') or f['fingerprint']} · "
                                               f"{STATE.get(f['state'], f['state'])}" for f in fams if f["family"] == k))
d = td.builder_family(pick)
if d.get("error"):
    st.error(d["error"])
    st.stop()
fam = d["family"]

st.divider()
st.subheader(f"{fam['client']} · {fam.get('title') or fam['fingerprint']}")
st.caption(f"Family `{fam['family']}` · state **{STATE.get(fam['state'], fam['state'])}** · path rules (AI later) · "
           + (f"EDL {d['edl']['name']} v{d['edl'].get('version')} ({d['edl'].get('status') or '?'})"
              if d["edl"].get("name") else "no EDL")
           + f" · feed {d.get('feed') or 'none'} · builds {fam.get('builds', 0)}")
lay = d.get("layout")
if lay:
    st.caption(f"Layout `{lay['file']}` · {lay['name']} v{lay['version']} · {lay['status']}"
               + (f" · revision {lay['revision']}" if lay.get("revision") else ""))
if d.get("revision_reason") and (d.get("revision") or 0) > 1:
    st.warning(f"**Revision {d['revision']}:** {d['revision_reason']}. Any earlier review of this draft no longer "
               "counts: review it again on the Approve page.")
for r in [x for x in fam.get("reasons") or [] if not x.startswith("revision ")]:
    (st.error if fam["state"] in ("needs_engineer", "no_edl") else st.info)(r)

# actions (no editing)
a1, a2 = st.columns(2)
with a1:
    if lay and lay["status"] == "draft":
        if st.button("Open in Approve", key="lb_open"):
            st.session_state["appr_open"] = lay["ref"]
            try:
                st.switch_page("views/8_Transformation_Approve.py")
            except Exception:                                   # noqa: BLE001 - runs on its own (tests)
                st.caption(f"Open the Approve page and pick {lay['ref']}.")
with a2:
    with st.expander("Rebuild this family"):
        st.caption("Builds the family again from its samples although nothing changed. Never touches an approved "
                   "layout. Recorded with your name.")
        who = st.text_input("Your name", value=st.session_state.get("who", ""), key="lb_rb_who")
        why = st.text_input("Reason", key="lb_rb_why")
        if st.button("Rebuild", key="lb_rb_go", disabled=not who.strip() or fam["state"] == "approved"):
            r = td.rebuild_family(pick, who, why)
            (st.success if r["started"] else st.warning)("Rebuild started" if r["started"] else r["reason"])

st.markdown("**Sample preview, each row coloured by its proposed type**")
pv = d.get("preview")
if pv:
    st.caption(f"{pv['file']} · first {len(pv['rows'])} rows · values shown on this machine only")
    df = pd.DataFrame([{"Row": r["row"], "Type": r["type"], **{c: r["cells"].get(c, "") for c in pv["columns"]}}
                       for r in pv["rows"]])
    st.dataframe(df.style.apply(lambda row: [f"background-color: {TINT.get(row['Type'], '#ffffff')}"] * len(row),
                                axis=1), hide_index=True, use_container_width=True,
                 height=min(36 * len(df) + 40, 760))
    st.markdown("**Row types: confidence and evidence**")
    st.dataframe([{"Row": r["row"], "Type": r["type"], "Confidence": r["confidence"], "Evidence": r["evidence"]}
                  for r in pv["rows"] if r["type"] != "blank"], hide_index=True, use_container_width=True)
else:
    st.caption("No preview: the builder did not get as far as reading the rows (see the reasons above).")

st.markdown("**Mapping: EDL column ← Excel source ← rule**")
if d["mapping"]:
    st.dataframe([{"EDL column": m["column"], "Excel source": m["source"], "Rule": m["rule"],
                   "Fill down": m["fill_down"] or "", "Confidence": m["confidence"] or "",
                   "Evidence": m["evidence"] or ""}
                  for m in d["mapping"]], hide_index=True, use_container_width=True)
else:
    st.caption("No mapping yet.")

c1, c2 = st.columns(2)
with c1:
    st.markdown("**Dropped (with reason)**")
    if d["dropped"]:
        st.dataframe(d["dropped"], hide_index=True, use_container_width=True)
    else:
        st.caption("Nothing dropped.")
with c2:
    st.markdown("**Checks and their source**")
    if d["checks"]:
        st.dataframe([{"Check": c["kind"], "On": c["on"], "Source": c["source"],
                   "Tolerance": "" if c["tolerance"] is None else str(c["tolerance"])}
                      for c in d["checks"]], hide_index=True, use_container_width=True)
    else:
        st.caption("No checks yet.")

st.markdown("**Unresolved (what blocked the rules path)**")
if d["unresolved"]:
    st.dataframe([{"What": u["what"], "Item": u["item"], "Reason": u["reason"]} for u in d["unresolved"]],
                 hide_index=True, use_container_width=True)
    st.caption(d["ai"]["note"] + f" It would be asked about {len(d['ai']['would_ask'])} item(s).")
else:
    st.caption("Nothing unresolved.")

st.markdown("**Trial run per sample file**")
if d["trial"]:
    st.dataframe([{"Sample file": t["file"], "Held file": "yes" if t.get("held") else "",
                   "Outcome": t["outcome"], "Problems": "; ".join(map(str, t["problems"])) or "",
                   "Certificate": t.get("certificate") or "", "Certificate result": t.get("result") or "",
                   "Convert report": t.get("report") or ""} for t in d["trial"]],
                 hide_index=True, use_container_width=True)
else:
    st.caption("No trial run (no draft).")

if d.get("layout_change"):
    lc = d["layout_change"]
    st.markdown(f"**{lc['label']}**")
    st.dataframe([{"Change": k, "Headings": ", ".join(
        x["label"] if "label" in x and k in ("added", "removed") else
        (f"{x['from']} → {x['to']}" if k == "renamed" else f"{x['label']} {x['from']}→{x['to']}") for x in lc[k])}
        for k in ("added", "removed", "renamed", "moved") if lc.get(k)], hide_index=True, use_container_width=True)

st.markdown("**Build history**")
st.dataframe([{"When": ui.when(h["at"]), "Event": h["event"], "State": STATE.get(h["state"], h["state"] or ""),
               "Layout": f"{h['layout']} v{h['layout_version']}" if h.get("layout") else "",
               "Revision": str(h.get("revision") or ""), "Reasons": "; ".join(h["reasons"]), "By": h.get("who") or ""}
              for h in reversed(d["history"])], hide_index=True, use_container_width=True)
