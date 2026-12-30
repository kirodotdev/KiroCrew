"""``recall_once``'s ``fit`` stops building evidence once the budget is spent.

A V1 store hands ``fit`` every fact that matches, ranked. Building a row's evidence
decodes and re-encodes its value, so building it for every fact past the budget made
each recall cost tens of thousands of builds on a large store, under the interpreter
lock every turn's context build needs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import memory_recall
from kiro_crew.vector_memory import VectorMemoryStore

QUERY = "where do we deploy the signer"
FACTS = 400


@pytest.fixture
def store(tmp_path: Path, opened) -> VectorMemoryStore:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db"))
    store.init()
    for i in range(FACTS):
        store.set_semantic(
            f"project.signer.deploy_{i:03d}",
            f"we deploy the signer to stage {i} through the release pipeline",
            0.9,
            "test",
        )
    return store


def _counting_builds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    builds = [0]
    build = memory_recall.recall_evidence

    def counted(row: dict, snippet: str, *, episodic: bool) -> dict:
        if not episodic:
            builds[0] += 1
        return build(row, snippet, episodic=episodic)

    monkeypatch.setattr(memory_recall, "recall_evidence", counted)
    return builds


def test_a_spent_budget_builds_no_more_fact_evidence(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    builds = _counting_builds(monkeypatch)

    result = store.recall(QUERY, cap=3000)

    facts = result["retrieval"]["facts"]
    assert facts, "every fact matches the question, so some must be selected"
    assert len(facts) < FACTS
    assert result["total_chars"] <= 3000
    # A cut row is built twice; nothing past the last selected row is built at all.
    assert builds[0] <= len(facts) + 2


def test_the_largest_cap_builds_a_count_set_by_the_budget_not_the_store(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    builds = _counting_builds(monkeypatch)

    result = store.recall(QUERY, cap=12000)

    facts = result["retrieval"]["facts"]
    assert facts
    # Rows near the end of the budget may still be built and then not fit, but
    # their number depends on the budget's last few characters, never on how many
    # facts the store holds.
    assert builds[0] < FACTS // 4
