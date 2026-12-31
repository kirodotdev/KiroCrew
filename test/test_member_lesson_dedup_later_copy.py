"""A lesson written after a queued new row does not hide the older stored rule it copies.

``memory_lesson_dedup._resolve_pending`` folds the stored lessons among themselves
(person-taught first, then newest) and compares a pending row with one row per
group: the first, in that order, written before the pending row. A later copy that
leads its group gives way to the older row it folded, and, since that copy comes
before the pending near-copy in leader order, the near-copy is retired under
``enforce``. A group led by an older inferred lesson keeps the near-copy. Counts
rows, log counters and the leader each fold chose, never time.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import injection_receipts
from kiro_crew import memory_lesson_dedup as mld
from kiro_crew.vector_memory import open_member_database

_T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
_SIG = "test-space"

RULE = "Run the linter before every commit"
RULE_CASE = "run the  LINTER before every commit"  # a textual copy of RULE
RULE_NEAR = "Execute lint checks prior to committing"  # a near copy (cosine 0.995)


def _vec(angle: float) -> list[float]:
    return [math.cos(angle), math.sin(angle), 0.0, 0.0]


@pytest.fixture
def store(tmp_path, monkeypatch):
    from kiro_crew import memory_stores, vector_memory

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    monkeypatch.setattr(injection_receipts, "_receipt_dir", lambda: tmp_path / "receipts")
    monkeypatch.setattr(mld, "automatic_writes_off", lambda: False)
    # Strictly increasing write stamps, so "written before" never rests on the clock.
    ticks = iter(range(1, 1_000_000))
    monkeypatch.setattr(
        vector_memory, "_now_iso", lambda: (_T0 + timedelta(microseconds=next(ticks))).isoformat()
    )
    directory = declare_v2_store(tmp_path, "member-alice")
    opened = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=4
    )
    opened.reconcile_embedding_space(_SIG)
    opened.embed_fn = {RULE: _vec(0), RULE_CASE: _vec(0), RULE_NEAR: _vec(0.1)}.get
    yield opened
    opened.close()


def _consolidate(store, rule: str, *, mode: str, n: int) -> None:
    store.apply_consolidation(
        source_id=f"src-{n}",
        session_key=f"s{n}",
        source_total=1,
        result={"lessons": [{"rule": rule}]},
        snapshot={},
        messages=[{"role": "user", "content": "hi"}],
        lesson_dedup_mode=mode,
    )


def _live_rules(store) -> list[str]:
    with store._db_lock:
        rows = store.db.execute(
            "SELECT value_json FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
        ).fetchall()
    return sorted(json.loads(r[0])["rule"] for r in rows)


def _vector_folds(store, mode: str) -> int:
    with store._db_lock:
        rows = store.db.execute(
            "SELECT value FROM memory_meta WHERE key GLOB ?", (mld.COUNTS_PREFIX + "*",)
        ).fetchall()
    return sum(json.loads(r[0]).get(mode, {}).get("vector_folds", 0) for r in rows)


def _spy_leaders(monkeypatch) -> list[str]:
    """The rule of each leader the vector step finds, in order."""
    found: list[str] = []
    real = mld.leader_of

    def spy(candidate, leaders):
        leader = real(candidate, leaders)
        if leader is not None and candidate.vector is not None:
            found.append(leader.text)
        return leader

    monkeypatch.setattr(mld, "leader_of", spy)
    return found


def _stored_rule_then_queued_near_copy(store, monkeypatch, mode: str) -> None:
    monkeypatch.setattr(mld, "configured_mode", lambda: mode)
    _consolidate(store, RULE, mode="off", n=1)
    store.backfill_missing_embeddings(pace=False)  # RULE is stored with its vector
    _consolidate(store, RULE_NEAR, mode=mode, n=2)  # queued, waiting for its vector


def test_enforce_retires_into_the_older_rule_after_a_later_textual_copy(store, monkeypatch):
    _stored_rule_then_queued_near_copy(store, monkeypatch, "enforce")
    # A textual copy written while the flag was off lands before the sweep runs.
    _consolidate(store, RULE_CASE, mode="off", n=3)
    leaders = _spy_leaders(monkeypatch)
    store.backfill_missing_embeddings(pace=False)
    # RULE_NEAR is retired into RULE, not into the later copy: one vector fold.
    assert _vector_folds(store, "enforce") == 1
    assert leaders == [RULE]
    assert _live_rules(store) == sorted([RULE, RULE_CASE])


@pytest.mark.parametrize("source", ["user_explicit", "agent"])
def test_enforce_retires_a_near_copy_after_a_later_learned_copy(store, monkeypatch, source):
    _stored_rule_then_queued_near_copy(store, monkeypatch, "enforce")
    # A learn_add of the same rule lands after the consolidation, before the sweep.
    store.write_lesson(RULE_CASE, source=source)
    store.backfill_missing_embeddings(pace=False)
    assert RULE_NEAR not in _live_rules(store)
    assert _vector_folds(store, "enforce") == 1
    # The rows a person or the Bot wrote are untouched.
    assert _live_rules(store) == sorted([RULE, RULE_CASE])


@pytest.mark.parametrize("source", ["user_explicit", "agent"])
def test_a_later_copy_near_only_in_meaning_does_not_hand_its_group_to_the_older_rule(
    store, monkeypatch, source
):
    # The paraphrase matches RULE (cosine 0.955) but not RULE_NEAR (0.921), and
    # its text differs from RULE's once normalized.
    paraphrase = "Lint the code before you commit"
    vectors = {RULE: _vec(0), RULE_NEAR: _vec(0.1), paraphrase: _vec(-0.3)}
    monkeypatch.setattr(store, "embed_fn", vectors.get)
    _stored_rule_then_queued_near_copy(store, monkeypatch, "enforce")
    store.write_lesson(paraphrase, source=source)
    store.backfill_missing_embeddings(pace=False)
    # The paraphrase leads RULE's group; RULE_NEAR was never compared with it as
    # the same item, so it is not folded through RULE into that group.
    assert _vector_folds(store, "enforce") == 0
    assert _live_rules(store) == sorted([RULE, RULE_NEAR, paraphrase])


def test_a_copy_stamped_at_the_same_instant_as_the_new_row_retires_nothing(store, monkeypatch):
    from kiro_crew import vector_memory

    _stored_rule_then_queued_near_copy(store, monkeypatch, "enforce")
    with store._db_lock:
        born = next(
            r[1]
            for r in store.db.execute(
                "SELECT value_json, created_at FROM semantic_memory WHERE key LIKE 'lesson.%'"
            )
            if json.loads(r[0])["rule"] == RULE_NEAR
        )
    # The Bot's copy of RULE lands at the near-copy's own instant and leads RULE's group.
    with monkeypatch.context() as tied:
        tied.setattr(vector_memory, "_now_iso", lambda: born)
        store.write_lesson(RULE_CASE, source="agent")
    store.backfill_missing_embeddings(pace=False)
    # The tied leader ends the group's offer, so RULE behind it is never compared.
    assert _vector_folds(store, "enforce") == 0
    assert _live_rules(store) == sorted([RULE, RULE_CASE, RULE_NEAR])


def test_with_no_later_copy_the_newest_older_row_still_leads(store, monkeypatch):
    monkeypatch.setattr(mld, "configured_mode", lambda: "enforce")
    _consolidate(store, RULE, mode="off", n=1)
    _consolidate(store, RULE_CASE, mode="off", n=2)  # an older copy, written before the sweep
    store.backfill_missing_embeddings(pace=False)
    _consolidate(store, RULE_NEAR, mode="enforce", n=3)
    leaders = _spy_leaders(monkeypatch)
    store.backfill_missing_embeddings(pace=False)
    # Every stored row predates the near-copy, so the group's leader is the newest one.
    assert leaders == [RULE_CASE]
    # That leader is an older inferred lesson, so the near-copy is kept.
    assert _vector_folds(store, "enforce") == 0
    assert RULE_NEAR in _live_rules(store)


def test_a_new_row_is_checked_against_an_older_new_row_of_the_same_sweep(store, monkeypatch):
    monkeypatch.setattr(mld, "configured_mode", lambda: "enforce")
    _consolidate(store, RULE, mode="enforce", n=1)
    _consolidate(store, RULE_NEAR, mode="enforce", n=2)
    # Both rows wait for their vectors; one sweep checks them oldest first.
    with store._db_lock:
        pending = mld._kind_log._loads_list(mld._kind_log._read(store.db, mld.PENDING_KEY))
    assert len(pending) == 2
    leaders = _spy_leaders(monkeypatch)
    store.backfill_missing_embeddings(pace=False)
    # RULE_NEAR matches RULE, the older new row, and is kept as the newer one.
    assert leaders == [RULE]
    assert _live_rules(store) == sorted([RULE, RULE_NEAR])
    assert _vector_folds(store, "enforce") == 0
