"""A V2 recall whose question holds no topic word lists only what its evidence admits.

``recall`` ranks facts on the question's topic terms (``recall_terms``). A question
made only of function words or punctuation ("where were we?", "what did I tell
you?", "??") has none, so its term string is empty, and an empty term string is
the fact read's no-request path, which keeps every fact. Recall keeps a fact only
when its evidence admits it: a member preference, or a row its vector admits.
"""

from __future__ import annotations

import struct

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_stores
from kiro_crew.vector_memory import open_member_database


@pytest.fixture
def member_store(tmp_path, monkeypatch):
    root = tmp_path / "memory_stores"
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: root)
    directory = declare_v2_store(tmp_path, "member-alice")
    store = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
    )
    try:
        yield store
    finally:
        store.close()


def _facts(store):
    assert (
        store.set_semantic("project.billing", "Invoices run on the 3rd", 1.0, "user_explicit")
        is None
    )
    assert store.set_semantic("user.phone", "+1 555 0100", 1.0, "user_explicit") is None
    assert store.set_semantic("pref.tone", "short replies", 1.0, "user_explicit") is None


@pytest.mark.parametrize("query", ["where were we?", "What did I tell you?", "??"])
def test_termless_question_recalls_no_unrelated_fact(member_store, query):
    _facts(member_store)
    result = member_store.recall(query)
    keys = [fact["key"] for fact in result["retrieval"]["facts"]]
    # A member preference is always kept; no other fact has evidence for this question.
    assert keys == ["pref.tone"]
    assert "Invoices" not in result["semantic_context"]
    assert "555" not in result["semantic_context"]
    assert all(fact["retrieval"]["admitted"] for fact in result["retrieval"]["facts"])


def test_termless_question_keeps_a_fact_its_vector_admits(member_store):
    _facts(member_store)
    # The fact holds the question's own vector, so any cosine floor admits it.
    blob = struct.pack("2f", 1.0, 0.0)
    member_store.db.execute(
        f"UPDATE {member_store._sem_rel} SET embedding = ? WHERE key = ?",
        (blob, "project.billing"),
    )
    member_store.db.commit()
    member_store._invalidate_semantic_scoring("project.billing")
    member_store.embed_fn = lambda text, **_: [1.0, 0.0]
    result = member_store.recall("where were we?")
    reasons = {fact["key"]: fact["retrieval"]["reason"] for fact in result["retrieval"]["facts"]}
    assert reasons == {"pref.tone": "member_preference", "project.billing": "semantic_match"}
