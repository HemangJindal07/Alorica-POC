"""Hand-filled draft forms (v2) describing F1 and F3: what an ideal model reply looks like.
Labels only, no client data. Items refer to header columns ('Start#2') or line fields ('Agent:#1')."""


def fld(typ, label_before="", in_parentheses=False, trim=False):
    return {"type": typ, "label_before": label_before, "in_parentheses": in_parentheses, "trim": trim}


def cell(col, label, *fields):
    return {"col": col, "label": label, "fields": list(fields)}


def cond(col, kind, value=""):
    return {"col": col, "kind": kind, "value": value}


def out(name, item, fill_down="", convert="passthrough"):
    return {"name": name, "item": item, "fill_down": fill_down, "convert": convert}


def check(kind, level="", columns=(), start="", end="", overnight_ok=False, items=()):
    return {"kind": kind, "level": level, "columns": list(columns), "start": start, "end": end,
            "overnight_ok": overnight_ok, "items": list(items)}


F3_FORM = {
    "title": "Agent Schedules",
    "title_repeats_per_section": True,
    "header": {"labels": ["Date", "Start", "End", "Scheduled Activity", "Start", "End"],
               "cols": ["C", "D", "E", "F", "H", "K"], "repeats": True, "last_col": "L"},
    "report_lines": [{"cells": [cell("B", "Date Range:", fld("date"), fld("date", "-"))]}],
    "levels": [{"start": {"cells": [cell("B", "Agent:", fld("id_token"), fld("rest_of_text"))]},
                "key": ["Agent:#1"], "continuation": "adjacent_same_key", "has_orphan_headers": True,
                "context_lines": []}],
    "noise_lines": [{"col": "B", "prefix": p} for p in (
        "Report Parameters", "Report By:", "Activity code description:", "Activity code icon:",
        "New page after each agent:", "Sort:", "Generation Date:", "NICE Workforce Management")],
    "totals": [],
    "excludes": [{"conditions": [cond("C", "date_text"), cond("D", "equals", "Off"), cond("G", "empty")],
                  "reason": "Days off are not in the reference.", "sum_in_totals": False}],
    "data_row": {"conditions": [cond("G", "text"), cond("H", "time_text"), cond("K", "time_text")]},
    "output": [out("Date", "Date", "Agent:"), out("Agent ID", "Agent:#1"), out("Agent Name", "Agent:#2"),
               out("Schedule Start", "Start", "Agent:"), out("Schedule End", "End", "Agent:"),
               out("Activity", "Scheduled Activity"), out("Actual Start", "Start#2"), out("Actual End", "End#2")],
    "dropped": [{"item": "Date Range:", "reason": "Report metadata, not in the reference."}],
    "checks": [check("time_order", start="Start#2", end="End#2", overnight_ok=True)],
}

F1_FORM = {
    "title": "EMPLOYEE ACTIVITY ROLL UP",
    "title_repeats_per_section": False,
    "header": {"labels": ["Activity", "Paid Time (Hours)", "Unpaid Time (Hours)", "Total Time (Hours)"],
               "cols": ["B", "D", "H", "I"], "repeats": False, "last_col": "J"},
    "report_lines": [
        {"cells": [cell("C", "From:", fld("date"), fld("time")), cell("G", "Filter By:", fld("rest_of_text", trim=True))]},
        {"cells": [cell("C", "To:", fld("date"), fld("time")), cell("G", "Time Zone:", fld("rest_of_text", trim=True))]}],
    "levels": [{"start": {"cells": [cell("B", "Employee:", fld("rest_of_text", trim=True)),
                                    cell("H", "ID:", fld("id_token"))]},
                "key": ["ID:#1"], "continuation": "none", "has_orphan_headers": False,
                "context_lines": [{"cells": [cell("B", "Supervisor:", fld("rest_of_text", trim=True))]}]}],
    "noise_lines": [],
    "totals": [{"level": "Employee:", "line": {"cells": [cell("B", "Totals:")]},
                "numeric_columns": ["Paid Time (Hours)", "Unpaid Time (Hours)", "Total Time (Hours)"]}],
    "excludes": [{"conditions": [cond("B", "equals", "Records Merge Activity"), cond("D", "number"),
                                 cond("H", "number"), cond("I", "number")],
                  "reason": "Not in the reference; the totals include them.", "sum_in_totals": True}],
    "data_row": {"conditions": [cond("B", "text"), cond("D", "number"), cond("H", "number"), cond("I", "number")]},
    "output": [out("Date", "From:#1"), out("Name", "Employee:"), out("Agent ID", "ID:"), out("Activity", "Activity"),
               out("Duration", "Total Time (Hours)", convert="excel_general")],
    "dropped": [{"item": "Paid Time (Hours)", "reason": "Only the total duration is in the reference."},
                {"item": "Unpaid Time (Hours)", "reason": "Only the total duration is in the reference."},
                {"item": "From:#2", "reason": "Report metadata, not in the reference."},
                {"item": "To:", "reason": "Report metadata, not in the reference."},
                {"item": "Filter By:", "reason": "Report metadata, not in the reference."},
                {"item": "Time Zone:", "reason": "Report metadata, not in the reference."},
                {"item": "Supervisor:", "reason": "Context only; the reference has no supervisor column."}],
    "checks": [check("block_totals", "Employee:", ["Paid Time (Hours)", "Unpaid Time (Hours)", "Total Time (Hours)"]),
               check("row_sum", columns=["Paid Time (Hours)", "Unpaid Time (Hours)", "Total Time (Hours)"])],
}
