"""The Global memory merge keeps the life id of each memory it adds.

A pin holds the life id its memory had when it was pinned. A merged-in memory that
gets a fresh id on the next open makes every pin on it read as deleted.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from kiro_crew import memory_record_metadata as meta
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.snapshot_merge import _merge_memory
from kiro_crew.vector_memory import VectorMemoryStore


def _make(path: Path, facts: dict[str, str]) -> None:
    store = VectorMemoryStore(db_path=path)
    store.init()
    try:
        for key, value in facts.items():
            store.set_semantic(key, value, 1.0, "user_explicit")
    finally:
        store.close()


def _life(path: Path, key: str) -> str:
    """The life id the store reports after a fresh open, which runs reconcile."""
    store = VectorMemoryStore(db_path=path)
    store.init()
    try:
        return meta.incarnation_of(store.db, f"key:{key}")
    finally:
        store.close()


def test_a_merged_in_memory_keeps_its_source_life_id(tmp_path: Path) -> None:
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    _make(src, {"project.repo": "Kiro Crew"})
    _make(dst, {"project.other": "x"})
    source_life = _life(src, "project.repo")
    assert source_life

    assert _merge_memory(src, dst)

    assert _life(dst, "project.repo") == source_life


def test_a_key_in_both_keeps_the_destination_life_id(tmp_path: Path) -> None:
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    _make(src, {"project.repo": "from source"})
    _make(dst, {"project.repo": "mine"})
    mine = _life(dst, "project.repo")
    assert mine != _life(src, "project.repo")

    assert _merge_memory(src, dst)

    assert _life(dst, "project.repo") == mine


def test_a_bundle_without_life_tables_merges_as_before(tmp_path: Path) -> None:
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    _make(dst, {})
    with closing(sqlite3.connect(src)) as conn:
        conn.execute(
            "CREATE TABLE semantic_memory (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, "
            "confidence REAL, source TEXT, created_at TEXT, updated_at TEXT, embedding BLOB, "
            "is_deleted INTEGER DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, "
            "updated_at) VALUES ('project.repo', '\"Kiro Crew\"', 1.0, 'user_explicit', "
            "'2026-01-01', '2026-01-01')"
        )
        conn.commit()

    assert _merge_memory(src, dst)

    assert _life(dst, "project.repo")


def test_a_life_note_in_the_source_is_the_life_id_that_is_copied(tmp_path: Path) -> None:
    """A build that writes no life ids leaves the current life as a note, not a row."""
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    _make(src, {"project.repo": "Kiro Crew"})
    _make(dst, {})
    with closing(sqlite3.connect(src)) as conn:
        conn.execute(
            "INSERT INTO memory_record_life_note (record_id, revision, token) "
            "VALUES ('key:project.repo', 2, 'feedfacefeedface')"
        )
        conn.commit()

    assert _merge_memory(src, dst)

    assert _life(dst, "project.repo") == "feedfacefeedface"
