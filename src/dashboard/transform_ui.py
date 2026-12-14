"""Shared page setup for the Transformation section (Streamlit; reads through transform_data only)."""

import datetime as dt
from pathlib import Path

import streamlit as st

import transform_data as td

PRODUCT = "Data Operations"
PAGE_ICON = str(Path(__file__).resolve().parent / "static" / "icon.png")

# Colours, fonts and radii come from .streamlit/config.toml; this covers only what the theme cannot set.
CSS = """
<style>
.block-container { max-width: 1320px; padding: 2.6rem 2.75rem 3rem 2.75rem; }
[data-testid="stSidebarHeader"]::before { content: "Data Operations"; font-weight: 600; font-size: 1.05rem;
    color: #1F3A5F; align-self: center; white-space: nowrap; }
[data-testid="stMarkdownContainer"] .t-title { font-size: 1.65rem; font-weight: 600; line-height: 1.3; margin: 0; }
.t-sub { color: #5B6573; margin: .15rem 0 .6rem 0; max-width: 78ch; }
.t-demo { color: #96600C; font-size: .87rem; margin: 0 0 .3rem 0; }
.t-steps { display: flex; margin: .4rem 0 1rem 0; padding: 0; list-style: none; }
.t-steps li { flex: 1; margin: 0; padding: .55rem .5rem 0 0; border-top: 3px solid #D9DDE3; color: #5B6573;
    font-size: .9rem; }
.t-steps li b { display: block; font-weight: 500; }
.t-steps li span { font-size: .82rem; }
.t-steps li.done { border-color: #1F3A5F; color: #1B2430; }
.t-steps li.stopped { border-color: #A8322A; color: #A8322A; }
.t-steps li.waiting { border-color: #B9770E; color: #96600C; }
.t-facts { display: grid; grid-template-columns: 8.5rem 1fr; gap: .3rem .8rem; font-size: .92rem; margin: 0; }
.t-facts dt { color: #5B6573; font-weight: 400; }
.t-facts dd { margin: 0; overflow-wrap: anywhere; }
.t-problem { border-left: 3px solid #A8322A; padding: 0 0 0 .8rem; margin: 0 0 .9rem 0; }
.t-problem.held { border-color: #B9770E; }
.t-problem b { font-weight: 600; }
.t-problem p { margin: .15rem 0 0 0; font-size: .92rem; color: #3D4754; }
</style>
"""


def init_state() -> None:
    names = list(td.workspaces())
    if st.session_state.get("ws") not in names:
        q = st.query_params.get("ws")
        st.session_state["ws"] = q if q in names else td.default_workspace()
    st.session_state.setdefault("who", td.os_user())          # every action has a name; default: the OS user


def _pick_ws() -> None:
    st.session_state["ws"] = st.session_state["_ws_pick"]
    for k in ("last_run", "files_run", "files_client", "fail_pick", "appr_pick", "map_table"):      # choices of the other workspace
        st.session_state.pop(k, None)


def _set_who() -> None:
    st.session_state["who"] = st.session_state["_who"].strip()


def open_page(page: str, label: str) -> None:
    """A link to another page; plain text when the page runs on its own (tests: no page registry)."""
    try:
        st.page_link(page, label=label)
    except Exception:              # noqa: BLE001
        st.caption(label)


def setup(title: str, subtitle: str = "") -> None:
    st.set_page_config(page_title=f"{title} | {PRODUCT}", page_icon=PAGE_ICON, layout="wide")
    init_state()
    ws = td.workspace()
    st.query_params["ws"] = ws["name"]
    st.markdown(CSS, unsafe_allow_html=True)
    st.markdown(('<p class="t-demo">Synthetic demo data</p>' if ws.get("demo") else "")
                + f'<p class="t-title">{title}</p>' + (f'<p class="t-sub">{subtitle}</p>' if subtitle else ""),
                unsafe_allow_html=True)
    with st.sidebar.expander("Settings"):
        names = list(td.workspaces())
        st.selectbox("Workspace", names, index=names.index(ws["name"]), key="_ws_pick", on_change=_pick_ws,
                     format_func=lambda n: td.workspaces()[n].get("label", n))
        st.text_input("Your name (recorded with every action)", value=st.session_state["who"], key="_who",
                      on_change=_set_who, help="Default: the OS user name. Left empty, the OS user name is used.")
        st.caption(f"Workspace: {ws.get('label', ws['name'])}  \nClients: `{short(td.clients_file())}`  \n"
                   f"Layouts: `{short(td.specs_dir())}`  \n"
                   f"Output: `{short(td.out_root())}`  \nSource: `{td.source() or 'as clients.yaml says'}`")
        open_page("views/12_Transformation_Reset.py", "Reset outputs")


def who() -> str:
    """The name typed in the sidebar (audit); the OS user name when the field is empty."""
    return (st.session_state.get("who") or "").strip() or td.os_user()


def short(p) -> str:
    """A path relative to the project, or its last three parts."""
    try:
        return str(p.relative_to(td.PROJECT_ROOT))
    except ValueError:
        return "…/" + "/".join(p.parts[-3:])


def client_filter(names: list[str], key: str) -> str | None:
    choice = st.selectbox("Client", ["All clients", *names], key=key)
    return None if choice == "All clients" else choice


def when(ts: float | str | None) -> str:
    if not ts:
        return ""
    if isinstance(ts, (int, float)):
        return dt.datetime.fromtimestamp(ts).strftime("%d %b %Y %H:%M")
    try:
        return dt.datetime.fromisoformat(str(ts)).strftime("%d %b %Y %H:%M")
    except ValueError:
        return str(ts)


def size(n: int | None) -> str:
    if not n:
        return ""
    return f"{n / 1024:.1f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


@st.cache_data(ttl=20, show_spinner="Reading the input source…")
def _status(client: str | None, ws: str, paths: tuple) -> dict:
    return td.status(client)


def status(client: str | None = None) -> dict:
    """`cli status --json` of the current workspace, cached for a few seconds (it reads every file's first rows)."""
    return _status(client, td.current_name(), (str(td.clients_file()), str(td.specs_dir()), str(td.out_root())))


def progress_panel(show_log: bool = False) -> str | None:
    """Live stages of the run started in this session (else the latest run). Returns the run state."""
    wanted = st.session_state.get("last_run")
    run, files = td.run_info(wanted) if wanted else (None, [])
    if wanted and run is None:
        log = td.run_log(wanted)
        if "REFUSED" in log:
            st.warning(log.strip().splitlines()[-1])
            return None
        if not log.strip():
            st.info(f"Run {wanted} is starting…")
            return None
    if run is None:
        run, files = td.run_info()
    if run is None:
        st.info("No run recorded yet.")
        return None
    done = sum(f["stage"] in td.FINAL for f in files)
    total = len(files)
    state = run["state"]
    if state == "running" and not td.lock()["held"]:
        state = "interrupted"
    st.markdown(f"**Run {run['run_id']}** · {state} · source {run.get('source')} · "
                f"elapsed {td.elapsed_s(run):.0f} s")
    st.progress(done / total if total else (1.0 if state == "finished" else 0.0),
                text=f"{done} of {total} file(s) finished")
    cols = st.columns(len(td.STAGES))
    for c, s in zip(cols, td.STAGES):
        c.metric(s, sum(f["stage"] == s for f in files))
    if files:
        st.dataframe([{"Stage": f["stage"], "Client": f["client"],
                       "File": f["file_name"], "Layout": f"{f['spec']} v{f['spec_version']}" if f["spec"] else "",
                       "Outcome": f["outcome"] or "", "Certificate": f["certificate"] or "",
                       "Reason": (f["reason"] or "")[:120]} for f in files],
                     hide_index=True, use_container_width=True)
    if state == "finished":
        code = run.get("exit_code")
        msg = f"Finished with exit code {code}: {td.EXIT_MEANING.get(code, 'unknown')}"
        (st.success if code == 0 else st.error if code == 1 else st.warning)(msg)
    if show_log:
        log = td.run_log(run["run_id"])
        if log.strip():
            with st.expander("Run output (streaming)", expanded=state == "running"):
                st.code("\n".join(log.strip().splitlines()[-40:]), language=None)
    return state


# --------------------------------------------------------------------------- issue scan (Issue scan, Cleansing)

SCAN_STATUS = {"fixed": "fixed", "info": "info", "needs review": "needs review"}
SCAN_COLUMNS = {"Status": st.column_config.TextColumn(width="medium")}


def scan_report(f: dict, again_key: str | None = None) -> dict:
    """The issue scan of a status file entry, cached per workspace, path and sha256 for this session."""
    cache = st.session_state.setdefault("scan_cache", {})
    key = (td.current_name(), f["path"], f.get("sha256"))
    if key not in cache or (again_key and st.button("Scan again", key=again_key)):
        with st.spinner("Scanning (read-only; nothing is written)…"):
            cache[key] = td.scan(f["path"], f.get("client"))
    return cache[key]


def cached_scan(f: dict) -> dict | None:
    return st.session_state.get("scan_cache", {}).get((td.current_name(), f["path"], f.get("sha256")))


def scan_status_metrics(rep: dict) -> None:
    b = rep.get("by_status") or {}
    s1, s2, s3 = st.columns(3)
    s1.metric("Fixed by the conversion chain", b.get("fixed", 0))
    s2.metric("Info: kept as written per EDL", b.get("info", 0))
    s3.metric("Needs review", b.get("needs review", 0))


def scan_issue_rows(rep: dict) -> list[dict]:
    rows = []
    for c in rep.get("columns", []):
        for i in c["issues"]:
            rows.append({"Column": c["column"], "Issue": i["label"], "Count": i["count"],
                         "Status": SCAN_STATUS[i["status"]],
                         "Fixed by": ", ".join(f"{k} ({n})" for k, n in i["fixed_by"].items()) or "—",
                         "Kept per EDL": i["info"], "Needs review": i["needs_review"],
                         "Examples": " · ".join(f"{e['cell'] or 'row ' + str(e['row'])}: {e.get('value', e['shape'])!r}"
                                                + (" (date cell)" if e.get("date_cell") else "")
                                                for e in i["examples"]),
                         "Note": i.get("note", "")})
    return rows


def stored_scan_for(f: dict | None, rec: dict | None) -> dict | None:
    """The scan stored by the last conversion of this file, if it was made from the file as it is now."""
    if not rec or (f and rec.get("sha256") != f.get("sha256")):
        return None
    return td.stored_scan(rec)


def fill_values(rep: dict, path: str | None, in_csv: dict | None = None) -> dict:
    """A stored (shape-only) scan with the values put back for this machine's UI: the source cells read from the
    file (`cli cells`), and the "after" values from the published CSV (through its source map) when there is one.
    Where no value can be found, the shape stays (marked "shape")."""
    import copy
    rep = copy.deepcopy(rep)
    in_csv = in_csv or {}
    refs = [e.get("cell") for c in rep.get("columns", []) for i in c["issues"] for e in i["examples"]]
    refs += [e.get("cell") for c in rep.get("columns", []) for s in c.get("corrections", []) + [c.get("refused") or {}]
             for e in s.get("examples", [])]
    refs += [v.get("cell") for s in rep.get("samples", []) for v in s["cells"].values()]
    vals = td.cells(path, rep.get("sheet_index", 0), refs) if path else {}
    if not vals:
        return rep
    rep["values"] = "shown (read from the source file on this machine)"

    def before(cell: str | None, shape: str) -> str:
        return vals.get(cell, f"shape {shape}") if cell else ""
    for c in rep.get("columns", []):
        for i in c["issues"]:
            for e in i["examples"]:
                e["value"] = before(e.get("cell"), e["shape"])
        for s in c.get("corrections", []):
            for e in s["examples"]:
                e["before"] = before(e.get("cell"), e.get("before_shape", ""))
                e["after"] = in_csv.get((c["column"], e.get("cell")), f"shape {e.get('after_shape')}")
        for e in (c.get("refused") or {}).get("examples", []):
            e["before"] = before(e.get("cell"), e.get("before_shape", ""))
    for s in rep.get("samples", []):
        for col, v in s["cells"].items():
            shape_b, shape_a = v["before"], v["after"]
            v["before"] = before(v.get("cell"), shape_b)
            if shape_a is not None and not s.get("exception"):
                v["after"] = in_csv.get((col, v.get("cell")), f"shape {shape_a}")
    return rep
