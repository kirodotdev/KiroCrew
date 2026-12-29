"""Crew's own memory through the provider contract: ``revisions`` lists changes the row took.

An inferred deletion (``propose_semantic_delete``, history consolidation's forget) is
filed in ``memory_revisions`` as a ``conflict`` proposal for review and leaves the row
live. ``BuiltinMemoryProvider.blocking_revisions`` does not report it as a revision:
the item history route and an export with ``include=revisions`` would show a
``forget`` of a fact that was never forgotten, under the revision number the fact
still has.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew.context import ContextBuilder
from kiro_crew.memory_provider.builtin import BUILTIN
from kiro_crew.memory_provider.contract import NewItem, ProviderScope
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

SCOPE = ProviderScope("default", None, "persistent", "dashboard")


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


def _history(item_id: str) -> list[tuple[int, str]]:
    return [(r.revision, r.op) for r in BUILTIN.blocking_revisions(SCOPE, item_id)]


def test_a_proposed_forget_is_not_listed_as_a_revision(store) -> None:
    written = BUILTIN.blocking_put(SCOPE, NewItem(kind="fact", text="PST", title="user.tz"), "k")
    assert written.outcome == "inserted" and written.id == "fact:user.tz"
    # Two consolidation passes each infer the fact is gone; review decides.
    assert store.propose_semantic_delete("user.tz", "consolidation")
    assert store.propose_semantic_delete("user.tz", "consolidation-2")
    assert store.get_semantic("user.tz") is not None
    assert _history(written.id) == [(1, "create")]

    assert store.set_semantic("user.tz", "CET", 1.0, "user_explicit") is None
    # Newest first, one entry per revision the fact took.
    assert _history(written.id) == [(2, "update"), (1, "create")]


def test_a_proposed_forget_of_a_lesson_is_not_listed_as_a_revision(store) -> None:
    written = BUILTIN.blocking_put(
        SCOPE, NewItem(kind="rule", text="Always run the linter before pushing."), "k"
    )
    assert written.outcome == "inserted" and written.id
    key = written.id.split(":", 1)[1]
    assert store.propose_semantic_delete(key, "consolidation")
    assert store.get_semantic(key) is not None
    assert _history(written.id) == [(1, "create")]
