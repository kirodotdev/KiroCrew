"""Deleting a document's items probes entity_relations instead of scanning it per item.

``entity_relations.source_item_id`` references ``items(id)``; with foreign keys
on, SQLite checks that reference for every item row a delete removes.
"""

from __future__ import annotations

from kiro_crew.knowledge.store import KnowledgeStore

_INDEX = "idx_entity_relations_source_item"
_DELETED = 10
_KEPT = 5
_NOW = "2026-01-01T00:00:00"


def _index_names(store: KnowledgeStore) -> set[str]:
    return {r[0] for r in store.db.execute("SELECT name FROM sqlite_schema WHERE type = 'index'")}


def _add_relations(store: KnowledgeStore, relations: int) -> tuple[str, list[str]]:
    sid = store.add_source(name="S", source_type="artifact", uri="artifact://x")
    ids = [
        store.add_item("t", f"c{i}", "document", source_id=sid, chunk_index=i)
        for i in range(_DELETED + _KEPT)
    ]
    db = store.db
    db.execute("BEGIN")
    try:
        for eid in ("e1", "e2"):
            db.execute(
                "INSERT INTO entities (id, name, entity_type, created_at, updated_at) "
                "VALUES (?, ?, 'concept', ?, ?)",
                (eid, eid, _NOW, _NOW),
            )
        db.executemany(
            "INSERT INTO entity_relations "
            "(id, source_id, target_id, relation_type, weight, source_item_id, created_at) "
            "VALUES (?, 'e1', 'e2', 'related_to', 1.0, ?, ?)",
            [(f"r{j}", ids[_DELETED + j % _KEPT], _NOW) for j in range(relations)],
        )
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
    return sid, ids


def _vm_steps_deleting_items(store: KnowledgeStore, relations: int) -> int:
    sid, ids = _add_relations(store, relations)
    steps = [0]
    store.db.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1) or 0, 1)
    try:
        store.delete_items_batch(ids[:_DELETED], owner_source_id=sid)
    finally:
        store.db.set_progress_handler(None, 0)
    return steps[0]


def test_item_delete_cost_does_not_grow_with_relation_count(tmp_path, opened):
    small = _vm_steps_deleting_items(opened(KnowledgeStore(str(tmp_path / "small.db"))), 200)
    large = _vm_steps_deleting_items(opened(KnowledgeStore(str(tmp_path / "large.db"))), 4000)
    assert large <= small * 2, (
        f"deleting {_DELETED} items took {small} SQLite steps with 200 relations and "
        f"{large} with 4,000: one full entity_relations scan per deleted item"
    )


def test_existing_library_gets_the_index_after_open(tmp_path, opened):
    path = str(tmp_path / "kb.db")
    store = opened(KnowledgeStore(path))
    _add_relations(store, 3)
    store.db.execute(f"DROP INDEX {_INDEX}")
    store.db.commit()

    reopened = opened(KnowledgeStore(path))
    assert _INDEX not in _index_names(reopened)
    assert reopened.has_pending_one_time_work()
    reopened.ensure_search_indexes()
    assert _INDEX in _index_names(reopened)
