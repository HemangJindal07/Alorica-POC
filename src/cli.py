"""
Command-line entry point.

    python -m src.cli doctor [--ollama-url URL] [--model NAME]

Step 0 provides `doctor` only. Later steps add profile, run, validate, draft
and approve.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import yaml

from src.ai.ollama_client import OllamaError, health_check
from src.batch.status_db import os_user

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.yaml"
REQUIREMENTS_PATH = PROJECT_ROOT / "requirements.txt"
HOOKS_PATH = "scripts/git-hooks"

# Probe files used to test git-ignore rules. They are never created.
IGNORE_PROBES = {
    "Raw/": "Raw/x.xlsx",
    "Processed/": "Processed/x.csv",
    "reference/": "reference/x.csv",
    "source/": "source/x.xlsx",
    "output/": "output/x.csv",
    "golden/": "golden/x.csv",
    "scratch/": "scratch/x.csv",
}
DATA_EXTENSIONS = (".xlsx", ".xls", ".xlsm", ".csv")


class Report:
    """Collects check lines and remembers whether anything failed."""

    def __init__(self) -> None:
        self.failed = False

    def section(self, title: str) -> None:
        print(f"\n== {title}")

    def ok(self, msg: str) -> None:
        print(f"  [ OK ] {msg}")

    def warn(self, msg: str) -> None:
        print(f"  [WARN] {msg}")

    def fail(self, msg: str) -> None:
        self.failed = True
        print(f"  [FAIL] {msg}")

    def info(self, msg: str) -> None:
        print(f"         {msg}")


def load_settings() -> dict:
    with SETTINGS_PATH.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True, check=False
    )


def check_python_and_packages(rep: Report) -> None:
    rep.section("Python and packages")
    rep.ok(f"Python {platform.python_version()} ({sys.executable})")
    pins = {}
    for line in REQUIREMENTS_PATH.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)==([^\s#]+)", line)
        if m:
            pins[m.group(1)] = m.group(2)
    for name, wanted in pins.items():
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            rep.fail(f"{name} not installed (pinned {wanted}). Fix: pip install -r requirements.txt")
            continue
        if have == wanted:
            rep.ok(f"{name} {have}")
        else:
            rep.fail(f"{name} {have} installed, but {wanted} is pinned. Fix: pip install -r requirements.txt")


def check_ollama(rep: Report, url: str, model: str, timeout: float) -> None:
    rep.section("Ollama (local AI, used only to draft specs for new layouts)")
    try:
        res = health_check(url, model, timeout=timeout)
    except OllamaError as exc:
        rep.fail(str(exc))
        return
    rep.ok(f"Ollama reachable at {res.url} (version {res.version or 'unknown'})")
    rep.ok(f"Model {res.model} is pulled")


def check_git_safety(rep: Report, data_paths: list[str]) -> None:
    rep.section("Git data safety")
    if git("rev-parse", "--is-inside-work-tree").returncode != 0:
        rep.warn("Not a git repository; skipping git checks.")
        return

    for path in data_paths:
        probe = IGNORE_PROBES.get(path, path.rstrip("/") + "/x.csv")
        if git("check-ignore", "-q", probe).returncode == 0:
            rep.ok(f"{path:<12} ignored (probe {probe})")
        else:
            rep.fail(f"{path:<12} NOT ignored (probe {probe}). Fix: add it to .gitignore")

    for ext in DATA_EXTENSIONS:
        probe = f"anywhere/x{ext}"
        if git("check-ignore", "-q", probe).returncode == 0:
            rep.ok(f"*{ext:<6} ignored outside tests/fixtures/")
        else:
            rep.fail(f"*{ext} NOT ignored. Fix: add it to .gitignore")

    tracked = [p for p in git("ls-files").stdout.splitlines()
               if p.lower().endswith(DATA_EXTENSIONS) and not p.startswith("tests/fixtures/")]
    if tracked:
        # Reported, not failed: history clean-up is handled outside this tool.
        rep.warn(f"{len(tracked)} client-data file(s) already tracked by git "
                 "(ignoring does not untrack them; remove them from the index and history):")
        for p in tracked:
            rep.info(p)
    else:
        rep.ok("No spreadsheet/CSV files tracked outside tests/fixtures/")

    staged = [p for p in git("diff", "--cached", "--name-only").stdout.splitlines()
              if p.lower().endswith(DATA_EXTENSIONS) and not p.startswith("tests/fixtures/")]
    if staged:
        rep.fail(f"{len(staged)} data file(s) staged: {staged[:5]}. Fix: git restore --staged <file>")
    else:
        rep.ok("No spreadsheet/CSV files staged")

    hooks = git("config", "--get", "core.hooksPath").stdout.strip()
    if hooks == HOOKS_PATH:
        rep.ok(f"Pre-commit data guard active (core.hooksPath={hooks})")
    else:
        rep.warn("Pre-commit data guard not installed. Fix: sh scripts/install-hooks.sh")


def check_reference(rep: Report, reference_root: str) -> None:
    rep.section("Client reference CSVs")
    root = PROJECT_ROOT / reference_root
    if not root.is_dir():
        rep.warn(f"{reference_root}/ does not exist (no reference outputs available)")
        return
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith("."))
    if not files:
        rep.warn(f"{reference_root}/ exists but is empty")
        return
    rep.ok(f"{reference_root}/ holds {len(files)} file(s):")
    for p in files:
        rep.info(str(p.relative_to(PROJECT_ROOT)))


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = load_settings()
    ol = settings["ollama"]
    rep = Report()
    print(f"Project root: {PROJECT_ROOT}")
    check_python_and_packages(rep)
    check_ollama(rep, args.ollama_url or ol["url"], args.model or ol["model"],
                 float(ol.get("health_timeout_s", 3)))
    check_git_safety(rep, settings["data_paths"])
    check_reference(rep, settings["paths"]["reference_root"])
    print("\nRESULT:", "FAIL" if rep.failed else "PASS")
    return 1 if rep.failed else 0


def cmd_profile(args: argparse.Namespace) -> int:
    import datetime as _dt

    from src.profiler.profile import run

    settings = load_settings()
    paths = settings["paths"]
    roots = [PROJECT_ROOT / r for r in (args.roots or [paths["input_root"], paths["reference_root"]])]
    roots = [r for r in roots if r.exists()]
    if not roots:
        print("No input roots found.")
        return 1
    out = Path(args.out) if args.out else (
        PROJECT_ROOT / paths["output_root"] / "runs" / _dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    workers = args.workers or int(settings.get("batch", {}).get("workers") or 4)
    rep = run(roots, out, workers, args.show_values, PROJECT_ROOT)
    fams = rep["families"]
    print(f"Profiled {len(rep['files'])} file(s) in {rep['elapsed_seconds']} s "
          f"({'redacted' if rep['redacted'] else 'VALUES SHOWN'})")
    for f in fams:
        print(f"  {f['label']} {f['id']}  {f['title']!r}: {len(f['files'])} file(s)")
    print(f"Report: {out / 'profile.md'}\n        {out / 'profile.json'}")
    return 0


def _run_id() -> str:
    import datetime as _dt
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _load_specs(spec_arg: str | None):
    from src.converter.spec import SPECS_DIR, load_all, load_spec
    if not spec_arg:
        return load_all(), None
    p = Path(spec_arg)
    if not p.suffix:
        p = SPECS_DIR / f"{spec_arg}.yaml"
    return None, load_spec(p)


def _print_result(res) -> None:
    rep = res.report
    print(f"{res.source.name}: {res.status.upper()}  spec={res.spec}  rows={rep.get('rows_read')}  "
          f"output_rows={rep.get('output_rows')}  {rep.get('timing', {}).get('total_s', rep.get('seconds'))} s")
    if res.csv_path:
        print(f"  csv:       {res.csv_path}\n  sourcemap: {res.sourcemap_path}")
    print(f"  report:    {res.report_path}")
    for c in rep.get("checks", []):
        print(f"  check {c['name']:<32} {c['status'].upper():<5} evaluated={c['evaluated']}"
              + (f" failures={c['failure_count']}" if c['failure_count'] else "")
              + (f" warnings={c['warning_count']}" if c['warning_count'] else ""))
    for e in rep.get("errors", [])[:10]:
        print(f"  ERROR {e}")


def cmd_convert(args: argparse.Namespace) -> int:
    from src.converter.engine import convert_file
    from src.converter.spec import SpecNotRunnable

    settings = load_settings()
    specs, spec = _load_specs(args.spec)
    out_root = PROJECT_ROOT / settings["paths"]["output_root"]
    try:
        if args.validate:
            from src.publish import convert_and_validate
            out = convert_and_validate(Path(args.file), specs=specs, spec=spec, dry_run=args.dry_run,
                                       out_root=out_root, run_id=args.run_id or _run_id())
            _print_result(out.conversion)
            if out.certificate:
                _print_certificate(out.certificate)
            if out.published_dir:
                print(f"  PUBLISHED to {out.published_dir}")
            elif out.failed_dir:
                print(f"  NOT published; moved to {out.failed_dir}")
            ok = out.certificate is not None and out.certificate["result"] == "PASSED"
            return 0 if ok else 1
        res = convert_file(Path(args.file), specs=specs, spec=spec, dry_run=args.dry_run,
                           out_root=out_root, run_id=args.run_id or _run_id())
    except SpecNotRunnable as exc:
        print(f"REFUSED: {exc}")
        return 2
    _print_result(res)
    return 0 if res.status in ("ok", "parsed") else 1


def _print_certificate(cert: dict) -> None:
    print(f"  certificate: {cert['result']}  ({cert.get('_path', '')})  validate {cert['timing']['total_s']} s")
    for c in cert["checks"]:
        line = f"    {c['name']:<16} {c['status'].upper()}"
        if c["failure_count"]:
            line += f"  failures={c['failure_count']}  first: {c['failures'][0]}"
        if c["warning_count"]:
            line += f"  warnings={c['warning_count']}"
        print(line)


def cmd_validate(args: argparse.Namespace) -> int:
    from src.validator.checks import validate
    if args.report:
        report = Path(args.report)
    elif args.csv:
        csv_path = Path(args.csv)
        report = csv_path.with_name(f"{csv_path.stem}.convert_report.json")
    else:
        print("give the CSV or --report <convert_report.json>")
        return 2
    cert = validate(Path(args.xlsx), report, spec_name=args.spec, show_values=args.show_values)
    _print_certificate(cert)
    return 0 if cert["result"] == "PASSED" else 1


def cmd_run(args: argparse.Namespace) -> int:
    from src.batch.discover import ConfigError
    from src.batch.runner import RunConfig, RunLocked, default_workers, run
    from src.converter.spec import SPECS_DIR

    settings = load_settings()
    b = settings.get("batch", {})
    try:
        inputs, out_root, override = _inputs(args)
        cfg = RunConfig(root=inputs.raw_root if args.root else inputs.landing_root, out_root=out_root,
                        inputs=inputs, source_override=override,
                        specs_dir=Path(args.specs) if args.specs else SPECS_DIR,
                        clients=inputs.entries, workers=args.workers or b.get("workers") or default_workers(),
                        dry_run=args.dry_run, client_filter=args.client, force=args.force,
                        only=frozenset(args.only or ()),
                        settle_seconds=b.get("settle_seconds", 30) if args.settle is None else args.settle,
                        timeout_s=b.get("timeout_s", 600), run_id=args.run_id or _run_id(),
                        lock_max_age_s=b.get("lock_max_age_s", 21600),
                        large_file_rows=int(b.get("large_file_rows") or 100_000),
                        large_file_bytes=int(b.get("large_file_bytes") or 20_000_000),
                        hard_limit_rows=int(b.get("hard_limit_rows") or 500_000))
        cfg.audit = _audit(args, cfg)                  # written by the runner once it holds the lock
        summary, code = run(cfg)                       # returns after the run lock is released
        _start_builder(args, cfg, settings)
    except RunLocked as exc:
        _audit_run(args, cfg, "refused: a run is active")
        print(f"REFUSED: {exc}")
        return 2
    except ConfigError as exc:
        print(f"REFUSED: {exc}")
        return 2
    if args.draft_new_layouts and summary.get("needs_layout"):
        from src.ai.draft import DraftConfig, DraftError, draft_new_layouts
        try:
            drafts = draft_new_layouts(cfg.out_root, summary["run_id"], cfg.specs_dir,
                                       DraftConfig.from_settings(settings))
        except DraftError as exc:
            drafts = [{"family": "-", "success": False, "errors": [[str(exc)]], "package": None}]
        for d in drafts:
            print(f"  draft for new layout {d['family']}: {'SUCCESS' if d['success'] else 'NOT SUCCESSFUL'} -> "
                  f"{d.get('package')}")
    print(f"Run {summary['run_id']}: {summary['totals']}  ({summary['seconds']} s, {summary['workers']} workers)")
    print(f"Summary: {cfg.out_root / 'runs' / summary['run_id'] / 'summary.md'}")

    waiting = summary.get("awaiting_approval") or any(
        f["status"] == "skipped" and str(f.get("reason", "")).endswith("(awaiting_approval)") for f in summary["files"])
    if waiting and not args.dry_run and not args.no_prompt and sys.stdin.isatty():
        approved = prompt_approvals(summary, cfg.specs_dir, cfg.out_root)
        if approved:
            print(f"\nPublishing files of the approved spec(s): {', '.join(approved)}")
            cfg.run_id = _run_id()
            try:
                summary, code = run(cfg)       # approved specs changed status, so their files are reprocessed
            except (ConfigError, RunLocked) as exc:
                print(f"REFUSED: {exc}")
                return 2
            print(f"Run {summary['run_id']}: {summary['totals']}  ({summary['seconds']} s, {summary['workers']} workers)")
            print(f"Summary: {cfg.out_root / 'runs' / summary['run_id'] / 'summary.md'}")
    return code


BUILDER_ENV = "LAYOUT_BUILDER_AFTER_RUN"     # "0": no background builder after runs (the test suite sets it)


def builder_command(out_root: Path, specs_dir: Path, clients: str | Path | None, by: str | None = None) -> list[str]:
    cmd = [sys.executable, "-m", "src.cli", "layout-build", "--pending", "--out", str(out_root),
           "--specs", str(specs_dir)]
    if clients:
        cmd += ["--clients", str(clients)]
    if by:
        cmd += ["--by", by]
    return cmd


def spawn_builder(out_root: Path, specs_dir: Path, clients: str | Path | None, by: str | None = None):
    """Start the Layout Builder as a detached process (own session, no terminal, output to
    <out>/builder/builder.log) and return at once: nothing waits for it."""
    import subprocess
    log_dir = Path(out_root) / "builder"
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / "builder.log", "ab") as log:
        return subprocess.Popen(builder_command(out_root, specs_dir, clients, by), cwd=PROJECT_ROOT,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)


def _start_builder(args: argparse.Namespace, cfg, settings: dict) -> None:
    """After a run (its lock released): the background builder for families that need a layout. Off with
    --no-builder, settings builder.after_run: false, or LAYOUT_BUILDER_AFTER_RUN=0."""
    if args.no_builder or os.environ.get(BUILDER_ENV) == "0" or \
            not (settings.get("builder") or {}).get("after_run", True):
        return
    try:
        p = spawn_builder(cfg.out_root, cfg.specs_dir, args.clients)
        print(f"Layout Builder started in the background (pid {p.pid}; log {cfg.out_root / 'builder' / 'builder.log'})")
    except OSError as exc:                                 # never fails the run
        print(f"warning: the Layout Builder did not start ({exc})", file=sys.stderr)


def cmd_layout_build(args: argparse.Namespace) -> int:
    """The Layout Builder pass (LB-5): every family that needs a layout, oldest first. Exit 0 (also when
    deferred or another builder is working: nothing to do now)."""
    import datetime as dt

    from src.builder.background import build_pending, status
    from src.converter.spec import SPECS_DIR

    settings = load_settings()
    out_root = Path(args.out) if args.out else PROJECT_ROOT / settings["paths"]["output_root"]
    if args.status or args.list:
        print(json.dumps(status(out_root), indent=1, default=str))
        return 0
    if args.show:
        from src.builder.background import detail
        d = detail(out_root, args.show, Path(args.specs) if args.specs else SPECS_DIR)
        print(json.dumps(d, indent=1, default=str, ensure_ascii=False))
        return 0 if "error" not in d else 1
    if not args.pending:
        print("REFUSED: pass --pending (build every family that needs a layout), --list or --show FAMILY")
        return 2
    if args.force and not (args.family and (args.requested_by or "").strip()):
        print("REFUSED: --force needs --family and --requested-by (the person who asks; audited)")
        return 2
    if hasattr(os, "nice"):
        try:
            os.nice(int((settings.get("builder") or {}).get("nice", 10)))   # never compete with a run
        except OSError:
            pass
    t0 = dt.datetime.now()
    s = build_pending(out_root, Path(args.specs) if args.specs else SPECS_DIR,
                      Path(args.clients) if args.clients else None, by=args.by, family=args.family,
                      force=args.force, requested_by=args.requested_by, reason=args.reason or "")
    print(f"[{t0:%Y-%m-%d %H:%M:%S}] Layout Builder pass ({(dt.datetime.now() - t0).total_seconds():.1f} s)")
    for k in ("refused", "deferred"):
        if s.get(k):
            print(f"  {k}: {s[k]}")
    for b in s["built"]:
        extra = f" -> {b.get('written')}" if b.get("written") else ""
        print(f"  {b['family']}: {b['state']}{extra}" + "".join(f"\n    - {r}" for r in b["reasons"][:6]))
    for k in s["skipped"]:
        print(f"  {k['family']}: skipped ({k['why']})")
    for h in s.get("held") or []:
        print(f"  {h['family']}: held files trial-run against {h['layout']}: {h['files']}"
              + (f" -> revision {h['revised']}" if h.get("revised") else "")
              + (f" -> {h['unchanged']}" if h.get("unchanged") else ""))
    if args.json:
        print(json.dumps(s, indent=1, default=str))
    return 0


def _audit(args: argparse.Namespace, cfg) -> dict:
    """Every run is audited with a name (--by, default the OS user): from the CLI, the scheduler or the
    dashboard (which passes the name typed there and the action, e.g. retry)."""
    only = sorted(args.only or ())
    return {"who": args.by, "action": args.audit_action, "workspace": args.workspace,
            "target": args.client or (", ".join(only) if only else "all clients"),
            "details": {"files": only, "dry_run": args.dry_run, "force": args.force}}


def _audit_run(args: argparse.Namespace, cfg, result: str) -> None:
    """A run that did not start (another run holds the lock) is audited too."""
    from src.batch.status_db import record_audit
    a = _audit(args, cfg)
    record_audit(cfg.out_root, a["who"], a["action"], a["workspace"], a["target"],
                 {"run_id": cfg.run_id, **a["details"]}, result)


def _inputs(args: argparse.Namespace):
    """(input config, output root, source override). `run ROOT` keeps the original behaviour: every client's
    files under ROOT (raw_folder). Without ROOT the configured source is used (default landing_raw)."""
    from src.batch.sources import load_input_config

    clients_path = Path(args.clients) if args.clients else PROJECT_ROOT / "config" / "clients.yaml"
    inputs = load_input_config(clients_path, PROJECT_ROOT)
    out_root = Path(args.out) if getattr(args, "out", None) else PROJECT_ROOT / inputs.output_root
    override = getattr(args, "source", None)
    if getattr(args, "root", None):
        inputs.raw_root = Path(args.root)
        override = override or "raw_folder"
    return inputs, out_root, override


def cmd_status(args: argparse.Namespace) -> int:
    """Ready files per client (active source) and the live per-file stages of the latest run. Read-only."""
    import time as _time

    from src.batch.discover import ConfigError
    from src.batch.ready import file_states
    from src.batch.sources import describe
    from src.batch.status_db import latest_run, open_readonly, run_files
    from src.converter.spec import SPECS_DIR, SpecIndex, load_all

    try:
        inputs, out_root, override = _inputs(args)
    except ConfigError as exc:
        print(f"REFUSED: {exc}")
        return 2
    specs_dir = Path(args.specs) if args.specs else SPECS_DIR
    settle = load_settings().get("batch", {}).get("settle_seconds", 30) if args.settle is None else args.settle
    n = 0
    while True:
        specs = SpecIndex(load_all(specs_dir, tolerate_edl_mismatch=True))
        try:
            states, notes = file_states(inputs, out_root, specs, settle, args.client, override,
                                        with_layout=args.json)
        except ConfigError as exc:
            print(f"REFUSED: {exc}")
            return 2
        con = open_readonly(out_root)
        try:
            run = latest_run(con)
            files = run_files(con, run["run_id"], args.client) if run else []
        finally:
            if con is not None:
                con.close()
        if args.json:
            import dataclasses
            print(json.dumps({"sources": describe(inputs, override), "notes": notes,
                              "files": [dataclasses.asdict(s) for s in states], "run": run, "run_files": files,
                              "lock": _lock_info(out_root), "output_root": str(out_root)}, default=str))
            return 0
        text = render_status(states, notes, describe(inputs, override), run, files, args.client)
        if args.watch:
            print("\033[2J\033[H" if sys.stdout.isatty() else "\n" + "=" * 100)
            print(f"{_time.strftime('%H:%M:%S')}  (refresh every {args.interval:g} s, Ctrl-C to stop)")
        print(text, flush=True)
        n += 1
        if not args.watch or (args.count and n >= args.count):
            return 0
        try:
            _time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


def _lock_info(out_root: Path) -> dict:
    lock = out_root / ".run.lock"
    try:
        info = json.loads(lock.read_text())
    except (OSError, ValueError):
        return {"held": False}
    alive = True
    try:
        os.kill(int(info.get("pid")), 0)
    except ProcessLookupError:
        alive = False
    except (PermissionError, TypeError, ValueError):
        pass
    return {"held": alive, "run_id": info.get("run_id"), "pid": info.get("pid"), "host": info.get("host")}


def render_status(states, notes, sources, run, files, client=None) -> str:
    import collections as _c

    L = ["READY FILES (per client, active input source)"]
    by = _c.defaultdict(list)
    if run and run["state"] == "running":       # files the running run is working on are not "ready"
        busy = {f["sha256"]: f["stage"] for f in files if f["stage"] not in ("published", "failed", "held")}
        for s in states:
            if s.state == "ready" and s.sha256 in busy:
                s.state, s.why = "running", f"{busy[s.sha256]} in run {run['run_id']}"
    for s in states:
        by[s.client or "_unmapped"].append(s)
    for name, src in sources.items():
        if client and name != client:
            continue
        sts = by.pop(name, [])
        cnt = _c.Counter(s.state for s in sts)
        L.append(f"  {name}  [{src}]  " + "  ".join(f"{k} {cnt.get(k, 0)}" for k in
                                                   ("ready", "running", "done", "failed", "held", "copying")))
        for s in sorted(sts, key=lambda s: (s.state != "ready", s.rel)):
            L.append(f"      {s.state.upper():<8} {s.rel}   ({s.why})")
    for name, sts in by.items():
        for s in sts:
            L.append(f"  {name}: {s.state.upper():<8} {s.rel}   ({s.why})")
    L += [f"  note: {x}" for x in notes]
    L.append("")
    if not run:
        L.append("RUN: none recorded yet (output_root/transform.db)")
        return "\n".join(L)
    L.append(f"RUN {run['run_id']}: {run['state'].upper()}  source {run['source']}  started {run['started_at']}"
             + (f"  finished {run['finished_at']}  exit {run['exit_code']}" if run.get("finished_at") else
                f"  heartbeat {run['heartbeat_at']}"))
    cnt = _c.Counter(f["stage"] for f in files)
    L.append("  " + "  ".join(f"{k} {cnt.get(k, 0)}" for k in
                              ("queued", "recognising", "converting", "validating", "published", "failed", "held")))
    if files:
        L.append(f"  {'STAGE':<12}{'CLIENT':<16}{'FILE':<44}{'LAYOUT':<26}DETAIL")
        for f in files:
            lay = f"{f['spec']} v{f['spec_version']}" if f.get("spec") else ""
            det = f["outcome"] or ""
            if f.get("certificate"):
                det += f" (certificate {f['certificate']})"
            if f["stage"] in ("failed", "held") and f.get("reason"):
                det += ": " + f["reason"][:70]
            L.append(f"  {f['stage']:<12}{(f['client'] or ''):<16}{f['file_name'][:42]:<44}{lay[:24]:<26}{det}")
    return "\n".join(L)


def prompt_approvals(summary: dict, specs_dir: Path, out_root: Path, ask=None) -> list[str]:
    """Ask the person at the terminal, spec by spec, whether to approve the specs whose files are
    awaiting approval. A human answers every question; nothing is approved without an explicit 'y'.
    The same checks as `cli approve` apply (golden references PASSED and IDENTICAL)."""
    from src.batch.approve import ApprovalRefused, approve

    ask = ask or (lambda prompt: input(prompt))
    by_spec: dict[str, list[dict]] = {}
    for f in summary["files"]:
        waiting = f["status"] == "awaiting_approval" or (
            f["status"] == "skipped" and str(f.get("reason", "")).endswith("(awaiting_approval)"))
        if waiting and f.get("spec"):
            by_spec.setdefault(f["spec"].split("@")[0], []).append(f)
    approved, approver = [], ""
    print("\nSpecs awaiting approval (their CSVs are dry runs, not published yet):")
    for name, files in sorted(by_spec.items()):
        print(f"\n  {name}  ({len(files)} file(s))")
        for f in files:
            print(f"    - {f['rel']}: {f.get('rows')} rows, certificate {f.get('certificate') or 'PASSED (earlier run)'}")
        try:
            from src.converter.spec import load_spec
            sp = load_spec(specs_dir / f"{name}.yaml", tolerate_edl_mismatch=True)
            if sp.edl:
                print(f"    EDL: {sp.edl.name} v{sp.edl.version} ({sp.edl.doc['identity']['status']})")
            if sp.status_note:
                print(f"    Why asked again: {sp.status_note}")
        except Exception:                      # noqa: BLE001 - informational only
            pass
        try:
            ans = ask(f"  Approve {name} and publish its files? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n  No answer; nothing approved.")
            break
        if ans not in ("y", "yes"):
            print(f"  Skipped {name}; its files stay awaiting approval.")
            continue
        while not approver:
            try:
                approver = ask("  Your name (recorded as approver): ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n  No name; nothing approved.")
                return approved
        try:
            info = approve(name, approver, specs_dir, out_root)
        except ApprovalRefused as exc:
            print(f"  REFUSED: {exc}")
            continue
        print(f"  APPROVED {info['spec']} v{info['version']} by {info['approved_by']} on {info['approved_on']}")
        approved.append(name)
    return approved


def cmd_scan(args: argparse.Namespace) -> int:
    """Issue scan (read-only): per output column, issue kinds with counts, examples and the fixing chain step."""
    from src.batch.discover import ConfigError
    from src.batch.sources import collect
    from src.converter.scan import render_text, scan_file
    from src.converter.spec import SPECS_DIR, SpecIndex, load_all

    path = Path(args.file).resolve()
    if not path.is_file():
        print(f"REFUSED: {path} is not a file")
        return 2
    specs = load_all(Path(args.specs) if args.specs else SPECS_DIR, tolerate_edl_mismatch=True)
    client = args.client
    if client is None:                    # the client whose input folder holds the file
        try:
            inputs, _, override = _inputs(args)
            found, _ = collect(inputs, 0, override)
        except ConfigError as exc:
            print(f"REFUSED: {exc}")
            return 2
        client = next((f.client for f in found if Path(f.path).resolve() == path), None)
        if client is None:
            print("REFUSED: the file is in no client's input folder; give --client")
            return 2
    spec = next((s for s in specs if s.name == args.spec), None) if args.spec else None
    if args.spec and spec is None:
        print(f"REFUSED: unknown layout {args.spec!r}")
        return 2
    rep = scan_file(path, specs=specs, spec=spec, client=client, show_values=args.show_values)
    if args.json:
        print(json.dumps(rep, default=str))
    else:
        print(render_text(rep), end="")
    return 0 if not rep.get("problem") else 1


def cmd_cells(args: argparse.Namespace) -> int:
    """The values of some cells of a source file (read-only; for the local dashboard, which shows the values behind a
    stored shape-only issue scan). One JSON object {cell: text}; a cell that is empty gives ""."""
    import re

    import openpyxl
    from openpyxl.utils import column_index_from_string

    from src.converter.chain import as_text

    path = Path(args.file).resolve()
    if not path.is_file():
        print(f"REFUSED: {path} is not a file")
        return 2
    want: dict[int, dict[int, str]] = {}
    for ref in args.cell[:5000]:
        m = re.fullmatch(r"([A-Z]{1,3})(\d+)", ref.strip())
        if m:
            want.setdefault(int(m.group(2)), {})[column_index_from_string(m.group(1))] = ref.strip()
    out = {ref: "" for row in want.values() for ref in row.values()}
    if want:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.worksheets[args.sheet]
            for r, row in enumerate(ws.iter_rows(min_row=min(want), max_row=max(want), values_only=True),
                                    start=min(want)):
                for c, ref in want.get(r, {}).items():
                    v = row[c - 1] if c - 1 < len(row) else None
                    out[ref] = as_text(v) if v is not None else ""
        finally:
            wb.close()
    print(json.dumps(out, default=str))
    return 0


def cmd_rulebook(args: argparse.Namespace) -> int:
    """The rule book of one layout (per client): Markdown + .xlsx in --out, or JSON on stdout (--json, dashboard)."""
    from src.converter.spec import SPECS_DIR, SpecError, load_spec
    from src.edl.rulebook import build, export

    d = Path(args.specs) if args.specs else SPECS_DIR
    p = Path(args.layout) if args.layout.endswith(".yaml") else d / f"{args.layout}.yaml"
    try:
        spec = load_spec(p, tolerate_edl_mismatch=True)
    except (SpecError, OSError) as exc:
        print(f"REFUSED: {exc}")
        return 1
    clients = [args.client] if args.client else (spec.clients or [None])
    if args.client and spec.clients and args.client not in spec.clients:
        print(f"REFUSED: layout {spec.name} is not a layout of client {args.client} (clients: {spec.clients})")
        return 1
    if args.json:
        print(json.dumps([build(spec, c) for c in clients], default=str))
        return 0
    out = Path(args.out) if args.out else PROJECT_ROOT / "docs" / "rulebooks"
    for c in clients:
        md, xl = export(spec, out, c)
        print(f"Rule book {spec.name} v{spec.version} ({spec.status}) for client {c or '-'}:\n  {md}\n  {xl}")
    return 0


def cmd_qa(args: argparse.Namespace) -> int:
    """QA summary (use case 7, read-only): every processed file (--list) or one file's summary; .md/.xlsx exports
    are shape-only."""
    from src.batch.qa import listing, record, summary, to_md, to_xlsx
    from src.converter.spec import SPECS_DIR

    out_root = Path(args.out) if args.out else PROJECT_ROOT / load_settings()["paths"]["output_root"]
    edl_dir = (Path(args.specs) if args.specs else SPECS_DIR).parent / "edl"
    if args.list or not args.file:
        rows = listing(out_root, edl_dir)
        if args.json:
            print(json.dumps(rows, default=str))
        else:
            for r in rows:
                print(f"{r['result']:<14} {r['release']:<26} {r['client']:<16} {r['source_rel']}"
                      + (f"  failed: {', '.join(r['failed_checks'])}" if r["failed_checks"] else ""))
        return 0
    rec = record(out_root, args.file)
    if rec is None:
        print(f"REFUSED: no processed file {args.file} in {out_root} (give the path as `cli qa --list` shows it)")
        return 2
    s = summary(out_root, rec, edl_dir)
    if args.md:
        Path(args.md).write_text(to_md(s), encoding="utf-8")
    if args.xlsx:
        Path(args.xlsx).write_bytes(to_xlsx(s))
    if args.json:
        print(json.dumps({**s, "markdown": to_md(s)}, default=str))
    elif not (args.md or args.xlsx):
        print(to_md(s))
    return 0


def cmd_qa_rerun(args: argparse.Namespace) -> int:
    """Re-run QA (UC7-2): validate a processed file again on its existing outputs (no conversion); a new
    certificate version, audited. --check only says whether it may run (JSON with --json)."""
    from src.batch.discover import ConfigError
    from src.batch.qa_rerun import QaRerunRefused, check, rerun
    from src.batch.sources import collect
    from src.converter.spec import SPECS_DIR, SpecIndex, load_all

    try:
        inputs, out_root, override = _inputs(args)
        found, _ = collect(inputs, 0, override)
    except ConfigError as exc:
        print(f"REFUSED: {exc}")
        return 2
    src = next((Path(f.path) for f in found if f.rel == args.file), None)
    specs = SpecIndex(load_all(Path(args.specs) if args.specs else SPECS_DIR, tolerate_edl_mismatch=True))
    if args.check:
        _, why = check(out_root, args.file, src, specs)
        print(json.dumps({"ok": not why, "reasons": why}) if args.json else ("OK" if not why else
                                                                             "REFUSED: " + "; ".join(why)))
        return 0 if not why else 1
    try:
        res = rerun(out_root, args.file, args.by, src, specs, workspace=args.workspace)
    except QaRerunRefused as exc:
        print(json.dumps({"ok": False, "reasons": [str(exc)]}) if args.json else f"REFUSED: {exc}")
        return 2
    if args.json:
        print(json.dumps({"ok": True, **res}))
    else:
        print(f"QA re-run: {res['result']} (was {res['previous']}), certificate v{res['version']}: {res['certificate']}"
              + (f"; failed checks {', '.join(res['failed_checks'])}" if res["failed_checks"] else ""))
    return 0 if res["result"] == "PASSED" else 1


def cmd_approve(args: argparse.Namespace) -> int:
    from src.batch.approve import ApprovalRefused, approve
    from src.converter.spec import SPECS_DIR

    settings = load_settings()
    out_root = Path(args.out) if args.out else PROJECT_ROOT / settings["paths"]["output_root"]
    if args.check:
        from src.batch.approve import resolve_spec_file, sample_review
        from src.converter.spec import load_spec
        try:
            sp = load_spec(resolve_spec_file(args.spec, Path(args.specs) if args.specs else SPECS_DIR))
        except ApprovalRefused as exc:
            print(json.dumps({"problems": [str(exc)]}))
            return 1
        rv = sample_review(sp, out_root)
        out = {"layout": sp.name, "version": sp.version, "problems": rv["problems"], "warnings": rv["warnings"],
               "left_out": rv["left_out"],
               "files": [{"source": f["source"], "outcome": f["outcome"], "passed": f["passed"],
                          "edl_conformance": f["edl_conformance"], "certificate": f["cert"]["result"],
                          "problems": f["problems"]} for f in rv["files"]]}
        print(json.dumps(out, default=str))
        return 0 if not rv["problems"] else 1
    try:
        info = approve(args.spec, args.by, Path(args.specs) if args.specs else SPECS_DIR, out_root, via=args.via,
                       reviewed=args.reviewed)
    except ApprovalRefused as exc:
        print(f"REFUSED: {exc}")
        return 1
    print(f"APPROVED {info['spec']} v{info['version']} by {info['approved_by']} on {info['approved_on']}"
          + (" (by sample: no golden reference)" if info.get("role") == "sample" else ""))
    for w in info.get("warnings") or []:
        print(f"WARNING {w}")
    for smp in info.get("samples") or []:
        print(f"  sample {smp['source']}: {smp['outcome']}" + (" (frozen as golden sample)" if smp["passed"] else ""))
    print(f"Covers EDL {info['edl']} v{info['edl_version']}" + (f" (re-approval: {info['replaces_approval']})"
                                                              if info.get("replaces_approval") else ""))
    print(f"Golden sample frozen in {out_root / info['golden_dir']}")
    return 0


def cmd_layout_retire(args: argparse.Namespace) -> int:
    from src.batch.approve import RetireRefused, retire
    from src.batch.status_db import record_audit
    from src.converter.spec import SPECS_DIR

    settings = load_settings()
    out_root = Path(args.out) if args.out else PROJECT_ROOT / settings["paths"]["output_root"]
    try:
        info = retire(args.layout, args.by, Path(args.specs) if args.specs else SPECS_DIR, args.reason)
    except RetireRefused as exc:
        record_audit(out_root, args.by, "retire", None, args.layout, {"refused": str(exc), "via": args.via}, "refused")
        print(f"REFUSED: {exc}")
        return 1
    record_audit(out_root, args.by, "retire", None, f"{info['layout']} v{info['version']}", {**info, "via": args.via},
                 "retired")
    print(f"RETIRED {info['layout']} v{info['version']} ({info['file']}, was {info['was']}) by {info['retired_by']}; "
          f"v{info['replaced_by_version']} stays")
    return 0


def cmd_approve_cleansing(args: argparse.Namespace) -> int:
    """Per-file cleansing approval (UC6-4): publish the held outputs of one file."""
    from src.batch.cleansing import CleansingRefused, approve_cleansing, held
    from src.converter.spec import SPECS_DIR, SpecIndex, load_all

    settings = load_settings()
    out_root = Path(args.out) if args.out else PROJECT_ROOT / settings["paths"]["output_root"]
    if args.list:
        for r in held(out_root):
            print(f"{r['source_rel']}  (client {r['client']}, run {r['run_id']}, layout {r['spec']} "
                  f"v{r['spec_version']})")
        return 0
    if not args.file:
        print("REFUSED: give the file (its path relative to the source root, as `status` shows it) or --list")
        return 2
    specs = SpecIndex(load_all(Path(args.specs) if args.specs else SPECS_DIR, tolerate_edl_mismatch=True))
    try:
        rec = approve_cleansing(out_root, args.file, args.by, specs, args.workspace)
    except CleansingRefused as exc:
        print(f"REFUSED: {exc}")
        return 1
    print(f"APPROVED cleansing of {args.file} by {rec['cleansing_approval']['by']}: {rec['status']} "
          f"{rec['outputs']['csv']} (run {rec['run_id']})")
    return 0


def cmd_mapping_add(args: argparse.Namespace) -> int:
    from src.batch.mappings import MappingRefused, add_rows
    from src.converter.spec import SPECS_DIR

    if len(args.key) != len(args.value):
        print("REFUSED: give one --value for every --key")
        return 1
    try:
        info = add_rows(Path(args.specs) if args.specs else SPECS_DIR, args.table, list(zip(args.key, args.value)),
                        args.by)
    except MappingRefused as exc:
        print(f"REFUSED: {exc}")
        return 1
    print(json.dumps(info))
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    import yaml

    from src.batch.reset import ResetRefused, reset

    try:
        doc = yaml.safe_load(Path(args.clients).read_text(encoding="utf-8")) or {}
        names = [c["name"] for c in doc.get("clients") or []]
        if not (args.dry_run or args.yes):
            raise ResetRefused("add --yes to confirm (or --dry-run to list what would be deleted)")
        info = reset(Path(args.out), names, args.by, client=args.client, workspace=args.workspace,
                     dry_run=args.dry_run)
    except (ResetRefused, OSError, KeyError, yaml.YAMLError) as exc:
        print(f"REFUSED: {exc}")
        return 1
    print(json.dumps(info))
    return 0


def cmd_audit_record(args: argparse.Namespace) -> int:
    from src.batch.status_db import record_audit

    try:
        details = json.loads(args.details) if args.details else {}
    except ValueError:
        print("REFUSED: --details is not JSON")
        return 1
    rid = record_audit(Path(args.out), args.who, args.action, args.workspace, args.target, details, args.result)
    print(json.dumps({"audit_id": rid}))
    return 0


def cmd_edl_export(args: argparse.Namespace) -> int:
    from src.edl.export import export
    from src.edl.template import EdlError, load_edl

    try:
        edl = load_edl(args.name)
    except EdlError as exc:
        print(f"REFUSED: {exc}")
        return 1
    md, xl = export(edl, Path(args.out) if args.out else PROJECT_ROOT / "docs" / "edl")
    print(f"EDL {edl.name} v{edl.version} ({edl.doc['identity']['status']}) exported:")
    print(f"  {md}\n  {xl}")
    return 0


def cmd_edl_resolve(args: argparse.Namespace) -> int:
    """Which EDL a source file is converted into (client feeds; read-only, no AI). Exit 0 resolved, 1 not."""
    from src.builder.edl_resolve import resolve
    from src.builder.feeds import FeedsError

    try:
        r = resolve(args.file, args.clients, args.client)
    except FeedsError as exc:
        print(f"REFUSED: {exc}")
        return 2
    if args.json:
        print(json.dumps(r.to_dict(), indent=2, ensure_ascii=False))
        return 0 if r.ok else 1
    if r.ok:
        print(f"{r.file}: client {r.client}, feed {r.feed or '-'} -> EDL {r.edl} v{r.edl_version} ({r.edl_status})")
    else:
        print(f"{r.file}: {r.outcome}" + (f" (client {r.client})" if r.client else "") + f": {r.reason}")
        for c in r.candidates:
            print(f"  candidate: {c['client']}/{c['feed']} -> {c['edl']}")
    for w in r.warnings:
        print(f"  WARNING {w}")
    return 0 if r.ok else 1


def cmd_edl_import(args: argparse.Namespace) -> int:
    """Client EDL workbook -> EDL YAML (never guesses: open items for what it cannot translate)."""
    from src.builder.edl_import import import_workbook

    r = import_workbook(args.workbook, client=args.client, name=args.name, out=args.out,
                        confirmed_by=args.confirmed_by, confirmed_on=args.confirmed_on, replace=args.replace,
                        mappings_dir=args.mappings)
    for w in r.warnings:
        print(f"WARNING {w}")
    if r.errors:
        print(f"REFUSED: {r.workbook}: {len(r.errors)} error(s); nothing written:")
        for e in r.errors:
            print(f"  - {e}")
    if r.open_items:
        print(f"NEEDS MANUAL INPUT: {len(r.open_items)} open item(s)" +
              (" (written into the YAML as open_items; the EDL cannot be used until they are resolved):"
               if r.written else ":"))
        for x in r.open_items:
            print(f"  - {x['where']}: {x['item']}")
    m = r.mappings
    if any(m.values()):
        print("Mapping tables: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in m.items() if v))
    if r.written:
        status = r.doc["identity"]["status"]
        print(f"EDL {args.name} v{r.version} ({status}) written: {r.out}")
    return 1 if r.errors else (3 if r.open_items else 0)


def cmd_layout_draft(args: argparse.Namespace) -> int:
    """Draft a layout from the client's EDL by rules (no AI) into a scratch folder. Exit 0 drafted, 1 needs an
    engineer (unresolved / unsupported / no EDL), 2 refused."""
    from src.builder.to_form import DraftError, draft, summary

    if not args.rules:
        print("REFUSED: only the rules path exists yet; pass --rules")
        return 2
    skip = None
    if args.replace:
        if not (args.write and args.reason):
            print("REFUSED: --replace needs --write and --reason (a recorded revision)")
            return 2
        from src.builder.write_draft import WriteRefused, replaceable
        try:
            old = yaml.safe_load(Path(args.replace).read_text(encoding="utf-8")) or {}
            replaceable(Path(args.replace), old.get("fingerprint"))
        except (OSError, yaml.YAMLError, WriteRefused) as exc:
            print(f"REFUSED: --replace {args.replace}: {exc}")
            return 2
        # a redraft of vN is not a change of its own later versions (nor of itself)
        sdir = Path(args.specs) if args.specs else PROJECT_ROOT / "config" / "specs"
        skip = [p for p in sdir.glob("*.yaml") if (lambda d: isinstance(d, dict) and d.get("name") == old.get("name")
                and int(d.get("version") or 1) >= int(old.get("version") or 1))(
                    yaml.safe_load(p.read_text(encoding="utf-8")))]
    try:
        r = draft([Path(f) for f in args.files], Path(args.out), clients_path=args.clients, client=args.client,
                  edl_path=args.edl, compare_with=[Path(d) for d in (args.compare_with or []) + ([args.specs] if args.specs else [])],
                  compare_skip=skip)
    except DraftError as exc:
        print(f"REFUSED: {exc}")
        return 2
    if r.status == "drafted" and not args.no_test_run:
        from src.builder.testrun import attach, test_run
        tr = test_run(r.spec_path, [Path(f) for f in args.files], r.out / "testrun",
                      [Path(d) for d in args.reference or []], r.result.get("files_left_out"))
        attach(r.out, tr)
        r.result = json.loads((r.out / "result.json").read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(r.result, indent=1, ensure_ascii=False, default=str))
    else:
        print(summary(r))
    if args.write:
        from src.builder.write_draft import WriteRefused, write_draft
        from src.converter.spec import SPECS_DIR
        settings = load_settings()
        from src.batch.status_db import record_audit
        out_root = Path(args.output) if args.output else PROJECT_ROOT / settings["paths"]["output_root"]
        try:
            w = write_draft(r, [Path(f) for f in args.files], specs_dir=Path(args.specs) if args.specs else SPECS_DIR,
                            out_root=out_root, by=args.by,
                            replace=Path(args.replace) if args.replace else None,
                            revision_reason=args.reason if args.replace else None)
        except WriteRefused as exc:
            print(f"NOT WRITTEN: {exc}")
            if args.replace:
                record_audit(out_root, args.by or os_user(), "layout_draft_revise", None, str(args.replace),
                             {"refused": str(exc), "reason": args.reason}, "refused")
            return 1
        if w["replaced"]:
            record_audit(out_root, args.by or os_user(), "layout_draft_revise", None, f"{w['name']} v{w['version']}",
                         {"revision": w["revision"], "reason": args.reason, "spec": str(w["spec"]),
                          "dry_run": (w.get("dry_run") or {}).get("run_id")}, "revised")
            print(f"REVISED {w['spec']} ({w['name']} v{w['version']}, revision {w['revision']}, status draft): "
                  f"{args.reason}")
        print(f"WRITTEN {w['spec']} ({w['name']} v{w['version']}, status draft); builder result in {w['builder_dir']}")
        for f, o in (w.get("dry_run") or {}).get("outcomes", {}).items():
            print(f"  dry run {f}: {o}")
    return 0 if r.status == "drafted" else 1


def cmd_draft(args: argparse.Namespace) -> int:
    from src.ai.draft import DraftConfig, DraftError, draft
    from src.converter.spec import SPECS_DIR

    settings = load_settings()
    cfg = DraftConfig.from_settings(settings, model=args.model, think=args.think, retries=args.retries)
    out_root = Path(args.out) if args.out else PROJECT_ROOT / settings["paths"]["output_root"]
    try:
        res = draft(Path(args.file), reference=Path(args.reference) if args.reference else None, mask=args.mask,
                    specs_dir=Path(args.specs) if args.specs else SPECS_DIR, out_root=out_root, cfg=cfg)
    except DraftError as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(f"Draft {'SUCCESS' if res['success'] else 'NOT SUCCESSFUL'} after {res['attempts']} attempt(s) "
          f"({res['mode']} mode), seconds per attempt {res['seconds']}")
    for i, errs in enumerate(res["errors"], 1):
        if errs:
            print(f"  attempt {i}: {len(errs)} problem(s): {errs[0][:160]}")
    print(f"Review package: {res['package']}/review.md  (never auto-approved)")
    return 0 if res["success"] else 1


def cmd_compare(args: argparse.Namespace) -> int:
    from src.converter.compare import compare_bytes, render
    res = compare_bytes(Path(args.ours).read_bytes(), Path(args.reference).read_bytes(), args.show_values)
    print(render(res))
    return 0 if res["identical"] else 1


def cmd_check_references(args: argparse.Namespace) -> int:
    """Dry-run every reference source of the spec(s) and compare with the reference CSVs."""
    from src.converter.compare import compare_bytes, render
    from src.converter.engine import convert_file

    settings = load_settings()
    specs, spec = _load_specs(args.spec)
    out_root = PROJECT_ROOT / settings["paths"]["output_root"]
    input_root = PROJECT_ROOT / settings["paths"]["input_root"]
    run_id = args.run_id or _run_id()
    worst = 0
    for s in ([spec] if spec else specs):
        for rf in s.raw["references"]["files"]:
            print(f"\n[{s.name}] {rf['source']} -> {rf['reference']}  (role {rf['role']}, expect {rf['expect']})")
            if rf["role"] != "golden":
                print("  diagnostic-only reference: not compared for identity (see docs/findings_reference_comparison.md)")
                continue
            src = next(iter(input_root.rglob(rf["source"])), None)
            ref = PROJECT_ROOT / s.raw["references"]["dir"] / rf["reference"]
            if src is None or not ref.exists():
                print(f"  MISSING {'source' if src is None else 'reference'} file")
                worst = max(worst, 1)
                continue
            res = convert_file(src, spec=s, dry_run=True, out_root=out_root, run_id=run_id)
            if res.status != "ok":
                _print_result(res)
                worst = max(worst, 1)
                continue
            cmp = compare_bytes(res.csv_path.read_bytes(), ref.read_bytes())
            print("  " + render(cmp).replace("\n", "\n  "))
            declared = [d["column"] for d in s.raw["references"].get("declared_changes", [])]
            if not cmp["identical"] and declared:
                # declared format changes: the validator's own comparison (every other column identical, each
                # declared column = the reference value through the column's declared conversion)
                from src.validator.checks import _strip_pad, reference_compare
                from src.validator.spec_data import load as vload
                core, _pad = _strip_pad(ref.read_bytes())
                fails, changed = reference_compare(res.csv_path.read_bytes(), core, vload(s.path), declared)
                cmp["identical"] = not fails
                print(f"  declared format changes {declared}: " + (
                    "every other column identical; values converted " + str(changed) if not fails else
                    f"{len(fails)} difference(s) beyond them, first: {fails[0]}"))
            ok = cmp["identical"] and (rf["expect"] == "identical_after_trailing_empty_rows"
                                       and cmp["trailing_empty_rows_in_reference"] == rf.get("trailing_empty_rows")
                                       or rf["expect"] == "identical"
                                       and cmp["trailing_empty_rows_in_reference"] == 0)
            print(f"  expectation {'MET' if ok else 'NOT MET'}  (ours: {res.csv_path})")
            worst = max(worst, 0 if ok else 1)
    return worst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    conv = sub.add_parser("convert", help="convert one workbook with its layout spec")
    conv.add_argument("file")
    conv.add_argument("--spec", help="spec name (config/specs/<name>.yaml) or path; default: match by fingerprint")
    conv.add_argument("--dry-run", action="store_true",
                      help="write to output/dryrun/<run>/ (required for draft or blocked specs)")
    conv.add_argument("--run-id", help="dry-run folder name (default: timestamp)")
    conv.add_argument("--validate", action="store_true",
                      help="validate after converting; publish only if the certificate is PASSED")
    conv.set_defaults(func=cmd_convert)
    val = sub.add_parser("validate", help="independently validate a conversion and write its certificate")
    val.add_argument("xlsx")
    val.add_argument("csv", nargs="?", help="the converted CSV (artifacts are found next to it)")
    val.add_argument("--report", help="convert_report.json (for runs without a CSV, e.g. blocked specs)")
    val.add_argument("--spec", help="spec name or path (default: the one named in the convert report)")
    val.add_argument("--show-values", action="store_true", help="include cell values in the certificate (LOCAL USE ONLY)")
    val.set_defaults(func=cmd_validate)
    cmpp = sub.add_parser("compare", help="compare our CSV with a reference CSV byte for byte")
    cmpp.add_argument("ours")
    cmpp.add_argument("reference")
    cmpp.add_argument("--show-values", action="store_true", help="print differing values (LOCAL USE ONLY)")
    cmpp.set_defaults(func=cmd_compare)
    rn = sub.add_parser("run", help="batch: convert + validate every workbook under a root folder")
    rn.add_argument("root", nargs="?",
                    help="optional: read every client's files under this folder (raw_folder); "
                         "default: the input source configured in clients.yaml (landing_raw)")
    rn.add_argument("--source", choices=["raw_folder", "landing_raw", "ingestion_processed"],
                    help="input source for every client (overrides clients.yaml)")
    rn.add_argument("--dry-run", action="store_true", help="never publish, even with approved specs")
    rn.add_argument("--workers", type=int, help="parallel processes (default: min(cpu-1, 4))")
    rn.add_argument("--client", help="only files of this client")
    rn.add_argument("--force", action="store_true", help="reprocess files the manifest would skip")
    rn.add_argument("--only", action="append", metavar="REL",
                    help="only this file (path relative to its source root, as `status` shows it); repeatable")
    rn.add_argument("--clients", help="client mapping file (default config/clients.yaml)")
    rn.add_argument("--specs", help="specs folder (default config/specs)")
    rn.add_argument("--out", help="output root (default: clients.yaml output_root)")
    rn.add_argument("--settle", type=float, help="skip files modified in the last N seconds (default from settings)")
    rn.add_argument("--run-id")
    rn.add_argument("--by", default=os_user(), help="who starts the run (audited; default: the OS user name)")
    rn.add_argument("--audit-action", default="run", help=argparse.SUPPRESS)      # dashboard: retry, ...
    rn.add_argument("--workspace", help=argparse.SUPPRESS)                        # dashboard workspace name
    rn.add_argument("--draft-new-layouts", action="store_true",
                    help="after the run, ask the local model to draft ONE spec per needs_layout family")
    rn.add_argument("--no-prompt", action="store_true",
                    help="never ask for approval at the terminal (scheduled runs; also off when not a terminal)")
    rn.add_argument("--no-builder", action="store_true",
                    help="do not start the background Layout Builder after the run")
    rn.set_defaults(func=cmd_run)
    stp = sub.add_parser("status", help="ready files per client and live stages of the latest run (read-only)")
    stp.add_argument("root", nargs="?", help="optional: raw_folder root (as for run)")
    stp.add_argument("--source", choices=["raw_folder", "landing_raw", "ingestion_processed"])
    stp.add_argument("--client", help="only this client")
    stp.add_argument("--watch", action="store_true", help="refresh until Ctrl-C")
    stp.add_argument("--interval", type=float, default=2.0, help="seconds between refreshes (default 2)")
    stp.add_argument("--count", type=int, help="with --watch: stop after N refreshes")
    stp.add_argument("--clients", help="client mapping file (default config/clients.yaml)")
    stp.add_argument("--specs", help="specs folder (default config/specs)")
    stp.add_argument("--out", help="output root (default: clients.yaml output_root)")
    stp.add_argument("--settle", type=float, help="files modified in the last N seconds count as still copying")
    stp.add_argument("--json", action="store_true",
                     help="one JSON document (ready files with the recognised layout, latest run, lock) for the UI")
    stp.set_defaults(func=cmd_status)
    sc = sub.add_parser("scan", help="issue scan of one file (read-only): per column, issue kinds, counts, "
                                     "examples and the chain step that fixes each (or needs review)")
    sc.add_argument("file")
    sc.add_argument("--client", help="the file's client (default: found from the input folders)")
    sc.add_argument("--spec", help="use this layout (default: recognised like a run)")
    sc.add_argument("--clients", help="client mapping file (default config/clients.yaml)")
    sc.add_argument("--specs", help="specs folder (default config/specs)")
    sc.add_argument("--source", choices=["raw_folder", "landing_raw", "ingestion_processed"])
    sc.add_argument("--json", action="store_true", help="one JSON document (for the dashboard)")
    sc.add_argument("--show-values", action="store_true",
                    help="show example values (local only; default: shapes A/a/9)")
    sc.set_defaults(func=cmd_scan)

    ac = sub.add_parser("approve-cleansing", help="per-file cleansing approval: publish a held file's outputs")
    ac.add_argument("file", nargs="?", help="the file's path relative to its source root (as `status` shows it)")
    ac.add_argument("--list", action="store_true", help="list the files waiting for cleansing approval")
    ac.add_argument("--by", default=os_user(), help="who approves (audited; default: the OS user name)")
    ac.add_argument("--out", help="output root (default from settings)")
    ac.add_argument("--specs", help="specs folder (default config/specs)")
    ac.add_argument("--workspace", help=argparse.SUPPRESS)
    ac.set_defaults(func=cmd_approve_cleansing)

    rb = sub.add_parser("rulebook", help="readable rule book of a layout per client (.md + .xlsx, no client values)")
    rb.add_argument("layout", help="layout name (config/specs/<name>.yaml) or a spec file path")
    rb.add_argument("--client", help="one client of the layout (default: each of its clients)")
    rb.add_argument("--specs", help="specs folder (default config/specs)")
    rb.add_argument("--out", help="folder (default docs/rulebooks)")
    rb.add_argument("--json", action="store_true", help="print the rule book as JSON instead (dashboard)")
    rb.set_defaults(func=cmd_rulebook)

    ce = sub.add_parser("cells", help="values of some cells of a source file (read-only; local dashboard)")
    ce.add_argument("file")
    ce.add_argument("--sheet", type=int, default=0, help="sheet index (default 0)")
    ce.add_argument("--cell", action="append", default=[], help="a cell reference such as A28 (repeatable)")
    ce.set_defaults(func=cmd_cells)
    dr = sub.add_parser("draft", help="draft a layout spec for a new report with the local model (review package)")
    dr.add_argument("file")
    dr.add_argument("--reference", help="client reference CSV for this file (goal: reference IDENTICAL)")
    dr.add_argument("--mask", action="store_true", help="mask rare text (names, IDs) in the prompt")
    dr.add_argument("--specs", help="specs folder used for the 'most similar spec' diff")
    dr.add_argument("--out", help="output root (default settings paths.output_root)")
    dr.add_argument("--model", help="override ollama.model")
    dr.add_argument("--think", action="store_true", default=None, help="enable the model's thinking mode")
    dr.add_argument("--retries", type=int, help="extra attempts after the first (default 3)")
    dr.set_defaults(func=cmd_draft)
    ex = sub.add_parser("edl-export", help="export an EDL template as .md and .xlsx (to send to the client)")
    ex.add_argument("name", help="EDL template name (config/edl/<name>.yaml)")
    ex.add_argument("--out", help="folder (default docs/edl)")
    ex.set_defaults(func=cmd_edl_export)
    er = sub.add_parser("edl-resolve", help="which EDL a source file is converted into (client feeds; read-only)")
    er.add_argument("file", help="source workbook (only its name and folder are used)")
    er.add_argument("--clients", help="clients.yaml with the feeds (default config/clients.yaml)")
    er.add_argument("--client", help="the client (default: from the file's folder, else from the feeds)")
    er.add_argument("--json", action="store_true", help="print the result as JSON")
    er.set_defaults(func=cmd_edl_resolve)
    ld = sub.add_parser("layout-draft", help="draft a layout from the client's EDL by rules (no AI) into a scratch "
                                            "folder (form, compiled draft spec, result.json; never config/)")
    ld.add_argument("files", nargs="+", help="sample workbooks of one report family")
    ld.add_argument("--rules", action="store_true", help="use the rules path (the only one for now)")
    ld.add_argument("--out", required=True, help="scratch folder for the outputs (not under config/ or data folders)")
    ld.add_argument("--clients", help="clients.yaml with the feeds (default config/clients.yaml)")
    ld.add_argument("--client", help="the client (default: from the file's folder, else from the feeds)")
    ld.add_argument("--edl", help="an EDL template file to use instead of resolving it from the feeds")
    ld.add_argument("--json", action="store_true", help="print result.json")
    ld.add_argument("--compare-with", action="append", metavar="DIR",
                    help="a folder of existing layouts (approved or draft) the family may be a change of; "
                         "config/specs is always compared (repeatable)")
    ld.add_argument("--reference", action="append", metavar="DIR",
                    help="a folder of reference CSVs for the test run, matched by output file name (repeatable)")
    ld.add_argument("--no-test-run", action="store_true", help="draft only; skip the test run on the samples")
    ld.add_argument("--write", action="store_true",
                    help="write a PROPOSED draft (no layout problem in the test run) into the specs folder as "
                         "<client>_<feed>.yaml, status draft (never approved); a layout change as a new version")
    ld.add_argument("--specs", help="with --write: the specs folder (default config/specs)")
    ld.add_argument("--by", help="with --write: who drafted it (default: the OS user name)")
    ld.add_argument("--replace", metavar="SPEC",
                    help="with --write: redraft this unapproved rules-drafted layout of the same family in place, as "
                         "its next recorded revision (same name and version; the review tick resets; audited)")
    ld.add_argument("--reason", help="with --replace: why it is redrafted (recorded on the layout and shown)")
    ld.add_argument("--output", help="with --write: output root for the dry run of the written layout on every "
                                     "sample (default: settings paths.output_root); use the dashboard's output folder")
    ld.set_defaults(func=cmd_layout_draft)
    ei = sub.add_parser("edl-import", help="read a client EDL workbook into an EDL template YAML "
                                           "(exit 0 ok, 3 written with open items, 1 refused)")
    ei.add_argument("workbook", help="the client EDL workbook (.xlsx, docs/edl/workbook_format.md)")
    ei.add_argument("--client", required=True, help="the client the EDL belongs to (clients.yaml name)")
    ei.add_argument("--name", required=True, help="the EDL template name")
    ei.add_argument("--confirmed-by", help="the client confirmed it: status confirmed, by this name")
    ei.add_argument("--confirmed-on", help="with --confirmed-by: YYYY-MM-DD (default today)")
    ei.add_argument("--out", help="EDL YAML to write (default: a new temporary folder, <tmp>/edl/<name>.yaml; "
                                  "config/edl/<name>.yaml only when given)")
    ei.add_argument("--replace", action="store_true", help="the --out file exists: save a NEW version of it "
                                                           "(the old one goes to history/)")
    ei.add_argument("--mappings", help="mappings folder for the workbook's mapping tables "
                                       "(default: <out folder>/../mappings when the folder is edl/)")
    ei.set_defaults(func=cmd_edl_import)
    qa = sub.add_parser("qa", help="QA summary of processed files (read-only; shape-only exports)")
    qa.add_argument("file", nargs="?", help="source file as `qa --list` shows it (default: list every file)")
    qa.add_argument("--list", action="store_true", help="one line per processed file")
    qa.add_argument("--json", action="store_true", help="JSON on stdout (for the dashboard)")
    qa.add_argument("--md", help="write the QA summary as Markdown to this path")
    qa.add_argument("--xlsx", help="write the QA summary as .xlsx to this path")
    qa.add_argument("--out", help="output root (default: settings paths.output_root)")
    qa.add_argument("--specs", help="specs folder; EDLs are in <specs>/../edl (default config/specs)")
    qa.set_defaults(func=cmd_qa)
    qr = sub.add_parser("qa-rerun", help="re-run QA on a processed file's existing outputs (no conversion; "
                                         "new certificate version, audited)")
    qr.add_argument("file", help="source file as `qa --list` shows it")
    qr.add_argument("--by", default=os_user(), help="who re-runs QA (audited; default: the OS user name)")
    qr.add_argument("--check", action="store_true", help="only say whether it may run (nothing is written; the run lock is checked when it runs)")
    qr.add_argument("--json", action="store_true")
    qr.add_argument("--clients", help="client mapping file (default config/clients.yaml)")
    qr.add_argument("--specs", help="specs folder (default config/specs)")
    qr.add_argument("--out", help="output root (default: clients.yaml output_root)")
    qr.add_argument("--source", choices=["raw_folder", "landing_raw", "ingestion_processed"])
    qr.add_argument("--settle", type=float, help=argparse.SUPPRESS)
    qr.add_argument("--workspace", help=argparse.SUPPRESS)
    qr.set_defaults(func=cmd_qa_rerun)
    ap = sub.add_parser("approve", help="approve a draft spec whose golden references were reproduced (PASSED)")
    ap.add_argument("spec")
    ap.add_argument("--by", default=os_user(), help="approver's name (default: the OS user name)")
    ap.add_argument("--specs", help="specs folder (default config/specs)")
    ap.add_argument("--out", help="output root holding the dry runs (default: settings paths.output_root)")
    ap.add_argument("--via", help="how the approval was given (recorded), e.g. dashboard")
    ap.add_argument("--check", action="store_true",
                    help="approval by sample: print the review (JSON: outcome per sample file, problems, warnings); "
                         "approves nothing")
    ap.add_argument("--reviewed", action="store_true",
                    help="I have reviewed the output (required for approval by sample, when the layout lists no "
                         "golden reference)")
    ap.set_defaults(func=cmd_approve)
    rt = sub.add_parser("layout-retire", help="retire one version of a layout (it then matches no file); audited")
    rt.add_argument("layout", help="the layout file name without .yaml (e.g. <layout> or <layout>.v2)")
    rt.add_argument("--by", required=True, help="who retires it (recorded)")
    rt.add_argument("--reason", default="", help="why (recorded)")
    rt.add_argument("--specs", help="specs folder (default config/specs)")
    rt.add_argument("--out", help="output root holding the audit log (default: settings paths.output_root)")
    rt.add_argument("--via", help="how it was given (recorded), e.g. dashboard")
    rt.set_defaults(func=cmd_layout_retire)
    lb = sub.add_parser("layout-build", help="Layout Builder: draft a layout for every report family that needs "
                                             "one (started in the background after each run)")
    lb.add_argument("--pending", action="store_true", help="build every family that needs a layout")
    lb.add_argument("--status", action="store_true", help="print the families and their states (JSON)")
    lb.add_argument("--list", action="store_true", help="the families as JSON (same as --status)")
    lb.add_argument("--show", metavar="FAMILY", help="one family in detail as JSON (<client>:<fingerprint id>)")
    lb.add_argument("--family", help="with --pending: only this family")
    lb.add_argument("--force", action="store_true", help="with --pending --family: build again although "
                                                         "nothing changed (needs --requested-by; audited)")
    lb.add_argument("--requested-by", help="the person who asks for a forced rebuild (audited)")
    lb.add_argument("--reason", help="why a forced rebuild is asked for (recorded)")
    lb.add_argument("--out", help="output root (default: settings paths.output_root)")
    lb.add_argument("--specs", help="layouts folder (default config/specs)")
    lb.add_argument("--clients", help="client mapping file (default config/clients.yaml)")
    lb.add_argument("--by", default="layout-builder", help="name recorded on drafts and audit rows")
    lb.add_argument("--json", action="store_true")
    lb.set_defaults(func=cmd_layout_build)
    mp = sub.add_parser("mapping-add", help="add rows to a mapping table: saves a NEW version (old one kept)")
    mp.add_argument("table")
    mp.add_argument("--key", action="append", required=True, help="source value (repeat, paired with --value)")
    mp.add_argument("--value", action="append", required=True, help="mapped value (repeat, paired with --key)")
    mp.add_argument("--by", default=os_user(), help="who adds the rows (recorded in the history; default: the OS "
                                                    "user name)")
    mp.add_argument("--specs", help="specs folder; the table is in <specs>/../mappings (default config/specs)")
    mp.set_defaults(func=cmd_mapping_add)
    au = sub.add_parser("audit-record", help="record one dashboard action in <out>/transform.db (audit table)")
    au.add_argument("--out", required=True, help="output root holding transform.db")
    au.add_argument("--who", default=os_user())
    au.add_argument("--action", required=True)
    au.add_argument("--workspace")
    au.add_argument("--target")
    au.add_argument("--details", help="JSON object")
    au.add_argument("--result")
    au.set_defaults(func=cmd_audit_record)
    rs = sub.add_parser("reset", help="delete a workspace's transformation outputs so every file is processed again "
                                      "(inputs, layouts and golden/ are kept)")
    rs.add_argument("--clients", default="config/clients.yaml", help="clients.yaml (client names)")
    rs.add_argument("--out", required=True, help="output root to reset")
    rs.add_argument("--client", help="only this client's outputs (default: every client)")
    rs.add_argument("--by", default=os_user(), help="who resets (recorded in the audit table; default: the OS user "
                                                    "name)")
    rs.add_argument("--workspace", help="workspace name, for the audit")
    rs.add_argument("--dry-run", action="store_true", help="only list what would be deleted")
    rs.add_argument("--yes", action="store_true", help="confirm the deletion (required unless --dry-run)")
    rs.set_defaults(func=cmd_reset)
    chk = sub.add_parser("check-references", help="dry-run each spec's reference sources and compare")
    chk.add_argument("--spec")
    chk.add_argument("--run-id")
    chk.set_defaults(func=cmd_check_references)
    prof = sub.add_parser("profile", help="profile workbooks/CSVs and group layout families (read-only)")
    prof.add_argument("roots", nargs="*", help="input roots (default: paths.input_root and paths.reference_root)")
    prof.add_argument("--out", help="report folder (default: output/runs/<timestamp>)")
    prof.add_argument("--workers", type=int, help="parallel processes (default: batch.workers)")
    prof.add_argument("--show-values", action="store_true",
                      help="print real cell values (LOCAL USE ONLY; default is redacted)")
    prof.set_defaults(func=cmd_profile)
    doc = sub.add_parser("doctor", help="check environment, Ollama, git data safety")
    doc.add_argument("--ollama-url", help="override ollama.url from config/settings.yaml")
    doc.add_argument("--model", help="override ollama.model from config/settings.yaml")
    doc.set_defaults(func=cmd_doctor)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
