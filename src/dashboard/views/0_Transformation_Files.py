"""Files (home): every file of every client in one list, what happened to it and why, and processing.

Covers what Ready, Run and Completed show. Processing is `cli run` in its own process, as on the Run page."""

import hashlib
import html
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # flat imports, as app.py

import datetime as dt  # noqa: E402
import time  # noqa: E402

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

STATUS = {"ready": "Ready", "running": "Processing", "done": "Published", "failed": "Not published",
          "held": "On hold", "copying": "Arriving"}
COLOUR = {"Published": "#2B6B4A", "Not published": "#A8322A", "On hold": "#96600C", "Ready": "#1F3A5F",
          "Processing": "#1F3A5F", "Arriving": "#5B6573"}
VIEWS = {"all": ("All", None), "attention": ("Needs attention", ("failed", "held")),
         "ready": ("Ready", ("ready", "copying", "running")), "done": ("Published", ("done",))}
STAGE = {"queued": "Waiting", "recognising": "Recognising", "converting": "Converting", "validating": "Checking",
         "published": "Published", "failed": "Not published", "held": "On hold"}
MARK = {"done": "", "stopped": "Stopped here", "waiting": "Waiting for approval", "todo": ""}
START_TIMEOUT = 20            # seconds a started run may take to show up before it counts as not started


def plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def coloured(df: pd.DataFrame, column: str = "Status"):
    return df.style.map(lambda v: f"color: {COLOUR.get(v, '#1B2430')}; font-weight: 500", subset=[column])


def start(only: list[str], dry_run: bool = False, force: bool = False) -> None:
    client = st.session_state.get("files_client")
    res = td.start_run(client=None if only or client in (None, "") else client, only=only, dry_run=dry_run,
                       force=force, who=ui.who())
    if res["started"]:
        st.session_state["last_run"] = res["run_id"]
        st.session_state["files_run"] = {"id": res["run_id"], "at": time.time(), "dry": dry_run}
    else:
        st.session_state["files_refused"] = res["reason"]
    st.cache_data.clear()


# --------------------------------------------------------------------------- run: live, then one line of outcome

def outcome(run: dict, files: list[dict], dry: bool) -> str:
    """The finished run in one sentence."""
    n = {s: sum(f["stage"] == s for f in files) for s in td.FINAL}
    at = dt.datetime.fromisoformat(run["finished_at"]).strftime("%H:%M") if run.get("finished_at") else ""
    if not files:
        return f"Run finished at {at}. No file needed processing."
    if dry:
        return (f"Trial run finished at {at}: {plural(len(files), 'file', 'files')} checked, "
                f"{n['failed']} with problems. Nothing was published.")
    parts = [f"{n['published']} published"] + [f"{n[k]} {t}" for k, t in
                                              (("failed", "not published"), ("held", "on hold")) if n[k]]
    return f"Run finished at {at} in {td.elapsed_s(run):.0f} seconds: " + ", ".join(parts) + "."


def run_state() -> tuple[str, dict | None, list[dict]]:
    """starting | running | interrupted | lost | finished | none, for the run started here or the one holding the lock."""
    mine, lk = st.session_state.get("files_run"), td.lock()
    wanted = lk.get("run_id") if lk["held"] else (mine or {}).get("id")
    if not wanted:
        return "none", None, []
    run, files = td.run_info(wanted)
    if run is None:
        if lk["held"] or (mine and time.time() - mine["at"] < START_TIMEOUT and "REFUSED" not in td.run_log(wanted)):
            return "starting", None, []
        return "lost", None, []
    if run["state"] == "running":
        return ("running" if lk["held"] else "interrupted"), run, files
    return "finished", run, files


@st.fragment(run_every=1)
def live() -> None:
    state, _, files = run_state()
    if state not in ("starting", "running"):
        st.cache_data.clear()
        st.rerun()
    done = sum(f["stage"] in td.FINAL for f in files)
    st.progress(done / len(files) if files else 0.0,
                text=f"Processing: {done} of {plural(len(files), 'file', 'files')} finished" if files
                else "Starting…")
    if files:
        st.dataframe(coloured(pd.DataFrame([{
            "Client": td.client_label(f["client"]), "File": f["file_name"], "Report": td.layout_label(f["spec"])
            if f["spec"] else "", "Status": STAGE.get(f["stage"], f["stage"])} for f in files])),
            hide_index=True, key="files_live")


# --------------------------------------------------------------------------- one file

def steps_html(f: dict) -> str:
    items = "".join(f'<li class="{mark}"><b>{step}</b><span>{MARK[mark]}</span></li>'
                    for step, mark in td.journey(f, f["rec"]))
    return f'<ol class="t-steps">{items}</ol>'


def facts_html(f: dict) -> str:
    rec = f["rec"] or {}
    facts = [("Client", td.client_label(f["client"])), ("Report", td.layout_label(f.get("layout"))),
             ("Received", ui.when(f.get("received"))), ("Size", ui.size(f.get("size")))]
    if rec.get("at"):
        facts.append(("Last processed", ui.when(rec["at"])))
    if f["state"] == "done" and (rec.get("outputs") or {}).get("csv"):
        facts += [("Output file", Path(rec["outputs"]["csv"]).name), ("Rows", f"{rec.get('rows') or 0:,}")]
    return '<dl class="t-facts">' + "".join(f"<dt>{k}</dt><dd>{html.escape(str(v))}</dd>" for k, v in facts if v) \
        + "</dl>"


def go(page: str, key: str, value: str) -> None:
    st.session_state[key] = value
    st.switch_page(page)


def detail(f: dict) -> None:
    rec = f["rec"]
    st.subheader(f["name"])
    st.markdown(steps_html(f), unsafe_allow_html=True)
    left, right = st.columns([2, 3], gap="large")
    left.markdown(facts_html(f), unsafe_allow_html=True)
    with right:
        found = td.problems(rec) if f["state"] in ("failed", "held") else []
        held = " held" if f["state"] == "held" else ""
        if not found:
            st.markdown(f["detail"] + ".")
        for p in found:
            named, used = [], 0
            for w in p["where"]:                  # the first places, each named once, without the long notes
                if len(named) == 4:
                    break
                w = w.split(" (")[0]
                named += [w] if w not in named else []
                used += 1
            more = p["count"] - used
            where = ", ".join(named) + (f" and {more} more" if more > 0 else "")
            title = p["title"][:1].upper() + p["title"][1:]
            st.markdown(f'<div class="t-problem{held}"><b>{html.escape(title)}</b>'
                        + (f"<p>Where: {html.escape(where)}</p>" if p["where"] else "")
                        + (f"<p>{html.escape(p['action'])}</p>" if p["action"] else "") + "</div>",
                        unsafe_allow_html=True)
        with st.container(horizontal=True):
            csv = ((rec or {}).get("outputs") or {}).get("csv") if f["state"] == "done" else None
            if csv and (td.out_root() / csv).exists():
                st.download_button("Download CSV", td.file_bytes(csv), file_name=Path(csv).name, mime="text/csv",
                                   key="files_csv")
                if st.button("Open output and certificate", key="files_result"):
                    go("views/4_Transformation_Results.py", "res_csv", csv)
            if rec and st.button("Open quality checks", key="files_qa"):
                go("views/3_Transformation_QA.py", "qa_pick", f["rel"])
            if rec and f["state"] in ("failed", "held") and st.button("Open full explanation", key="files_why"):
                go("views/5_Transformation_Failures.py", "fail_pick", f["rel"])


# --------------------------------------------------------------------------- page

ui.setup("Files")
st.markdown('<style>[data-testid="stElementToolbar"] {display: none}</style>', unsafe_allow_html=True)
data = ui.status()
if data.get("error"):
    st.error("The input folders could not be read.")
    with st.expander("Technical detail"):
        st.code(data["error"], language=None)
    st.stop()

everything = td.file_rows(data.get("files", []))
state, run, run_files = run_state()
busy = state in ("starting", "running")

head, act = st.columns([4, 1.4], vertical_alignment="bottom")
clients = sorted(set(data.get("sources", {})) | {f["client"] for f in everything if f["client"]})
with head:
    f1, f2 = st.columns([1, 2])
    client = f1.selectbox("Client", ["", *clients], key="files_client",
                          format_func=lambda c: td.client_label(c) if c else "All clients")
    text = f2.text_input("Find a file", key="files_search", placeholder="File name").strip().lower()
mine = [f for f in everything if (not client or f["client"] == client) and text in f["name"].lower()]
count = {v: sum(states is None or f["state"] in states for f in mine) for v, (_, states) in VIEWS.items()}
ready = [f for f in everything if f["state"] == "ready" and (not client or f["client"] == client)]
act.button(f"Process {plural(len(ready), 'ready file', 'ready files')}" if ready else "No files to process",
           type="primary", width="stretch", disabled=busy or not ready, key="files_go", on_click=start, args=([],))

if st.session_state.get("files_refused"):
    st.warning(st.session_state.pop("files_refused").capitalize() + ".")
if busy:
    live()
    st.stop()
if state in ("lost", "interrupted"):
    st.error("The run did not start." if state == "lost" else "The run stopped before it finished. Process the files "
             "again.")
    log = td.run_log((st.session_state.get("files_run") or {}).get("id") or "")
    if log.strip():
        with st.expander("Technical detail"):
            st.code("\n".join(log.strip().splitlines()[-20:]), language=None)
elif state == "finished":
    st.info(outcome(run, run_files, (st.session_state.get("files_run") or {}).get("dry", False)))

summary = [f"{plural(count['done'], 'file', 'files')} published"]
if count["attention"]:
    summary.append(f"{count['attention']} {'needs' if count['attention'] == 1 else 'need'} attention")
if count["ready"]:
    summary.append(f"{count['ready']} waiting to be processed")
st.markdown(f"**{', '.join(summary)}.**" if mine else "**No files match.**" if everything else
            "**No files have arrived yet.**")

v1, v2 = st.columns([5, 1], vertical_alignment="bottom")
view = v1.segmented_control("Show", list(VIEWS), default="all", required=True, key="files_view",
                            format_func=lambda v: f"{VIEWS[v][0]} ({count[v]})", label_visibility="collapsed")
if v2.button("Refresh", key="files_refresh", width="stretch"):
    st.cache_data.clear()
    st.rerun()
shown = [f for f in mine if VIEWS[view][1] is None or f["state"] in VIEWS[view][1]]
if not shown:
    if mine:
        st.caption("No files in this view.")
    st.stop()

# The selection is by row number: a new key whenever the rows change, so it can never point at another file.
key = "files_" + hashlib.sha1(repr([(f["rel"], f["state"]) for f in shown]).encode()).hexdigest()[:12]
table = pd.DataFrame([{
    "Client": td.client_label(f["client"]), "File": f["name"], "Report": td.layout_label(f.get("layout")),
    "Status": STATUS.get(f["state"], f["state"]), "Detail": f["detail"],
    "Received": dt.datetime.fromtimestamp(f["received"]) if f.get("received") else None} for f in shown])
event = st.dataframe(coloured(table), hide_index=True, key=key, on_select="rerun", selection_mode="multi-row",
                     height="content" if len(shown) <= 15 else 560, row_height=38, column_config={
                         "Client": st.column_config.TextColumn(width=110),
                         "File": st.column_config.TextColumn(width=245),
                         "Report": st.column_config.TextColumn(width=175),
                         "Status": st.column_config.TextColumn(width=110),
                         "Detail": st.column_config.TextColumn(width=285),
                         "Received": st.column_config.DatetimeColumn(format="D MMM, HH:mm", width=110)})
picked = [shown[i] for i in event.selection.rows if i < len(shown)]
if not picked:
    st.caption("Select a file to see where it stands. Select several to process them together.")
    st.stop()

again = any(f["state"] != "ready" for f in picked)
runnable = [f["rel"] for f in picked if f["state"] != "copying"]
with st.container(horizontal=True, vertical_alignment="center"):
    st.button(f"Process {'again' if again else 'selected'} ({len(picked)})", key="files_run_picked",
              disabled=not runnable, on_click=start, args=(runnable,), kwargs={"force": again})
    if not again:          # ready files only: a trial run of a processed file would hide its real result in QA
        st.button(f"Trial run ({len(picked)})", key="files_trial", on_click=start, args=(runnable,),
                  kwargs={"dry_run": True}, help="Converts and checks the files without publishing anything.")
if len(picked) == 1:
    detail(picked[0])
