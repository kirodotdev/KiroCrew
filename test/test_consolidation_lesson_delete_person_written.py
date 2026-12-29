"""History consolidation must not retire a lesson a person saved on a model's guess.

The background contradiction sweep skips a lesson whose writer is a person
(``user_explicit``) or unknown, whatever its tier. History consolidation is the
sibling model-judged deletion path: its delete site refuses a standing
(``always`` or unstated) lesson but reads only the tier, so a lesson a person saved
as an ``on_topic`` finding (through ``kirocrew learn add --applies on_topic``, an
agent's ``learn_add`` on the person's behalf, or the re-tier route) is tombstoned when the
model lists its key under ``"delete": true``. These tests pin the same writer rule
at that site.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock

import pytest

from kiro_crew.history import HistoryConsolidator
from kiro_crew.lesson_validation import LESSON_APPLIES_ALWAYS, LESSON_APPLIES_ON_TOPIC
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key


def _store(tmp_path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    return store


def _consolidator(store: VectorMemoryStore) -> HistoryConsolidator:
    return HistoryConsolidator(
        log=MagicMock(), memory=MagicMock(), vector_store=store, migrated=True
    )


def _delete(store: VectorMemoryStore, key: str) -> None:
    _consolidator(store)._write_structured_memory(
        {"semantic": [{"key": key, "delete": True}]}, key="s1"
    )


def _alive(store: VectorMemoryStore, key: str) -> bool:
    return store.get_semantic(key) is not None


def _set_source(store: VectorMemoryStore, key: str, source: str) -> None:
    with store._db_lock, store.db:
        store.db.execute("UPDATE semantic_memory SET source = ? WHERE key = ?", (source, key))


def test_a_finding_a_person_saved_survives_a_consolidation_delete(tmp_path) -> None:
    """The way the CLI and an agent's ``learn_add`` store a finding: ``user_explicit``."""
    store = _store(tmp_path)
    try:
        rule = "in repo foo the flaky timing test needs a wider bound"
        assert store.write_lesson(
            rule, "knowledge", source="user_explicit", applies=LESSON_APPLIES_ON_TOPIC
        )
        key = _lesson_key(rule)
        assert _alive(store, key), "precondition: the finding is stored"

        _delete(store, key)

        assert _alive(store, key), "a model's guess must not retire a lesson a person saved"
    finally:
        store.close()


def test_a_standing_rule_a_person_moved_to_on_topic_survives(tmp_path) -> None:
    """The re-tier route (``PATCH /api/lessons``) rewrites the row in place and keeps its writer."""
    store = _store(tmp_path)
    try:
        rule = "squash fork PRs to one commit"
        assert store.write_lesson(
            rule, "preference", source="user_explicit", applies=LESSON_APPLIES_ALWAYS
        )
        key = _lesson_key(rule)
        assert (
            store.update_lesson_applies(
                rule, current=LESSON_APPLIES_ALWAYS, applies=LESSON_APPLIES_ON_TOPIC
            )
            == "updated"
        )

        _delete(store, key)

        assert _alive(store, key), "the tier the person chose does not make it the model's"
    finally:
        store.close()


def test_a_finding_with_no_recorded_writer_survives(tmp_path) -> None:
    """An unknown writer (the column is NOT NULL, so the empty string) is the protected side."""
    store = _store(tmp_path)
    try:
        rule = "the staging bucket is named after the team"
        assert store.write_lesson(
            rule, "knowledge", source="user_explicit", applies=LESSON_APPLIES_ON_TOPIC
        )
        key = _lesson_key(rule)
        _set_source(store, key, "")

        _delete(store, key)

        assert _alive(store, key)
    finally:
        store.close()


@pytest.mark.parametrize("source", ["consolidation", "agent_learn_add"])
def test_a_finding_an_automatic_writer_stored_is_still_deleted(tmp_path, source) -> None:
    """The rule narrows what a guess may retire; it removes none of the old reach."""
    store = _store(tmp_path)
    try:
        rule = "in repo foo the flaky timing test needs a wider bound"
        assert store.write_lesson(rule, "knowledge", source=source, applies=LESSON_APPLIES_ON_TOPIC)
        key = _lesson_key(rule)

        _delete(store, key)

        assert not _alive(store, key)
    finally:
        store.close()


def test_a_writer_change_between_the_check_and_the_delete_is_not_deleted(
    tmp_path, monkeypatch
) -> None:
    """The delete re-checks the writer in its own UPDATE, as the sweep's does.

    The guard reads an automatic writer; by the delete a person has saved the same
    body (a re-add that changes only the writer), so the body compare alone passes.
    """
    store = _store(tmp_path)
    try:
        rule = "in repo foo the flaky timing test needs a wider bound"
        assert store.write_lesson(
            rule, "knowledge", source="user_explicit", applies=LESSON_APPLIES_ON_TOPIC
        )
        key = _lesson_key(rule)
        real_get_semantic = store.get_semantic

        def _stale_read(k):
            row = real_get_semantic(k)
            if isinstance(row, dict) and k == key:
                row = dict(row, source="consolidation")
            return row

        monkeypatch.setattr(store, "get_semantic", _stale_read)

        _delete(store, key)

        assert real_get_semantic(key) is not None
    finally:
        store.close()


def test_a_fact_a_person_saved_is_still_deleted_as_before(tmp_path) -> None:
    """Facts are out of scope: the rule is about lessons (``test_consolidation_lesson_delete_guard``)."""
    store = _store(tmp_path)
    try:
        store.set_semantic("project.status", "active", 0.9, source="user_explicit")

        _delete(store, "project.status")

        assert not _alive(store, "project.status")
    finally:
        store.close()


def test_the_refusal_is_logged_apart_from_a_tier_refusal(tmp_path, caplog) -> None:
    store = _store(tmp_path)
    try:
        rule = "in repo foo the flaky timing test needs a wider bound"
        assert store.write_lesson(
            rule, "knowledge", source="user_explicit", applies=LESSON_APPLIES_ON_TOPIC
        )
        key = _lesson_key(rule)

        with caplog.at_level(logging.INFO, logger="kiro_crew.history"):
            _delete(store, key)

        assert "a person saved it" in caplog.text
        assert "1 protected (standing or person-saved)" in caplog.text
        assert json.loads(store.get_semantic(key)["value_json"])["rule"] == rule
    finally:
        store.close()
