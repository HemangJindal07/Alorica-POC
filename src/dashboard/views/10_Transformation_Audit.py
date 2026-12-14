"""Audit: every action taken from the dashboard (run, retry, approve, mapping change, demo action)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

import transform_data as td  # noqa: E402
import transform_ui as ui  # noqa: E402

ui.setup("Activity", "Who did what, and when.")

rows = td.audit_rows()
if not rows:
    st.info("No dashboard action recorded in this workspace yet.")
    st.stop()


def _details(d: str | None) -> str:
    try:
        o = json.loads(d or "{}")
    except ValueError:
        return d or ""
    return ", ".join(f"{k}: {v}" for k, v in o.items() if v not in (None, "", [], {}) and k != "output")


st.dataframe([{"When": ui.when(r["at"]), "Who": r["who"], "Action": r["action"], "Target": r["target"],
               "Result": r["result"], "Details": _details(r["details"])} for r in rows],
             hide_index=True, use_container_width=True)
st.caption(f"{len(rows)} action(s), newest first. Stored in `{ui.short(td.out_root() / 'transform.db')}`.")
