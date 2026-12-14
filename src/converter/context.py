"""
Context levels (for example section > agent, or organization > employee > day).

A block_start row is first held as a PENDING header. It becomes real when the first data or
excluded row arrives. Fields captured by block_start / block_field rows belong to the block.
Output columns look fields up from the innermost level outwards, then in the report fields.

Headers, exactly:
- ORPHAN (excluded by the level's orphan rule and counted, in two subtypes):
  a) before_same_key: a pending header (no data/excluded rows) followed by another header at the
     same level with the SAME key;
  b) repeat_of_previous: a pending header with no rows whose key equals the IMMEDIATELY preceding
     block's key, where that block had at least one row, and the next event is another header
     at the same level (a header repeated at a page break with nothing under it).
  Any other empty header is an error, including one ended by an outer-level header or the end
  of the file.
- CONTINUATION (continuation: adjacent_same_key): a header whose key equals the key of the
  IMMEDIATELY preceding real block at that level, and that has rows. It is the same block: the
  segment number increases, so fill-down used after it is reported as continuation_fill.
- NEW BLOCK: anything else. A repeated key in a non-adjacent block is a new block, which the
  distinct_keys check then reports.
- A pending header for a NEW key with no rows, followed by a different key, an outer-level
  header or the end of the file, is an error (empty block).

A header at one level closes every inner level.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field


class ContextError(Exception):
    pass


@dataclass
class FieldValue:
    value: str
    cell: str
    rule: str
    group: str


@dataclass
class Block:
    level: str
    key: tuple
    ordinal: int
    start_row: int
    fields: dict[str, FieldValue]
    rows: int = 0
    segment: int = 0
    totals_rows: int = 0
    fill: dict[str, tuple[object, str, int]] = field(default_factory=dict)   # out col -> (value, cell, segment)
    accum: dict[str, float] = field(default_factory=lambda: collections.defaultdict(float))


@dataclass
class Pending:
    row: int
    key: tuple
    captured: dict[str, FieldValue]
    kind: str            # "new" | "continuation" (tentative)


@dataclass
class LevelStats:
    headers: int = 0
    new_blocks: int = 0
    continuations: int = 0
    orphans: int = 0
    orphan_rows: list[int] = field(default_factory=list)
    orphan_subtypes: collections.Counter = field(default_factory=collections.Counter)
    subtype_by_row: dict[int, str] = field(default_factory=dict)      # header row -> subtype
    continuation_rows: list[int] = field(default_factory=list)
    keys: collections.Counter = field(default_factory=collections.Counter)

    def as_dict(self) -> dict:
        repeated = {k: n for k, n in self.keys.items() if n > 1}
        return {
            "headers": self.headers, "new_blocks": self.new_blocks, "continuations": self.continuations,
            "orphans": self.orphans, "orphan_subtypes": dict(self.orphan_subtypes),
            "distinct_keys": len(self.keys),
            "keys_in_more_than_one_block": len(repeated),
            "orphan_rows": self.orphan_rows, "continuation_rows": self.continuation_rows,
        }


class Context:
    def __init__(self, spec_raw: dict):
        self.levels = spec_raw["context"]["levels"]
        self.names = [lv["name"] for lv in self.levels]
        self.cfg = {lv["name"]: lv for lv in self.levels}
        self.block: dict[str, Block | None] = {n: None for n in self.names}
        self.pending: dict[str, Pending | None] = {n: None for n in self.names}
        self.stats = {n: LevelStats() for n in self.names}
        self.report_fields: dict[str, FieldValue] = {}
        self.ordinal = collections.Counter()
        self.closed: list[Block] = []          # drained by the engine for end-of-block checks
        self.errors: list[str] = []

    # ----------------------------------------------------------------- lookup
    def lookup(self, name: str) -> FieldValue | None:
        for lv in reversed(self.names):
            b = self.block[lv]
            if b is not None and name in b.fields:
                return b.fields[name]
        return self.report_fields.get(name)

    def _key(self, level: str, captured: dict[str, FieldValue], row: int) -> tuple:
        key_fields = self.cfg[level]["key"]
        if key_fields == ["#ordinal"]:
            return (self.ordinal[level] + 1,)
        vals = []
        outer = self.names[: self.names.index(level)]
        for k in key_fields:
            fv = captured.get(k)
            for lv in reversed(outer):      # outer headers may still be pending (no rows yet)
                if fv is not None:
                    break
                p, b = self.pending[lv], self.block[lv]
                fv = (p.captured.get(k) if p else None) or (b.fields.get(k) if b else None)
            fv = fv or self.report_fields.get(k)
            if fv is None:
                raise ContextError(f"row {row}: key field {k!r} of level {level!r} has no value")
            vals.append(fv.value)
        return tuple(vals)

    # ----------------------------------------------------------------- closing
    def _close_block(self, level: str) -> None:
        b = self.block[level]
        if b is not None:
            self.closed.append(b)
            self.block[level] = None

    def _orphan(self, level: str, p: Pending, subtype: str) -> None:
        st = self.stats[level]
        st.orphans += 1
        st.orphan_rows.append(p.row)
        st.orphan_subtypes[subtype] += 1
        st.subtype_by_row[p.row] = f"orphan:{subtype}"

    def _drop_pending(self, level: str, why: str) -> None:
        p = self.pending[level]
        if p is not None:
            self.errors.append(f"row {p.row}: empty {level} block (no data or excluded rows before {why})")
            self.stats[level].subtype_by_row[p.row] = "error:empty_block"
            self.pending[level] = None

    def _close_inner(self, level: str, why: str) -> None:
        idx = self.names.index(level)
        for inner in reversed(self.names[idx + 1:]):
            self._drop_pending(inner, why)
            self._close_block(inner)

    # ----------------------------------------------------------------- events
    def header(self, level: str, row: int, captured: dict[str, FieldValue]) -> str:
        """A block_start row. Returns 'pending', or 'pending_after_orphan'."""
        st = self.stats[level]
        st.headers += 1
        self._close_inner(level, f"the {level} header at row {row}")
        key = self._key(level, captured, row)
        outcome = "pending"
        p = self.pending[level]
        if p is not None:
            orphan = self.cfg[level].get("orphan")
            if orphan and p.key == key:
                self._orphan(level, p, "before_same_key")
                outcome = "pending_after_orphan"
            elif orphan and p.kind == "continuation" and self.block[level] is not None \
                    and self.block[level].rows >= 1:
                self._orphan(level, p, "repeat_of_previous")
                outcome = "pending_after_orphan"
            else:
                self.errors.append(f"row {p.row}: empty {level} block (no data or excluded rows before "
                                   f"the next {level} header at row {row}, which has a different key)")
                st.subtype_by_row[p.row] = "error:empty_block"
            self.pending[level] = None
        cur = self.block[level]
        kind = "continuation" if (self.cfg[level]["continuation"] == "adjacent_same_key"
                                  and cur is not None and cur.key == key) else "new"
        self.pending[level] = Pending(row, key, captured, kind)
        return outcome

    def add_fields(self, level: str, row: int, captured: dict[str, FieldValue]) -> None:
        p = self.pending[level]
        if p is not None:
            p.captured.update(captured)
            return
        b = self.block[level]
        if b is None:
            raise ContextError(f"row {row}: field row for level {level!r} outside any {level} block")
        b.fields.update(captured)

    def _materialize(self, level: str) -> None:
        p = self.pending[level]
        if p is None:
            return
        st = self.stats[level]
        cur = self.block[level]
        if p.kind == "continuation" and cur is not None:
            for name, fv in p.captured.items():
                old = cur.fields.get(name)
                if old is not None and old.value != fv.value:
                    raise ContextError(f"row {p.row}: continuation header field {name!r} = {fv.value!r} "
                                       f"differs from {old.value!r} at {old.cell}")
                cur.fields[name] = fv       # the nearest header carrying the same value
            cur.segment += 1
            st.continuations += 1
            st.continuation_rows.append(p.row)
            st.subtype_by_row[p.row] = "continuation"
        else:
            self._close_block(level)
            self.ordinal[level] += 1
            st.new_blocks += 1
            st.keys[p.key] += 1
            st.subtype_by_row[p.row] = "new"
            self.block[level] = Block(level, p.key, self.ordinal[level], p.row, dict(p.captured))
        self.pending[level] = None

    def row(self, row: int) -> None:
        """A data or excluded row: pending headers become real; every open block gains a row."""
        for lv in self.names:
            self._materialize(lv)
        for lv in self.names:
            b = self.block[lv]
            if b is not None:
                b.rows += 1

    def current(self, level: str) -> Block | None:
        return self.block[level]

    def finish(self) -> None:
        for lv in reversed(self.names):
            self._drop_pending(lv, "the end of the file")
            self._close_block(lv)
