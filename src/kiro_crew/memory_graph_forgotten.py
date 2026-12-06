"""What the memory graph's layout file still holds of memories the store forgot.

The graph answers from its layout file as it is while the background catch-up
brings it up to date, so the file can still hold a row the store has forgotten.
No reply may carry such a row: not its dot's opaque id, not a link to it, and
not a topic name that may be made of its words.

Each catch-up pass records, in the layout file's meta, where the store's change
logs stood when it began (:func:`store_marks`): its revision log
(``memory_revisions``) and its event log (``memory_events``, where a fact write
that retires an old experience records it). Every row forgotten since then is
named in one of those logs after the marks, so :func:`forgotten_rows` reads only
the log entries since the marks. Its cost follows the number of changes since the
last pass, not the size of the store. A layout file with no marks yet (a fresh
build before its first pass, a store without the logs) is compared with the
store whole, once per request.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.sqlite_uri import read_only_uri

#: Ids per IN (...) list, under SQLite's bound-variable limit.
_CHUNK = 500


def _connect_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(read_only_uri(Path(path).resolve()), uri=True)


def _max_id(db: sqlite3.Connection, table: str) -> int | None:
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name = ?", (table,)).fetchone():
        return None
    return int(db.execute(f"SELECT coalesce(max(id), 0) FROM {table}").fetchone()[0])


def store_marks(db_path: Path) -> dict | None:
    """Where the store's revision and event logs stand now, or None when either
    log is missing or cannot be read (a busy store)."""
    try:
        db = _connect_ro(db_path)
        try:
            revisions, events = _max_id(db, "memory_revisions"), _max_id(db, "memory_events")
        finally:
            db.close()
    except sqlite3.Error:
        return None
    if revisions is None or events is None:
        return None
    return {"revisions": revisions, "events": events}


def live_ids(db_path: Path, ids: Iterable[str]) -> set[str]:
    """Which of the layout ids *ids* name a live row of the store at *db_path*:
    an experience by its id, a fact or lesson by its key."""
    wanted = sorted({str(i) for i in ids})
    if not wanted:
        return set()
    out: set[str] = set()
    db = _connect_ro(db_path)
    try:
        for s in range(0, len(wanted), _CHUNK):
            part = wanted[s : s + _CHUNK]
            marks = ",".join("?" * len(part))
            for table, column in (("episodic_memories", "id"), ("semantic_memory", "key")):
                q = (
                    f"SELECT json_group_array(CAST({column} AS TEXT)) FROM {table} "
                    f"WHERE is_deleted = 0 AND {column} IN ({marks})"
                )
                out.update(str(i) for i in json.loads(db.execute(q, part).fetchone()[0]))
    finally:
        db.close()
    return out


def _changed_since(db_path: Path, marks: dict) -> set[str]:
    """Layout ids of every row the store's logs name after *marks*."""
    db = _connect_ro(db_path)
    try:
        named = {
            str(r[0]).removeprefix("key:")
            for r in db.execute(
                "SELECT DISTINCT record_id FROM memory_revisions WHERE id > ?",
                (int(marks["revisions"]),),
            )
        }
        named.update(
            str(r[0])
            for r in db.execute(
                "SELECT DISTINCT memory_key FROM memory_events WHERE id > ?",
                (int(marks["events"]),),
            )
        )
    finally:
        db.close()
    return named


def _clusters_of(sidecar_path: Path, ids: Iterable[str]) -> dict[str, int]:
    wanted = sorted(set(ids))
    out: dict[str, int] = {}
    if not wanted:
        return out
    db = _connect_ro(sidecar_path)
    try:
        for s in range(0, len(wanted), _CHUNK):
            part = wanted[s : s + _CHUNK]
            q = f"SELECT id, cluster FROM nodes WHERE id IN ({','.join('?' * len(part))})"
            out.update({str(i): int(c) for i, c in db.execute(q, part)})
    finally:
        db.close()
    return out


def _all_forgotten(db_path: Path, sidecar_path: Path) -> dict[str, int]:
    """Every row of the layout file the store has forgotten, with its topic: one
    read of the store with the layout file attached read-only."""
    db = _connect_ro(db_path)
    try:
        db.execute("ATTACH DATABASE ? AS g", (read_only_uri(Path(sidecar_path).resolve()),))
        rows = db.execute(
            "SELECT n.id, n.cluster FROM g.nodes AS n WHERE "
            "(n.kind = 'episode' AND NOT EXISTS (SELECT 1 FROM main.episodic_memories AS e "
            "WHERE e.is_deleted = 0 AND e.id = n.id)) OR "
            "(n.kind != 'episode' AND NOT EXISTS (SELECT 1 FROM main.semantic_memory AS m "
            "WHERE m.is_deleted = 0 AND m.key = n.id))"
        ).fetchall()
    finally:
        db.close()
    return {str(i): int(c) for i, c in rows}


def forgotten_rows(db_path: Path, sidecar_path: Path, marks: object) -> dict[str, int]:
    """The rows of the layout file at *sidecar_path* that the store at *db_path*
    has forgotten and no pass has removed yet, each with its topic (cluster id).
    *marks* are the layout file's ``forget_marks`` (None or malformed: the store
    and the file are compared whole)."""
    if not (
        isinstance(marks, dict)
        and isinstance(marks.get("revisions"), int)
        and isinstance(marks.get("events"), int)
    ):
        return _all_forgotten(db_path, sidecar_path)
    named = _changed_since(db_path, marks)
    if not named:
        return {}
    gone = named - live_ids(db_path, named)
    return _clusters_of(sidecar_path, gone)


def forgotten_in(graph: Any) -> dict[str, int]:
    """:func:`forgotten_rows` for a ``StoreGraph`` (its store and layout file)."""
    sidecar = graph.sidecar
    meta = sidecar.meta() or {}
    return forgotten_rows(graph.db_path, sidecar.path, meta.get("forget_marks"))
