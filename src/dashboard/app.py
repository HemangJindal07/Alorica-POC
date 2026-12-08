"""
Data Acquisition Dashboard
--------------------------
Shows the clients scheduled for extraction (client, source, accepted file
types, schedule), whether each one runs automatically, and what its last run did.

Two ways to acquire a client's files, both through ingestion.service.run_feed:
  * automatically  - the orchestrator (src/orchestrator/main.py) runs the client at its scheduled time
  * manually       - the analyst clicks "Start acquisition"

Each run receives the files waiting at the client's sources (a shared folder, a
SharePoint library, or both): accepted file types go to
landing/<client>/raw/ (other types to failed/), then a format check decides
whether the file is renamed and moved to processed/ or moved to failed/.
Every file is recorded in the database and the latest run is shown under the
client's row.

Run from the project root:  streamlit run src/dashboard/app.py
(and, in a second terminal, the scheduler:  python src/orchestrator/main.py)
"""

import html
import logging
import sys
from datetime import datetime, time, timezone
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # makes the `ingestion` package importable

from ingestion import acquisition, checks, database, landing, schedule, service, sharepoint  # noqa: E402
from ingestion.sources import ALL_SOURCES, SHAREPOINT, SHARED_FOLDER  # noqa: E402

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Page setup
# --------------------------------------------------------------------------
st.set_page_config(
    page_title="Data Acquisition Dashboard",
    page_icon="🗂️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
database.init_db()  # creates / migrates the SQLite file (cheap and idempotent)
clients = database.get_clients()

# Make sure every client has its landing folders (covers clients added before this feature).
for _client in clients:
    landing.create_client_folders(_client["folder_name"])

FREQUENCIES = ["Daily", "Weekly", "Monthly"]
SCHEDULER_ALIVE_SECONDS = 120   # the orchestrator counts as running if it checked in this recently
AUTO_REFRESH_SECONDS = 10       # how often the page checks for runs started by the orchestrator

# UI state only (clients and runs live in the database)
for _key, _default in (("show_add_form", False), ("flash", None), ("form_error", None), ("acq_focus", None)):
    if _key not in st.session_state:
        st.session_state[_key] = _default


# --------------------------------------------------------------------------
# Action
# --------------------------------------------------------------------------
def initiate_acquisition(client: dict) -> dict:
    """Manual trigger: acquire the client's files now.

    This is the same code path the orchestrator uses for scheduled runs, so a
    manual run is recorded in the run history just like an automatic one.
    Raises service.RunInProgressError if the client is already running.
    Returns the finished run (a dict from the runs table).
    """
    return service.run_feed(client, service.MANUAL)


# --------------------------------------------------------------------------
# Styling
# --------------------------------------------------------------------------
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap');

    :root {
        --ink: #1B2A41;
        --muted: #667085;
        --line: #E3E8EF;
        --canvas: #F4F6F9;
        --surface: #FFFFFF;
        --accent: #0F6CBD;
        --accent-dark: #0B5499;
        --accent-soft: #E8F1FA;
    }

    html, body, [class*="css"], .stApp {
        font-family: 'IBM Plex Sans', system-ui, sans-serif;
        color: var(--ink);
    }
    .stApp { background: var(--canvas); }
    /* Light-touch chrome clean-up. We deliberately do NOT hide the header or
       the toolbar: Streamlit places the sidebar collapse / expand button there,
       so hiding them makes a collapsed sidebar impossible to re-open. */
    footer { visibility: hidden; }
    header[data-testid="stHeader"] { background: transparent; }
    [data-testid="stDecoration"],
    [data-testid="stAppDeployButton"], .stAppDeployButton, .stDeployButton,
    [data-testid="stMainMenu"], #MainMenu { display: none; }
    .block-container { max-width: 1280px; padding-top: 3.2rem; padding-bottom: 3rem; }

    /* ---- Page header ---- */
    .page-title { font-size: 1.85rem; font-weight: 600; letter-spacing: -0.015em; margin: 0; }
    .page-sub   { color: var(--muted); font-size: 0.95rem; margin: 0.25rem 0 0 0; }
    .header-meta { text-align: right; color: var(--muted); font-size: 0.85rem; padding-top: 0.6rem; }
    .header-meta b { color: var(--ink); font-weight: 500; }
    .header-rule { border: 0; border-top: 1px solid var(--line); margin: 1.4rem 0 1.2rem 0; }

    /* ---- Column header ---- */
    .col-head { color: var(--muted); font-size: 0.8rem; font-weight: 500; padding: 0 0.25rem 0.5rem 0.25rem; }

    /* ---- Client row (bordered container) ---- */
    div[data-testid="stVerticalBlockBorderWrapper"] {
        background: var(--surface);
        border: 1px solid var(--line) !important;
        border-radius: 10px;
        box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04);
        padding: 0.15rem 0.35rem;
        margin-bottom: 0.15rem;
    }
    div[data-testid="stVerticalBlockBorderWrapper"]:hover { border-color: #C9D3E0 !important; }

    /* Client cell */
    .client { display: flex; align-items: center; gap: 0.8rem; min-height: 56px; }
    .avatar {
        width: 38px; height: 38px; flex: 0 0 38px; border-radius: 8px;
        background: var(--accent-soft); color: var(--accent);
        display: flex; align-items: center; justify-content: center;
        font-weight: 600; font-size: 0.95rem;
    }
    .client-name { font-weight: 600; font-size: 0.97rem; line-height: 1.25; }

    /* Source cell */
    .cell { display: flex; flex-direction: column; justify-content: center; min-height: 56px; }
    .source-top { display: flex; align-items: center; gap: 0.45rem; font-weight: 500; font-size: 0.92rem; white-space: nowrap; }
    .sp-dot {
        width: 18px; height: 18px; border-radius: 5px; background: #036C70; color: #fff;
        font-size: 0.68rem; font-weight: 600; display: inline-flex; align-items: center; justify-content: center;
    }
    .sub { color: var(--muted); font-size: 0.82rem; margin-top: 0.15rem; }

    /* File types cell */
    .chips { display: flex; flex-wrap: wrap; gap: 0.3rem; }
    .chip {
        font-size: 0.78rem; font-weight: 500; color: var(--ink);
        background: #F1F5F9; border: 1px solid var(--line); border-radius: 6px; padding: 0.2rem 0.55rem;
    }

    /* Schedule cell */
    .sched-top { font-weight: 500; font-size: 0.92rem; }

    /* ---- Action button ---- */
    button[kind="primary"], button[kind="primaryFormSubmit"],
    button[data-testid="stBaseButton-primary"], button[data-testid="stBaseButton-primaryFormSubmit"] {
        width: 100%;
        background: var(--accent); color: #fff; border: 1px solid var(--accent);
        border-radius: 8px; font-family: 'IBM Plex Sans', sans-serif;
        font-weight: 500; font-size: 0.88rem; padding: 0.55rem 0.9rem;
        transition: background 0.15s ease, border-color 0.15s ease;
    }
    button[kind="primary"]:hover, button[kind="primaryFormSubmit"]:hover,
    button[data-testid="stBaseButton-primary"]:hover, button[data-testid="stBaseButton-primaryFormSubmit"]:hover,
    button[kind="primary"]:active, button[kind="primaryFormSubmit"]:active,
    button[data-testid="stBaseButton-primary"]:active, button[data-testid="stBaseButton-primaryFormSubmit"]:active {
        background: var(--accent-dark); border-color: var(--accent-dark); color: #fff;
    }
    button[kind="primary"]:focus-visible, button[kind="primaryFormSubmit"]:focus-visible { outline: 3px solid #9CC7EE; outline-offset: 2px; }

    /* ---- Sidebar ---- */
    section[data-testid="stSidebar"] { background: var(--surface); border-right: 1px solid var(--line); }
    section[data-testid="stSidebar"] .block-container,
    section[data-testid="stSidebar"] div[data-testid="stSidebarUserContent"] { padding-top: 1.6rem; }
    .side-title { font-size: 1.05rem; font-weight: 600; margin: 0; }
    .side-sub   { color: var(--muted); font-size: 0.85rem; margin: 0.2rem 0 1rem 0; line-height: 1.4; }
    .side-rule  { border: 0; border-top: 1px solid var(--line); margin: 1rem 0; }
    .side-stat  { display: flex; justify-content: space-between; font-size: 0.88rem; padding: 0.3rem 0; }
    .side-stat span:first-child { color: var(--muted); }
    .side-form-title { font-size: 0.95rem; font-weight: 600; margin: 0 0 0.6rem 0; }

    section[data-testid="stSidebar"] label p { font-size: 0.84rem; font-weight: 500; color: var(--ink); }
    section[data-testid="stSidebar"] input,
    section[data-testid="stSidebar"] div[data-baseweb="select"] > div {
        border-radius: 8px; font-family: 'IBM Plex Sans', sans-serif;
    }
    section[data-testid="stSidebar"] div[data-testid="stForm"] {
        border: 1px solid var(--line); border-radius: 10px; padding: 1rem; background: #FBFCFD;
    }
    /* Secondary buttons (Cancel / Close) */
    button[kind="secondary"], button[kind="secondaryFormSubmit"],
    button[data-testid="stBaseButton-secondary"], button[data-testid="stBaseButton-secondaryFormSubmit"] {
        width: 100%; border-radius: 8px; font-weight: 500; font-size: 0.88rem;
        background: var(--surface); color: var(--ink); border: 1px solid #CBD5E1;
    }
    button[kind="secondary"]:hover, button[kind="secondaryFormSubmit"]:hover,
    button[data-testid="stBaseButton-secondary"]:hover, button[data-testid="stBaseButton-secondaryFormSubmit"]:hover {
        background: #F1F5F9; color: var(--ink); border-color: #CBD5E1;
    }

    /* ---- Client filter ---- */
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div { border-radius: 8px; background: var(--surface); }

    /* ---- Acquisition results (inside a client row) ---- */
    div[data-testid="stExpander"] { border: none; background: transparent; margin-top: 0.15rem; }
    div[data-testid="stExpander"] details { border: none; border-top: 1px solid var(--line); border-radius: 0; background: transparent; }
    div[data-testid="stExpander"] summary { padding: 0.65rem 0.25rem 0.35rem 0.25rem; }
    div[data-testid="stExpander"] summary p { font-size: 0.85rem; color: var(--muted); }
    div[data-testid="stExpander"] div[data-testid="stExpanderDetails"] { padding: 0 0.25rem 0.4rem 0.25rem; }

    .res-row {
        display: grid; grid-template-columns: minmax(0, 3fr) 0.8fr 1.1fr minmax(0, 4.2fr);
        gap: 0.9rem; align-items: center; padding: 0.5rem 0; border-top: 1px solid var(--line);
    }
    .res-file { font-family: 'IBM Plex Mono', monospace; font-size: 0.84rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .res-detail { color: var(--muted); font-size: 0.85rem; }
    .res-type { color: var(--muted); font-size: 0.82rem; }
    .res-src { color: var(--muted); font-size: 0.75rem; margin-top: 0.1rem; }
    .pill { display: inline-block; width: fit-content; font-size: 0.75rem; font-weight: 500; padding: 0.15rem 0.6rem; border-radius: 999px; }
    .pill-processed, .pill-transferred { background: #E7F6EC; color: #157F3B; }
    .pill-failed      { background: #FDECEC; color: #B42318; }
    .pill-skipped     { background: #EEF1F5; color: #475467; }
    .res-failed-detail { color: #B42318; }

    /* ---- Schedule / auto-run ---- */
    .cell { min-width: 0; }
    .source-top .src-text { overflow: hidden; text-overflow: ellipsis; }
    .cell .sub { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .src + .src { margin-top: 0.45rem; }
    .sp-folder { background: #475467; }
    .sched-next { color: var(--muted); font-size: 0.82rem; margin-top: 0.15rem; }
    .sched-next.off { color: #98A2B3; }

    /* ---- Scheduler status (sidebar) ---- */
    .status-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 0.45rem; }
    .dot-on  { background: #12B76A; }
    .dot-off { background: #F04438; }
    .side-hint { color: var(--muted); font-size: 0.78rem; line-height: 1.4; margin-top: 0.2rem; }
    .side-hint code { font-size: 0.75rem; }

    /* Align widgets vertically with the text cells */
    div[data-testid="stHorizontalBlock"] { align-items: center; }
    </style>
    """,
    unsafe_allow_html=True,
)

# --------------------------------------------------------------------------
# Sidebar: add client
# --------------------------------------------------------------------------
def save_client() -> None:
    """'Save client' callback: validate, store in the database and create the landing folders."""
    ss = st.session_state
    name = ss["f_name"].strip()
    chosen_sources = [src for src in ALL_SOURCES if src in ss["f_sources"]]   # keep the standard order
    uses_sharepoint = SHAREPOINT in chosen_sources
    site = ss.get("f_site", "").strip() if uses_sharepoint else ""
    folder = ss.get("f_folder", "").strip() if uses_sharepoint else ""
    file_types = [t for t in checks.FILE_TYPES if t in ss["f_types"]]   # keep the standard order
    frequency = ss["f_freq"]

    if not name:
        ss.form_error = "Enter the client name."
        return
    if not chosen_sources:
        ss.form_error = "Select at least one source."
        return
    if uses_sharepoint and not (site and folder):
        ss.form_error = "Enter the SharePoint site and folder path."
        return
    if not file_types:
        ss.form_error = "Select at least one file type."
        return

    run_day = {"Weekly": ss.get("f_day_weekly"), "Monthly": ss.get("f_day_monthly")}.get(frequency)
    try:
        folder_name = database.add_client(
            name, site, folder, file_types, frequency, ss["f_time"].strftime("%H:%M"), run_day, ss["f_auto"],
            sources=chosen_sources,
        )
    except database.ClientExistsError:
        ss.form_error = f"A client named “{name}” already exists."
        return
    except Exception:
        logger.exception("Could not save client %s", name)
        ss.form_error = "Couldn't save the client to the database. Check the logs and try again."
        return

    # landing/<folder_name>/{raw,processed,failed}
    try:
        landing.create_client_folders(folder_name)
    except OSError:
        # The client is saved; the folders are re-created on the next run.
        logger.exception("Could not create landing folders for %s", folder_name)

    ss.form_error = None
    ss.flash = f"{name} added to the schedule"
    ss.show_add_form = False


def scheduler_alive() -> bool:
    seen = database.scheduler_last_seen()
    return seen is not None and (datetime.now(timezone.utc) - seen).total_seconds() < SCHEDULER_ALIVE_SECONDS


def close_form() -> None:
    st.session_state.show_add_form = False
    st.session_state.form_error = None


def toggle_auto_run(client_id: int) -> None:
    database.set_auto_run(client_id, st.session_state[f"auto_{client_id}"])


with st.sidebar:
    st.markdown(
        """
        <p class="side-title">Client management</p>
        <p class="side-sub">Add a client and the SharePoint file to extract for them.</p>
        """,
        unsafe_allow_html=True,
    )

    if not st.session_state.show_add_form:
        if st.button("Add client", key="open_add_form", type="primary", use_container_width=True):
            st.session_state.show_add_form = True
            st.rerun()
    else:
        with st.container(border=True):
            st.markdown('<p class="side-form-title">New client</p>', unsafe_allow_html=True)
            st.text_input("Client name", key="f_name", placeholder="e.g. Contoso Ltd.")
            chosen = st.multiselect(
                "Sources",
                ALL_SOURCES,
                key="f_sources",
                placeholder="Where do this client's files come from?",
                help="Shared folder: files in source/<Client name>/. SharePoint: a document library on SharePoint.",
            )
            if SHAREPOINT in chosen:
                library = sharepoint.default_library() or "Library"
                st.text_input(
                    "SharePoint site", key="f_site", value=sharepoint.default_site(),
                    placeholder="e.g. Alorica-POC",
                    help="The site name in its URL: https://<tenant>.sharepoint.com/sites/<this part>",
                )
                st.text_input(
                    "SharePoint folder", key="f_folder", placeholder=f"e.g. {library} / Client name",
                    help="The document library, then the folder: <Library> / <Folder>",
                )
            st.multiselect(
                "File types",
                list(checks.FILE_TYPES),
                key="f_types",
                placeholder="Select the types this client sends",
                help="Files of these types go to raw and are format-checked. Any other type goes to failed.",
            )

            frequency = st.selectbox("Frequency", FREQUENCIES, key="f_freq")
            if frequency == "Weekly":
                st.selectbox("Run on", range(7), key="f_day_weekly", format_func=lambda i: schedule.WEEKDAYS[i])
            elif frequency == "Monthly":
                st.selectbox(
                    "Day of month", range(1, 32), key="f_day_monthly",
                    help="In shorter months the run happens on the last day.",
                )
            st.time_input(
                f"Extraction time ({schedule.timezone_name()})", value=time(6, 0), step=900, key="f_time"
            )
            st.checkbox(
                "Run automatically", value=True, key="f_auto",
                help="The scheduler acquires this client's files at the time above. "
                "Turn off for manual-only clients.",
            )

            if st.session_state.form_error:
                st.error(st.session_state.form_error)

            st.button("Save client", type="primary", use_container_width=True, on_click=save_client)
            st.button("Cancel", type="secondary", use_container_width=True, on_click=close_form)

    alive = scheduler_alive()
    auto_count = sum(1 for c in clients if c["auto_run"])

    st.markdown('<hr class="side-rule">', unsafe_allow_html=True)
    st.markdown(
        f"""
        <div class="side-stat"><span>Clients scheduled</span><span><b>{len(clients)}</b></span></div>
        <div class="side-stat"><span>Auto-run on</span><span><b>{auto_count}</b> of {len(clients)}</span></div>
        <div class="side-stat"><span>Scheduler</span>
            <span><span class="status-dot {'dot-on' if alive else 'dot-off'}"></span>{'Running' if alive else 'Offline'}</span></div>
        """,
        unsafe_allow_html=True,
    )
    if not alive:
        st.markdown(
            '<div class="side-hint">Automatic runs need the scheduler. Start it with '
            "<code>python src/orchestrator/main.py</code></div>",
            unsafe_allow_html=True,
        )

if st.session_state.flash:
    st.toast(st.session_state.flash, icon="✅")
    st.session_state.flash = None

# --------------------------------------------------------------------------
# Header
# --------------------------------------------------------------------------
left, right = st.columns([3, 2])
with left:
    st.markdown(
        """
        <h1 class="page-title">Data Acquisition Dashboard</h1>
        <p class="page-sub">Client files scheduled for extraction from SharePoint.</p>
        """,
        unsafe_allow_html=True,
    )
with right:
    st.markdown(
        f"""
        <div class="header-meta">
            <b>{len(clients)}</b> clients scheduled<br>
            {datetime.now(timezone.utc).strftime("%d %b %Y, %I:%M %p")} UTC
        </div>
        """,
        unsafe_allow_html=True,
    )

st.markdown('<hr class="header-rule">', unsafe_allow_html=True)

# --------------------------------------------------------------------------
# Client filter
# --------------------------------------------------------------------------
filter_col, _ = st.columns([3, 9])
selected = filter_col.selectbox(
    "Client", ["All clients", *[c["name"] for c in clients]], label_visibility="collapsed"
)
visible_clients = clients if selected == "All clients" else [c for c in clients if c["name"] == selected]

# --------------------------------------------------------------------------
# Table header
# --------------------------------------------------------------------------
COLS = [2.1, 3.3, 2.5, 2.1, 0.9, 1.9]
heads = st.columns(COLS)
for col, label in zip(heads, ["Client", "Source location", "File types", "Extraction schedule", "Auto-run", "Action"]):
    col.markdown(f'<div class="col-head">{label}</div>', unsafe_allow_html=True)

# --------------------------------------------------------------------------
# Results panel
# --------------------------------------------------------------------------
STATUS_LABEL = {
    acquisition.PROCESSED: "Processed",
    acquisition.FAILED: "Failed",
    acquisition.SKIPPED: "Skipped",
    "transferred": "Transferred",   # runs recorded before the processing step existed
}


def _utc(iso: str) -> str:
    """'2026-12-02T06:00:00+00:00' -> '02 Dec, 06:00 AM UTC'"""
    return datetime.fromisoformat(iso).strftime("%d %b, %I:%M %p") + " UTC"


def render_results(client: dict, run: dict) -> None:
    """Show the outcome of the client's latest run (manual or scheduled), inside its row."""
    who = "Scheduled" if run["trigger"] == service.SCHEDULED else "Manual"
    status = run["status"]

    if status == "running":
        st.info(f"{who} run in progress since {_utc(run['started_at'])}…", icon="⏳")
        return
    if status == "missed":
        st.warning(f"The scheduled run for {_utc(run['scheduled_for'])} was missed. {run['message']}", icon="⚠️")
        return
    if status == "error":
        st.error(f"{who} run at {_utc(run['started_at'])} could not run. {run['message']}", icon="⚠️")
        return

    label = (
        f"Last run  ·  {who}  ·  {_utc(run['started_at'])}  ·  "
        f"{run['processed']} processed  ·  {run['failed']} failed"
    )
    if run["skipped"]:
        label += f"  ·  {run['skipped']} skipped"

    details = run["details"]
    with st.expander(label, expanded=st.session_state.acq_focus == client["id"]):
        rows = "".join(
            f"""
            <div class="res-row">
                <div style="min-width:0">
                    <div class="res-file" title="{html.escape(f['name'])}">{html.escape(f['name'])}</div>
                    <div class="res-src">{html.escape(f.get('source') or '')}</div>
                </div>
                <div class="res-type">{html.escape(f.get('type') or '-')}</div>
                <div><span class="pill pill-{f['status']}">{STATUS_LABEL.get(f['status'], f['status'].title())}</span></div>
                <div class="res-detail{' res-failed-detail' if f['status'] == acquisition.FAILED else ''}">{html.escape(f['detail'])}</div>
            </div>"""
            for f in details["files"]
        )
        st.markdown(rows, unsafe_allow_html=True)


# --------------------------------------------------------------------------
# Client rows
# --------------------------------------------------------------------------
now_utc = datetime.now(timezone.utc)

for client in visible_clients:
    initials = html.escape("".join(w[0] for w in client["name"].split()[:2]).upper())
    name = html.escape(client["name"])
    site = html.escape(client["site"])
    folder = html.escape(client["folder"])

    # Source cell: one block per source the client uses
    source_blocks = ""
    for source in client["sources"]:
        if source == SHAREPOINT:
            source_blocks += (
                '<div class="src"><div class="source-top"><span class="sp-dot">S</span>'
                f'<span class="src-text">SharePoint &middot; {site}</span></div><div class="sub" title="{folder}">{folder}</div></div>'
            )
        elif source == SHARED_FOLDER:
            source_blocks += (
                '<div class="src"><div class="source-top"><span class="sp-dot sp-folder">F</span>'
                f'<span class="src-text">Shared folder</span></div><div class="sub">source/{name}</div></div>'
            )
    source_blocks = source_blocks or '<div class="sub">No source set</div>'
    chips = "".join(f'<span class="chip">{html.escape(t)}</span>' for t in client["file_types"]) or (
        '<span class="sub">None set</span>'
    )

    # Schedule cell: "Daily · 06:00 AM UTC" + the next automatic run (or "Auto-run off")
    run_time = datetime.strptime(client["run_time"], "%H:%M").strftime("%I:%M %p")
    sched_top = html.escape(f"{schedule.frequency_label(client)} · {run_time} {schedule.timezone_name()}")
    next_slot = schedule.next_slot(client, now_utc) if client["auto_run"] else None
    if next_slot:
        sched_next = "Next: " + next_slot.astimezone(schedule.schedule_tz()).strftime("%a %d %b, %I:%M %p")
        sched_next_class = "sched-next"
    else:
        sched_next, sched_next_class = "Auto-run off", "sched-next off"

    with st.container(border=True):
        c_client, c_source, c_file, c_sched, c_auto, c_action = st.columns(COLS)

        c_client.markdown(
            f"""
            <div class="client">
                <div class="avatar">{initials}</div>
                <div class="client-name">{name}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        c_source.markdown(
            f'<div class="cell">{source_blocks}</div>',
            unsafe_allow_html=True,
        )

        c_file.markdown(
            f"""
            <div class="cell">
                <div class="chips">{chips}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        c_sched.markdown(
            f"""
            <div class="cell">
                <div class="sched-top">{sched_top}</div>
                <div class="{sched_next_class}">{sched_next}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        c_auto.toggle(
            "Auto-run",
            value=client["auto_run"],
            key=f"auto_{client['id']}",
            label_visibility="collapsed",
            on_change=toggle_auto_run,
            args=(client["id"],),
            help="Run this client automatically at its scheduled time.",
        )

        if c_action.button("Start acquisition", key=f"acq_{client['id']}", type="primary"):
            st.session_state.acq_focus = client["id"]
            try:
                with st.spinner(f"Acquiring files for {client['name']}…"):
                    run = initiate_acquisition(client)
            except service.RunInProgressError:
                st.toast(f"{client['name']}: a run is already in progress", icon="⏳")
            except Exception:
                logger.exception("Manual run failed for client %s", client["id"])
                st.toast(f"{client['name']}: acquisition failed", icon="⚠️")
            else:
                if run["status"] == "error":
                    st.toast(f"{client['name']}: acquisition could not run", icon="⚠️")
                else:
                    message = f"{client['name']}: {run['processed']} processed"
                    if run["failed"]:
                        message += f", {run['failed']} failed"
                    st.toast(message, icon="⚠️" if run["failed"] else "✅")

        latest = database.latest_run(client["id"])
        if latest:
            render_results(client, latest)


# --------------------------------------------------------------------------
# Live updates
# --------------------------------------------------------------------------
# Streamlit only redraws when someone interacts with the page, so a run started by
# the orchestrator would stay invisible. This invisible fragment checks the run
# history every few seconds and refreshes the whole page when something changed
# (a run started or finished, or the scheduler went online / offline).
def _page_state() -> tuple:
    return database.runs_signature(), scheduler_alive()


@st.fragment(run_every=AUTO_REFRESH_SECONDS)
def refresh_when_runs_change(shown_state: tuple) -> None:
    if _page_state() != shown_state:
        st.rerun()


refresh_when_runs_change(_page_state())