# Conversion chains (use case 5: standardized transformation)

A layout description (spec) says, for every output column, **where** the value comes from (`source`) and
**how** it is written (`convert`). Besides the original single conversions (`passthrough`, `excel_general`,
`strftime`, used by the Ally and Centene layouts and unchanged), `convert` can be a **chain**: an ordered list
of reusable steps.

Output column **names** come from the client's EDL format. Renaming "Customer Name" to `CUSTOMER_NAME` is a
matter of naming the output column, not a conversion.

## Syntax

```yaml
output:
  columns:
    - name: CUSTOMER_NAME
      source: {span: Customer Name}
      convert: [trim, collapse_spaces, upper]          # inline chain
      validate: {required: true}
    - name: CUSTOMER_ID
      source: {span: Customer ID}
      convert: {use: customer_id_std}                  # named chain, reused by several layouts
```

A named chain lives in the `conversions/` folder next to the specs folder (`config/conversions/<name>.yaml`,
or `demo/config/conversions/` for the demo):

```yaml
name: customer_id_std
description: 'Legacy customer codes mapped to standard IDs; an unknown code fails the file.'
chain:
  - map:
      table: demo_customer_ids      # mappings/demo_customer_ids.csv next to the specs folder
      version: 1                    # raise when the table changes
      key: [trim, upper]            # how codes are normalised before the lookup (both sides of the table)
      on_unmapped: fail             # fail | warn (keep the value, warning) | keep (keep the value, counted)
```

## Steps

| Step | Options | Result | Refused (the file fails at the cell) |
|---|---|---|---|
| `trim` | – | leading/trailing whitespace removed (incl. non-breaking spaces) | a number with decimals or a date (add a number/date step first) |
| `collapse_spaces` | – | every whitespace run becomes one space | as above |
| `upper` / `lower` | – | letter case changed (accents kept: josé → JOSÉ) | as above |
| `title` | – | Title Case | as above. **Risky for names**: "mcdonald" → "Mcdonald", "o'neil" → "O'Neil", "van der berg" → "Van Der Berg". Prefer `upper` unless the client asks for title case. |
| `date` | `input`: strptime formats; `excel_date`: true/false; `output`: strftime format | the date written in `output` (e.g. `%Y-%m-%d`) | text matching no input format; text matching two formats with **different** dates (e.g. 01/02/2026 with both `%d/%m/%Y` and `%m/%d/%Y`): never guessed; an Excel date cell when `excel_date` is false; impossible dates (29-Feb-2025) |
| `number` | `decimals`, `currency` symbols, `thousands` separator, `decimal_point`, `parentheses_negative` | plain decimal, exactly `decimals` decimals, optional minus, never `-0.00` | anything not a plain amount after removing one currency symbol (before or after), the declared thousands separators in valid groups (1,250 yes; 1,25 no) and a sign/parentheses; two negative signs |
| `map` | `table`, `version`, `key`, `on_unmapped` | the table's `target` for the normalised `source` | an unmapped value with `on_unmapped: fail` |

**Rounding** is declared in the EDL column (`rounding: half_up | half_even | half_ceiling`), never defaulted:
a layout whose number conversion fills a column without a declared mode is refused when loaded (and the validator
refuses the column). A chain may also write `rounding:`; it must then agree with the EDL. `half_up` = ties away
from zero (-12.345 → -12.35), `half_even` = ties to the even digit (10.005 → 10.00), `half_ceiling` = ties toward
+infinity (-12.345 → -12.34). Rounding is done on the decimal value **as written** (from the text, or from the
Excel number's shortest representation), never on the binary float: 2.675 → 2.68 and 1.005 → 1.01 half_up
(float rounding would give 2.67 and 1.00). The validator computes it its own way (floor(x·10ᴺ + ½)). The mode
used is stated per number step in the report and the certificate.

Whole numbers stored as number cells (e.g. a customer code `1006`) are accepted by text and map steps as their
digits. Excel numbers go through `number` exactly as stored (Python's shortest representation, so 10.005 rounds
half-up to 10.01 and 0.30000000000000004 to 0.30).

Mapping tables are CSV files with the header `source,target`. Keys must stay unique after key normalisation.
Real client tables go in `config/mappings/` (git-ignored: they hold client vocabulary).

## Evidence

- **Convert report** (`conversions`): per column the chain, where it came from (`inline` or `library <name>`
  with the chain file's SHA-256), the number of converted cells, and per step how many values it **changed**
  and left **unchanged** (map steps also **unmapped**; number steps the **rounding** mode), and per column up
  to 3 examples: the Excel cell as it was → the value written to the CSV (the whole chain), **as shapes** that keep
  letter case (A capital, a small letter, 9 digit; e.g. `  aaaaa   AAAAAA ` → `AAAAA AAAAAA`). Mapping tables:
  version, SHA-256, rows.
- **Certificate**, check `conversions` (the 10th check; not applicable to layouts without chains): the
  validator resolves every chain and table with its **own** code (`src/validator/conversions.py`, which does not
  import the converter), recounts changed/unchanged/unmapped per step and compares with the report, and compares
  each table's SHA-256 and version. Its details are the certificate's conversion section (examples are shapes
  unless `validate --show-values`).
- **Certificate**, check `csv_to_excel`: every converted CSV cell equals the validator's own conversion of its
  source cell. A wrong case, date format, rounding or mapped ID fails at that CSV row, column and Excel cell.
- **Certificate**, check `edl_conformance`: the EDL can require `case: upper|lower` (text, id) and
  `decimals: N` (number); dates are checked against the EDL `format`. A spec whose chain writes a different date
  format, number of decimals or case than its EDL is refused when loaded.
- **Batch runner**: a changed named chain or mapping table counts as a change, like a new layout or EDL
  version, so the affected files are processed again on the next run.

## Plain-English reasons

| Case | Example reason (values shown by shape) | Suggested action |
|---|---|---|
| Value has no mapping | `cell E6: column 'CUSTOMER_ID': no mapping for value shaped 'A-999' in table demo_customer_ids v1` | add the code to the table and raise its version, or correct the source |
| Date cannot be read | `date value shaped '99-AAA-9999' matches none of the input formats` | check the cell; add the format to the date step if the client changed it |
| Amount cannot be read | `number value shaped '$9,9,99' has misplaced thousands separators` | check the cell; add a new currency/format to the number step |
| Value of an unexpected kind | `trim needs text (add a number or date step first), got a float` | check the cell or adjust the chain |

## Demo

`python demo/make_demo.py` writes two synthetic clients with different layouts that share one EDL and four named
chains (`demo/config/`). Run:

```bash
python -m src.cli run demo/input --clients demo/config/clients.yaml --specs demo/config/specs \
    --out demo/output --settle 0 --no-prompt
python demo/before_after.py demo/output/dryrun --rows 5
```
