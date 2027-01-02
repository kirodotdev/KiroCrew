"""The store reconcile names each lesson it adopts with no history.

Such a lesson was stored by a path that kept no history, so the write-time copy
check never ran on it; the log line is how a copy among them can be found.
"""

from __future__ import annotations

import json

from kiro_crew import memory_record_metadata as meta
from kiro_crew.vector_memory import VectorMemoryStore


def _raw(store: VectorMemoryStore, key: str, value: object, deleted: int = 0) -> None:
    """Insert a row the way a writer that keeps no history would."""
    store.db.execute(
        "INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, "
        "updated_at, is_deleted) VALUES (?, ?, 0.5, 'consolidation', '2026-01-01', "
        "'2026-01-01', ?)",
        (key, json.dumps(value), deleted),
    )


def _adopted_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == meta.__name__ and "adopted" in r.getMessage()
    ]


def test_reconcile_logs_each_lesson_it_adopts_with_no_history(tmp_path, caplog):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    store.set_semantic("lesson.kept", {"rule": "Kept a history"}, 0.5, "consolidation")
    _raw(store, "lesson.copy", {"rule": "Prefer ripgrep for code search"})
    _raw(store, "user.city", "Lisbon")
    store.db.commit()
    store.close()

    with caplog.at_level("WARNING", logger=meta.__name__):
        store.init()
    try:
        lines = [
            r.getMessage()
            for r in caplog.records
            if r.name == meta.__name__ and "adopted" in r.getMessage()
        ]
        assert len(lines) == 1
        assert "adopted 1 lesson(s)" in lines[0]
        assert "lesson.copy" in lines[0]
        assert "lesson.kept" not in lines[0] and "user.city" not in lines[0]
        assert meta.get_record_metadata(store.db, "key:lesson.copy")
    finally:
        store.close()


def test_reconcile_names_at_most_twenty_adopted_lessons(tmp_path, caplog):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    for n in range(25):
        _raw(store, f"lesson.copy{n:02d}", {"rule": f"Rule {n}"})
    store.db.commit()
    store.close()

    with caplog.at_level("WARNING", logger=meta.__name__):
        store.init()
    try:
        line = next(
            r.getMessage()
            for r in caplog.records
            if r.name == meta.__name__ and "adopted" in r.getMessage()
        )
        assert "adopted 25 lesson(s)" in line
        assert "lesson.copy19" in line and "lesson.copy20" not in line
        assert line.endswith("; and 5 more")
    finally:
        store.close()


def test_reconcile_skips_deleted_lessons_and_escapes_each_key(tmp_path, caplog):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    _raw(store, "lesson.gone", {"rule": "Deleted"}, deleted=1)
    _raw(store, "lesson.two\nlines", {"rule": "A key with a newline"})
    store.db.commit()
    store.close()

    with caplog.at_level("WARNING", logger=meta.__name__):
        store.init()
    try:
        lines = _adopted_lines(caplog)
        assert len(lines) == 1
        assert "adopted 1 lesson(s)" in lines[0]
        assert "lesson.gone" not in lines[0]
        assert "\n" not in lines[0] and "'lesson.two\\nlines'" in lines[0]
    finally:
        store.close()
