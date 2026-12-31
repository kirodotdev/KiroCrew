"""A ``legacy_tier`` claim keeps a lesson out of no merge a later run finds.

A ``legacy_tier`` proposal changes only a lesson's ``applies``, so when a near-copy
of a lesson arrives in a run after the one that listed the lesson's tier, Dreaming
still proposes the pair. Without that, a copy that skipped the write-time copy check
(for one, a row the store reconcile adopted with no history) was never proposed.
"""

from __future__ import annotations

import math

import pytest
from test_memory_dream import _SIG, _kinds, _lesson, _run

from kiro_crew import memory_dream as md
from kiro_crew.vector_memory import VectorMemoryStore

_A = [0.0, 1.0, 0.0, 0.0]
# Cosine 0.92 to _A: the uncertain band the model is asked about.
_B = [0.0, 0.92, 0.0, math.sqrt(1 - 0.92**2)]
# Cosine 0.91 to _A, also in the uncertain band.
_B2 = [0.0, 0.91, math.sqrt(1 - 0.91**2), 0.0]
# Cosine 0.97 to _A: a near copy code folds with no model call.
_C = [0.0, 0.97, 0.0, math.sqrt(1 - 0.97**2)]


@pytest.fixture
def store(tmp_path):
    opened = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=4)
    opened.init()
    opened.reconcile_embedding_space(_SIG)
    yield opened
    opened.close()


async def _same(_prompt):
    return {"same": True, "merged": "Prefer ripgrep for searching code"}


async def _different(_prompt):
    return {"same": False}


@pytest.mark.parametrize("copy_arrives_later", [False, True])
def test_an_uncertain_copy_of_a_tier_listed_lesson_is_still_asked_about(store, copy_arrives_later):
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=_A, applies="always")
    if copy_arrives_later:
        _run(store, merge=_same)
        assert _kinds(store) == {md.KIND_TIER: [["lesson.a"]]}
    _lesson(store, "b", "Use ripgrep for searching the code", vec=_B, applies="always")

    receipt = _run(store, merge=_same)

    assert receipt.model_calls == 1
    assert ["lesson.a", "lesson.b"] in _kinds(store)[md.KIND_UNCERTAIN]


def test_a_near_copy_of_a_tier_listed_lesson_is_still_folded(store):
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=_A, applies="always")
    _run(store)
    _lesson(store, "c", "Prefer ripgrep when searching code please", vec=_C, applies="always")

    _run(store)

    folds = _kinds(store).get(md.KIND_NEAR, []) + _kinds(store).get(md.KIND_EXACT, [])
    assert folds and set(folds[0]) == {"lesson.a", "lesson.c"}


def test_a_declined_pair_lists_the_tier_of_each_row_once(store):
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=_A, applies="always")
    _run(store, merge=_different)
    _lesson(store, "b", "Use ripgrep for searching the code", vec=_B, applies="always")

    receipt = _run(store, merge=_different)

    assert receipt.model_calls == 1
    assert sorted(_kinds(store)[md.KIND_TIER]) == [["lesson.a"], ["lesson.b"]]
    assert not receipt.refused


def test_a_row_in_a_merge_is_held_out_of_a_second_one(store):
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=_A, applies="always")
    _run(store, merge=_same)
    _lesson(store, "b", "Use ripgrep for searching the code", vec=_B, applies="always")
    _run(store, merge=_same)
    # A third copy, near both: lesson.a is now in a merge, so it is claimed again.
    _lesson(store, "d", "Prefer ripgrep when you search code", vec=_C, applies="always")

    _run(store, merge=_same)

    merged = [k for keys in _kinds(store).get(md.KIND_UNCERTAIN, []) for k in keys]
    merged += [k for keys in _kinds(store).get(md.KIND_NEAR, []) for k in keys]
    merged += [k for keys in _kinds(store).get(md.KIND_EXACT, []) for k in keys]
    assert merged.count("lesson.a") == 1


def test_a_tier_held_lesson_joins_one_merge_a_run_even_across_batches(store, monkeypatch):
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=_A, applies="always")
    _run(store, merge=_same)
    monkeypatch.setattr(md, "BATCH_ROWS", 1)  # each new copy lands in its own batch
    _lesson(store, "b", "Use ripgrep for searching the code", vec=_B, applies="always")
    _lesson(store, "e", "Use ripgrep to search the code base", vec=_B2, applies="always")

    receipt = _run(store, merge=_same)

    assert receipt.model_calls == 1
    assert _kinds(store)[md.KIND_UNCERTAIN] == [["lesson.a", "lesson.b"]]
    assert ["lesson.e"] in _kinds(store)[md.KIND_TIER]
    assert not receipt.refused


def test_declined_pair_keeps_tier_held_lesson_available_to_the_next_batch(store, monkeypatch):
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=_A, applies="always")
    _run(store)
    monkeypatch.setattr(md, "BATCH_ROWS", 1)
    _lesson(store, "b", "Use ripgrep to search the docs", vec=_B, applies="always")
    _lesson(store, "e", "Use ripgrep for searching the code base", vec=_B2, applies="always")

    async def merge(prompt):
        if "search the docs" in prompt:
            return await _different(prompt)
        return await _same(prompt)

    receipt = _run(store, merge=merge)

    assert receipt.model_calls == 2
    assert _kinds(store)[md.KIND_UNCERTAIN] == [["lesson.a", "lesson.e"]]
    assert not receipt.refused


def test_tier_held_names_only_rows_whose_every_open_proposal_is_a_tier_one():
    from kiro_crew.memory_dream_tier import tier_held

    listed = [
        {"kind": md.KIND_TIER, "keys": ["lesson.a"]},
        {"kind": md.KIND_TIER, "keys": ["lesson.b"]},
        {"kind": md.KIND_UNCERTAIN, "keys": ["lesson.b", "lesson.c"]},
        {"kind": md.KIND_STATE, "keys": ["project.x"]},
    ]

    assert tier_held(listed) == {"lesson.a"}
