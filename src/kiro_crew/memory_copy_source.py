"""What a copy job reads from its source (``memory_copy_job``): the cutoff Start pins,
and one step's rows.

Start does not read the selection. It pins, per physical table of the source,
the rowid range that exists now (:func:`pin`): one table on the crew lineage
(``memory_items`` holds facts, lessons and episodes), two on v1 (Global memory's
``semantic_memory`` and ``episodic_memories``). SQLite gives a later insert a
higher rowid and no memory table is ever hard-deleted, so "rowid at most the
cutoff" is "there at Start". A step then reads one window of rowids
(:func:`window`), on a short read of its own, and filters it the way the
record list does. Every step first checks the pin still holds
(:func:`moved`): a restore installs a new file (a new inode) and a
``VACUUM`` may renumber rows (the row at the cutoff changes), and either ends
the copy instead of copying the wrong rows.

A selection that names rows (hand picks, or a graph box frozen into ids at
Start) has no rowid range: its steps take the next few of those rows
(:func:`named`).
"""

from __future__ import annotations

import contextlib
import os
from datetime import datetime
from typing import Any, Iterator

from kiro_crew import memory_record_facets, memory_schema

#: A copy step reads at most this many rowids of its source.
WINDOW_ROWS = 256

#: ``table name -> (relation, its identity column)``.
_TABLES = {
    "items": ("memory_items", "id"),
    "semantic": ("semantic_memory", "key"),
    "episodic": ("episodic_memories", "id"),
}


def tables(store: Any) -> tuple[str, ...]:
    """The physical tables a copy steps through on *store*."""
    if store._lineage == memory_schema.LINEAGE_CREW:
        return ("items",)
    return ("semantic", "episodic")


class _ReadOnlySource:
    """*tier* read through *conn*, a read-only connection of its own, under a lock
    no other caller takes: the source's writers and readers never wait for it."""

    def __init__(self, tier: Any, conn: Any) -> None:
        from kiro_crew.vector_memory_lifecycle import StoreDbLock

        self._tier, self.db, self._db_lock = tier, conn, StoreDbLock()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tier, name)


@contextlib.contextmanager
def snapshot(tier: Any) -> Iterator[Any]:
    """One short read snapshot of *tier*, the store handed back to read.

    On a store whose read pool is on (open, migrated, WAL) it is a pooled
    read-only connection's own transaction, so no writer or recall waits for
    it; any other store reads on its shared connection under its lock.
    """
    from kiro_crew import memory_edit as edit

    readers = getattr(tier, "_readers", None)
    conn = readers.checkout() if readers is not None and readers.enabled else None
    if conn is None or readers is None:
        with tier._db_lock, edit._read_snapshot(tier):
            yield tier
        return
    broken = True
    try:
        conn.execute("BEGIN")
        try:
            yield _ReadOnlySource(tier, conn)
        finally:
            if conn.in_transaction:
                conn.rollback()
        broken = False
    finally:
        readers.checkin(conn, broken=broken)


def _file(store: Any) -> list[int]:
    found = os.stat(store._db_path)
    return [found.st_dev, found.st_ino]


def pin(store: Any) -> dict:
    """The source's cutoff now: ``{"file": [dev, ino], "tables": {name: {lo, hi, id}}}``.

    *lo* is one below the first rowid and *hi* the last, so the share of
    ``(lo, hi]`` a copy has read is its progress; *id* is the identity of the
    row at *hi*, checked by :func:`moved`. Indexed reads only.
    """
    out: dict[str, Any] = {"file": _file(store), "tables": {}}
    with snapshot(store) as reader:
        for name in tables(store):
            relation, column = _TABLES[name]
            low, high = reader.db.execute(
                f"SELECT min(rowid), max(rowid) FROM {relation}"
            ).fetchone()
            row = (
                reader.db.execute(
                    f"SELECT {column} FROM {relation} WHERE rowid = ?", (high,)
                ).fetchone()
                if high is not None
                else None
            )
            out["tables"][name] = {
                "lo": (low or 1) - 1,
                "hi": high or 0,
                "id": row[0] if row is not None else None,
            }
    return out


def moved(store: Any, cutoff: dict) -> bool:
    """Whether the source differs from the file and rows *cutoff* was pinned on
    (restored from a backup, or renumbered)."""
    if _file(store) != list(cutoff["file"]):
        return True
    with snapshot(store) as reader:
        for name, table in cutoff["tables"].items():
            if not table["hi"]:
                continue
            relation, column = _TABLES[name]
            row = reader.db.execute(
                f"SELECT {column} FROM {relation} WHERE rowid = ?", (table["hi"],)
            ).fetchone()
            if row is None or row[0] != table["id"]:
                return True
    return False


def _after(stamp: str, started: str) -> bool:
    """Whether *stamp* is at or after *started* (both ISO times)."""
    try:
        return datetime.fromisoformat(stamp) >= datetime.fromisoformat(started)
    except (TypeError, ValueError):
        return bool(stamp) and stamp >= started


def _passes(summary: dict, filters: dict, excluded: set) -> bool:
    from kiro_crew.memory_record_metadata import record_identity_or_none

    identity = summary["kind"], summary["id"]
    if identity in excluded or record_identity_or_none(*identity) is None:
        return False
    return not filters or memory_record_facets.matches(summary, filters)


def _filter(plan: dict) -> tuple[dict, dict, set]:
    """The plan's query (without filters), its filters and its exclusions."""
    query = dict(plan["query"])
    filters = query.pop("filters", None) or {}
    return query, filters, {(item["kind"], item["id"]) for item in plan.get("exclude", [])}


def window(store: Any, plan: dict, table: str, after: int, upto: int, limit: int) -> dict:
    """The matches in rowids ``(after, upto]`` of *table*, at most *limit* of them.

    Returns ``{"rows": [(kind, id)], "reached": rowid, "deleted": n}``: the
    matches in rowid order, the rowid the step reached (the last match taken
    when more follow it in the window, else *upto*), and how many rows the
    selection would have taken that were forgotten after Start, up to there.
    The filter is read on Start's clock (*plan* ``now``), so a memory's
    strength does not drift out of the selection during a long copy.
    """
    from kiro_crew import memory_edit as edit

    query, filters, excluded = _filter(plan)
    now = datetime.fromisoformat(plan["now"])
    bounds = (table, after, upto)
    with snapshot(store) as reader:
        live: list[dict] = []
        rows = edit._rows(reader, query, summaries=True, now=now, window=bounds)
        try:
            for summary in rows:
                if _passes(summary, filters, excluded):
                    live.append(summary)
                    # One past the step's rows says more follow: read no further.
                    if len(live) > limit:
                        break
        finally:
            rows.close()
        reached = upto
        if len(live) > limit:
            live, reached = live[:limit], live[limit - 1]["rowid"]
        gone = sum(
            1
            for summary in edit._rows(
                reader, query, summaries=True, now=now, window=bounds, deleted=True
            )
            if summary["rowid"] <= reached
            and _passes(summary, filters, excluded)
            and _after(summary["meta_updated_at"], plan["now"])
        )
    return {
        "rows": [(summary["kind"], summary["id"]) for summary in live],
        "reached": reached,
        "deleted": gone,
    }


def _candidates(entry: list) -> list[tuple[str, str]]:
    kind, identity = entry
    if kind is not None:
        return [(kind, identity)]
    # A graph id is an episode's id, or a fact's or lesson's key.
    return [
        ("directive" if identity.startswith("lesson.") else "fact", identity),
        ("episode", identity),
    ]


def named(store: Any, plan: dict, entries: list) -> dict:
    """Which of *entries* (``[kind | None, id]`` from the frozen list) to copy now.

    A hand pick (with its kind) is copied as is. A graph box's id (kind
    ``None``) is copied when the box's query and filters, read on Start's
    clock, still take it. Returns ``{"rows": [(kind, id)], "deleted": n}``,
    counting the rows forgotten after Start, plus ``revisions`` for hand picks
    that carry one (``[kind, id, revision]``).
    """
    from kiro_crew import memory_edit as edit

    if plan.get("query") is None:
        # A card-started pick carries the revision the person reviewed as a third field.
        return {
            "rows": [(entry[0], entry[1]) for entry in entries],
            "deleted": 0,
            "revisions": {(e[0], e[1]): e[2] for e in entries if len(e) > 2},
        }
    query, filters, excluded = _filter(plan)
    now = datetime.fromisoformat(plan["now"])
    wanted = [pair for entry in entries for pair in _candidates(entry)]
    with snapshot(store) as reader:
        live = [
            summary
            for summary in edit._rows(reader, query, wanted, summaries=True, now=now)
            if _passes(summary, filters, excluded)
        ]
        seen = {(summary["kind"], summary["id"]) for summary in live}
        missing = [pair for pair in wanted if pair not in seen]
        gone = (
            sum(
                1
                for summary in edit._rows(
                    reader, query, missing, summaries=True, now=now, deleted=True
                )
                if _passes(summary, filters, excluded)
                and _after(summary["meta_updated_at"], plan["now"])
            )
            if missing
            else 0
        )
    return {"rows": [(summary["kind"], summary["id"]) for summary in live], "deleted": gone}


_BOX_KEYS = ("box", "box_layout", "box_kinds")


def plan(store: Any, selection: Any, now: str) -> tuple[tuple[dict, dict, int], list | None]:
    """What Start records for a "select all matching" *selection* on *store*.

    A graph box is resolved here, once, into the ids the layout places in it
    (``memory_edit._with_box`` refuses a box drawn on an older layout), so a
    relayout during the copy cannot change what it copies; the query's other
    terms are kept and checked when each id is reached. Any other selection
    keeps its query and the source's cutoff (:func:`pin`). Reads the graph
    layout or a few indexed rows, never the selection itself.
    """
    from kiro_crew import memory_copy_job as jobs
    from kiro_crew import memory_edit as edit

    checked = edit._selection(selection)
    if "query" not in checked:
        raise edit.MemoryEditError("Select all matching memories with a query.")
    query, exclude = checked["query"], checked["exclude"]
    filters = query.get("filters") or {}
    if "box" not in filters:
        return jobs.rows_plan(query, exclude, pin(store), now), None
    # With search words, only the box's lit matches: what the graph counted, in the
    # search's mode. Over a search by meaning those ids are the whole selection: the
    # words are not matched as words again at each id.
    meaning = bool(query.get("meaning"))
    inside = edit._with_box(store, filters, query.get("q") or "", meaning=meaning)[
        memory_record_facets.BOX_IDS
    ]
    rest = {key: value for key, value in filters.items() if key not in _BOX_KEYS}
    terms = {key: value for key, value in query.items() if key not in {"filters", "meaning"}}
    if meaning:
        # The ids already answer the meaning; empty words take every one of them.
        terms["q"] = ""
    if rest:
        terms["filters"] = rest
    entries = [[None, identity] for identity in sorted(inside)]
    return jobs.named_plan(terms, exclude, len(entries), now), entries
