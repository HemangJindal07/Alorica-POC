"""
Data Acquisition Dashboard
--------------------------
Shows the client files scheduled for extraction (client, SharePoint source,
expected file, schedule) with a button per client to start acquisition.
The sidebar lets the analyst onboard a new client, which is stored in SQLite
(see database.py).

Start acquisition copies the client's files from source/<client>/ into
landing/<client>/raw/ (files that fail the checks go to failed/) and shows
the outcome under the client's row (see acquisition.py).

Onboarding a client also creates landing/<client-name-slug>/{raw,processed,failed}
(see landing.py).

Run from the project root:  streamlit run src/dashboard/app.py
"""

import html
import logging
from datetime import datetime, time

import streamlit as st

import acquisition
import database
import landing
from acquisition import AcquisitionError, AcquisitionResult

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

# UI state only (the client list itself now lives in the database)
if "show_add_form" not in st.session_state:
    st.session_state.show_add_form = False
if "flash" not in st.session_state:
    st.session_state.flash = None
if "acq_results" not in st.session_state:
    st.session_state.acq_results = {}   # client id -> AcquisitionResult, or an error message (str)
if "acq_focus" not in st.session_state:
    st.session_state.acq_focus = None   # client whose results panel opens automatically


# --------------------------------------------------------------------------
# Action
# --------------------------------------------------------------------------
def initiate_acquisition(client: dict) -> AcquisitionResult:
    """Acquire the client's files from the source folder into landing/<client>/raw/.

    Files that fail validation go to landing/<client>/failed/ instead.
    Raises AcquisitionError if the acquisition can't run at all.

    NOTE: the source is a shared folder (source/<client>/) for now;
    SharePoint will replace it later.
    """
    return acquisition.acquire(client)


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

    /* File cell */
    .file {
        font-family: 'IBM Plex Mono', monospace; font-size: 0.84rem;
        background: #F6F8FB; border: 1px solid var(--line); border-radius: 6px;
        padding: 0.3rem 0.55rem; display: inline-block; width: fit-content; max-width: 100%;
        overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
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
        display: grid; grid-template-columns: minmax(0, 3.2fr) 1.3fr minmax(0, 4fr);
        gap: 0.9rem; align-items: center; padding: 0.5rem 0; border-top: 1px solid var(--line);
    }
    .res-file { font-family: 'IBM Plex Mono', monospace; font-size: 0.84rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .res-detail { color: var(--muted); font-size: 0.85rem; }
    .res-source { color: var(--muted); font-size: 0.8rem; padding: 0.1rem 0 0.4rem 0; }
    .pill { display: inline-block; width: fit-content; font-size: 0.75rem; font-weight: 500; padding: 0.15rem 0.6rem; border-radius: 999px; }
    .pill-transferred { background: #E7F6EC; color: #157F3B; }
    .pill-failed      { background: #FDECEC; color: #B42318; }
    .pill-skipped     { background: #EEF1F5; color: #475467; }
    .res-failed-detail { color: #B42318; }

    /* Align widgets vertically with the text cells */
    div[data-testid="stHorizontalBlock"] { align-items: center; }
    </style>
    """,
    unsafe_allow_html=True,
)

# --------------------------------------------------------------------------
# Sidebar: add client
# --------------------------------------------------------------------------
def add_client(name, site, folder, file, frequency, run_time) -> "str | None":
    """Validate and save a new client. Returns an error message or None."""
    name, site, folder, file = (v.strip() for v in (name, site, folder, file))

    if not all([name, site, folder, file]):
        return "Fill in the client name, SharePoint site, folder path and expected file."

    try:
        folder_name = database.add_client(name, site, folder, file, frequency, run_time.strftime("%H:%M"))
    except database.ClientExistsError:
        return f"A client named “{name}” already exists."
    except Exception:
        logger.exception("Could not save client %s", name)
        return "Couldn't save the client to the database. Check the logs and try again."

    # landing/<folder_name>/{raw,processed,failed}
    try:
        landing.create_client_folders(folder_name)
    except OSError:
        # The client is saved; the folders are re-created on the next run.
        logger.exception("Could not create landing folders for %s", folder_name)
    return None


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
        st.markdown('<p class="side-form-title">New client</p>', unsafe_allow_html=True)
        with st.form("add_client_form", clear_on_submit=False, border=False):
            f_name = st.text_input("Client name", placeholder="e.g. Contoso Ltd.")
            f_site = st.text_input("SharePoint site", placeholder="e.g. Contoso-DataExchange")
            f_folder = st.text_input("Folder path", placeholder="e.g. Shared Documents / Outbound")
            f_file = st.text_input("Expected file", placeholder="e.g. Contoso_Sales_YYYYMMDD.xlsx")
            f_freq = st.selectbox("Frequency", FREQUENCIES)
            f_time = st.time_input("Extraction time", value=time(6, 0), step=900)

            submitted = st.form_submit_button("Save client", type="primary", use_container_width=True)
            cancelled = st.form_submit_button("Cancel", use_container_width=True, type="secondary")

        if submitted:
            error = add_client(f_name, f_site, f_folder, f_file, f_freq, f_time)
            if error:
                st.error(error)
            else:
                st.session_state.flash = f"{f_name.strip()} added to the schedule"
                st.session_state.show_add_form = False
                st.rerun()
        elif cancelled:
            st.session_state.show_add_form = False
            st.rerun()

    st.markdown('<hr class="side-rule">', unsafe_allow_html=True)
    st.markdown(
        f"""
        <div class="side-stat"><span>Clients scheduled</span><span><b>{len(clients)}</b></span></div>
        """,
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
            {datetime.now().strftime("%d %b %Y, %I:%M %p")}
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
COLS = [2.3, 3.5, 3.4, 1.9, 1.9]
heads = st.columns(COLS)
for col, label in zip(heads, ["Client", "Source location", "Expected file", "Extraction schedule", "Action"]):
    col.markdown(f'<div class="col-head">{label}</div>', unsafe_allow_html=True)

# --------------------------------------------------------------------------
# Results panel
# --------------------------------------------------------------------------
STATUS_LABEL = {
    acquisition.TRANSFERRED: "Transferred",
    acquisition.FAILED: "Failed",
    acquisition.SKIPPED: "Skipped",
}


def render_results(client: dict, outcome) -> None:
    """Show the outcome of the client's last acquisition, inside its row."""
    if isinstance(outcome, str):   # the run couldn't start
        st.error(outcome, icon="⚠️")
        return

    transferred = outcome.count(acquisition.TRANSFERRED)
    failed = outcome.count(acquisition.FAILED)
    skipped = outcome.count(acquisition.SKIPPED)

    label = f"Last run at {outcome.ran_at.strftime('%I:%M %p')}  ·  {transferred} transferred  ·  {failed} failed"
    if skipped:
        label += f"  ·  {skipped} skipped"

    with st.expander(label, expanded=st.session_state.acq_focus == client["id"]):
        rows = "".join(
            f"""
            <div class="res-row">
                <div class="res-file" title="{html.escape(f.name)}">{html.escape(f.name)}</div>
                <div><span class="pill pill-{f.status}">{STATUS_LABEL[f.status]}</span></div>
                <div class="res-detail{' res-failed-detail' if f.status == acquisition.FAILED else ''}">{html.escape(f.detail)}</div>
            </div>"""
            for f in outcome.files
        )
        st.markdown(
            f'<div class="res-source">Source: {html.escape(outcome.source)}/</div>{rows}',
            unsafe_allow_html=True,
        )


# --------------------------------------------------------------------------
# Client rows
# --------------------------------------------------------------------------
for client in visible_clients:
    initials = html.escape("".join(w[0] for w in client["name"].split()[:2]).upper())
    name = html.escape(client["name"])
    site = html.escape(client["site"])
    folder = html.escape(client["folder"])
    file = html.escape(client["file"])
    frequency = html.escape(client["frequency"])
    run_time = html.escape(datetime.strptime(client["run_time"], "%H:%M").strftime("%I:%M %p"))

    with st.container(border=True):
        c_client, c_source, c_file, c_sched, c_action = st.columns(COLS)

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
            f"""
            <div class="cell">
                <div class="source-top"><span class="sp-dot">S</span>SharePoint &middot; {site}</div>
                <div class="sub">{folder}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        c_file.markdown(
            f"""
            <div class="cell">
                <span class="file" title="{file}">{file}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )

        c_sched.markdown(
            f"""
            <div class="cell">
                <div class="sched-top">{frequency}</div>
                <div class="sub">at {run_time}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        if c_action.button("Start acquisition", key=f"acq_{client['id']}", type="primary"):
            st.session_state.acq_focus = client["id"]
            try:
                with st.spinner(f"Acquiring files for {client['name']}…"):
                    outcome = initiate_acquisition(client)
            except AcquisitionError as exc:
                st.session_state.acq_results[client["id"]] = str(exc)
                st.toast(f"{client['name']}: acquisition could not run", icon="⚠️")
            except Exception:
                logger.exception("Acquisition failed for client %s", client["id"])
                st.session_state.acq_results[client["id"]] = "Something unexpected went wrong. Check the logs."
                st.toast(f"{client['name']}: acquisition failed", icon="⚠️")
            else:
                st.session_state.acq_results[client["id"]] = outcome
                n_ok, n_bad = outcome.count(acquisition.TRANSFERRED), outcome.count(acquisition.FAILED)
                st.toast(
                    f"{client['name']}: {n_ok} transferred" + (f", {n_bad} failed" if n_bad else ""),
                    icon="⚠️" if n_bad else "✅",
                )

        if client["id"] in st.session_state.acq_results:
            render_results(client, st.session_state.acq_results[client["id"]])