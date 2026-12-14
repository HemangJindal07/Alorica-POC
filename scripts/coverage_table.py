"""Per-module and per-package coverage table (statements + branches) from a coverage JSON report.

    python -m pytest --cov --cov-report=json:cov.json
    python scripts/coverage_table.py cov.json
"""

import json
import sys
from collections import defaultdict


def pct(hit: int, total: int) -> float:
    return 100.0 * hit / total if total else 100.0


def main(path: str) -> None:
    files = json.load(open(path))["files"]
    pk = defaultdict(lambda: [0, 0, 0, 0])
    rows = []
    for name, f in sorted(files.items()):
        s = f["summary"]
        st, ms, br, mb = s["num_statements"], s["missing_lines"], s["num_branches"], s["missing_branches"]
        parts = name.split("/")
        pkg = "/".join(parts[:2]) if len(parts) > 2 else name
        for k, v in zip(range(4), (st, ms, br, mb)):
            pk[pkg][k] += v
            pk["TOTAL"][k] += v
        rows.append((name, st, ms, br, mb, pct(st - ms + br - mb, st + br)))
    print("| Module | Stmts | Miss | Branches | Br miss | Cover |\n|---|---:|---:|---:|---:|---:|")
    for r in rows:
        print(f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} | {r[5]:.1f}% |")
    print("\n| Package | Stmts | Miss | Branches | Br miss | Cover |\n|---|---:|---:|---:|---:|---:|")
    for k, (st, ms, br, mb) in sorted(pk.items(), key=lambda x: (x[0] == "TOTAL", x[0])):
        print(f"| {k} | {st} | {ms} | {br} | {mb} | {pct(st - ms + br - mb, st + br):.1f}% |")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "coverage.json")
