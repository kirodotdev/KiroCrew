"""V2 recall ranks the query word few rows hold above words most rows share."""

from __future__ import annotations

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_stores, memory_v2
from kiro_crew.vector_memory import open_member_database

QUESTION = "What bug did zed42 report on Slack and how was it fixed?"
OTHERS = ("bob", "carol", "dan", "erin")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    v2 = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
    )
    try:
        yield v2
    finally:
        v2.close()


def test_term_weights_favour_the_rare_term():
    weights = memory_v2.term_weights(
        ["bug", "zed42"], [["bug"], ["bug"], ["bug"], ["bug", "zed42"]]
    )
    assert weights["zed42"] > weights["bug"] > 0
    assert memory_v2.weighted_coverage(weights, ["zed42"]) > 0.5
    assert memory_v2.weighted_coverage(weights, ["bug"]) < 0.5
    assert memory_v2.weighted_coverage({}, ["bug"]) == 0.0


def test_fact_naming_the_person_outranks_facts_sharing_common_words(store):
    for name in OTHERS:
        value = f"{name} filed a bug report from Slack, fixed by a restart"
        assert store.set_semantic(f"user.{name}", value, 1.0, "user_explicit") is None
    value = "login loop bug, fixed by clearing cookies"
    assert store.set_semantic("user.zed42", value, 1.0, "user_explicit") is None

    facts = store.recall(QUESTION)["retrieval"]["facts"]

    assert facts[0]["key"] == "user.zed42"
    top = facts[0]["retrieval"]
    assert "zed42" in top["matched_terms"]
    assert top["query_coverage"] < facts[1]["retrieval"]["query_coverage"]
    assert top["weighted_coverage"] > facts[1]["retrieval"]["weighted_coverage"]


def test_episode_naming_the_person_outranks_episodes_sharing_common_words(store):
    for name in OTHERS:
        text = f"{name} filed a bug report from Slack, fixed by a restart."
        assert store.write_episodic(text, defer_embedding=True)
    target = "zed42 hit a login loop bug, fixed by clearing cookies."
    assert store.write_episodic(target, defer_embedding=True)

    results = store.search_episodic(query_text=QUESTION, relevance_filter=True, mmr=False)

    assert results[0]["text"] == target
    assert (
        results[0]["retrieval"]["weighted_coverage"] > results[1]["retrieval"]["weighted_coverage"]
    )
