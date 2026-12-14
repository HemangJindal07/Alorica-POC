"""
Transformation section of the dashboard: data access (read-only) and actions (CLI subprocesses only).

The UI never imports converter, validator or batch code. It reads:
- transform.db (run status, SQLite, opened read-only), manifest.jsonl, certificates, reason.md, _ready.json,
  the layout and EDL YAML files;
- `cli status --json` (ready files with the recognised layout), run as a subprocess.
It starts work only with `python -m src.cli run ... --no-prompt` in a separate process; the CLI's run lock
still guarantees one run at a time.

Configuration: workspaces in config/workspaces.yaml ("real", "demo"): clients.yaml, layouts folder, output root,
input source, settle seconds. The current workspace is chosen in the sidebar (session state, ?ws=...). No
environment variable is needed; these still override the workspace (tests):
  TRANSFORM_WORKSPACES  workspaces file      (default config/workspaces.yaml)
  TRANSFORM_CLIENTS     clients.yaml
  TRANSFORM_SPECS       layouts folder
  TRANSFORM_OUT         output root
  TRANSFORM_PYTHON      Python for the CLI     (default: this interpreter)
  TRANSFORM_SETTLE      seconds a file must be unchanged before it counts as arrived
  TRANSFORM_SOURCE      input source (with TRANSFORM_CLIENTS set and this unset: as clients.yaml says)
"""

import csv
import datetime as dt
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EXIT_MEANING = {
    0: "All done: every file was published or skipped.",
    1: "A file failed: see Problems.",
    2: "Refused: another run is active, or the configuration could not be read.",
    3: "Attention needed: files are waiting for approval, a layout, or a blocked layout (see Problems).",
    4: "Published with exceptions: some rows were quarantined (see each CSV's exceptions file).",
}
STAGES = ("queued", "recognising", "converting", "validating", "published", "failed", "held")
FINAL = ("published", "failed", "held")


def _abs(p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else PROJECT_ROOT / q


# --------------------------------------------------------------------------- workspaces

_FALLBACK = {"real": {"label": "Real", "clients": "config/clients.yaml", "specs": "config/specs"}}
_selected: str | None = None           # outside Streamlit (scripts, tests): set with use_workspace()


def workspaces_file() -> Path:
    return _abs(os.environ.get("TRANSFORM_WORKSPACES") or "config/workspaces.yaml")


def workspaces() -> dict[str, dict]:
    try:
        doc = yaml.safe_load(workspaces_file().read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        doc = {}
    return doc.get("workspaces") or _FALLBACK


def default_workspace() -> str:
    try:
        doc = yaml.safe_load(workspaces_file().read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        doc = {}
    ws = workspaces()
    return doc.get("default") if doc.get("default") in ws else next(iter(ws))


def use_workspace(name: str | None) -> None:
    global _selected
    _selected = name


def current_name() -> str:
    name = None
    try:                                # the session's choice when running in Streamlit
        import streamlit as st
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx() is not None:
            name = st.session_state.get("ws")
    except Exception:                   # noqa: BLE001 - not running in Streamlit
        name = None
    name = name or _selected
    ws = workspaces()
    return name if name in ws else default_workspace()


def workspace() -> dict:
    return {"name": current_name(), **workspaces()[current_name()]}


def is_demo() -> bool:
    return bool(workspace().get("demo"))


def clients_file() -> Path:
    return _abs(os.environ.get("TRANSFORM_CLIENTS") or workspace().get("clients") or "config/clients.yaml")


def specs_dir() -> Path:
    return _abs(os.environ.get("TRANSFORM_SPECS") or workspace().get("specs") or "config/specs")


def out_root() -> Path:
    if os.environ.get("TRANSFORM_OUT"):
        return _abs(os.environ["TRANSFORM_OUT"])
    if workspace().get("output"):
        return _abs(str(workspace()["output"]))
    try:
        doc = yaml.safe_load(clients_file().read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        doc = {}
    return _abs(doc.get("output_root", "output"))


def source() -> str | None:
    """--source for the CLI. With TRANSFORM_CLIENTS set (tests), clients.yaml decides unless TRANSFORM_SOURCE."""
    if os.environ.get("TRANSFORM_SOURCE"):
        return os.environ["TRANSFORM_SOURCE"]
    if os.environ.get("TRANSFORM_CLIENTS"):
        return None
    return workspace().get("source") or None


def settle() -> str | None:
    s = os.environ.get("TRANSFORM_SETTLE")
    if s is None and workspace().get("settle") is not None:
        s = str(workspace()["settle"])
    return s


def python() -> str:
    return os.environ.get("TRANSFORM_PYTHON") or sys.executable


def _common() -> list[str]:
    s = settle()                         # seconds a file must be unchanged (default: settings)
    return ["--clients", str(clients_file()), "--specs", str(specs_dir()), "--out", str(out_root())] + \
        (["--settle", s] if s else []) + (["--source", source()] if source() else [])


# --------------------------------------------------------------------------- CLI (subprocess)

def status(client: str | None = None) -> dict:
    """`cli status --json`: ready files (with recognised layout), the latest run and the lock."""
    cmd = [python(), "-m", "src.cli", "status", "--json", *_common()] + (["--client", client] if client else [])
    p = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=300)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (p.stdout + p.stderr).strip()[-2000:] or f"status exited {p.returncode}", "files": [],
                "sources": {}, "notes": [], "run": None, "run_files": [], "lock": lock()}


def lock() -> dict:
    """The CLI's run lock (output_root/.run.lock): held while its process is alive."""
    try:
        info = json.loads((out_root() / ".run.lock").read_text())
    except (OSError, ValueError):
        return {"held": False}
    held = True
    try:
        os.kill(int(info.get("pid")), 0)
    except ProcessLookupError:
        held = False
    except (PermissionError, TypeError, ValueError):
        pass
    return {"held": held, "run_id": info.get("run_id"), "pid": info.get("pid")}


def new_run_id() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-ui"


def start_run(client: str | None = None, only: list[str] | tuple = (), dry_run: bool = False,
              force: bool = False, run_id: str | None = None, who: str | None = None,
              action: str = "run") -> dict:
    """Start `cli run` in its own process (never waits for it). Refused when a run holds the lock.
    The CLI audits the run with the name given here (default: the OS user name)."""
    who = (who or "").strip() or os_user()
    lk = lock()
    if lk["held"]:
        record_audit(who, action, client, {"files": list(only)}, "refused: a run is active")
        return {"started": False, "reason": f"a run is already active (run {lk.get('run_id')}, pid {lk.get('pid')})"}
    run_id = run_id or new_run_id()
    cmd = [python(), "-m", "src.cli", "run", *_common(), "--no-prompt", "--run-id", run_id, "--by", who,
           "--audit-action", action, "--workspace", current_name()]
    if client:
        cmd += ["--client", client]
    for rel in only:
        cmd += ["--only", rel]
    if dry_run:
        cmd.append("--dry-run")
    if force:
        cmd.append("--force")
    logs = out_root() / ".ui"
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"{run_id}.log"
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=PROJECT_ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    return {"started": True, "run_id": run_id, "pid": proc.pid, "log": str(log), "command": cmd}


# --------------------------------------------------------------------------- Layout Builder (LB-5)

BUILDER_STATES = ("queued", "building", "proposed", "needs_engineer", "no_edl", "approved")


def _lock_alive(name: str) -> dict | None:
    try:
        info = json.loads((out_root() / name).read_text())
    except (OSError, ValueError):
        return None
    try:
        os.kill(int(info.get("pid")), 0)
    except ProcessLookupError:
        return None
    except (PermissionError, TypeError, ValueError):
        pass
    return info


def builder_status() -> dict:
    """The background builder's families (transform.db builder_family, read-only) and whether it is working."""
    out = {"working": _lock_alive(".builder.lock") is not None, "counts": {}, "families": [], "last": None}
    con = _db()
    if con is None:
        return out
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM builder_family ORDER BY first_seen, family")]
    except sqlite3.Error:                                 # no builder table yet (no builder has run)
        rows = []
    finally:
        con.close()
    for r in rows:
        out["counts"][r["state"]] = out["counts"].get(r["state"], 0) + 1
        r["reasons"] = json.loads(r.get("reasons") or "[]")
    out["families"] = rows
    out["last"] = max((r["finished_at"] for r in rows if r.get("finished_at")), default=None)
    return out


def start_builder(who: str | None = None) -> dict:
    """Start `cli layout-build --pending` in its own process (never waits). Refused while a run or another
    builder is active (a run starts the builder itself when it ends)."""
    who = (who or "").strip() or os_user()
    if lock()["held"]:
        return {"started": False, "reason": "a run is active; it starts the Layout Builder when it ends"}
    if _lock_alive(".builder.lock"):
        return {"started": False, "reason": "the Layout Builder is already working"}
    cmd = [python(), "-m", "src.cli", "layout-build", "--pending", "--clients", str(clients_file()),
           "--specs", str(specs_dir()), "--out", str(out_root())]
    logs = out_root() / "builder"
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "builder.log", "ab") as fh:
        proc = subprocess.Popen(cmd, cwd=PROJECT_ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    record_audit(who, "layout_build_start", "all families", {"pid": proc.pid}, "started")
    return {"started": True, "pid": proc.pid}


def _cli_json(args: list[str], timeout: int = 300) -> dict:
    p = subprocess.run([python(), "-m", "src.cli", *args], cwd=PROJECT_ROOT, capture_output=True, text=True,
                       timeout=timeout)
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"error": (p.stdout + p.stderr).strip()[-2000:] or f"exited {p.returncode}"}


def builder_families() -> dict:
    """`cli layout-build --list` (JSON): every family, its state, and whether a builder is working."""
    return _cli_json(["layout-build", "--list", "--out", str(out_root())])


def builder_family(fid: str) -> dict:
    """`cli layout-build --show FAMILY` (JSON): one family in detail. The preview holds cell values of a sample
    file: shown on this machine only, never stored or sent."""
    return _cli_json(["layout-build", "--show", fid, "--out", str(out_root()), "--specs", str(specs_dir())])


def rebuild_family(fid: str, who: str, reason: str = "") -> dict:
    """A forced rebuild of one family (a person's request, audited), in its own process (never waits)."""
    who = (who or "").strip()
    if not who:
        return {"started": False, "reason": "type your name first (a forced rebuild is audited)"}
    if lock()["held"]:
        return {"started": False, "reason": "a run is active; try again when it ends"}
    if _lock_alive(".builder.lock"):
        return {"started": False, "reason": "the Layout Builder is already working"}
    cmd = [python(), "-m", "src.cli", "layout-build", "--pending", "--family", fid, "--force", "--requested-by", who,
           "--clients", str(clients_file()), "--specs", str(specs_dir()), "--out", str(out_root())]
    if reason.strip():
        cmd += ["--reason", reason.strip()]
    logs = out_root() / "builder"
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "builder.log", "ab") as fh:
        proc = subprocess.Popen(cmd, cwd=PROJECT_ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    record_audit(who, "layout_build_rebuild", fid, {"pid": proc.pid, "reason": reason.strip()}, "started")
    return {"started": True, "pid": proc.pid}


def run_log(run_id: str) -> str:
    try:
        return (out_root() / ".ui" / f"{run_id}.log").read_text(encoding="utf-8")
    except OSError:
        return ""


# --------------------------------------------------------------------------- transform.db (read-only)

def _db() -> sqlite3.Connection | None:
    p = out_root() / "transform.db"
    if not p.exists():
        return None
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def run_info(run_id: str | None = None) -> tuple[dict | None, list[dict]]:
    """A run (default: the latest) and its files, from transform.db."""
    con = _db()
    if con is None:
        return None, []
    try:
        if run_id:
            r = con.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        else:
            r = con.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        if r is None:
            return None, []
        files = [dict(x) for x in con.execute("SELECT * FROM file_status WHERE run_id = ? ORDER BY source_rel",
                                              (r["run_id"],))]
        return dict(r), files
    except sqlite3.Error:
        return None, []
    finally:
        con.close()


def elapsed_s(run: dict) -> float:
    start = dt.datetime.fromisoformat(run["started_at"])
    end = dt.datetime.fromisoformat(run["finished_at"]) if run.get("finished_at") else dt.datetime.now()
    return max(0.0, (end - start).total_seconds())


# --------------------------------------------------------------------------- manifest, outputs

def manifest() -> list[dict]:
    p = out_root() / "manifest.jsonl"
    out = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def published() -> list[dict]:
    """Latest publication of every CSV that is still in place."""
    latest: dict[str, dict] = {}
    for r in manifest():
        csv_rel = (r.get("outputs") or {}).get("csv") if r.get("status") in ("published", "published_with_exceptions") \
            else None
        if csv_rel:
            latest[csv_rel] = r
    out = []
    for csv_rel, r in sorted(latest.items()):
        if (out_root() / csv_rel).exists():
            out.append({**r, "csv_rel": csv_rel, "report": Path(csv_rel).parent.name})
    return out


def csv_preview(csv_rel: str, n: int = 50) -> tuple[list[str], list[list[str]], int]:
    """(header, first n rows, total rows) of a published CSV."""
    text = (out_root() / csv_rel).read_bytes().decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return [], [], 0
    return rows[0], rows[1:n + 1], len(rows) - 1


def csv_rows(rel: str) -> list[dict]:
    """A small CSV under the output root as records (e.g. an exceptions file)."""
    try:
        return list(csv.DictReader(io.StringIO((out_root() / rel).read_bytes().decode("utf-8-sig"), newline="")))
    except OSError:
        return []


def certificate_for(csv_rel: str) -> dict | None:
    p = out_root() / csv_rel
    c = p.with_name(p.stem + ".certificate.json")
    try:
        return json.loads(c.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def file_bytes(rel: str) -> bytes:
    return (out_root() / rel).read_bytes()


def attention() -> list[dict]:
    """The latest record of every source file whose outcome needs a person: failed, held (awaiting
    approval, blocked) or needs_layout; with its reason.md when there is one."""
    latest: dict[str, dict] = {}
    for r in manifest():
        if r.get("status") in ("skipped", "skipped_duplicate"):
            continue
        latest[r["source_rel"]] = r
    out = []
    for rel, r in sorted(latest.items()):
        if r.get("status") not in ("failed", "needs_layout", "awaiting_approval", "blocked",
                                   "awaiting_cleansing_approval"):
            continue
        out.append({**r, "reason_md": reason_md(r)})
    return out


def reason_md(r: dict) -> str | None:
    o = r.get("outputs") or {}
    stem = Path(r.get("source_name") or r["source_rel"]).stem
    cands = []
    if o.get("failed_dir"):
        cands.append(out_root() / o["failed_dir"] / "reason.md")
    if o.get("needs_layout"):
        cands.append((out_root() / o["needs_layout"]).with_suffix(".reason.md"))
        cands.append(out_root() / "needs_layout" / str(r.get("client")) / f"{stem}.reason.md")
    cands.append(out_root() / "failed" / str(r.get("client") or "_unmapped") / (r.get("feed") or "_unknown_feed")
                 / stem / "reason.md")
    for c in cands:
        if c.is_file():
            return c.read_text(encoding="utf-8")
    return None


def reason_json(rec: dict) -> dict | None:
    """The structured reason of this record's failure (reason.json), only when it was written by the same run."""
    o = rec.get("outputs") or {}
    stem = Path(rec.get("source_name") or rec["source_rel"]).stem
    client = str(rec.get("client") or "_unmapped")
    cands = [out_root() / o["failed_dir"] / "reason.json"] if o.get("failed_dir") else []
    if o.get("needs_layout"):
        cands.append((out_root() / o["needs_layout"]).with_suffix(".reason.json"))
    cands.append(out_root() / "needs_layout" / client / f"{stem}.reason.json")
    cands.append(out_root() / "failed" / client / (rec.get("feed") or "_unknown_feed") / stem / "reason.json")
    for c in cands:
        try:
            doc = json.loads(c.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if doc.get("run_id") == rec.get("run_id") and doc.get("source_rel") == rec.get("source_rel"):
            return doc
    return None


# --------------------------------------------------------------------------- display names (config/labels.yaml)

def _labels() -> dict:
    return _yaml(PROJECT_ROOT / "config" / "labels.yaml")


def _pretty(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


def client_label(name: str | None) -> str:
    return ((_labels().get("clients") or {}).get(name) or _pretty(name)) if name else "No client"


def layout_label(name: str | None) -> str:
    return ((_labels().get("layouts") or {}).get(name) or _pretty(name)) if name else "Not recognised"


# --------------------------------------------------------------------------- Files page: one row per file

STEPS = ("Received", "Recognised", "Converted", "Checked", "Published")
# explanation case -> (one, many); the count is the number of occurrences in the file
PHRASES = {
    "Header with nothing under it": ("1 section has no rows under its header", "{n} sections have no rows under "
                                                                                "their header"),
    "Report dates inconsistent": ("dates in the report do not agree",) * 2,
    "Unclassified row": ("1 row of an unknown kind", "{n} rows of an unknown kind"),
    "Two values in one column span": ("1 row has values in the wrong column", "{n} rows have values in the wrong "
                                                                               "column"),
    "Required value empty": ("1 required value is empty", "{n} required values are empty"),
    "Value has no mapping": ("1 value has no mapping", "{n} values have no mapping"),
    "Date cannot be read": ("1 date cannot be read", "{n} dates cannot be read"),
    "Amount cannot be read": ("1 amount cannot be read", "{n} amounts cannot be read"),
    "Bad value": ("1 value has the wrong format", "{n} values have the wrong format"),
    "Totals mismatch": ("rows do not add up to the report's totals",) * 2,
    "Report structure unexpected": ("the report's structure is not as expected",) * 2,
}
CONSEQUENCES = ("No CSV written",)            # follows from another problem: named only when it is the only one
NOT_OPENED = ("unreadable", "unsupported_format", "no_client_mapping", "too_large")


def _phrase(e: dict) -> str:
    n, what = int(e.get("count") or 1), str(e.get("what") or "")
    if "matches no feed" in what:
        return "file name is not as expected"
    if "empty agent block" in what:
        return "1 agent section has no rows" if n == 1 else f"{n} agent sections have no rows"
    one, many = PHRASES.get(e.get("case"), (None, None))
    if one:
        return one if n == 1 else many.format(n=n)
    case = str(e.get("case") or "unknown problem")
    return (case[:1].lower() + case[1:]) + (f" ({n})" if n > 1 else "")


def problems(rec: dict | None) -> list[dict]:
    """The distinct problems of a failed or held record: {title, count, means, expected, action, where}."""
    doc = reason_json(rec) if rec else None
    ex = (doc or {}).get("explanations") or []
    main = [e for e in ex if e.get("case") not in CONSEQUENCES] or ex
    out = []
    for e in main:
        wheres = [w for f in e.get("findings") or [] for w in f.get("wheres") or []]
        out.append({"title": _phrase(e), "count": e.get("count") or 1, "expected": e.get("expected") or "",
                    "action": e.get("action") or "",
                    "where": wheres})
    return out


def _sentence(parts: list[str]) -> str:
    text = parts[0] + (f" (+{len(parts) - 1} more)" if len(parts) > 1 else "")
    return text[:1].upper() + text[1:]


def _ready_text(f: dict) -> str:
    ls = f.get("layout_status") or ""
    if ls == "awaiting approval":
        return "Report type awaits approval: it will be checked, not published"
    if ls == "blocked":
        return "Report type is blocked"
    if ls.startswith("another client"):
        return "Matches a report type of another client"
    if ls in ("unknown layout", "layout not linked to a client"):
        return "Report type not recognised"
    if ls.startswith("unreadable"):
        return "The file cannot be opened"
    why = f.get("why") or ""
    return ("New file" if why == "new" else "Rules changed since the last run" if "changed" in why else
            "Will be tried again" if why.startswith("retry") else _sentence([why]))


def _held_text(rec: dict | None, why: str) -> str:
    return {"awaiting_approval": "Checks done, report type awaits approval",
            "awaiting_cleansing_approval": "Checks done, corrections await approval",
            "blocked": "Report type is blocked", "needs_layout": "Report type not recognised"}.get(
                (rec or {}).get("status"), _sentence([why]))


def file_detail(f: dict, rec: dict | None) -> str:
    """One plain sentence: why the file is where it is."""
    st = f["state"]
    if st == "ready":
        return _ready_text(f)
    if st == "held":
        return _held_text(rec, f.get("why") or "")
    if st == "copying":
        return "Still being copied"
    if st == "running":
        return "Being processed"
    if st == "done":
        n = ((rec or {}).get("exceptions") or {}).get("rows") or 0
        return "All checks passed" if not n else f"Checks passed, {n} row{'s' if n > 1 else ''} set aside"
    found = [p["title"] for p in problems(rec)]
    return _sentence(found or [(rec or {}).get("reason") or f.get("why") or "No reason recorded"])


def journey(f: dict, rec: dict | None) -> list[tuple[str, str]]:
    """(step, done | stopped | waiting | todo) for every step, from the file's state and its latest record."""
    st, rec = f["state"], rec or {}
    if st == "done":
        return [(s, "done") for s in STEPS]
    if st in ("ready", "copying", "running"):
        at, mark = 1, "todo"
    elif st == "held":
        at, mark = (1, "stopped") if rec.get("status") == "needs_layout" else (4, "waiting")
    else:
        kind = rec.get("failure_kind")
        at = 1 if not rec or kind in NOT_OPENED or not rec.get("spec") else 3 if kind == "validation_failed" else \
            4 if kind == "output_name_collision" else 2
        mark = "stopped"
    return [(s, "done" if i < at else mark if i == at else "todo") for i, s in enumerate(STEPS)]


def file_rows(files: list[dict]) -> list[dict]:
    """The files of `cli status` with their latest record for the same content, and the texts the Files page shows.
    Files that need a person come first, then ready, then published; newest first within each."""
    latest: dict[str, dict] = {}
    for r in manifest():
        if r.get("status") not in ("skipped", "skipped_duplicate", "ignored", "deferred", "dry_run_passed"):
            latest[r["source_rel"]] = r
    out = []
    for f in files:
        rec = latest.get(f["rel"])
        rec = rec if rec and rec.get("sha256") == f.get("sha256") else None
        out.append({**f, "rec": rec, "detail": file_detail(f, rec)})
    order = {"failed": 0, "held": 0, "running": 1, "copying": 1, "ready": 1, "done": 2}
    return sorted(out, key=lambda x: (order.get(x["state"], 1), -int((x.get("received") or 0) // 86400),
                                       x["client"] or "", x["name"]))


def ready_indexes() -> list[dict]:
    """Every _ready.json hand-off index under the output root."""
    out = []
    for p in sorted(out_root().glob("*/*/_ready.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        doc["_path"] = str(p.relative_to(out_root()))
        out.append(doc)
    return out


# --------------------------------------------------------------------------- layouts and EDLs (YAML, read-only)

_OWN = {"name", "version", "status", "approval", "clients", "edl", "blocked_by", "description", "notes",
        "references", "drafted_by", "inherits"}


def _yaml(p: Path) -> dict:
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def edls() -> dict[str, dict]:
    d = specs_dir().parent / "edl"
    out = {}
    for p in sorted(d.glob("*.yaml")):
        doc = _yaml(p)
        ident = doc.get("identity") or {}
        if ident.get("name"):
            out[ident["name"]] = doc
    return out


def layouts() -> list[dict]:
    """One entry per layout: identity, clients, approval, effective status, EDL, conversions per column."""
    all_edls = edls()
    out = []
    for p in sorted(specs_dir().glob("*.yaml")):
        doc = _yaml(p)
        if not doc.get("name"):
            continue
        full = doc
        if doc.get("inherits"):
            parent = _yaml(p.parent / f"{doc['inherits'].get('layout')}.yaml")
            full = {**{k: v for k, v in parent.items() if k not in _OWN}, **doc}
        edl = all_edls.get(doc.get("edl") or "")
        ev = ((edl or {}).get("identity") or {}).get("version")
        appr = doc.get("approval") or {}
        status = doc.get("status")
        if status == "approved" and edl is not None and appr.get("edl_version") != ev:
            status = "needs re-approval (EDL changed)"
        cols = []
        for c in (full.get("output") or {}).get("columns", []):
            conv = c.get("convert")
            if isinstance(conv, dict) and "use" in conv:
                how = f"chain {conv['use']}"
            elif isinstance(conv, list):
                how = "chain: " + ", ".join(s if isinstance(s, str) else next(iter(s)) for s in conv)
            else:
                how = str(conv)
            src = c.get("source") or {}
            cols.append({"column": c.get("name"), "from": src.get("span") or src.get("field"), "conversion": how})
        out.append({"ref": p.stem, "file": p.name, "drafted_by": doc.get("drafted_by"),
                    "retired": doc.get("retired"),
                    "layout": doc["name"], "version": doc.get("version"), "status": status,
                    "clients": doc.get("clients") or [], "edl": doc.get("edl"), "edl_version": ev,
                    "approved_by": appr.get("approved_by"), "approved_on": appr.get("approved_on"),
                    "inherits": (doc.get("inherits") or {}).get("layout"), "columns": cols,
                    "description": doc.get("description") or ""})
    return out


def chain_steps(name: str) -> list:
    return _yaml(specs_dir().parent / "conversions" / f"{name}.yaml").get("chain") or []


# --------------------------------------------------------------------------- approval review pack (read-only)

def _spec_doc(name: str) -> dict:
    """The layout file <name>.yaml (a file stem: <layout> or <layout>.v<N>); else the newest version named so."""
    doc = _yaml(specs_dir() / f"{name}.yaml")
    if doc:
        return doc
    docs = [d for d in (_yaml(p) for p in sorted(specs_dir().glob("*.yaml"))) if d.get("name") == name]
    return max(docs, key=lambda d: (d.get("status") != "retired", d.get("version") or 0)) if docs else {}


def cleansing_mode(layout: str | None) -> str:
    """automatic or per_file (UC6-4): the layout's cleansing.approval, else its EDL's, else automatic."""
    doc = _spec_doc(layout) if layout else {}
    own = (doc.get("cleansing") or {}).get("approval")
    edl = (edls().get(doc.get("edl") or "") or {}).get("cleansing") or {}
    return own or edl.get("approval") or "automatic"


def awaiting_approval() -> list[dict]:
    """Layouts a person may approve: draft, or approved with a stale EDL version. Blocked ones never."""
    return [x for x in layouts() if x["status"] == "draft" or str(x["status"]).startswith("needs re-approval")]


def latest_dry_runs(spec: str, version: int | None = None) -> dict[str, dict]:
    """source file -> the newest dry-run certificate of this layout (and version; same rule as `cli approve`)."""
    best: dict[str, tuple[float, Path, dict]] = {}
    for p in (out_root() / "dryrun").rglob("*.certificate.json"):
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (c.get("spec") or {}).get("name") != spec:
            continue
        if version is not None and (c.get("spec") or {}).get("version") != version:
            continue
        key = c["source"]["file"]
        m = p.stat().st_mtime
        if key not in best or m > best[key][0]:
            best[key] = (m, p, c)
    return {k: {"path": v[1], "cert": v[2]} for k, v in best.items()}


def _check(c: dict, name: str) -> dict:
    return next((x for x in c.get("checks", []) if x.get("name") == name), {})


def builder_info(doc: dict) -> dict | None:
    """A Layout Builder draft: path, test-run outcome per sample file, default safety checks, layout change."""
    db = doc.get("drafted_by") or {}
    if db.get("path") != "rules":
        return None
    res = {}
    if db.get("result"):
        try:
            res = json.loads((PROJECT_ROOT / db["result"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            res = {}
    tr = (res.get("test_run") or {}).get("files") or []
    samples = [{"file": e["file"], "outcome": e["outcome"],
                "problems": "; ".join(p["what"] + (f" ({', '.join(map(str, p.get('cells') or p.get('excel_rows') or []))})"
                                                   if p.get("cells") or p.get("excel_rows") else "")
                                      for p in e.get("problems") or [])} for e in tr] or \
        [{"file": f, "outcome": o, "problems": ""} for f, o in (db.get("test_run") or {}).items()]
    checks = [{"check": c.get("name"), "kind": c.get("kind"),
               "origin": {"default_safety_check": "default safety check", "edl_business_check": "EDL business check",
                          "layout": "layout"}.get(c.get("origin"), c.get("origin") or "layout")}
              for c in doc.get("checks") or []]
    lc = res.get("layout_change") or {}
    return {"path": db["path"], "by": db.get("by"), "at": db.get("at"), "edl": db.get("edl"),
            "edl_version": db.get("edl_version"), "samples": samples, "left_out": db.get("left_out") or [],
            "checks": checks, "layout_change": db.get("layout_change"), "header_change": lc.get("header"),
            "result": db.get("result"), "revision": db.get("revision") or 1,
            "revision_reason": db.get("revision_reason"), "held": res.get("held_files") or []}


def review_pack(spec: str) -> dict:
    """Everything the approver reviews, and whether `cli approve` would accept (the CLI checks again).
    spec: the layout file stem (<layout>, or <layout>.v<N> for a later version)."""
    doc = _spec_doc(spec)
    name = doc.get("name") or spec
    lay = next((x for x in layouts() if x.get("ref") == spec), None) or \
        next((x for x in layouts() if x["layout"] == spec), {})
    refs = (doc.get("references") or {}).get("files") or []
    golden = [r for r in refs if r.get("role") == "golden"]
    runs = latest_dry_runs(name, doc.get("version"))
    files, problems = [], []
    if lay.get("status") not in ("draft",) and not str(lay.get("status")).startswith("needs re-approval"):
        problems.append(f"layout is {lay.get('status')}; only a draft layout (or a stale approval) can be approved")
    if not doc.get("edl"):
        problems.append("layout is not linked to an EDL")
    sample = None
    if not golden:                      # approval by sample: `cli approve --check` decides (the same rule it applies)
        res = _cli(["approve", spec, "--check", "--specs", str(specs_dir()), "--out", str(out_root())], timeout=120)
        try:
            sample = json.loads(res["out"].splitlines()[-1])
        except (ValueError, IndexError):
            sample = {"problems": [f"could not check approval by sample: {res['out'][-300:]}"], "files": []}
        problems += sample.get("problems") or []
    for g in golden:
        hit = runs.get(g["source"])
        if hit is None:
            problems.append(f"{g['source']}: no dry run yet (run the transformation first)")
            continue
        c = hit["cert"]
        rm = _check(c, "reference_match")
        summary = str((rm.get("details") or {}).get("summary", ""))
        if c.get("result") != "PASSED":
            problems.append(f"{g['source']}: dry-run certificate is {c.get('result')}")
        elif rm.get("status") != "pass" or not summary.startswith("IDENTICAL"):
            problems.append(f"{g['source']}: reference comparison is not IDENTICAL")
        elif (c["spec"].get("version"), c["spec"].get("status")) != (doc.get("version"), "draft"):
            problems.append(f"{g['source']}: the dry run is for v{c['spec'].get('version')} "
                            f"({c['spec'].get('status')}); run again")
        elif c["spec"].get("edl_version") != lay.get("edl_version"):
            problems.append(f"{g['source']}: the dry run used EDL v{c['spec'].get('edl_version')}; run again")
    rules = {r.get("name"): r.get("kind") for r in doc.get("rows") or [] if isinstance(r, dict)}
    for src, hit in sorted(runs.items(), key=lambda kv: (kv[0] not in {g["source"] for g in golden}, kv[0])):
        c, p = hit["cert"], hit["path"]
        stem = p.name[: -len(".certificate.json")]
        csv_p = p.with_name(f"{stem}.csv")
        head, rows, total = [], [], 0
        if csv_p.is_file():
            data = list(csv.reader(io.StringIO(csv_p.read_bytes().decode("utf-8-sig"), newline="")))
            head, rows, total = (data[0], data[1:21], len(data) - 1) if data else ([], [], 0)
        rm = _check(c, "reference_match")
        conv = (_check(c, "conversions").get("details") or {}).get("columns") or {}
        dropped = [{"item": k, "what": "source cells read but not written", "count": v.get("cells"),
                    "reason": v.get("reason")} for k, v in (c.get("dropped_by_design") or {}).items()]
        dropped += [{"item": k, "what": f"rows excluded by rule ({rules.get(k) or 'rule'})", "count": n,
                     "reason": f"row rule '{k}' classifies these rows as {rules.get(k) or 'not data'}; "
                               "they are not data rows"} for k, n in (c.get("exclusions_by_rule") or {}).items()]
        files.append({"source": src, "golden": any(g["source"] == src for g in golden),
                      "certificate": c.get("result"), "cert_path": str(p.relative_to(out_root())),
                      "run": p.relative_to(out_root()).parts[1] if len(p.relative_to(out_root()).parts) > 1 else "",
                      "spec_version": c["spec"].get("version"), "spec_status": c["spec"].get("status"),
                      "edl": c["spec"].get("edl"), "edl_version": c["spec"].get("edl_version"),
                      "checks": [{"check": x.get("name"), "status": x.get("status"),
                                  "failures": x.get("failure_count", 0), "warnings": x.get("warning_count", 0)}
                                 for x in c.get("checks", [])],
                      "reference": {"file": (rm.get("details") or {}).get("reference"),
                                    "summary": (rm.get("details") or {}).get("summary"),
                                    "status": rm.get("status")} if rm else None,
                      "conversions": conv, "dropped": dropped, "header": head, "rows": rows, "total_rows": total})
    return {"layout": name, "ref": spec, "version": doc.get("version"), "status": lay.get("status"),
            "edl": doc.get("edl"), "edl_version": lay.get("edl_version"), "golden": golden, "files": files,
            "role": "golden" if golden else "sample", "sample": sample, "builder": builder_info(doc),
            "warnings": (sample or {}).get("warnings") or [], "approvable": not problems, "problems": problems}


# --------------------------------------------------------------------------- mapping tables

_UNMAPPED = re.compile(r"cell (\S+): column '([^']+)': no mapping for '((?:[^'\\]|\\.)*)' in table (\S+) v(\d+)")


def mapping_tables() -> dict[str, dict]:
    """table -> {version, key steps, rows, used_by} from the conversion chains and layouts."""
    base = specs_dir().parent
    out: dict[str, dict] = {}

    def walk(o, where):
        if isinstance(o, dict):
            m = o.get("map")
            if isinstance(m, dict) and m.get("table"):
                e = out.setdefault(m["table"], {"versions": set(), "key": m.get("key") or [], "used_by": []})
                e["versions"].add(m.get("version"))
                e["used_by"].append(where)
            for v in o.values():
                walk(v, where)
        elif isinstance(o, list):
            for v in o:
                walk(v, where)
    for folder in ("conversions", "specs"):
        for p in sorted((base / folder).glob("*.yaml")):
            walk(_yaml(p), f"{folder}/{p.name}")
    for name, e in out.items():
        e["version"] = sorted(e.pop("versions"), key=str)[-1] if e["versions"] else None
        f = base / "mappings" / f"{name}.csv"
        e["file"] = str(f)
        try:
            data = list(csv.reader(io.StringIO(f.read_bytes().decode("utf-8-sig"), newline="")))
            e["rows"] = [tuple(r) for r in data[1:] if r]
        except OSError:
            e["rows"] = []
        hist = base / "mappings" / "history" / f"{name}.log.jsonl"
        e["history"] = [json.loads(x) for x in hist.read_text(encoding="utf-8").splitlines()
                        if x.strip()] if hist.is_file() else []
    return out


def _report_errors(r: dict) -> list[str]:
    o = r.get("outputs") or {}
    paths = []
    if o.get("failed_dir"):
        paths += sorted((out_root() / o["failed_dir"]).glob("*.convert_report.json"))
    if o.get("dryrun_report"):
        paths.append(out_root() / o["dryrun_report"])
    errs = []
    for p in paths:
        try:
            errs += [str(e) for e in json.loads(p.read_text(encoding="utf-8")).get("errors") or []]
        except (OSError, ValueError):
            pass
    return errs


def unmapped_values() -> list[dict]:
    """Values with no mapping, from the latest record of every failed or held file (convert reports)."""
    seen = {}
    for r in attention():
        for e in _report_errors(r):
            m = _UNMAPPED.search(e)
            if not m:
                continue
            cell, col, val, table, ver = m.groups()
            key = (table, r.get("client"), val)
            hit = seen.setdefault(key, {"table": table, "client": r.get("client"), "value": val, "column": col,
                                        "table_version": int(ver), "files": [], "cells": []})
            if r["source_rel"] not in hit["files"]:
                hit["files"].append(r["source_rel"])
            hit["cells"].append(cell)
    return sorted(seen.values(), key=lambda x: (x["table"], str(x["client"]), x["value"]))


# --------------------------------------------------------------------------- audit (read-only here)

def audit_rows(limit: int = 500) -> list[dict]:
    con = _db()
    if con is None:
        return []
    try:
        return [dict(r) for r in con.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
    except sqlite3.Error:
        return []
    finally:
        con.close()


# --------------------------------------------------------------------------- actions (CLI subprocesses)

def _cli(args: list[str], timeout: int = 600) -> dict:
    p = subprocess.run([python(), "-m", "src.cli", *args], cwd=PROJECT_ROOT, capture_output=True, text=True,
                       timeout=timeout)
    return {"code": p.returncode, "out": (p.stdout + p.stderr).strip(), "command": ["python", "-m", "src.cli", *args]}


def scan(path: str, client: str | None) -> dict:
    """`cli scan --json --show-values` (read-only): the issue scan of one source file, with values (local UI)."""
    args = ["scan", str(path), "--clients", str(clients_file()), "--specs", str(specs_dir()), "--json",
            "--show-values"] + (["--client", client] if client else []) + (["--source", source()] if source() else [])
    res = _cli(args)
    for line in reversed(res["out"].splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"error": res["out"][-2000:] or f"scan exited {res['code']}"}


def rulebook(layout: str, client: str) -> dict:
    """`cli rulebook <layout> --client C --json` (read-only): the layout's rule book for one client."""
    res = _cli(["rulebook", layout, "--client", client, "--specs", str(specs_dir()), "--json"], timeout=120)
    for line in reversed(res["out"].splitlines()):
        if line.startswith("["):
            try:
                return json.loads(line)[0]
            except (ValueError, IndexError):
                break
    return {"error": res["out"][-2000:] or f"rulebook exited {res['code']}"}


def rulebook_files(layout: str, client: str) -> dict:
    """`cli rulebook --out <tmp>`: the .md and .xlsx exports as bytes (no client values), for the downloads."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        res = _cli(["rulebook", layout, "--client", client, "--specs", str(specs_dir()), "--out", d], timeout=120)
        files = {p.name: p.read_bytes() for p in Path(d).glob("*.rulebook.*")}
    return {"files": files, "error": None if files else res["out"][-2000:]}


def os_user() -> str:
    """The OS user name: the default name of every audited action."""
    import getpass
    try:
        return getpass.getuser().strip() or "unknown-user"
    except Exception:                      # noqa: BLE001
        return os.environ.get("USER") or os.environ.get("USERNAME") or "unknown-user"


def record_audit(who: str, action: str, target: str | None, details: dict | None, result: str) -> dict:
    who = (who or "").strip() or os_user()
    return _cli(["audit-record", "--out", str(out_root()), "--who", who, "--action", action,
                 "--workspace", current_name(), "--target", target or "", "--details", json.dumps(details or {}),
                 "--result", result])


# --------------------------------------------------------------------------- cleansing (UC6-3)

def latest_record(source_rel: str) -> dict | None:
    """The latest manifest record of a source file that is not a skip (the outcome that counts)."""
    rec = None
    for r in manifest():
        if r.get("source_rel") == source_rel and r.get("status") not in ("skipped", "skipped_duplicate"):
            rec = r
    return rec


def csv_by_cell(rec: dict) -> dict[tuple[str, str], str]:
    """(output column, source cell) -> value in the published CSV, through the source map beside it."""
    csv_rel = (rec.get("outputs") or {}).get("csv")
    if not csv_rel or not (out_root() / csv_rel).exists():
        return {}
    rows = csv_rows(csv_rel)
    sm = str(Path(csv_rel).with_name(Path(csv_rel).stem + ".sourcemap.csv"))
    out = {}
    for m in csv_rows(sm):
        try:
            out[(m["csv_col"], m["excel_cell"])] = rows[int(m["csv_row"]) - 1].get(m["csv_col"], "")
        except (KeyError, ValueError, IndexError):
            continue
    return out


def stored_scan(rec: dict | None) -> dict | None:
    """The issue scan stored by the conversion of this record (shape-only), or None."""
    rel = ((rec or {}).get("outputs") or {}).get("scan")
    try:
        return json.loads((out_root() / rel).read_text(encoding="utf-8")) if rel else None
    except (OSError, ValueError):
        return None


def cells(path: str, sheet: int, refs: list[str]) -> dict[str, str]:
    """`cli cells` (read-only): the values of these cells of a source file, for the local UI."""
    refs = sorted({r for r in refs if r})
    if not refs or not Path(path).is_file():
        return {}
    args = ["cells", str(path), "--sheet", str(sheet)]
    for r in refs:
        args += ["--cell", r]
    res = _cli(args, timeout=300)
    for line in reversed(res["out"].splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {}


def cleansing_reviews() -> dict[str, dict]:
    """source_rel -> its latest "cleansing confirmed" audit row (details parsed)."""
    out: dict[str, dict] = {}
    for a in audit_rows(5000):                                    # newest first
        if a.get("action") == "cleansing_confirmed" and a.get("target") and a["target"] not in out:
            try:
                a = {**a, "details": json.loads(a.get("details") or "{}")}
            except ValueError:
                a = {**a, "details": {}}
            out[a["target"]] = a
    return out


def approve_cleansing(source_rel: str, by: str) -> dict:
    """`cli approve-cleansing` (UC6-4): publish the held outputs of one file; the CLI writes the audit row."""
    res = _cli(["approve-cleansing", source_rel, "--by", (by or "").strip() or os_user(), "--out", str(out_root()),
                "--specs", str(specs_dir()), "--workspace", current_name()])
    res["approved"] = res["code"] == 0
    return res


def confirm_cleansing(source_rel: str, by: str, details: dict) -> dict:
    """Mark a file's cleansing reviewed: an audit row (who, when, the file's sha256, run, CSV, exceptions)."""
    res = record_audit(by, "cleansing_confirmed", source_rel, details, "reviewed")
    res["confirmed"] = res["code"] == 0
    return res


def approve(spec: str, by: str, reviewed: bool = False) -> dict:
    """`cli approve` (it repeats every check), recorded as given via the dashboard, plus an audit row.
    reviewed: the approver ticked 'I have reviewed the output' (required for approval by sample)."""
    res = _cli(["approve", spec, "--by", by, "--specs", str(specs_dir()), "--out", str(out_root()),
                "--via", "dashboard"] + (["--reviewed"] if reviewed else []))
    res["approved"] = res["code"] == 0
    record_audit(by, "approve", spec, {"output": res["out"][-1500:]}, "approved" if res["approved"] else "refused")
    return res


def versions() -> dict[str, list[dict]]:
    """Layouts with more than one version (a layout change): name -> versions, oldest first."""
    by: dict[str, list[dict]] = {}
    for x in layouts():
        by.setdefault(x["layout"], []).append(x)
    return {k: sorted(v, key=lambda x: x.get("version") or 0) for k, v in by.items() if len(v) > 1}


def retire(ref: str, by: str, reason: str) -> dict:
    """`cli layout-retire` (it records the audit row), given via the dashboard."""
    res = _cli(["layout-retire", ref, "--by", by, "--reason", reason, "--specs", str(specs_dir()),
                "--out", str(out_root()), "--via", "dashboard"])
    res["retired"] = res["code"] == 0
    return res


def mapping_add(table: str, rows: list[tuple[str, str]], by: str) -> dict:
    args = ["mapping-add", table, "--by", by, "--specs", str(specs_dir())]
    for k, v in rows:
        args += ["--key", k, "--value", v]
    res = _cli(args)
    info = {}
    if res["code"] == 0:
        try:
            info = json.loads(res["out"].splitlines()[-1])
        except (ValueError, IndexError):
            info = {}
    res["info"] = info
    record_audit(by, "mapping_add", table,
                 {"rows": len(rows), "from_version": info.get("from_version"), "to_version": info.get("to_version"),
                  "output": "" if info else res["out"][-800:]}, "saved" if res["code"] == 0 else "refused")
    return res


DEMO_ACTIONS = {"demo_generate": ["--reset"], "demo_unmapped": ["--unmapped"], "demo_new_file": ["--new-file"],
                "demo_exceptions": ["--exceptions-demo"], "demo_formats": ["--formats-demo"]}


def demo_action(action: str, by: str) -> dict:
    """make_demo.py in its own process (Demo workspace only)."""
    if not is_demo():
        return {"code": 2, "out": "demo actions are only available in the Demo workspace"}
    if action == "demo_generate" and lock()["held"]:
        return {"code": 2, "out": "a run is active; wait for it to finish"}
    cmd = [python(), str(_abs(str(workspace().get("demo_script") or "demo/make_demo.py"))), *DEMO_ACTIONS[action]]
    p = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=300)
    res = {"code": p.returncode, "out": (p.stdout + p.stderr).strip()}
    record_audit(by, action, "demo", {"command": " ".join(["make_demo.py", *DEMO_ACTIONS[action]])},
                 "done" if p.returncode == 0 else "failed")
    return res


# --------------------------------------------------------------------------- reset outputs

def client_names() -> list[str]:
    return [c.get("name") for c in (_yaml(clients_file()).get("clients") or []) if c.get("name")]


def _reset_args(client: str | None, by: str) -> list[str]:
    return ["reset", "--clients", str(clients_file()), "--out", str(out_root()), "--by", by or "(preview)",
            "--workspace", current_name()] + (["--client", client] if client else [])


def reset_preview(client: str | None = None) -> dict:
    """What `cli reset` would delete (nothing is deleted)."""
    if not out_root().is_dir():
        return {"files": 0, "paths": [], "kept": ["golden/", "audit table"]}
    res = _cli(_reset_args(client, "(preview)") + ["--dry-run"], timeout=120)
    try:
        return json.loads(res["out"].splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": res["out"][-800:]}


def reset(client: str | None, by: str) -> dict:
    """`cli reset --yes`: deletes the outputs; it records its own audit row (or a refusal is recorded here)."""
    res = _cli(_reset_args(client, by) + ["--yes"], timeout=600)
    res["done"] = res["code"] == 0
    if not res["done"]:
        record_audit(by, "reset", client or "all clients", {"output": res["out"][-800:]}, "refused")
    return res


# --------------------------------------------------------------------------- QA (use case 7, UC7-1)

def _json_line(out: str, start: str) -> object | None:
    for line in reversed(out.splitlines()):
        if line.startswith(start):
            try:
                return json.loads(line)
            except ValueError:
                return None
    return None


def qa_list() -> dict:
    """`cli qa --list --json` (read-only): the QA result of every processed file (latest outcome per source)."""
    res = _cli(["qa", "--list", "--json", "--out", str(out_root()), "--specs", str(specs_dir())], timeout=300)
    rows = _json_line(res["out"], "[")
    return {"rows": rows} if isinstance(rows, list) else {"rows": [], "error": res["out"][-2000:] or
                                                         f"qa exited {res['code']}"}


def qa_summary(source_rel: str) -> dict:
    """`cli qa <file> --json`: one file's QA summary, certificate checks and failing cells (shape-only), plus the
    summary as Markdown."""
    res = _cli(["qa", source_rel, "--json", "--out", str(out_root()), "--specs", str(specs_dir())], timeout=300)
    s = _json_line(res["out"], "{")
    return s if isinstance(s, dict) else {"error": res["out"][-2000:] or f"qa exited {res['code']}"}


def qa_xlsx(source_rel: str) -> bytes | None:
    """`cli qa <file> --xlsx <tmp>`: the QA summary as .xlsx bytes (shape-only), for the download."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "qa.xlsx"
        _cli(["qa", source_rel, "--xlsx", str(p), "--out", str(out_root()), "--specs", str(specs_dir())], timeout=300)
        return p.read_bytes() if p.is_file() else None


def _qa_rerun_args(source_rel: str) -> list[str]:
    return ["qa-rerun", source_rel, "--json", "--clients", str(clients_file()), "--specs", str(specs_dir()),
            "--out", str(out_root())] + (["--source", source()] if source() else [])


def qa_rerun_check(source_rel: str) -> dict:
    """`cli qa-rerun --check` (read-only): {ok, reasons} — whether QA may be re-run on the file's existing outputs."""
    res = _cli(_qa_rerun_args(source_rel) + ["--check"], timeout=300)
    got = _json_line(res["out"], "{")
    return got if isinstance(got, dict) else {"ok": False, "reasons": [res["out"][-500:] or f"exit {res['code']}"]}


def qa_rerun(source_rel: str, by: str) -> dict:
    """`cli qa-rerun` (UC7-2): validate again on the existing outputs; a new certificate version; the CLI audits."""
    who = (by or "").strip() or os_user()
    res = _cli(_qa_rerun_args(source_rel) + ["--by", who, "--workspace", current_name()], timeout=600)
    got = _json_line(res["out"], "{")
    return got if isinstance(got, dict) else {"ok": False, "reasons": [res["out"][-500:] or f"exit {res['code']}"]}
