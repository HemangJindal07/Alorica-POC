"""
Evaluate AI layout drafting with the real local model (Step 6). Not a test: it takes a long time.

The approved specs are hidden (an empty temp specs folder), and each family is drafted from its first file:
  F1/F3 with reference  : success = schema-valid, 0 unclassified rows, 0 leftovers, checks pass, reference IDENTICAL
  F1/F3/F2 no reference : success = parses fully, 0 leftovers, checks pass (proposal mode)
Each configuration runs `--runs` times (stability). Results go to output/eval_drafts/<ts>/results.json and a
table is printed (pasted into docs/ai_drafting_eval.md).

Usage: python scripts/eval_ai_drafting.py [--runs 3] [--model qwen3:14b] [--think] [--only F3-ref,F1-ref]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from src.ai.draft import DraftConfig, DraftError, draft  # noqa: E402

RAW, REF = ROOT / "Raw", ROOT / "reference"
CONFIGS = {
    # fastest first; F2 (largest) last
    "F1-ref": ("Ally Verint Files Raw/Ally Verint Activities 112326.xlsx",
               "Ally Verint Files Final/Ally Verint Export for Activities_20261123.csv"),
    "F3-ref": ("Centene_Schedules_Raw_20261124/Centene_Schedules_20261123.xlsx",
               "Centene_Schedules_Final_20261124/Centene_Schedules_20261123.csv"),
    "F1-noref": ("Ally Verint Files Raw/Ally Verint Activities 112326.xlsx", None),
    "F3-noref": ("Centene_Schedules_Raw_20261124/Centene_Schedules_20261123.xlsx", None),
    "F2-noref": ("Ally Verint Files Raw/Ally Verint Attendance 111226-112326.xlsx", None),
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--model")
    ap.add_argument("--think", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--no-mask", action="store_true")
    a = ap.parse_args()
    settings = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text())
    cfg = DraftConfig.from_settings(settings, model=a.model, think=a.think or None)
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_root = ROOT / "output" / "eval_drafts" / f"{ts}_{cfg.model.replace(':', '-')}{'_think' if cfg.think else ''}"
    hidden_specs = Path(tempfile.mkdtemp())            # approved specs hidden
    results = []
    names = a.only.split(",") if a.only else list(CONFIGS)
    for name in names:
        sample, ref = CONFIGS[name]
        for run in range(1, a.runs + 1):
            t0 = time.perf_counter()
            try:
                r = draft(RAW / sample, reference=REF / ref if ref else None, mask=not a.no_mask,
                          specs_dir=hidden_specs, out_root=out_root, cfg=cfg, run_id=f"{name}_run{run}")
            except DraftError as exc:
                r = {"success": False, "attempts": 0, "seconds": [], "errors": [[str(exc)]], "package": None,
                     "columns": []}
            r.update(config=name, run=run, wall_s=round(time.perf_counter() - t0, 1))
            results.append(r)
            last = next((e for e in reversed(r["errors"]) if e), [])
            print(f"{name}{' think' if cfg.think else ''} run {run}: after-fixes={'SUCCESS' if r['success'] else 'fail'} "
                  f"model-alone={'SUCCESS' if r.get('success_model_alone') else 'fail'} attempts={r['attempts']} "
                  f"s/attempt={r['seconds']} errors/attempt={r.get('errors_per_attempt')} "
                  f"normalisations/attempt={r.get('normalizations')} last_errors={[x[:160] for x in last[:2]]}",
                  flush=True)
            (out_root / "results.json").parent.mkdir(parents=True, exist_ok=True)
            (out_root / "results.json").write_text(json.dumps(results, indent=2, default=str))
    print(f"\nresults: {out_root / 'results.json'}")


if __name__ == "__main__":
    main()
