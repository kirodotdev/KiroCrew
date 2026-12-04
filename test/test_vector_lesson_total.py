"""A vector memory store holds at most ``_MAX_LESSONS_TOTAL`` lessons, as ``lessons.jsonl`` does."""

from __future__ import annotations

import json
import logging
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
#: An automated writer's source: the rows eviction may remove.
_AUTO = "consolidation"
#: A fixed ``lessons.jsonl`` stamp, never the host clock.
_STAMP = "2026-01-01T00:00:00+00:00"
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


def _seed(
    store: VectorMemoryStore, tiers: list[str | None], start: int = 0, source: str = _AUTO
) -> list[str]:
    """Store one lesson per tier, oldest first, with set creation stamps; return the rules."""
    rules = _rules(len(tiers), start)
    for index, (rule, tier) in enumerate(zip(rules, tiers)):
        value: dict[str, object] = {"rule": rule, "category": "knowledge", "negative": None}
        if tier:
            value["applies"] = tier
        key = _lesson_key(rule)
        assert store.set_semantic(key, value, 1.0, source) is None
        with store._db_lock, store.db:
            store.db.execute(
                f"UPDATE {store._sem_rel} SET created_at = ? WHERE key = ?",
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


def test_vector_lesson_store_stays_within_the_lesson_total(store: VectorMemoryStore) -> None:
    outcomes = [
        store.write_lesson(rule, "knowledge", source=_AUTO).outcome
        for rule in _rules(_MAX_LESSONS_TOTAL + _EXTRA)
    ]
    assert set(outcomes) == {LessonWriteOutcome.INSERTED}, "every rule is distinct"
    assert _active_lesson_rows(store) == _MAX_LESSONS_TOTAL
    assert store.count_lessons() == _MAX_LESSONS_TOTAL


@pytest.mark.parametrize("protected", ["user_explicit", "user_seed", "migration", "import", ""])
def test_an_automated_write_never_evicts_a_row_a_person_wrote(
    store: VectorMemoryStore, protected: str, caplog: pytest.LogCaptureFixture
) -> None:
    rules = _seed(store, [LESSON_APPLIES_ON_TOPIC] * _MAX_LESSONS_TOTAL, source=protected)
    new = _rules(1, start=500)[0]

    with caplog.at_level(logging.INFO, logger="kiro_crew.vector_memory"):
        result = store.write_lesson(new, "knowledge", source=_AUTO, applies=LESSON_APPLIES_ALWAYS)

    # No row may be evicted, so the write lands and the store passes the total.
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert _active_rules(store) == set(rules) | {new}
    assert any("none may be evicted" in record.getMessage() for record in caplog.records)
    with store._db_lock:
        tombstones = store.db.execute(
            "SELECT COUNT(*) FROM semantic_memory WHERE is_deleted = 1 AND key LIKE 'lesson.%'"
        ).fetchone()
    assert tombstones[0] == 0


def test_a_persons_write_lands_and_evicts_only_an_automated_row(
    store: VectorMemoryStore,
) -> None:
    people = _seed(store, [LESSON_APPLIES_ON_TOPIC] * 150, source="user_explicit")
    automated = _seed(store, [LESSON_APPLIES_ALWAYS] * 50, start=150)
    new = _rules(1, start=500)[0]

    assert store.write_lesson(new, "knowledge").outcome is LessonWriteOutcome.INSERTED

    assert _active_rules(store) == set(people) | set(automated[1:]) | {new}


def test_a_persons_write_lands_when_every_row_is_protected(store: VectorMemoryStore) -> None:
    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL, source="user_explicit")
    new = _rules(1, start=500)[0]

    assert store.write_lesson(new, "knowledge").outcome is LessonWriteOutcome.INSERTED

    assert _active_rules(store) == set(rules) | {new}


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
            bot.write_lesson(rule, "knowledge", source=_AUTO).outcome
            for rule in _rules(_MAX_LESSONS_TOTAL + _EXTRA)
        ]
        assert set(outcomes) == {LessonWriteOutcome.INSERTED}, "every rule is distinct"
        assert bot.count_lessons() == _MAX_LESSONS_TOTAL
    finally:
        bot.close()


def test_file_lesson_store_control_stops_at_the_lesson_total(tmp_path: Path) -> None:
    lessons = LessonStore(base_dir=tmp_path)
    stamp = _STAMP
    for rule in _rules(_MAX_LESSONS_TOTAL + _EXTRA):
        lessons.save(Lesson(ts=stamp, rule=rule, category="knowledge"))
    assert len(lessons.load_all()) == _MAX_LESSONS_TOTAL


def test_both_stores_evict_the_same_rows(store: VectorMemoryStore, tmp_path: Path) -> None:
    cycle = [LESSON_APPLIES_ALWAYS, None, LESSON_APPLIES_ON_TOPIC]
    tiers = [cycle[index % 3] for index in range(_MAX_LESSONS_TOTAL + 70)]
    rules = _rules(len(tiers))
    file_store = LessonStore(base_dir=tmp_path / "file")
    stamp = _STAMP
    for rule, tier in zip(rules, tiers):
        file_store.save(Lesson(ts=stamp, rule=rule, category="knowledge", applies=tier))
        store.write_lesson(rule, "knowledge", source=_AUTO, applies=tier)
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

    result = store.write_lesson(finding, "knowledge", source=_AUTO, applies=LESSON_APPLIES_ON_TOPIC)

    assert result.outcome is LessonWriteOutcome.REFUSED
    assert result.reason == LESSON_REFUSED_AT_CAPACITY
    assert _active_rules(store) == set(rules)
    assert store.get_semantic(_lesson_key(finding)) is None


def test_an_enrich_at_the_total_evicts_nothing(store: VectorMemoryStore) -> None:
    rules = _seed(store, [None] * _MAX_LESSONS_TOTAL)

    result = store.write_lesson(rules[0], "knowledge", negative="never on a weekend")

    assert result.outcome is LessonWriteOutcome.ENRICHED
    assert _active_rules(store) == set(rules)


@pytest.mark.parametrize("stored", [_MAX_LESSONS_TOTAL, _MAX_LESSONS_TOTAL + 10])
def test_a_supersede_at_the_total_evicts_nothing_extra(
    store: VectorMemoryStore, stored: int
) -> None:
    rules = _seed(store, [None] * stored)
    wider = f"{rules[-1]} qextraz"

    # A person's write: an automated one does not outrank the stored rows it covers.
    result = store.write_lesson(wider, "knowledge")

    assert result.outcome is LessonWriteOutcome.INSERTED
    assert len(result.superseded) == 1
    assert _active_rules(store) == set(rules[:-1]) | {wider}


def test_a_store_past_the_total_is_never_trimmed_in_bulk(
    store: VectorMemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    rules = _seed(store, [None] * 2000)
    new = _rules(1, start=5000)[0]

    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        result = store.write_lesson(new, "knowledge")

    assert result.outcome is LessonWriteOutcome.INSERTED
    assert store.count_lessons() == 2000
    assert _active_rules(store) == set(rules[1:]) | {new}
    assert any("evicted 1 of 2001" in record.getMessage() for record in caplog.records)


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
            bot.write_lesson(rule, "knowledge", source=_AUTO)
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


@pytest.mark.parametrize("enriched", [0, -1])
def test_an_enrich_on_a_store_past_the_total_evicts_nothing(
    store: VectorMemoryStore, enriched: int
) -> None:
    rules = _seed(store, [None] * (_MAX_LESSONS_TOTAL + 10))

    result = store.write_lesson(rules[enriched], "knowledge", negative="never on a weekend")

    assert result.outcome is LessonWriteOutcome.ENRICHED
    assert _active_rules(store) == set(rules)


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

    # Each pass may evict two rows, so each alone would take the store to the total.
    lesson_total.hold(store, "user_explicit", written=(first,), budget=2)
    lesson_total.hold(store, "user_explicit", written=(second,), budget=2)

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
            target.write_lesson(rule, "knowledge", source=_AUTO, applies=LESSON_APPLIES_ON_TOPIC)
        assert target.delete_lesson(rules[0], exact=True)
        # A person re-adds it: a lesson they removed is theirs to bring back.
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
            bot.write_lesson(rule, "knowledge", source=_AUTO, applies=LESSON_APPLIES_ALWAYS)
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


@pytest.mark.parametrize("protected", ["user_explicit", "user_seed"])
def test_a_bot_consolidation_never_evicts_an_owner_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protected: str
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
        rules = _seed(bot, [LESSON_APPLIES_ON_TOPIC] * _MAX_LESSONS_TOTAL, source=protected)
        receipt = bot.apply_consolidation(
            source_id="span-1",
            session_key="chat:alice",
            source_total=0,
            snapshot={},
            messages=[],
            result={
                "lessons": [
                    {"rule": rule, "applies": LESSON_APPLIES_ALWAYS}
                    for rule in _rules(3, start=500)
                ]
            },
        )
        # No row may be evicted, so all three land and the store passes the total.
        assert receipt["lessons"] == 3
        assert set(rules) <= _active_rules(bot)
        assert bot.count_lessons() == _MAX_LESSONS_TOTAL + 3
    finally:
        bot.close()


def _consolidate(bot: VectorMemoryStore, lessons: list[dict]) -> dict:
    return bot.apply_consolidation(
        source_id="span-1",
        session_key="chat:alice",
        source_total=0,
        snapshot={},
        messages=[],
        result={"lessons": lessons},
    )


@pytest.fixture
def bot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from member_memory_helpers import declare_v2_store

    from kiro_crew import memory_stores
    from kiro_crew.vector_memory import open_member_database

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    member = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=32
    )
    try:
        yield member
    finally:
        member.close()


def test_a_bot_pass_evicts_only_the_automated_rows_there_are(bot: VectorMemoryStore) -> None:
    people = _seed(bot, [LESSON_APPLIES_ON_TOPIC] * 198, source="user_explicit")
    findings = _seed(bot, [LESSON_APPLIES_ON_TOPIC] * 2, start=198)
    new = _rules(3, start=500)

    receipt = _consolidate(bot, [{"rule": rule, "applies": LESSON_APPLIES_ALWAYS} for rule in new])

    assert receipt["lessons"] == 3
    assert _active_rules(bot) == set(people) | set(new)
    assert not set(findings) & _active_rules(bot)


def test_a_bot_pass_on_a_store_past_the_total_evicts_what_it_adds(
    bot: VectorMemoryStore,
) -> None:
    rules = _seed(bot, [LESSON_APPLIES_ON_TOPIC] * (_MAX_LESSONS_TOTAL + 10))
    new = _rules(3, start=500)

    receipt = _consolidate(bot, [{"rule": rule, "applies": LESSON_APPLIES_ALWAYS} for rule in new])

    assert receipt["lessons"] == 3
    assert bot.count_lessons() == _MAX_LESSONS_TOTAL + 10
    assert _active_rules(bot) == set(rules[3:]) | set(new)


def test_a_consolidation_never_evicts_a_migrated_lesson(store: VectorMemoryStore) -> None:
    from kiro_crew.config import config_dir

    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    rules = _rules(_MAX_LESSONS_TOTAL)
    (home / "lessons.jsonl").write_text(
        "".join(
            json.dumps({"ts": _STAMP, "rule": rule, "category": "knowledge"}) + "\n"
            for rule in rules
        ),
        encoding="utf-8",
    )
    store.migrate_from_markdown()
    assert _active_rules(store) == set(rules)
    new = _rules(1, start=500)[0]

    assert store.write_lesson(new, "knowledge", source=_AUTO).outcome is LessonWriteOutcome.INSERTED

    assert _active_rules(store) == set(rules) | {new}


def test_only_a_revived_lesson_takes_a_fresh_created_at(store: VectorMemoryStore) -> None:
    def created(key: str) -> str:
        with store._db_lock:
            row = store.db.execute(
                f"SELECT created_at FROM {store._sem_rel} WHERE key = ?", (key,)
            ).fetchone()
        return str(row[0])

    rule = _rules(1, start=700)[0]
    key = _lesson_key(rule)
    store.write_lesson(rule, "knowledge")
    assert store.set_semantic("project.codename", "aurora", 1.0, "user_explicit") is None
    first_lesson, first_fact = created(key), created("project.codename")
    assert store.delete_lesson(rule, exact=True)
    assert store.delete_semantic("project.codename", "user_explicit")

    store.write_lesson(rule, "knowledge")
    assert store.set_semantic("project.codename", "aurora", 1.0, "user_explicit") is None

    assert created(key) > first_lesson
    assert created("project.codename") == first_fact
