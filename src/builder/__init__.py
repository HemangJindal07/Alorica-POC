"""
Layout Builder (docs/PLAN.md, steps LB-1 to LB-8): drafts a layout for a file that has none.

LB-1: client feeds (feeds.py), the EDL resolver (edl_resolve.py) and the client EDL workbook import (edl_import.py).

Import-isolated: src/batch, src/converter and src/validator never import this package (tests/test_import_boundaries.py).
Nothing in the daily run uses it yet; the background builder job wires it in at LB-5. No client-specific code here:
every client is described only by configuration (feeds, EDL, layout, mapping tables).
"""
