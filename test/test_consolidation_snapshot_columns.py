"""A consolidation pass snapshots only the semantic columns it reads.

``_semantic_snapshot_in_pages`` walks the whole active table once per pass. The
stored embedding is most of a row's bytes and the pass never reads it, so the
walk asks for ``key``, ``value_json``, ``confidence`` and ``updated_at`` only. The
rows and their order must be what a full read gives on those columns, on every
relation the store can read: the v1 table, the table under the v1 crew-schema
view, and the crew schema's ``memory_items``.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import memory_schema
from kiro_crew.history_consolidation_memory import _semantic_snapshot_in_pages
from kiro_crew.vector_memory_runtime import semantic

_READ = ("key", "value_json", "confidence", "updated_at")


def _projected(rows: list[dict]) -> list[dict]:
    return [{field: row[field] for field in _READ} for row in rows]


class _Paged:
    """The store surface the pager calls, over ``semantic.get_all_semantic``."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def get_all_semantic(self, **kwargs: Any) -> list[dict]:
        return semantic.get_all_semantic(self._store, **kwargs)


def _assert_slim_and_same(store: Any, expected: list[dict]) -> None:
    full = semantic.get_all_semantic(store)
    assert any(row.get("embedding") for row in full), "the fixture must store vectors"
    # A page smaller than the table, so the keyset walk crosses pages.
    rows = _semantic_snapshot_in_pages(_Paged(store), page=7)
    assert rows == _projected(full) == expected
    assert all(set(row) == set(_READ) for row in rows), "the snapshot must carry no other column"


def test_v1_store_snapshot_reads_only_the_pass_columns(tmp_path) -> None:
    from kiro_crew.vector_memory import VectorMemoryStore

    vs = VectorMemoryStore(db_path=tmp_path / "vm.db")
    vs.init()
    try:
        for index in range(30):
            vs.set_semantic(
                f"project.k_{(index * 7) % 30:03d}", {"v": index}, 0.9, "t", defer_embedding=True
            )
        vs.set_semantic("project.gone", {"v": "x"}, 0.9, "t", defer_embedding=True)
        vs.delete_semantic("project.gone", "t")
        vs.db.execute("UPDATE semantic_memory SET embedding = randomblob(4096)")
        vs.db.commit()
        expected = _projected(
            [
                dict(r)
                for r in vs.db.execute(
                    "SELECT * FROM semantic_memory WHERE is_deleted = 0 ORDER BY key"
                )
            ]
        )
        assert len(expected) == 30
        _assert_slim_and_same(vs, expected)
    finally:
        close = getattr(vs, "close", None)
        if callable(close):
            close()


@pytest.mark.parametrize("version", ["v1", "v2"], ids=["v1-crew-view", "v2-memory-items"])
def test_crew_schema_snapshot_reads_only_the_pass_columns(version: str) -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(memory_schema.CREW_SCHEMA_SQL)
    for index in range(20):
        db.execute(
            "INSERT INTO memory_items (id, kind, key, text, value_json, embedding, confidence,"
            " source, created_at, updated_at, is_deleted) VALUES (?, ?, ?, ?, ?, randomblob(4096),"
            " ?, 't', ?, ?, ?)",
            (
                f"id{index}",
                "fact" if index % 3 else "directive",
                f"user.k_{(index * 11) % 20:03d}",
                "text " * 50,
                f'"{index}"',
                0.8 + index / 1000,
                f"2026-01-{1 + index % 28:02d}T00:00:00",
                f"2026-02-{1 + index % 28:02d}T00:00:00",
                1 if index == 5 else 0,
            ),
        )
    # An episode has no key and is never a semantic row.
    db.execute(
        "INSERT INTO memory_items (id, kind, text, source, created_at, updated_at)"
        " VALUES ('ep', 'episode', 'e', 't', 'x', 'x')"
    )
    store = SimpleNamespace(
        algorithm_version=version,
        _sem_rel="memory_items",
        _sem_guard=memory_schema.semantic_guard(memory_schema.LINEAGE_CREW),
        _fetch_all_locked=lambda sql, params=(): db.execute(sql, params).fetchall(),
    )
    expected = _projected(
        [
            dict(r)
            for r in db.execute(
                "SELECT * FROM memory_items WHERE is_deleted = 0 AND kind IN ('directive', 'fact')"
                " ORDER BY key"
            )
        ]
    )
    assert len(expected) == 19
    _assert_slim_and_same(store, expected)
