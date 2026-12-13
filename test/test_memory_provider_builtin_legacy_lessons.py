"""Crew's own memory through the provider contract lists a legacy string lesson.

``learn_add`` once stored a lesson as the bare string ``"<rule>"`` or
``"<rule> — NOT: <clause>"``. The prompt still serves such a row as a rule and
``learn_list`` lists it, so ``BuiltinMemoryProvider.blocking_list`` lists it too, and
``get`` and ``delete`` reach the id it lists: a move or an export reads the store page
by page, and would otherwise end ``done`` without it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew.context import ContextBuilder
from kiro_crew.memory_provider import migration
from kiro_crew.memory_provider.builtin import BUILTIN
from kiro_crew.memory_provider.contract import ProviderScope
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key, open_member_database

SCOPE = ProviderScope("default", None, "persistent", "dashboard")
LEGACY = "Run the full test suite before every release tag."
RULE = "Pin the base image digest in every Dockerfile."
CLAUSE = "pinning only the tag"
MAPPED = "Use tabs in Makefiles."


@pytest.fixture(params=["v1", "v2"])
def store(request, tmp_path, monkeypatch):
    if request.param == "v1":
        vectors = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=4)
        vectors.init()
    else:
        from kiro_crew import memory_stores

        monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
        directory = declare_v2_store(tmp_path, "member-alice")
        vectors = open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=4
        )
    memory = SimpleNamespace(vector_store=vectors, markdown_snapshot=lambda: {})
    lessons = SimpleNamespace(load_all=lambda: [])
    monkeypatch.setattr(ContextBuilder, "get_memory_for", staticmethod(lambda **_k: memory))
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", staticmethod(lambda **_k: lessons))
    yield vectors
    vectors.close()


def _write_lessons(store) -> None:
    for key, value, source in (
        (_lesson_key(LEGACY), LEGACY, "user_explicit"),
        # The legacy in-band NOT-clause, keyed by its rule, so the split is certain.
        (_lesson_key(RULE), f"{RULE} — NOT: {CLAUSE}", "user_explicit"),
        (_lesson_key(MAPPED), {"rule": MAPPED}, "import"),
    ):
        assert store.set_semantic_if_absent(key, value, 1.0, source) == "imported"


def _listed() -> list:
    items, cursor = [], None
    while True:
        page = BUILTIN.blocking_list(SCOPE, cursor, None, None)
        items.extend(page.items)
        cursor = page.cursor
        if not cursor:
            return items


def test_every_served_lesson_is_listed_and_reachable_by_its_id(store) -> None:
    _write_lessons(store)
    served = store.get_lessons_context()
    assert all(rule in served for rule in (LEGACY, RULE, MAPPED))

    listed = {i.text: i for i in _listed()}
    assert set(listed) == {LEGACY, RULE, MAPPED}
    assert {i.kind for i in listed.values()} == {"rule"}
    assert listed[RULE].meta.get("negative") == CLAUSE
    assert "negative" not in listed[LEGACY].meta

    legacy_id = "lesson:" + _lesson_key(LEGACY)
    got = BUILTIN.blocking_get(SCOPE, legacy_id)
    assert got is not None and got.text == LEGACY
    assert BUILTIN.blocking_delete(SCOPE, legacy_id).outcome == "deleted"
    assert store.get_semantic(_lesson_key(LEGACY)) is None


def test_an_export_carries_every_stored_lesson(store) -> None:
    _write_lessons(store)

    async def export() -> list[str]:
        return [line async for line in migration.export_lines(BUILTIN, "builtin", SCOPE)]

    trailer = json.loads(asyncio.run(export())[-1])
    assert trailer["by_kind"] == {"rule": store.count_lessons()}


@pytest.mark.parametrize("store", ["v1"], indirect=True)
def test_a_lesson_row_that_does_not_decode_stays_unlisted(store) -> None:
    """The prompt and ``learn_list`` both skip such a row, so the provider does too."""
    key = _lesson_key(LEGACY)
    assert store.set_semantic_if_absent(key, LEGACY, 1.0, "user_explicit") == "imported"
    with store._db_lock, store.db:
        store.db.execute(
            "UPDATE semantic_memory SET value_json = ? WHERE key = ?", ("{not json", key)
        )
    assert BUILTIN.blocking_list(SCOPE, None, None, None).items == ()
    assert BUILTIN.blocking_get(SCOPE, "lesson:" + key) is None
