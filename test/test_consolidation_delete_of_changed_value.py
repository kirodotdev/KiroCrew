"""A consolidation delete must not tombstone a value the model never read.

A pass snapshots the semantic table, shows it to the model, and waits on the model
for seconds to minutes. Another writer can change a shown key in that window: a
person on the dashboard Memory tab, the agent of another chat storing what the user
just told it, or another session's consolidation pass. The model's
``"delete": true`` for that key was decided against the OLD value, so the V1 writer
compares-and-deletes against the value the pass showed (the snapshot it already
holds) and keeps a value that moved, as the ``lesson.*`` delete, the contradiction
sweep and ``kirocrew memory forget`` do.

Real V1 ``VectorMemoryStore``, page read, bounded table and writer.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

from kiro_crew.history import HistoryConsolidator
from kiro_crew.history_consolidation_memory import _semantic_snapshot_in_pages
from kiro_crew.history_consolidation_selection import _newest_semantic_table
from kiro_crew.vector_memory import VectorMemoryStore

KEY = "project.x.status"
LOGGER = "kiro_crew.history"


def _store(tmp_path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    return store


def _consolidator(store: VectorMemoryStore) -> HistoryConsolidator:
    return HistoryConsolidator(
        log=MagicMock(), memory=MagicMock(), vector_store=store, migrated=True
    )


def _snapshot_and_visible(store: VectorMemoryStore) -> tuple[dict, frozenset[str]]:
    """What ``_consolidate`` builds before the model call, reduced as it reduces it."""
    rows = _semantic_snapshot_in_pages(store)
    entries = [
        {"key": r["key"], "value_json": r["value_json"], "confidence": r["confidence"]}
        for r in rows
    ]
    _text, _omitted, visible, _reached = _newest_semantic_table(rows, entries, 65_536)
    snapshot = {
        r["key"]: {f: r[f] for f in ("value_json", "updated_at", "record_revision") if f in r}
        for r in rows
    }
    return snapshot, visible


def _delete_after(store: VectorMemoryStore, change, caplog) -> list[logging.LogRecord]:
    """Snapshot, let *change* land while the model "thinks", then write its delete."""
    assert store.set_semantic(KEY, "active", 0.9, source="consolidation:s0") is None
    snapshot, visible = _snapshot_and_visible(store)
    assert KEY in visible
    change(store)
    result = {"semantic": [{"key": KEY, "delete": True}]}
    with caplog.at_level(logging.INFO, logger=LOGGER):
        _consolidator(store)._write_structured_memory(
            result, "s1", store, snapshot=snapshot, visible_keys=visible
        )
    return [r for r in caplog.records if r.name == LOGGER]


def _another_pass_rewrote_it(store: VectorMemoryStore) -> None:
    assert store.set_semantic(KEY, "paused until Q3", 0.9, source="consolidation:s2") is None


def _the_owner_rewrote_it(store: VectorMemoryStore) -> None:
    assert store.set_semantic(KEY, "shipped", 1.0, source="user_explicit") is None


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        pytest.param(_another_pass_rewrote_it, "paused until Q3", id="another-session-pass"),
        pytest.param(_the_owner_rewrote_it, "shipped", id="owner-user-explicit"),
    ],
)
def test_a_value_changed_while_the_model_thought_is_kept(tmp_path, caplog, change, kept) -> None:
    store = _store(tmp_path)
    try:
        records = _delete_after(store, change, caplog)

        row = store.get_semantic(KEY)
        assert row is not None, (
            "consolidation deleted a value written after its snapshot: the model was "
            f"shown 'active' and never saw {kept!r}"
        )
        assert kept in row["value_json"]
        messages = [r.getMessage() for r in records]
        assert any(
            f"skipped delete of {KEY!r}" in m and "compare-and-delete no-op" in m for m in messages
        ), messages
        assert any(", 0 deleted," in m and ", 1 stale-skipped" in m for m in messages), messages
    finally:
        store.close()


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda store: None, id="unchanged"),
        pytest.param(
            lambda store: store.set_semantic(KEY, "active", 0.9, source="consolidation:s0"),
            id="same-value-re-saved",
        ),
    ],
)
def test_the_value_the_model_was_shown_still_deletes(tmp_path, caplog, change) -> None:
    store = _store(tmp_path)
    try:
        records = _delete_after(store, change, caplog)

        assert store.get_semantic(KEY) is None, "a delete of the shown value stands"
        messages = [r.getMessage() for r in records]
        assert any(", 1 deleted," in m and ", 0 stale-skipped" in m for m in messages), messages
    finally:
        store.close()


def test_a_key_already_gone_is_not_reported_as_a_skip(tmp_path, caplog) -> None:
    store = _store(tmp_path)
    try:
        records = _delete_after(store, lambda s: s.delete_semantic(KEY, "consolidation:s2"), caplog)

        assert store.get_semantic(KEY) is None
        messages = [r.getMessage() for r in records]
        assert not any(f"skipped delete of {KEY!r}" in m for m in messages), messages
    finally:
        store.close()


def test_a_delete_without_a_snapshot_stays_unconditional(tmp_path) -> None:
    store = _store(tmp_path)
    try:
        assert store.set_semantic("project.y.status", "active", 0.9, source="user_explicit") is None
        result = {"semantic": [{"key": "project.y.status", "delete": True}]}
        _consolidator(store)._write_structured_memory(result, "s1", store)
        assert store.get_semantic("project.y.status") is None
    finally:
        store.close()


def _write_with_delete(tmp_path, delete: object) -> str | None:
    """The stored value after the V1 writer reads one update item carrying *delete*."""
    store = _store(tmp_path)
    try:
        assert store.set_semantic(KEY, "active", 0.9, source="consolidation:s0") is None
        item = {"key": KEY, "value": "paused until Q3", "confidence": 0.9, "delete": delete}
        _consolidator(store)._write_structured_memory({"semantic": [item]}, "s1", store)
        row = store.get_semantic(KEY)
        return None if row is None else row["value_json"]
    finally:
        store.close()


@pytest.mark.parametrize("delete", [False, None, "false", " False "])
def test_a_delete_that_reads_as_false_applies_the_update(tmp_path, delete) -> None:
    assert _write_with_delete(tmp_path, delete) == '"paused until Q3"'


@pytest.mark.parametrize("delete", [True, "true", "TRUE"])
def test_a_delete_that_reads_as_true_deletes(tmp_path, delete) -> None:
    assert _write_with_delete(tmp_path, delete) is None


@pytest.mark.parametrize("delete", ["maybe", "", 1, 0, ["false"]])
def test_an_unreadable_delete_leaves_the_fact_as_it_was(tmp_path, delete) -> None:
    assert _write_with_delete(tmp_path, delete) == '"active"'
