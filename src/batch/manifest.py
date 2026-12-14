"""
Manifest: an append-only JSON-lines file (output_root/manifest.jsonl), one record per file per run.

Decision key: source SHA-256 + spec name@version (+ spec status, so that approving a spec makes its
files run again).

Crash safety: each record is appended and fsync'ed as soon as it is added (right after its file was
published), so a run killed half-way keeps the records of everything it already published. A record cut off
by a crash (a truncated last line) is ignored on load; a bad line anywhere else is an error.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

RETRY = {"exception", "timeout", "edl_mismatch"}         # previous outcomes that are retried even if nothing changed



PUBLISHED = ("published", "published_with_exceptions")   # a CSV was published (with quarantined rows or not)

class Manifest:
    def __init__(self, path: Path):
        self.path = path
        self.records: list[dict] = []
        self._good_bytes: int | None = None        # set when a crash-truncated last line must be cut off
        self._newline_first = False                 # last record complete but its newline was not written
        if path.exists():
            data = path.read_bytes()
            pos = 0
            parts = data.split(b"\n")
            for i, raw in enumerate(parts):
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    try:
                        self.records.append(json.loads(line))
                    except ValueError:
                        if any(x.strip() for x in parts[i + 1:]):
                            raise ValueError(f"{path}: line {i + 1} is not valid JSON (manifest damaged)") from None
                        self._good_bytes = pos         # cut off by a crash mid-write: dropped on the next add
                        break
                pos += len(raw) + 1
            self._newline_first = bool(data) and self._good_bytes is None and not data.endswith(b"\n")

    @property
    def truncated_tail(self) -> bool:
        return self._good_bytes is not None

    def latest_by_rel(self, rel: str) -> dict | None:
        for r in reversed(self.records):
            if r["source_rel"] == rel:
                return r
        return None

    def first_holder_of_sha(self, sha: str, other_than: str, client: str | None = None) -> dict | None:
        """An earlier record of the same content under another path of the SAME client (not itself a
        duplicate). Identical content sent by another client is that client's own file, never a duplicate."""
        for r in self.records:
            if r["sha256"] == sha and r["source_rel"] != other_than and r["status"] != "skipped_duplicate" \
                    and (client is None or r.get("client") == client) \
                    and r.get("failure_kind") not in RETRY:
                return r
        return None

    def publisher_of(self, csv_rel: str) -> dict | None:
        """The latest record that published this CSV path."""
        for r in reversed(self.records):
            if r.get("status") in PUBLISHED and (r.get("outputs") or {}).get("csv") == csv_rel:
                return r
        return None

    def latest_published_by_rel(self, rel: str) -> dict | None:
        for r in reversed(self.records):
            if r["source_rel"] == rel and r.get("status") in PUBLISHED:
                return r
        return None

    def add(self, rec: dict) -> None:
        """Append the record durably now (one line, flushed and fsync'ed)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._good_bytes is not None:        # drop the crash-truncated last line first
            with self.path.open("r+b") as fh:
                fh.truncate(self._good_bytes)
            self._good_bytes = None
        prefix, self._newline_first = ("\n" if self._newline_first else ""), False
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(prefix + json.dumps(rec, sort_keys=True, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self.records.append(rec)

    def flush(self) -> None:
        """Kept for callers; records are already on disk."""
