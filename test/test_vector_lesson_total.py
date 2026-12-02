"""A vector memory store holds at most ``_MAX_LESSONS_TOTAL`` lessons, as ``lessons.jsonl`` does."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kiro_crew.learn import _MAX_LESSONS_TOTAL, Lesson, LessonStore
from kiro_crew.lesson_validation import (
    LESSON_APPLIES_ALWAYS,
    LESSON_APPLIES_ON_TOPIC,
    LESSON_REFUSED_AT_CAPACITY,
)
from kiro_crew.vector_memory import LessonWriteOutcome, VectorMemoryStore, _lesson_key

_EXTRA = 5
_ALPHABET = "abcdefghijklmnopqrstuvwxy"


def _word(n: int) -> str:
    letters = ""
    while True:
        n, digit = divmod(n, len(_ALPHABET))
        letters += _ALPHABET[digit]
        if n == 0:
            break
    return f"q{letters}z"


def _rules(count: int, start: int = 0) -> list[str]:
    """*count* rules sharing no word, so no dedup rule can merge two of them."""
    return [" ".join(_word(i * 6 + k) for k in range(6)) for i in range(start, start + count)]


def _active_lesson_rows(store: VectorMemoryStore) -> int:
    with store._db_lock:
        row = store.db.execute(
            "SELECT COUNT(*) FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
        ).fetchone()
    return int(row[0])


def _active_rules(store: VectorMemoryStore) -> set[str]:
    return {json.loads(row["value_json"])["rule"] for row in store.get_lessons()}


def _seed(store: VectorMemoryStore, tiers: list[str | None], start: int = 0) -> list[str]:
    """Store one lesson per tier, oldest first, with set creation stamps; return the rules."""
    rules = _rules(len(tiers), start)
    for index, (rule, tier) in enumerate(zip(rules, tiers)):
        value: dict[str, object] = {"rule": rule, "category": "knowledge", "negative": None}
        if tier:
            value["applies"] = tier
        key = _lesson_key(rule)
        assert store.set_semantic(key, value, 1.0, "user_explicit") is None
        with store._db_lock, store.db:
            store.db.execute(
                "UPDATE semantic_memory SET created_at = ? WHERE key = ?",
                (f"2026-01-01T00:00:00.{index:06d}+00:00", key),
            )
    return rules


@pytest.fixture(autouse=True)
def ticking_clock(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every write a strictly later stamp than ``_seed``'s, never a tie or the host clock."""
    from kiro_crew import vector_memory

    ticks = iter(range(100_000))
    _floor_monkeypatch.setattr(
        vector_memory, "_now_iso", lambda: f"2026-01-02T00:00:00.{next(ticks):06d}+00:00"
    )


@pytest.fixture
def store(tmp_path: Path):
    vector = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=32)
    vector.init()
    try:
        yield vector
    finally:
        vector.close()


@pytest.mark.parametrize("source", ["user_explicit", "consolidation"])
def test_vector_lesson_store_stays_within_the_lesson_total(
    store: VectorMemoryStore, source: str
) -> None:
    outcomes = [
        store.write_lesson(rule, "knowledge", source=source).outcome
        for rule in _rules(_MAX_LESSONS_TOTAL + _EXTRA)
    ]
    assert set(outcomes) == {LessonWriteOutcome.INSERTED}, "every rule is distinct"
    assert _active_lesson_rows(store) == _MAX_LESSONS_TOTAL
    assert store.count_lessons() == _MAX_LESSONS_TOTAL


def test_bot_store_stays_within_the_lesson_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from member_memory_helpers import declare_v2_store

    from kiro_crew import memory_stores
    from kiro_crew.vector_memory import open_member_database

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    bot = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=32
    )
    try:
        assert bot.algorithm_version == "v2"
        outcomes = [
            bot.write_lesson(rule, "knowledge").outcome
            for rule in _rules(_MAX_LESSONS_TOTAL + _EXTRA)
        ]
        assert set(outcomes) == {LessonWriteOutcome.INSERTED}, "every rule is distinct"
        assert bot.count_lessons() == _MAX_LESSONS_TOTAL
    finally:
        bot.close()


def test_file_lesson_store_control_stops_at_the_lesson_total(tmp_path: Path) -> None:
    lessons = LessonStore(base_dir=tmp_path)
    stamp = datetime.now(timezone.utc).isoformat()
    for rule in _rules(_MAX_LESSONS_TOTAL + _EXTRA):
        lessons.save(Lesson(ts=stamp, rule=rule, category="knowledge"))
    assert len(lessons.load_all()) == _MAX_LESSONS_TOTAL


def test_both_stores_evict_the_same_rows(store: VectorMemoryStore, tmp_path: Path) -> None:
    cycle = [LESSON_APPLIES_ALWAYS, None, LESSON_APPLIES_ON_TOPIC]
    tiers = [cycle[index % 3] for index in range(_MAX_LESSONS_TOTAL + 70)]
    rules = _rules(len(tiers))
    file_store = LessonStore(base_dir=tmp_path / "file")
    stamp = datetime.now(timezone.utc).isoformat()
    for rule, tier in zip(rules, tiers):
        file_store.save(Lesson(ts=stamp, rule=rule, category="knowledge", applies=tier))
        store.write_lesson(rule, "knowledge", applies=tier)
    kept = {lesson.rule for lesson in file_store.load_all()}
    assert len(kept) == _MAX_LESSONS_TOTAL
    assert _active_rules(store) == kept


def test_eviction_leaves_a_tombstone_and_an_audit_event(store: VectorMemoryStore) -> None:
    tiers: list[str | None] = [LESSON_APPLIES_ALWAYS] * 100 + [None] * 99
    tiers.insert(50, LESSON_APPLIES_ON_TOPIC)
    rules = _seed(store, tiers)
    evicted_key = _lesson_key(rules[50])

    result = store.write_lesson(_rules(1, start=500)[0], "knowledge")

    assert result.outcome is LessonWriteOutcome.INSERTED
    assert store.count_lessons() == _MAX_LESSONS_TOTAL
    with store._db_lock:
        tombstone = store.db.execute(
            "SELECT is_deleted FROM semantic_memory WHERE key = ?", (evicted_key,)
        ).fetchone()
        event = store.db.execute(
            "SELECT new_value FROM memory_events WHERE event_type = 'delete' AND memory_key = ?",
            (evicted_key,),
        ).fetchone()
    assert tombstone[0] == 1
    assert json.loads(event[0]) == {"superseded_by": result.key, "reason": "lesson_total"}


def test_a_write_every_stored_row_outranks_is_refused(store: VectorMemoryStore) -> None:
    rules = _seed(store, [LESSON_APPLIES_ALWAYS] * _MAX_LESSONS_TOTAL)
    finding = _rules(1, start=500)[0]

    result = store.write_lesson(finding, "knowledge", applies=LESSON_APPLIES_ON_TOPIC)

    assert result.outcome is LessonWriteOutcome.REFUSED
    assert result.reason == LESSON_REFUSED_AT_CAPACITY
    assert _active_rules(store) == set(rules)
    assert store.get_semantic(_lesson_key(finding)) is None


def test_an_enrich_at_the_total_evicts_nothing(store: VectorMemoryStore) -> None:
    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL)

    result = store.write_lesson(rules[0], "knowledge", negative="never on a weekend")

    assert result.outcome is LessonWriteOutcome.ENRICHED
    assert _active_rules(store) == set(rules)


def test_a_supersede_at_the_total_evicts_nothing_extra(store: VectorMemoryStore) -> None:
    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL)
    wider = f"{rules[-1]} qextraz"

    result = store.write_lesson(wider, "knowledge")

    assert result.outcome is LessonWriteOutcome.INSERTED
    assert len(result.superseded) == 1
    assert _active_rules(store) == set(rules[:-1]) | {wider}


def test_one_write_trims_a_large_store_and_logs_the_count(
    store: VectorMemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    rules = _seed(store, [None] * 2000)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        result = store.write_lesson(_rules(1, start=5000)[0], "knowledge")

    assert result.outcome is LessonWriteOutcome.INSERTED
    assert store.count_lessons() == _MAX_LESSONS_TOTAL
    assert _active_rules(store) == set(rules[-(_MAX_LESSONS_TOTAL - 1) :]) | {
        _rules(1, start=5000)[0]
    }
    assert any("evicted 1801 of 2001" in record.getMessage() for record in caplog.records)


def test_the_import_stops_at_the_lesson_total(store: VectorMemoryStore) -> None:
    from kiro_crew.onboarding_import import _write_instruction
    from kiro_crew.onboarding_scan import _Item

    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL)
    item = _Item("source", "instructions", "rule", {"rule": _rules(1, start=500)[0]})

    assert _write_instruction(item, None, store).status == "rejected"
    assert _active_rules(store) == set(rules)


def test_a_bot_store_consolidation_holds_the_lesson_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from member_memory_helpers import declare_v2_store

    from kiro_crew import memory_stores
    from kiro_crew.vector_memory import open_member_database

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    bot = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=32
    )
    try:
        for rule in _rules(_MAX_LESSONS_TOTAL):
            bot.write_lesson(rule, "knowledge")
        new = _rules(3, start=500)
        receipt = bot.apply_consolidation(
            source_id="span-1",
            session_key="chat:alice",
            source_total=0,
            snapshot={},
            messages=[],
            result={"lessons": [{"rule": rule} for rule in new]},
        )
        assert receipt["lessons"] == 3
        assert bot.count_lessons() == _MAX_LESSONS_TOTAL
        assert set(new) <= _active_rules(bot)
    finally:
        bot.close()


def test_an_enrich_on_a_store_past_the_total_trims_it(store: VectorMemoryStore) -> None:
    rules = _seed(store, [None] * (_MAX_LESSONS_TOTAL + 10))

    result = store.write_lesson(rules[-1], "knowledge", negative="never on a weekend")

    assert result.outcome is LessonWriteOutcome.ENRICHED
    assert _active_rules(store) == set(rules[10:])


def test_the_absent_only_writer_refuses_a_new_lesson_at_the_total(
    store: VectorMemoryStore,
) -> None:
    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL)
    new = _rules(1, start=500)[0]
    value = {"rule": new, "category": "knowledge", "negative": None}

    assert store.set_semantic_if_absent(_lesson_key(new), value, 1.0, "import") == "rejected"
    assert _active_rules(store) == set(rules)
    assert store.set_semantic_if_absent("project.codename", "aurora", 1.0, "import") == "imported"


def test_an_eviction_that_loses_its_compare_is_retried(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL)
    real = store.delete_semantic
    lost: list[str] = []

    def lose_the_first(key: str, source: str, **kwargs: object) -> bool:
        if not lost and kwargs.get("supersede_reason") == "lesson_total":
            lost.append(key)
            return False
        return real(key, source, **kwargs)

    monkeypatch.setattr(store, "delete_semantic", lose_the_first)
    new = _rules(1, start=500)[0]

    assert store.write_lesson(new, "knowledge").outcome is LessonWriteOutcome.INSERTED
    assert lost == [_lesson_key(rules[0])]
    assert _active_rules(store) == set(rules[1:]) | {new}


def test_an_enrich_of_the_oldest_row_past_the_total_keeps_it(store: VectorMemoryStore) -> None:
    rules = _seed(store, [None] * (_MAX_LESSONS_TOTAL + 1))

    result = store.write_lesson(rules[0], "knowledge", negative="never on a weekend")

    assert result.outcome is LessonWriteOutcome.ENRICHED
    assert _active_rules(store) == set(rules) - {rules[1]}


def test_overlapping_evictions_never_take_the_store_below_the_total(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.vector_memory_runtime import lesson_total

    tiers: list[str | None] = [LESSON_APPLIES_ON_TOPIC] + [LESSON_APPLIES_ALWAYS] * 199
    rules = _seed(store, tiers + [LESSON_APPLIES_ON_TOPIC, LESSON_APPLIES_ALWAYS])
    first, second = _lesson_key(rules[-2]), _lesson_key(rules[-1])
    stale = lesson_total._rows_oldest_first(store)
    # Both passes rank the snapshot they read before either one evicted.
    monkeypatch.setattr(lesson_total, "_rows_oldest_first", lambda _store: list(stale))
    monkeypatch.setattr(lesson_total, "live_lesson_count", lambda _store: len(stale))

    lesson_total.hold(store, "user_explicit", written=first)
    lesson_total.hold(store, "user_explicit", written=second)

    assert store.count_lessons() == _MAX_LESSONS_TOTAL


@pytest.mark.parametrize("bot", [False, True])
def test_a_re_added_rule_ranks_as_the_newest_row(
    store: VectorMemoryStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bot: bool,
) -> None:
    target = store
    if bot:
        from member_memory_helpers import declare_v2_store

        from kiro_crew import memory_stores
        from kiro_crew.vector_memory import open_member_database

        monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
        directory = declare_v2_store(tmp_path, "member-alice")
        target = open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=32
        )
    try:
        rules = _rules(_MAX_LESSONS_TOTAL)
        for rule in rules:
            target.write_lesson(rule, "knowledge", applies=LESSON_APPLIES_ON_TOPIC)
        assert target.delete_lesson(rules[0], exact=True)
        target.write_lesson(rules[0], "knowledge", applies=LESSON_APPLIES_ON_TOPIC)
        new = _rules(1, start=500)[0]

        target.write_lesson(new, "knowledge", applies=LESSON_APPLIES_ON_TOPIC)

        assert _active_rules(target) == set(rules) - {rules[1]} | {new}
    finally:
        if bot:
            target.close()


def test_a_consolidation_finding_never_displaces_a_standing_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from member_memory_helpers import declare_v2_store

    from kiro_crew import memory_stores
    from kiro_crew.vector_memory import open_member_database

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    bot = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=32
    )
    try:
        rules = _rules(_MAX_LESSONS_TOTAL)
        for rule in rules:
            bot.write_lesson(rule, "knowledge", applies=LESSON_APPLIES_ALWAYS)
        finding = _rules(1, start=500)[0]
        receipt = bot.apply_consolidation(
            source_id="span-1",
            session_key="chat:alice",
            source_total=0,
            snapshot={},
            messages=[],
            result={"lessons": [{"rule": finding, "applies": LESSON_APPLIES_ON_TOPIC}]},
        )
        assert receipt["lessons"] == 0
        assert _active_rules(bot) == set(rules)
    finally:
        bot.close()
