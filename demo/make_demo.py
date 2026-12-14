"""
Synthetic demo for use case 5 (Standardized Data Transformation). No client data: every name, date,
amount and ID below is invented.

Creates, under demo/:
  config/clients.yaml                       two demo clients
  config/edl/demo_orders.yaml               ONE target format (EDL) shared by both clients
  config/conversions/*.yaml                 four named, reusable conversion chains
  config/mappings/demo_customer_ids.csv     legacy customer code -> standard customer ID
  config/specs/demo_orders_report.yaml      Demo Client 1: report-style layout (title, region blocks, totals)
  config/specs/demo_order_export.yaml       Demo Client 2: a different, plain-table layout
  input/Demo Client 1/*.xlsx, input/Demo Client 2/*.xlsx      messy source workbooks
  landing/demo-client-{1,2}/{raw,processed,failed}/       the same workbooks as ingestion would leave them in
                                            raw/ (the default input source, landing_raw)
  reference/Demo Client {1,2}/*.csv         the expected CSVs, written from the clean truth table below
                                            (a third, independent statement of the right answer)

Usage:
  python demo/make_demo.py                  # (re)create everything
  python demo/make_demo.py --unmapped       # add a Client 1 file whose customer code has no mapping (generates the
                                            # demo first if there is none; an existing demo keeps its approvals)
  python demo/make_demo.py --reset          # as above, and delete demo/output and the mapping history
  python demo/make_demo.py --new-file       # only add a later, valid Client 2 file (ready detection)
  python demo/make_demo.py --exceptions-demo  # add Demo Client 3, whose EDL quarantines bad rows (use case 6)
  python demo/make_demo.py --formats-demo     # add Demo Client 4: its own EDL formats (whole amounts, MM/DD/YYYY)
                                              # and per-file cleansing approval (use case 6, UC6-4)
"""

from __future__ import annotations

import argparse
import datetime as dt
import shutil
from pathlib import Path

from openpyxl import Workbook

DEMO = Path(__file__).resolve().parent
D = dt.datetime

# --------------------------------------------------------------------------- truth and messy versions
# (clean CUSTOMER_NAME, ORDER_DATE, AMOUNT, CUSTOMER_ID) followed by how the source system writes them.

CLIENT1 = {  # region -> rows
    "North": [
        (("ALICE VEXLEY", "2026-01-15", "1250.00", "CUST-0001"), ("  alice   VEXLEY ", "15-Jan-2026", "$1,250.00", "c-001")),
        (("BOB O'NEIL", "2026-01-14", "-300.50", "CUST-0002"), ("Bob  O'Neil", D(2026, 1, 14), "(300.50)", " C-002")),
        (("JOSÉ ÁLVAREZ", "2026-01-13", "99.50", "CUST-0003"), ("josé álvarez", "13-Jan-2026", 99.5, "C-003 ")),
    ],
    "South": [
        (("CAROL DE LA CRUZ", "2026-02-28", "2000.00", "CUST-0017"), (" Carol De La Cruz", D(2026, 2, 28), "2,000", "leg-17")),
        (("DAVID MCDONALD", "2024-02-29", "10.01", "CUST-0004"), ("david mcdonald", "29-Feb-2024", 10.005, "C-004")),
        (("EVE ZHANG", "2026-01-02", "0.00", "CUST-0005"), ("Eve  Zhang", "02-Jan-2026", "$0.00", "c-005")),
    ],
}
CLIENT2 = [
    (("FRANK LIU", "2026-01-15", "-45.10", "CUST-0006"), (1006, "($45.10)", "frank   liu", "2026/01/15")),
    (("GRACE HOPPER", "2026-01-16", "1234.50", "CUST-0007"), ("1007", 1234.5, "GRACE hopper", D(2026, 1, 16))),
    (("HENRI DUPONT", "2026-01-17", "300.00", "CUST-0018"), (" leg-18", "USD 300", "Henri  Dupont ", "01/17/2026")),
    (("IRIS NAKAMURA", "2026-01-18", "1000001.00", "CUST-0008"), ("C-008", "1,000,000.999", "iris nakamura", "2026/01/18")),
    (("JAMAL WRIGHT", "2026-01-19", "-12.35", "CUST-0009"), ("c-009", "-12.345", "Jamal Wright", D(2026, 1, 19))),
    (("KAREN SMITH", "2026-01-20", "0.30", "CUST-0010"), ("C-010", 0.30000000000000004, "  karen smith", "01/20/2026")),
]
MAPPING = [("C-001", "CUST-0001"), ("C-002", "CUST-0002"), ("C-003", "CUST-0003"), ("C-004", "CUST-0004"),
           ("C-005", "CUST-0005"), ("1006", "CUST-0006"), ("1007", "CUST-0007"), ("C-008", "CUST-0008"),
           ("C-009", "CUST-0009"), ("C-010", "CUST-0010"), ("LEG-17", "CUST-0017"), ("LEG-18", "CUST-0018")]
UNMAPPED_DAY = [  # --unmapped: a later Client 1 file with one code the table does not know
    ("North", ("NORA BLAKE", "2026-01-16", "75.00", "CUST-0011"), ("nora blake", "16-Jan-2026", "$75.00", "C-011")),
    ("North", ("ALICE VEXLEY", "2026-01-16", "20.00", "CUST-0001"), ("Alice Vexley", "16-Jan-2026", "20", "C-001")),
]
EXTRA_MAPPING = [("C-011", "CUST-0011")]          # what the analyst adds to fix the --unmapped file
NEW_FILE_DAY = [  # --new-file: a later Client 2 export whose codes are all mapped (shows ready detection)
    (("LENA PARK", "2026-01-21", "512.40", "CUST-0006"), ("1006", "512.4", "lena  park", "2026/01/21")),
    (("OMAR HADID", "2026-01-21", "-7.25", "CUST-0008"), ("C-008", "($7.25)", "Omar Hadid ", D(2026, 1, 21))),
    (("PIA ROSSI", "2026-01-22", "88.00", "CUST-0018"), ("leg-18", "USD 88", " pia rossi", "01/22/2026")),
]

HEADER = ["CUSTOMER_NAME", "ORDER_DATE", "AMOUNT", "CUSTOMER_ID"]

# --------------------------------------------------------------------------- configuration files

CLIENTS_YAML = """\
# Demo clients (synthetic). Paths are relative to the project root.
output_root: demo/output
input:
  source: landing_raw                 # default: files that passed ingestion's checks (landing/<client>/raw)
  raw_folder: {root: demo/input}      # Raw/-style: <root>/<folder matching folder_regex>
  landing_raw: {root: demo/landing}   # <root>/<slug of display_name>/raw (the dashboard's slug rule)
  ingestion_processed: {enabled: false, root: demo/landing, marker: folder}   # placeholder, not active
clients:
  - name: demo_client_1
    folder_regex: '^Demo Client 1$'
    display_name: Demo Client 1         # the name given at onboarding -> landing/demo-client-1
  - name: demo_client_2
    folder_regex: '^Demo Client 2$'
    display_name: Demo Client 2
"""
LANDING = {"Demo Client 1": "demo-client-1", "Demo Client 2": "demo-client-2",
           "Demo Client 3": "demo-client-3", "Demo Client 4": "demo-client-4"}   # dashboard slugs
CLIENT3_YAML = """\
  - name: demo_client_3
    folder_regex: '^Demo Client 3$'
    display_name: Demo Client 3         # --exceptions-demo: its EDL quarantines bad rows instead of failing
"""
CLIENT4_YAML = """\
  - name: demo_client_4
    folder_regex: '^Demo Client 4$'
    display_name: Demo Client 4         # --formats-demo: its own EDL formats and per-file cleansing approval
"""


def land(src: Path) -> None:
    """Copy a workbook to demo/landing/<client>/raw as ingestion's acquire() would (copy keeps the time)."""
    dest = DEMO / "landing" / LANDING[src.parent.name] / "raw" / src.name
    for sub in ("raw", "processed", "failed"):
        (dest.parent.parent / sub).mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)

EDL_YAML = """\
# Target CSV format (EDL) shared by both demo clients. Synthetic.
edl_schema_version: 1
identity:
  name: demo_orders
  client: demo
  clients: [demo_client_1, demo_client_2]     # the clients whose layouts may write this format
  report: Demo orders (any source layout)
  version: 1
  status: confirmed
  source_of_truth: synthetic demo (demo/make_demo.py)
  confirmed_by: Demo client
  confirmed_on: '2026-01-10'
output:
  granularity: one_csv_per_source_file
file:
  name_pattern: ^Demo_Orders_(?P<date>\\d{8})\\.csv$
  name_example: Demo_Orders_20260115.csv
  name_date: {group: date, format: '%Y%m%d', meaning: report or export date}
  encoding: utf-8
  bom: true
  delimiter: ','
  line_ending: crlf
  final_newline: true
  quoting: minimal
  header_row: true
  blank_rows: none
  padding: none
columns:
  - name: CUSTOMER_NAME
    type: text
    case: upper
    required: true
    example: JANE DOE
    description: Customer name in capitals, single spaces, no leading or trailing spaces.
    source: the customer name column of the source report
  - name: ORDER_DATE
    type: date
    format: '%Y-%m-%d'
    format_human: YYYY-MM-DD
    required: true
    example: '2026-01-15'
    description: Order date.
    source: the order date column (text in several formats, or an Excel date)
  - name: AMOUNT
    type: number
    decimals: 2
    rounding: half_up        # ties away from zero; required for a number conversion (no default)
    required: true
    example: '1250.00'
    description: Order amount, plain decimal with 2 decimals; negative for refunds.
    source: the amount column (currency symbols, thousands separators and parentheses removed)
  - name: CUSTOMER_ID
    type: id
    required: true
    example: CUST-0001
    description: Standard customer ID.
    source: the legacy customer code, mapped with the demo_customer_ids table
rows:
  represents: One order.
  excluded: []
checks:
  business: []
  uniqueness_key:
    columns: [CUSTOMER_ID, ORDER_DATE, AMOUNT]
    scope: per_file
"""

CHAINS = {
    "customer_name_std": ("Customer names: trimmed, single spaces, capitals.",
                          "  - trim\n  - collapse_spaces\n  - upper\n"),
    "order_date_std": ("Order dates: strict text formats or a real Excel date, written YYYY-MM-DD.",
                       "  - date:\n      input: ['%d-%b-%Y', '%Y/%m/%d', '%m/%d/%Y']   # never both %d/%m and %m/%d\n"
                       "      excel_date: true\n      output: '%Y-%m-%d'\n"),
    "amount_std": ("Amounts: currency and thousands separators removed, (x) is negative, 2 decimals; "
                   "the rounding mode comes from the EDL column.",
                   "  - number:\n      decimals: 2\n      currency: ['$', 'USD']\n"
                   "      thousands: ','\n      decimal_point: '.'\n      parentheses_negative: true\n"),
    "customer_id_std": ("Legacy customer codes mapped to standard IDs; an unknown code fails the file.",
                        "  - map:\n      table: demo_customer_ids\n      version: 1\n      key: [trim, upper]\n"
                        "      on_unmapped: fail\n"),
}


def chain_yaml(name: str) -> str:
    desc, body = CHAINS[name]
    return f"# Reusable conversion chain (synthetic demo).\nname: {name}\ndescription: '{desc}'\nchain:\n{body}"


COMMON_OUTPUT = """\
output:
  columns:                        # names come from the EDL; the chains do the transformation
    - name: CUSTOMER_NAME
      source: {{span: {name}}}
      convert: {{use: customer_name_std}}
      validate: {{required: true}}
    - name: ORDER_DATE
      source: {{span: {date}}}
      convert: {{use: order_date_std}}
      validate: {{required: true}}
    - name: AMOUNT
      source: {{span: {amount}}}
      convert: {{use: amount_std}}
      validate: {{required: true}}
    - name: CUSTOMER_ID
      source: {{span: {cid}}}
      convert: {{use: customer_id_std}}
      validate: {{required: true}}

csv:
  encoding: utf-8
  bom: true
  line_ending: crlf
  final_newline: true
  quoting: minimal
  header: [CUSTOMER_NAME, ORDER_DATE, AMOUNT, CUSTOMER_ID]
  pad_to_lines: null
"""

SPEC1 = """\
# Demo Client 1: report-style orders report (synthetic). Title, report date, region blocks, region totals.
schema_version: 1
name: demo_orders_report
edl: demo_orders
clients: [demo_client_1]          # a layout applies only to the clients listed here
version: 1
status: draft
approval: {{approved_by: null, approved_on: null}}
description: One CSV row per order line. Region and report date are read as context, not written.

source:
  producer: Synthetic demo report
  sheet_index: 0
  other_sheets: fail

fingerprint:
  title: DEMO ORDERS REPORT
  header_labels: [Customer Name, Order Date, Amount, Customer ID]
  header_cols:   [B,             C,          D,      E]

spans:
  last_col: E
  multiple_values_in_span: fail_on_data_rows

parsing:
  empty_string_is_empty: true    # the workbook reader returns '' for blank cells inside the used range

rows:
  - name: blank
    kind: noise
    when: {{blank: true}}
  - name: report_title
    kind: report_title
    when: {{col: B, equals: DEMO ORDERS REPORT}}
  - name: report_date_line
    kind: report_field
    when: {{col: B, regex: '^Report date:.*$'}}
    captures:
      - {{col: B, regex: '^Report date:\\s+(?P<report_date>\\d{{2}}/\\d{{2}}/\\d{{4}})$'}}
  - name: column_header
    kind: column_header
    repeats: false
    when: {{matches_header: true}}
  - name: region_header
    kind: block_start
    level: region
    when: {{col: B, regex: '^Region:.*$'}}
    captures:
      - {{col: B, regex: '^Region:\\s+(?P<region>\\S.*)$'}}
  - name: region_total
    kind: totals
    level: region
    when:
      all:
        - {{col: B, equals: Region total}}
        - {{col: C, regex: '^\\d+ orders?$'}}
  - name: end_of_report
    kind: noise
    when: {{col: B, equals: End of report}}
  - name: order_row
    kind: data
    when:
      all:
        - {{col: B, type: text}}
        - {{col: C, type: nonempty}}
        - {{col: D, type: nonempty}}
        - {{col: E, type: nonempty}}

context:
  levels:
    - name: region
      key: [region]
      start_rule: region_header
      continuation: none

{output}
feeds:
  - name: orders
    filename_regex: '^Demo_Orders_Report_\\d{{8}}\\.xlsx$'
    output_filename:
      template: 'Demo_Orders_{{report_date}}.csv'
      vars:
        report_date: {{field: report_date, parse: '%m/%d/%Y', format: '%Y%m%d'}}

references:
  dir: demo/reference/Demo Client 1
  files:
    - {{source: Demo_Orders_Report_20260115.xlsx, reference: Demo_Orders_20260115.csv, role: golden, expect: identical}}

checks:
  - name: required_values_present
    kind: required_fields
    fields: [CUSTOMER_NAME, ORDER_DATE, AMOUNT, CUSTOMER_ID]

dropped:
  - name: report_context
    reason: Report date and region are read for the file name and the blocks; the target format has no such columns.
    covers: {{fields: [report_date, region]}}
"""

SPEC2 = """\
# Demo Client 2: plain order export (synthetic). Different column labels AND order than Client 1.
schema_version: 1
name: demo_order_export
edl: demo_orders
clients: [demo_client_2]
version: 1
status: draft
approval: {{approved_by: null, approved_on: null}}
description: One CSV row per table row. Same target format and the same conversion chains as Client 1.

source:
  producer: Synthetic demo export
  sheet_index: 0
  other_sheets: fail

fingerprint:
  title: ORDER EXPORT
  header_labels: [Cust ID, Order Total, Client, Date of Order]
  header_cols:   [A,       B,           C,      D]

spans:
  last_col: D
  multiple_values_in_span: fail_on_data_rows

parsing:
  empty_string_is_empty: true    # the workbook reader returns '' for blank cells inside the used range

rows:
  - name: blank
    kind: noise
    when: {{blank: true}}
  - name: export_title
    kind: block_start
    level: export
    when: {{col: A, equals: ORDER EXPORT}}
    captures:
      - {{col: A, regex: '^(?P<export_title>ORDER EXPORT)$'}}
  - name: exported_line
    kind: report_field
    when: {{col: A, regex: '^Exported:.*$'}}
    captures:
      - {{col: A, regex: '^Exported:\\s+(?P<export_date>\\d{{2}}/\\d{{2}}/\\d{{4}})$'}}
  - name: column_header
    kind: column_header
    repeats: false
    when: {{matches_header: true}}
  - name: row_count_footer
    kind: noise
    when: {{col: A, regex: '^Rows: \\d+$'}}
  - name: order_row
    kind: data
    when:
      all:
        - {{col: A, type: nonempty}}
        - {{col: B, type: nonempty}}
        - {{col: C, type: text}}
        - {{col: D, type: nonempty}}

context:
  levels:
    - name: export
      key: ['#ordinal']
      start_rule: export_title
      continuation: none

{output}
feeds:
  - name: orders
    filename_regex: '^Demo_Order_Export_\\d{{8}}\\.xlsx$'
    output_filename:
      template: 'Demo_Orders_{{export_date}}.csv'
      vars:
        export_date: {{field: export_date, parse: '%m/%d/%Y', format: '%Y%m%d'}}

references:
  dir: demo/reference/Demo Client 2
  files:
    - {{source: Demo_Order_Export_20260115.xlsx, reference: Demo_Orders_20260115.csv, role: golden, expect: identical}}

checks:
  - name: required_values_present
    kind: required_fields
    fields: [CUSTOMER_NAME, ORDER_DATE, AMOUNT, CUSTOMER_ID]

dropped:
  - name: export_context
    reason: The export title and date are read for the blocks and the file name; the target format has no such columns.
    covers: {{fields: [export_title, export_date]}}
"""

# --------------------------------------------------------------------------- writers


def csv_bytes(rows: list[tuple[str, ...]]) -> bytes:
    def q(v: str) -> str:
        return '"' + v.replace('"', '""') + '"' if any(ch in v for ch in ',"\r\n') else v
    lines = [",".join(q(v) for v in r) for r in [tuple(HEADER), *rows]]
    return b"\xef\xbb\xbf" + ("\r\n".join(lines) + "\r\n").encode("utf-8")


def put(ws, ref: str, v) -> None:
    ws[ref] = v
    if isinstance(v, dt.datetime):
        ws[ref].number_format = "mm/dd/yyyy"


def client1_book(path: Path, report_date: str, regions: dict) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    put(ws, "B1", "DEMO ORDERS REPORT")
    put(ws, "B2", f"Report date: {report_date}")
    for c, lab in zip("BCDE", ["Customer Name", "Order Date", "Amount", "Customer ID"]):
        put(ws, f"{c}4", lab)
    r = 5
    for region, rows in regions.items():
        put(ws, f"B{r}", f"Region: {region}")
        r += 1
        for _, (name, date, amount, cid) in rows:
            for c, v in zip("BCDE", (name, date, amount, cid)):
                put(ws, f"{c}{r}", v)
            r += 1
        put(ws, f"B{r}", "Region total")
        put(ws, f"C{r}", f"{len(rows)} order" + ("s" if len(rows) != 1 else ""))
        r += 2
    put(ws, f"B{r}", "End of report")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def client2_book(path: Path, export_date: str, rows: list) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Export"
    put(ws, "A1", "ORDER EXPORT")
    put(ws, "A2", f"Exported: {export_date}")
    for c, lab in zip("ABCD", ["Cust ID", "Order Total", "Client", "Date of Order"]):
        put(ws, f"{c}4", lab)
    for i, (_, src) in enumerate(rows, start=5):
        for c, v in zip("ABCD", src):
            put(ws, f"{c}{i}", v)
    put(ws, f"A{5 + len(rows) + 1}", f"Rows: {len(rows)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def write(path: Path, text: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.write_bytes if isinstance(text, bytes) else lambda t: path.write_text(t, encoding="utf-8"))(text)


# --------------------------------------------------------------------------- --exceptions-demo (use case 6)
# Demo Client 3 exports like Client 2, but its client decided that a bad ROW must not stop the file:
# its EDL (demo_orders_q) says records.on_invalid_record: quarantine, max_exception_share 0.05.

def edl_q_yaml() -> str:
    t = EDL_YAML.replace("  name: demo_orders\n", "  name: demo_orders_q\n", 1)
    t = t.replace("  clients: [demo_client_1, demo_client_2]", "  clients: [demo_client_3]", 1)
    t = t.replace("# Target CSV format (EDL) shared by both demo clients. Synthetic.",
                  "# Target CSV format (EDL) of Demo Client 3: the same columns, but bad rows are quarantined.", 1)
    return t + ("records:                            # client decision (use case 6): a bad row does not stop the file\n"
                "  on_invalid_record: quarantine     # the row goes to <csv>.exceptions.csv; good rows are published\n"
                "  max_exception_share: 0.05         # above 5 % of the data rows the whole file fails\n")


def spec3() -> str:
    t = SPEC2.replace("# Demo Client 2: plain order export (synthetic). Different column labels AND order than Client 1.",
                      "# Demo Client 3: the same export as Client 2 (synthetic); its EDL quarantines bad rows.", 1)
    t = t.replace("name: demo_order_export\n", "name: demo_order_export_q\n", 1)
    t = t.replace("edl: demo_orders\n", "edl: demo_orders_q\n", 1)
    t = t.replace("clients: [demo_client_2]", "clients: [demo_client_3]", 1)
    # a missing customer ID is a RECORD problem here (quarantined), so the data rule does not require column A
    t = t.replace("        - {{col: A, type: nonempty}}\n        - {{col: B, type: nonempty}}",
                  "        - {{col: B, type: nonempty}}", 1)
    t = t.replace("dir: demo/reference/Demo Client 2", "dir: demo/reference/Demo Client 3", 1)
    out = COMMON_OUTPUT.format(name="Client", date="Date of Order", amount="Order Total", cid="Cust ID")
    # who/when a quarantined row is about: written next to each exception (client data, like the CSV)
    out = out.replace("output:\n", "output:\n  record_keys: [CUSTOMER_NAME, ORDER_DATE]\n", 1)
    return t.format(output=out)


FIRST = ["ANA", "BEN", "CARA", "DEV", "ELLA", "FINN", "GIA", "HUGO", "IDA", "JON"]
LAST = ["ROSS", "KANE", "LOPEZ", "NGUYEN", "OKAFOR", "PATEL", "QUINN", "RAMOS"]


def exceptions_day() -> list:
    """40 rows of a later Client 3 export: 38 good, one blank customer ID, one code missing from the table."""
    codes = [(s, tgt) for s, tgt in MAPPING]
    rows = []
    for i in range(40):
        src_code, truth_id = codes[i % len(codes)]
        name = f"{FIRST[i % len(FIRST)]} {LAST[i % len(LAST)]}"
        cents = 1000 + 137 * i
        amount = f"{cents // 100}.{cents % 100:02d}"
        day = 1 + i % 28
        src_code = {7: None, 23: "C-099"}.get(i, src_code)          # row 7: blank; row 23: not in the table
        rows.append(((name, f"2026-02-{day:02d}", amount, truth_id),
                     (src_code, f"${amount}", name.title(), f"02/{day:02d}/2026")))
    return rows


def exceptions_demo() -> None:
    cfg = DEMO / "config"
    text = (cfg / "clients.yaml").read_text(encoding="utf-8")
    if "demo_client_3" not in text:
        (cfg / "clients.yaml").write_text(text + CLIENT3_YAML, encoding="utf-8")
    write(cfg / "edl" / "demo_orders_q.yaml", edl_q_yaml())
    write(cfg / "specs" / "demo_order_export_q.yaml", spec3())
    client2_book(DEMO / "input" / "Demo Client 3" / "Demo_Order_Export_20260115.xlsx", "01/15/2026", CLIENT2)
    write(DEMO / "reference" / "Demo Client 3" / "Demo_Orders_20260115.csv", csv_bytes([t for t, _ in CLIENT2]))
    client2_book(DEMO / "input" / "Demo Client 3" / "Demo_Order_Export_20260201.xlsx", "02/01/2026",
                 exceptions_day())
    for name in ("Demo_Order_Export_20260115.xlsx", "Demo_Order_Export_20260201.xlsx"):
        land(DEMO / "input" / "Demo Client 3" / name)


# --------------------------------------------------------------------------- --formats-demo (use case 6, UC6-4)
# Demo Client 4 exports like Client 2, but its EDL wants whole amounts ($1,250.00 -> 1250) and US dates
# (11/25/2026 stays 11/25/2026), and its analyst approves the cleansing of every file before it is published.
# The other demo clients keep YYYY-MM-DD and 2 decimals: the output format follows each client's EDL.

CLIENT4 = [  # (truth: CUSTOMER_NAME, ORDER_DATE, AMOUNT, CUSTOMER_ID), (source: Cust ID, Order Total, Client, Date)
    (("MIRA VELBROOK", "11/25/2026", "1250", "CUST-0001"), ("C-001", "$1,250.00", "Mira Velbrook", "11/25/2026")),
    (("OTTO QUARNLEY", "11/25/2026", "980", "CUST-0002"), ("c-002", "980.40", "otto  quarnley", "25-Nov-2026")),
    (("LENA OSTRANE", "11/25/2026", "-301", "CUST-0003"), ("C-003", "(300.50)", " Lena Ostrane", "2026/11/25")),
    (("TOBIAS PELLWYN", "11/25/2026", "2500", "CUST-0004"), ("C-004", "USD 2,499.50", "TOBIAS pellwyn",
                                                             D(2026, 11, 25))),
    (("ISLA DRUMACRE", "11/25/2026", "75", "CUST-0005"), ("C-005", 75, "Isla Drumacre", "11/25/2026")),
]
CHAINS_F = {
    "order_date_mdy": ("Order dates: strict text formats or a real Excel date, written MM/DD/YYYY (the EDL of Client 4).",
                       "  - date:\n      input: ['%d-%b-%Y', '%Y/%m/%d', '%m/%d/%Y']   # never both %d/%m and %m/%d\n"
                       "      excel_date: true\n      output: '%m/%d/%Y'\n"),
    "amount_whole": ("Amounts: currency and thousands separators removed, (x) is negative, whole numbers "
                     "(0 decimals, the EDL of Client 4); the rounding mode comes from the EDL column.",
                     "  - number:\n      decimals: 0\n      currency: ['$', 'USD']\n"
                     "      thousands: ','\n      decimal_point: '.'\n      parentheses_negative: true\n"),
}


def edl_f_yaml() -> str:
    t = EDL_YAML.replace("  name: demo_orders\n", "  name: demo_orders_f\n", 1)
    t = t.replace("  clients: [demo_client_1, demo_client_2]", "  clients: [demo_client_4]", 1)
    t = t.replace("# Target CSV format (EDL) shared by both demo clients. Synthetic.",
                  "# Target CSV format (EDL) of Demo Client 4: whole amounts, US dates, per-file cleansing approval. "
                  "Synthetic.", 1)
    t = t.replace("    format: '%Y-%m-%d'\n    format_human: YYYY-MM-DD\n    required: true\n    example: '2026-01-15'",
                  "    format: '%m/%d/%Y'\n    format_human: MM/DD/YYYY\n    required: true\n    example: '11/25/2026'", 1)
    t = t.replace("    decimals: 2\n", "    decimals: 0\n", 1)
    t = t.replace("    example: '1250.00'\n    description: Order amount, plain decimal with 2 decimals; negative for refunds.",
                  "    example: '1250'\n    description: Order amount, a whole number (no decimals); negative for refunds.", 1)
    assert "demo_orders_f" in t and "%m/%d/%Y" in t and "decimals: 0" in t
    return t + ("cleansing:                          # client decision (use case 6): an analyst approves every file\n"
                "  approval: per_file                # held in awaiting_cleansing/ until approved (Cleansing page)\n")


def spec4() -> str:
    t = SPEC2.replace("# Demo Client 2: plain order export (synthetic). Different column labels AND order than Client 1.",
                      "# Demo Client 4: the same export as Client 2 (synthetic); its EDL wants whole amounts and US "
                      "dates.", 1)
    t = t.replace("name: demo_order_export\n", "name: demo_order_export_f\n", 1)
    t = t.replace("edl: demo_orders\n", "edl: demo_orders_f\n", 1)
    t = t.replace("clients: [demo_client_2]", "clients: [demo_client_4]", 1)
    t = t.replace("dir: demo/reference/Demo Client 2", "dir: demo/reference/Demo Client 4", 1)
    t = t.replace("Demo_Order_Export_20260115.xlsx, reference: Demo_Orders_20260115.csv",
                  "Demo_Order_Export_20261125.xlsx, reference: Demo_Orders_20261125.csv", 1)
    out = COMMON_OUTPUT.format(name="Client", date="Date of Order", amount="Order Total", cid="Cust ID")
    out = out.replace("use: order_date_std", "use: order_date_mdy", 1).replace("use: amount_std", "use: amount_whole", 1)
    return t.format(output=out)


def formats_demo() -> None:
    cfg = DEMO / "config"
    text = (cfg / "clients.yaml").read_text(encoding="utf-8")
    if "demo_client_4" not in text:
        (cfg / "clients.yaml").write_text(text + CLIENT4_YAML, encoding="utf-8")
    write(cfg / "edl" / "demo_orders_f.yaml", edl_f_yaml())
    for n, (desc, body) in CHAINS_F.items():
        write(cfg / "conversions" / f"{n}.yaml",
              f"# Reusable conversion chain (synthetic demo).\nname: {n}\ndescription: '{desc}'\nchain:\n{body}")
    write(cfg / "specs" / "demo_order_export_f.yaml", spec4())
    client2_book(DEMO / "input" / "Demo Client 4" / "Demo_Order_Export_20261125.xlsx", "11/25/2026", CLIENT4)
    write(DEMO / "reference" / "Demo Client 4" / "Demo_Orders_20261125.csv", csv_bytes([t for t, _ in CLIENT4]))
    land(DEMO / "input" / "Demo Client 4" / "Demo_Order_Export_20261125.xlsx")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--unmapped", action="store_true",
                    help="also create a later Client 1 file with a customer code missing from the mapping table")
    ap.add_argument("--add-mapping", action="store_true",
                    help="add the missing code to the mapping table (version 2) to fix the --unmapped file")
    ap.add_argument("--reset", action="store_true",
                    help="also delete demo/output and the mapping history (a fresh demo; layouts back to draft)")
    ap.add_argument("--exceptions-demo", action="store_true",
                    help="add Demo Client 3 (EDL with quarantine): a clean golden file and a 40-row file with one "
                         "blank and one unmapped customer ID (published with 2 exceptions once approved)")
    ap.add_argument("--formats-demo", action="store_true",
                    help="add Demo Client 4: its EDL wants whole amounts and MM/DD/YYYY dates, and per-file cleansing "
                         "approval (the file waits for an analyst's approval before it is published)")
    ap.add_argument("--new-file", action="store_true",
                    help="only add a later, valid Client 2 file (input + landing), to show ready detection")
    a = ap.parse_args()
    cfg = DEMO / "config"
    if a.exceptions_demo and (cfg / "specs").is_dir() and not a.reset:
        exceptions_demo()
        print("added Demo Client 3 (quarantine EDL): Demo_Order_Export_20260115.xlsx and _20260201.xlsx")
        return
    if a.formats_demo and (cfg / "specs").is_dir() and not a.reset:
        formats_demo()
        print("added Demo Client 4 (whole amounts, MM/DD/YYYY, per-file cleansing approval): "
              "Demo_Order_Export_20261125.xlsx")
        return
    if a.new_file:
        client2_book(DEMO / "input" / "Demo Client 2" / "Demo_Order_Export_20260121.xlsx", "01/21/2026",
                     NEW_FILE_DAY)
        land(DEMO / "input" / "Demo Client 2" / "Demo_Order_Export_20260121.xlsx")
        print("added Demo Client 2 file Demo_Order_Export_20260121.xlsx (input and landing)")
        return
    if a.reset:
        for sub in ("output",):
            shutil.rmtree(DEMO / sub, ignore_errors=True)
        shutil.rmtree(cfg / "mappings" / "history", ignore_errors=True)
    # --unmapped / --add-mapping on an existing demo only add to it (layouts keep their approval)
    generate = a.reset or not (a.add_mapping or (a.unmapped and (cfg / "specs").is_dir()))
    if generate:
        for sub in ("input", "reference", "landing"):
            shutil.rmtree(DEMO / sub, ignore_errors=True)
        for stale in (cfg / "edl" / "demo_orders_q.yaml", cfg / "specs" / "demo_order_export_q.yaml",
                      cfg / "edl" / "demo_orders_f.yaml", cfg / "specs" / "demo_order_export_f.yaml",
                      *(cfg / "conversions" / f"{n}.yaml" for n in CHAINS_F)):
            stale.unlink(missing_ok=True)                 # Clients 3 and 4 exist only with their flags
        write(cfg / "clients.yaml", CLIENTS_YAML)
        write(cfg / "edl" / "demo_orders.yaml", EDL_YAML)
        for n in CHAINS:
            write(cfg / "conversions" / f"{n}.yaml", chain_yaml(n))
        write(cfg / "specs" / "demo_orders_report.yaml",
              SPEC1.format(output=COMMON_OUTPUT.format(name="Customer Name", date="Order Date", amount="Amount",
                                                       cid="Customer ID")))
        write(cfg / "specs" / "demo_order_export.yaml",
              SPEC2.format(output=COMMON_OUTPUT.format(name="Client", date="Date of Order", amount="Order Total",
                                                       cid="Cust ID")))
        write(cfg / "mappings" / "demo_customer_ids.csv", csv_mapping(MAPPING))
        client1_book(DEMO / "input" / "Demo Client 1" / "Demo_Orders_Report_20260115.xlsx", "01/15/2026", CLIENT1)
        client2_book(DEMO / "input" / "Demo Client 2" / "Demo_Order_Export_20260115.xlsx", "01/15/2026", CLIENT2)
        for book in sorted((DEMO / "input").rglob("*.xlsx")):
            land(book)
        write(DEMO / "reference" / "Demo Client 1" / "Demo_Orders_20260115.csv",
              csv_bytes([t for rows in CLIENT1.values() for t, _ in rows]))
        write(DEMO / "reference" / "Demo Client 2" / "Demo_Orders_20260115.csv", csv_bytes([t for t, _ in CLIENT2]))
    if a.unmapped:
        regions: dict = {}
        for region, truth, src in UNMAPPED_DAY:
            regions.setdefault(region, []).append((truth, src))
        client1_book(DEMO / "input" / "Demo Client 1" / "Demo_Orders_Report_20260116.xlsx", "01/16/2026", regions)
        land(DEMO / "input" / "Demo Client 1" / "Demo_Orders_Report_20260116.xlsx")
    if a.add_mapping:
        write(cfg / "mappings" / "demo_customer_ids.csv", csv_mapping(MAPPING + EXTRA_MAPPING))
        p = cfg / "conversions" / "customer_id_std.yaml"
        p.write_text(p.read_text(encoding="utf-8").replace("version: 1", "version: 2"), encoding="utf-8")
    if a.exceptions_demo:
        exceptions_demo()
    if a.formats_demo:
        formats_demo()
    print(f"demo written under {DEMO.relative_to(DEMO.parent)}/ (config, input, landing, reference)")


def csv_mapping(rows: list[tuple[str, str]]) -> bytes:
    return ("source,target\r\n" + "".join(f"{s},{t}\r\n" for s, t in rows)).encode("utf-8")


if __name__ == "__main__":
    main()
