"""
Dashboard entry point: the navigation. Each entry is a page script; this file holds no page content.

- The page scripts are in views/ (not pages/), so Streamlit never lists them on its own: the sidebar shows only the
  entries below, with these labels and in this order.
- Ingestion: Data acquisition (acquisition_page.py).
- Transformation: Progress (views/0_Transformation_Files.py) is the home page.
- Reset is opened from Settings in the sidebar; Demo controls is listed in the Demo workspace only.

Run from the project root:  streamlit run src/dashboard/app.py
"""

import streamlit as st

import transform_data as td
import transform_ui as ui

st.set_page_config(page_title=ui.PRODUCT, page_icon=ui.PAGE_ICON, layout="wide")
ui.init_state()


def page(file: str, title: str, hidden: bool = False, **kw) -> st.Page:
    return st.Page(f"views/{file}.py", title=title, visibility="hidden" if hidden else "visible", **kw)


pages = {
    "Ingestion": [
        st.Page("acquisition_page.py", title="Data acquisition", url_path="acquisition"),
    ],
    "Transformation": [
        page("1_Transformation_Ready", "Ready"),
        page("2_Transformation_Run", "Run"),
        page("0_Transformation_Files", "Progress", default=True),
        page("3_Transformation_QA", "QA"),
        page("4_Transformation_Results", "Results"),
        page("14_Transformation_Cleansing", "Cleansing"),
        page("5_Transformation_Failures", "Failures"),
        page("9_Transformation_Mappings", "Mappings"),
        page("6_Transformation_Completed", "Completed"),
        page("8_Transformation_Approve", "Approve"),
        page("15_Transformation_Layout_Builder", "Layout Builder"),
        page("7_Transformation_Layouts_and_EDL", "Layouts & EDL"),
        page("13_Transformation_Issue_scan", "Issue scan"),
        page("10_Transformation_Audit", "Audit"),
        page("11_Transformation_Demo_controls", "Demo controls", hidden=not td.is_demo()),
        page("12_Transformation_Reset", "Reset", hidden=True),
    ],
}
st.navigation(pages, expanded=True).run()
