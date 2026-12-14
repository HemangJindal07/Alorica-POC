"""
Validator: every source-map, ledger and workbook tampering the validator must catch (synthetic, Step 7).

Each case converts a synthetic workbook (dry run, tmp_path), checks the untouched result PASSES, applies one
tampering to the converter's artifacts or the workbook copy, re-validates and expects FAILED with the named
check and a problem text containing the given words. Complements test_validator_mutations.py.
"""

from __future__ import annotations

import csv
import io

import pytest

from src.validator.checks import validate
from tests.test_validator_mutations import edit_xlsx, make, rewrite_csv, rewrite_dict_csv


def _sm(o):
    return list(csv.DictReader(io.StringIO(o.sm.read_text(encoding="utf-8"), newline="")))


def _set_sm(o, row: str, col: str, **kw):
    rewrite_dict_csv(o.sm, lambda rows: [dict(r, **kw) if (r["csv_row"], r["csv_col"]) == (row, col) else r
                                         for r in rows])


def _set_led(o, excel_row: int, **kw):
    rewrite_dict_csv(o.led, lambda rows: [dict(r, **kw) if r["excel_row"] == str(excel_row) else r for r in rows])


# --------------------------------------------------------------------------- source map (F3 fixture)

def sm_bad_ref(o):
    _set_sm(o, "1", "Activity", excel_cell="G")
    return "csv_to_excel", "bad cell reference"


def sm_empty_cell(o):
    _set_sm(o, "1", "Activity", excel_cell="G9")
    return "csv_to_excel", "mapped cell is empty"


def sm_outside_span(o):
    _set_sm(o, "1", "Activity", excel_cell="C10")
    return "csv_to_excel", "outside span"


def sm_span_not_on_row(o):
    _set_sm(o, "2", "Date", origin="span")
    return "csv_to_excel", "origin span but the cell is not on the data row"


def sm_fill_without_fill_down(o):
    _set_sm(o, "2", "Activity", origin="fill_down", excel_cell="G10")
    return "csv_to_excel", "fill-down origin for a column without fill_down"


def sm_fill_from_header(o):
    _set_sm(o, "2", "Date", excel_cell="C8")
    return "csv_to_excel", "fill-down source must be an earlier data row"


def sm_fill_wrong_block(o):
    _set_sm(o, "5", "Date", origin="fill_down", excel_cell="C10")     # CSV row 5 is agent 202, C10 is agent 101
    return "csv_to_excel", "fill-down source is outside the agent block"


def sm_fill_wrong_kind(o):
    _set_sm(o, "4", "Date", origin="fill_down")
    return "csv_to_excel", "but the validator derives continuation_fill"


def sm_bad_origin_span(o):
    _set_sm(o, "1", "Activity", origin="field")
    return "csv_to_excel", "not valid for a span column"


def sm_bad_origin_field(o):
    _set_sm(o, "1", "Agent ID", origin="span")
    return "csv_to_excel", "not valid for a field column"


def sm_wrong_rule(o):
    _set_sm(o, "1", "Agent ID", rule="activity_row")
    return "csv_to_excel", "not classified by the rule named"


def sm_wrong_group(o):
    _set_sm(o, "1", "Agent ID", capture_group="agent_name")
    return "csv_to_excel", "capture group does not come from this cell"


def sm_field_other_block(o):
    m = [x for x in _sm(o) if x["csv_col"] == "Agent ID"][-1]
    rewrite_csv(o, lambda rows: [r if i != int(m["csv_row"]) else [*r[:1], "101", *r[2:]] for i, r in enumerate(rows)])
    _set_sm(o, m["csv_row"], "Agent ID", excel_cell="B6")
    return "csv_to_excel", "outside the agent block"


def sm_entry_for_empty_cell(o):
    rewrite_csv(o, lambda rows: [rows[0], [*rows[1][:5], "", *rows[1][6:]], *rows[2:]])
    return "csv_to_excel", "source-map entry for an empty CSV cell"


# --------------------------------------------------------------------------- ledger (F3 fixture: see row layout)

def led_duplicate(o):
    rewrite_dict_csv(o.led, lambda rows: rows + [rows[-1]])
    return "ledger_claims", "appears 2 times in the ledger"


def led_empty_row(o):
    rewrite_dict_csv(o.led, lambda rows: rows + [dict(rows[1], excel_row="3")])
    return "ledger_claims", "ledger row is empty in the workbook"


def led_unknown_rule(o):
    _set_led(o, 10, rule_name="no_such_rule")
    return "ledger_claims", "is not a rule of the spec"


def led_kind_mismatch(o):
    _set_led(o, 10, rule_kind="noise")
    return "ledger_claims", "ledger kind noise but rule activity_row is data"


def led_condition_false(o):
    _set_led(o, 10, rule_name="agent_header", rule_kind="block_start")
    return "ledger_claims", "the rule's condition is false on this row"


def led_cells_consumed(o):
    _set_led(o, 10, cells_consumed="G10")
    return "ledger_claims", "cells_consumed differs"


def led_subtype(o):
    _set_led(o, 13, subtype="new")
    return "ledger_claims", "ledger subtype"


def led_level(o):
    _set_led(o, 6, level="section")
    return "ledger_claims", "ledger level differs"


def led_block_key(o):
    _set_led(o, 6, block_key="999")
    return "ledger_claims", "ledger block key differs"


# --------------------------------------------------------------------------- workbook (copy in tmp_path)

def wb_hidden_column_with_data(o):
    edit_xlsx(o, lambda wb: setattr(wb.active.column_dimensions["G"], "hidden", True))
    return "excel_traps", "hidden column WITH data"


def wb_huge_number(o):
    edit_xlsx(o, lambda wb: wb.active.__setitem__("Z52", 12345678901234567.0))
    return "excel_traps", "16+ digits"


def wb_value_outside_spans(o):
    edit_xlsx(o, lambda wb: wb.active.__setitem__("Z10", "stray"))
    return "excel_to_csv", "data cell outside every span"


def wb_value_next_to_header(o):
    edit_xlsx(o, lambda wb: wb.active.__setitem__("G6", "stray"))
    return "excel_to_csv", "leftover"


CASES = [sm_bad_ref, sm_empty_cell, sm_outside_span, sm_span_not_on_row, sm_fill_without_fill_down,
         sm_fill_from_header, sm_fill_wrong_block, sm_fill_wrong_kind, sm_bad_origin_span, sm_bad_origin_field,
         sm_wrong_rule, sm_wrong_group, sm_field_other_block, sm_entry_for_empty_cell,
         led_duplicate, led_empty_row, led_unknown_rule, led_kind_mismatch, led_condition_false,
         led_cells_consumed, led_subtype, led_level, led_block_key,
         wb_hidden_column_with_data, wb_huge_number, wb_value_outside_spans, wb_value_next_to_header]


@pytest.mark.parametrize("fn", CASES, ids=lambda f: f.__name__)
def test_tampering_is_caught(fn, tmp_path):
    o = make("f3", tmp_path)
    assert validate(o.xlsx, o.report, write=False)["result"] == "PASSED"
    check, words = fn(o)
    words = (words,) if isinstance(words, str) else words
    cert = validate(o.xlsx, o.report, write=False)
    assert cert["result"] == "FAILED", fn.__name__
    c = next(c for c in cert["checks"] if c["name"] == check)
    assert c["status"] == "fail", (check, c)
    texts = [str(f.get("problem", f)) for f in c["failures"]]
    assert any(w in t for t in texts for w in words), (words, texts[:5])
