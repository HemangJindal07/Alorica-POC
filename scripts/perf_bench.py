"""
Scale and performance benchmark (Step 7) on SYNTHETIC data only.

    python scripts/perf_bench.py <work_dir> [--clients 20] [--files 10] [--workers 1,2,4,8] [--big 200000]
    python scripts/perf_bench.py <work_dir> --memory-only

1. Generates <clients> client folders x <files> workbooks in F1 (Verint roll-up) and F3 (NICE schedules) layouts,
   3k-50k rows each (log-uniform, fixed seed), plus one 200k-row F3 file, under <work_dir>/in (streamed with
   openpyxl write_only). All names, IDs and activities are made up.
2. Runs the batch runner (approved spec copies, publish mode) once per worker count, each into a fresh
   <work_dir>/out_w<N>: wall time, files/minute, rows/second, convert vs validate time, peak RSS per worker.
3. Memory scaling: one file per size (10k .. 200k rows, F1 and F3) converted + validated in a FRESH process;
   peak RSS against rows shows whether memory is bounded.

Writes <work_dir>/perf.json and prints markdown tables (copied into docs/performance.md).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openpyxl import Workbook  # noqa: E402

F3_HDR = {"C": "Date", "D": "Start", "E": "End", "F": "Scheduled Activity", "H": "Start", "K": "End"}
F3_FOOTER = ["Report Parameters", "Report By: Agent", "Activity code description: Description",
             "Activity code icon: Standard", "New page after each agent: No", "Sort: Agent Name Asc",
             "Generation Date: 01/02/26 9:00 AM", "NICE Workforce Management"]
COLS = "ABCDEFGHIJK"
ACTS = ["Open", "X-Rest", "X-Meal", "Training", "Coaching", "Meeting", "Project", "Offline"]
FIRST = ["Alex", "Sam", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn"]
LAST = ["Testperson", "Sample", "Example", "Dummy", "Synth", "Mock", "Fakeley", "Placeholder"]


def _row(**cells) -> list:
    r = [None] * 11
    for c, v in cells.items():
        r[COLS.index(c)] = v
    return r


def _name(i: int) -> str:
    return f"{LAST[i % len(LAST)]}{i // 80}, {FIRST[(i // 8) % len(FIRST)]}"


def _t(minutes: int) -> str:
    h, m = divmod(minutes % (24 * 60), 60)
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def f3_book(path: Path, rows: int, seed: int) -> int:
    """F3 (NICE Agent Schedules) layout; about `rows` Excel rows. Returns the number of data rows."""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet()
    ws.append([]); ws.append(_row(B="Agent Schedules")); ws.append([]); ws.append([])
    ws.append(_row(B="Date Range: 01/01/26 - 01/01/26"))
    n, data, agent = 5, 0, 0
    per = 8
    while n + 4 + per + len(F3_FOOTER) <= rows or agent == 0:
        aid = 10000 + agent
        ws.append(_row(B=f"Agent: {aid} {_name(agent + seed)}")); ws.append([])
        ws.append(_row(**F3_HDR)); ws.append([])
        for k in range(per):
            s = 8 * 60 + 30 * k
            if k == 0:
                ws.append(_row(C="01/01/26", D="8:00 AM", E="5:00 PM", G=ACTS[k], H=_t(s), K=_t(s + 30)))
            else:
                ws.append(_row(G=ACTS[k], H=_t(s), K=_t(s + 30)))
        n += 4 + per
        data += per
        agent += 1
    for line in F3_FOOTER:
        ws.append(_row(B=line))
    wb.save(path)
    return data


def f1_book(path: Path, rows: int, seed: int, day: int) -> int:
    """F1 (Verint Employee Activity Roll Up) layout; about `rows` Excel rows. Returns the number of data rows."""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet()
    ws.append(_row(B="EMPLOYEE ACTIVITY ROLL UP")); ws.append([])
    ws.append(_row(C=f"From:  01/{day:02d}/2026 12:00 AM", G="Filter By:  All"))
    ws.append(_row(C=f"To:  01/{day:02d}/2026 11:59 PM", G="Time Zone:  (GMT-06:00) Central Time (US & Canada)"))
    ws.append([]); ws.append([])
    ws.append(_row(B="Activity", D="Paid Time (Hours)", H="Unpaid Time (Hours)", I="Total Time (Hours)"))
    n, data, emp = 7, 0, 0
    per = 6
    rnd = random.Random(seed)
    while n + 3 + per <= rows or emp == 0:
        ws.append(_row(B=f"Employee: {_name(emp + seed)}  ", H=f"ID: QX{emp:04d}"))
        ws.append(_row(B="Supervisor: Lead, Test  "))
        tp = tu = 0.0
        for k in range(per):
            paid, unpaid = (rnd.randint(1, 16) * 0.25, 0.0) if k % 3 else (0.0, rnd.randint(1, 4) * 0.25)
            ws.append(_row(B=ACTS[k], D=paid, H=unpaid, I=paid + unpaid))
            tp, tu = tp + paid, tu + unpaid
        ws.append(_row(B="Totals:", D=tp, H=tu, I=tp + tu))
        n += 3 + per
        data += per
        emp += 1
    wb.save(path)
    return data


def generate(work: Path, clients: int, files: int, big: int, seed: int = 7) -> dict:
    inp = work / "in"
    rnd = random.Random(seed)
    made = {"files": 0, "data_rows": 0, "excel_rows": 0, "sizes": []}
    t = time.perf_counter()
    for c in range(1, clients + 1):
        d = inp / f"bench_client_{c:02d}"
        d.mkdir(parents=True, exist_ok=True)
        for k in range(1, files + 1):
            rows = int(math.exp(rnd.uniform(math.log(3000), math.log(50000))))
            if k % 2:
                n = f3_book(d / f"Centene_Schedules_202601{k:02d}.xlsx", rows, c * 100 + k)
            else:
                n = f1_book(d / f"Ally Verint Activities 01{k:02d}26.xlsx", rows, c * 100 + k, k)
            made["files"] += 1; made["data_rows"] += n; made["excel_rows"] += rows; made["sizes"].append(rows)
    d = inp / "bench_client_big"
    d.mkdir(parents=True, exist_ok=True)
    n = f3_book(d / "Centene_Schedules_20260131.xlsx", big, 999)
    made["files"] += 1; made["data_rows"] += n; made["excel_rows"] += big; made["sizes"].append(big)
    made["generate_s"] = round(time.perf_counter() - t, 1)
    made["input_mb"] = round(sum(p.stat().st_size for p in inp.rglob("*.xlsx")) / 1e6, 1)
    return made


def bench_clients(work: Path) -> Path:
    """One client per generated folder (each client has its own output folder, as in production)."""
    p = work / "clients.yaml"
    lines = ["output_root: out", "clients:"]
    for d in sorted(x for x in (work / "in").iterdir() if x.is_dir()):
        lines += [f"  - name: {d.name.replace('bench_client_', 'c')}", f"    folder_regex: '{d.name}'"]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def run_once(work: Path, workers: int) -> dict:
    from src.batch.discover import load_clients
    from src.batch.runner import RunConfig, run
    from tests.test_batch import copy_specs
    specs = copy_specs(work / f"specs_w{workers}", approved=("nice_agent_schedules", "verint_activity_rollup"))
    clients, _ = load_clients(bench_clients(work))
    out = work / f"out_w{workers}"
    cfg = RunConfig(root=work / "in", out_root=out, specs_dir=specs, clients=clients, workers=workers,
                    settle_seconds=0, timeout_s=1800, run_id=f"w{workers}")
    t = time.perf_counter()
    s, code = run(cfg)
    wall = time.perf_counter() - t
    files = [f for f in s["files"] if f["status"] not in ("ignored", "deferred")]
    rows = sum(f.get("rows") or 0 for f in files)
    per_pid: dict = {}
    for f in files:
        if f.get("worker_pid"):
            per_pid[f["worker_pid"]] = max(per_pid.get(f["worker_pid"], 0), f.get("peak_rss_mb") or 0)
    return {"workers": workers, "exit_code": code, "totals": s["totals"], "wall_s": round(wall, 1),
            "files": len(files), "files_per_min": round(len(files) / wall * 60, 1), "rows": rows,
            "rows_per_s": round(rows / wall), "convert_s_sum": round(sum(f.get("convert_s") or 0 for f in files), 1),
            "validate_s_sum": round(sum(f.get("validate_s") or 0 for f in files), 1),
            "peak_rss_mb_per_worker": sorted(per_pid.values()), "worker_processes": len(per_pid)}


MEM_CHILD = r'''
import json, sys, time
sys.path.insert(0, {root!r})
from pathlib import Path
from src.batch.worker import process, peak_rss_mb
from src.converter.spec import load_all
base = peak_rss_mb()
t = time.perf_counter()
r = process({{"idx": 0, "path": {path!r}, "rel": "x", "client": "bench", "specs_dir": {specs!r},
             "out_root": {out!r}, "run_id": "m", "dry_run": False, "timeout_s": 3600}})
print(json.dumps({{"status": r["status"], "rows": r.get("rows"), "convert_s": r.get("convert_s"),
                  "validate_s": r.get("validate_s"), "peak_rss_mb": r["peak_rss_mb"], "baseline_mb": base,
                  "wall_s": round(time.perf_counter() - t, 1)}}))
'''


def memory_scaling(work: Path, sizes=(10000, 50000, 100000, 200000)) -> list[dict]:
    from tests.test_batch import copy_specs
    specs = copy_specs(work / "specs_mem", approved=("nice_agent_schedules", "verint_activity_rollup"))
    d = work / "mem"
    d.mkdir(exist_ok=True)
    res = []
    for kind in ("F3", "F1"):
        for n in sizes:
            p = d / (f"Centene_Schedules_2026{n // 1000:04d}.xlsx" if kind == "F3" else f"Ally Verint Activities 01{n // 10000:02d}26.xlsx")
            if not p.exists():
                (f3_book(p, n, 5) if kind == "F3" else f1_book(p, n, 5, n // 10000))
            code = MEM_CHILD.format(root=str(ROOT), path=str(p), specs=str(specs), out=str(work / "mem_out"))
            out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)
            r = json.loads(out.stdout.strip().splitlines()[-1])
            res.append({"layout": kind, "excel_rows": n, "file_mb": round(p.stat().st_size / 1e6, 1), **r})
            print(f"  memory {kind} {n:>7} rows: {r}", flush=True)
    return res


def machine() -> dict:
    def sysctl(k):
        try:
            return subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()
        except OSError:
            return ""
    return {"platform": platform.platform(), "machine": sysctl("hw.model") or platform.machine(),
            "cpu": sysctl("machdep.cpu.brand_string") or platform.processor(), "cores": os.cpu_count(),
            "ram_gb": round(int(sysctl("hw.memsize") or 0) / 2**30, 1), "python": platform.python_version()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("work")
    ap.add_argument("--clients", type=int, default=20)
    ap.add_argument("--files", type=int, default=10)
    ap.add_argument("--workers", default="1,2,4,8")
    ap.add_argument("--big", type=int, default=200000)
    ap.add_argument("--memory-only", action="store_true")
    ap.add_argument("--mem-sizes", default="10000,50000,100000,200000")
    a = ap.parse_args()
    work = Path(a.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    result = {"machine": machine()}
    print("machine:", result["machine"], flush=True)
    if not a.memory_only:
        if not (work / "in").exists():
            result["data"] = generate(work, a.clients, a.files, a.big)
            json.dump(result["data"], open(work / "data.json", "w"))
        else:
            result["data"] = json.load(open(work / "data.json"))
        print("data:", {k: v for k, v in result["data"].items() if k != "sizes"}, flush=True)
        result["runs"] = []
        for w in [int(x) for x in a.workers.split(",")]:
            r = run_once(work, w)
            result["runs"].append(r)
            print("run:", r, flush=True)
    result["memory"] = memory_scaling(work, tuple(int(x) for x in a.mem_sizes.split(",")))
    (work / "perf.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"wrote {work / 'perf.json'}")


if __name__ == "__main__":
    main()
