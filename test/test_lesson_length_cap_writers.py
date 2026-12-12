"""Every writer of a NEW lesson refuses a rule or NOT-clause over ``MAX_SHORT_STRING``.

``LEARN_ADD_SCHEMA`` caps both fields for ``learn_add``, ``POST /api/lessons`` and
``kirocrew learn add`` (``test_learn_add_length_limit.py``). The writers that do not
pass that schema apply the same cap through ``oversized_lesson_reason``: history
consolidation into the main store and into a Bot's own store, the task runner's
``write_lesson``, the JSONL fallback and ``PUT /api/memory/semantic`` with a
``lesson.*`` key. Each refuses the lesson whole. A lesson already stored longer stays
readable, re-tierable and deletable, a provider move copies it, and the legacy
``lessons.jsonl`` import and the onboarding import still bring such rows across.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from handlers_memory_coverage_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _body,
    _make_request,
    _make_state,
    _store,
)
from member_memory_helpers import declare_v2_store

import kiro_crew.dashboard.handlers.memory as mem_mod
from kiro_crew import lesson_validation
from kiro_crew.constants import MAX_SHORT_STRING
from kiro_crew.history import HistoryConsolidator
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key, open_member_database

_OVER = "Keep the deploy retries bounded and log each one. " * 12  # 600 characters
_AT_CAP = ("x" * (MAX_SHORT_STRING - 1)) + "."
_SHORT = "Keep the deploy retries bounded."
_TS = "2026-01-01T00:00:00+00:00"

# (rule, negative, expected reason): a rule over the cap, and a short rule whose
# NOT-clause is over it.
_REFUSED = [
    (_OVER, None, "rule_too_long"),
    (_SHORT, _OVER, "negative_too_long"),
]
_IDS = ["rule", "negative"]


def _main_store(tmp_path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    return store


def _lesson_rows(store: VectorMemoryStore) -> list[dict]:
    return [json.loads(row["value_json"]) for row in store.get_lessons()]


def test_predicate_names_the_field_over_the_cap() -> None:
    oversized_lesson_reason = lesson_validation.oversized_lesson_reason
    assert (len(_OVER), len(_AT_CAP)) == (600, MAX_SHORT_STRING)
    assert oversized_lesson_reason(_OVER) == "rule_too_long"
    assert oversized_lesson_reason(_SHORT, _OVER) == "negative_too_long"
    assert oversized_lesson_reason(_AT_CAP, _AT_CAP) is None
    # Some writers store the value unstripped, so padding counts.
    assert oversized_lesson_reason(f"{_SHORT}{' ' * MAX_SHORT_STRING}") == "rule_too_long"
    # A non-string field is treated as absent, as the writers treat it.
    assert oversized_lesson_reason(None, 123) is None


@pytest.mark.parametrize(("rule", "negative", "reason"), _REFUSED, ids=_IDS)
def test_v1_consolidation_stores_no_over_cap_lesson(tmp_path, rule, negative, reason) -> None:
    store = _main_store(tmp_path)
    try:
        consolidator = HistoryConsolidator(
            log=MagicMock(), memory=MagicMock(), vector_store=store, migrated=True
        )
        consolidator._save_lessons(
            [{"rule": rule, "negative": negative, "category": "knowledge"}], key="s1"
        )
        assert _lesson_rows(store) == []
        consolidator._save_lessons([{"rule": _AT_CAP, "category": "knowledge"}], key="s1")
        assert [row["rule"] for row in _lesson_rows(store)] == [_AT_CAP]
    finally:
        store.close()


@pytest.mark.parametrize(("rule", "negative", "reason"), _REFUSED, ids=_IDS)
def test_task_runner_write_is_refused_with_a_reason(tmp_path, rule, negative, reason) -> None:
    store = _main_store(tmp_path)
    try:
        result = store.write_lesson(rule, "tool", negative, "task_runner")
        assert result.outcome.value == "refused"
        assert result.reason == reason
        assert _lesson_rows(store) == []
        assert store.write_lesson(_AT_CAP, "tool", None, "task_runner").outcome.value == "inserted"
    finally:
        store.close()


def test_writers_measure_the_form_they_store(tmp_path) -> None:
    # A clause is stored stripped, so edge whitespace does not push it over;
    # a rule is stored raw, so padding cannot slip it under.
    store = _main_store(tmp_path)
    try:
        padded = f"{_AT_CAP}\n"
        assert store.write_lesson(_SHORT, "tool", padded, "task_runner").outcome.value == "inserted"
        result = store.write_lesson(
            f"{_SHORT}{' ' * MAX_SHORT_STRING}", "tool", None, "task_runner"
        )
        assert result.reason == "rule_too_long"
    finally:
        store.close()
    lessons = LessonStore(base_dir=tmp_path / "lessons")
    lesson = Lesson(ts=_TS, rule=_SHORT, category="knowledge", negative=f"{_AT_CAP}\n")
    assert lessons.save(lesson) == "inserted"


@pytest.mark.parametrize(("rule", "negative", "reason"), _REFUSED, ids=_IDS)
def test_member_consolidation_counts_no_over_cap_lesson(
    tmp_path, monkeypatch, rule, negative, reason
) -> None:
    from kiro_crew import memory_stores

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    store = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=4
    )
    try:

        def apply(i: int, item: dict) -> dict:
            return store.apply_consolidation(
                source_id=f"src-{i}",
                session_key="s1",
                source_total=1,
                result={"lessons": [item]},
                snapshot={},
                messages=[{"role": "user", "content": "hi"}],
            )

        receipt = apply(0, {"rule": rule, "negative": negative, "category": "knowledge"})
        assert receipt["lessons"] == 0
        assert _lesson_rows(store) == []
        assert apply(1, {"rule": _AT_CAP, "category": "knowledge"})["lessons"] == 1
    finally:
        store.close()


@pytest.mark.parametrize(("rule", "negative", "reason"), _REFUSED, ids=_IDS)
def test_jsonl_fallback_refuses_an_over_cap_lesson(tmp_path, rule, negative, reason) -> None:
    store = LessonStore(base_dir=tmp_path / "lessons")
    assert store.save(Lesson(ts=_TS, rule=rule, category="knowledge", negative=negative)) == (
        "refused"
    )
    assert store.load_all() == []
    assert store.save(Lesson(ts=_TS, rule=_AT_CAP, category="knowledge")) == "inserted"
    # A provider move or restore copies a lesson already stored elsewhere.
    copy = Lesson(ts=_TS, rule=rule, category="knowledge", negative=negative)
    assert store.save(copy, new_lesson=False) == "inserted"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ({"rule": _OVER, "category": "knowledge", "negative": None}, "rule_too_long"),
        ({"rule": _SHORT, "category": "knowledge", "negative": _OVER}, "negative_too_long"),
        # The Memory page's raw form sends a string, which reads back as one rule.
        (_OVER, "rule_too_long"),
        # Legacy separators are not decoded here: the string is measured whole.
        ("ordinary — NOT: " * 1000, "rule_too_long"),
    ],
    ids=["rule", "negative", "string", "separators"],
)
async def test_put_semantic_refuses_an_over_cap_lesson(value, reason) -> None:
    store = _store()
    req = _make_request(
        _make_state(vector_store=store),
        method="PUT",
        json_body={"key": "lesson.deploy_retries", "value": value},
        session_key="dashboard:ui",
    )
    resp = await mem_mod.api_memory_semantic_write(req)
    assert resp.status == 422
    assert _body(resp)["code"] == reason
    store.set_semantic.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("lesson.deploy_retries", {"rule": _AT_CAP, "category": "knowledge"}),
        # The cap is a lesson's: a fact of the same length is the store's to judge.
        ("pref.deploy_retries", _OVER),
    ],
)
async def test_put_semantic_forwards_what_the_cap_allows(key, value) -> None:
    store = _store()
    req = _make_request(
        _make_state(vector_store=store),
        method="PUT",
        json_body={"key": key, "value": value},
        session_key="dashboard:ui",
    )
    assert _body(await mem_mod.api_memory_semantic_write(req)) == {"ok": True}
    store.set_semantic.assert_called_once()


@pytest.mark.parametrize("vector", [True, False], ids=["vector", "jsonl"])
def test_onboarding_keeps_a_directive_over_the_cap(tmp_path, vector) -> None:
    from kiro_crew import onboarding_import

    store = _main_store(tmp_path) if vector else None
    try:
        lessons = LessonStore(base_dir=tmp_path / "lessons")
        item = onboarding_import._Item("codex", "instructions", "over", {"rule": _OVER})
        # The user's own text keeps the planner's paragraph limit, not this cap.
        assert onboarding_import._write_instruction(item, lessons, store).status == "imported"
        stored = _lesson_rows(store) if store is not None else lessons.load_all()
        assert [row["rule"] if store is not None else row.rule for row in stored] == [_OVER.strip()]
    finally:
        if store is not None:
            store.close()


@pytest.mark.parametrize(("rule", "negative", "reason"), _REFUSED, ids=_IDS)
def test_a_provider_move_keeps_a_stored_over_cap_lesson(rule, negative, reason) -> None:
    from kiro_crew.memory_provider.builtin import CAPABILITIES
    from kiro_crew.memory_provider.contract import MemoryItem
    from kiro_crew.memory_provider.migration import _plan_item, new_job

    job = new_job(
        source="src",
        target="dst",
        store="default",
        kinds=None,
        include_retired=False,
        preserve_timestamps=True,
        dry_run=True,
        caller="owner",
    )
    meta = {"negative": negative} if negative else {}
    stored = MemoryItem(id="s1", kind="rule", text=rule, created_at=1_700_000_000.0, meta=meta)
    # A move copies a lesson already stored; only a new one meets the cap.
    assert _plan_item(job, stored, CAPABILITIES).outcome == "write", reason


@pytest.mark.parametrize(("rule", "negative", "reason"), _REFUSED, ids=_IDS)
def test_the_provider_screen_refuses_a_new_over_cap_lesson(rule, negative, reason) -> None:
    from kiro_crew.memory_provider.contract import NewItem
    from kiro_crew.memory_provider.migration import screen_refuses

    meta = {"negative": negative} if negative else {}
    item = NewItem(kind="rule", text=rule, meta=meta)
    # Create screens a new lesson; a move, an edit of a stored item and the
    # onboarding import do not meet the cap.
    assert screen_refuses(item)
    assert not screen_refuses(item, new_lesson=False)
    assert not screen_refuses(NewItem(kind="rule", text=_AT_CAP))


def test_a_provider_lesson_is_measured_after_redaction() -> None:
    from kiro_crew.memory_provider.consolidation import extracted_items
    from kiro_crew.memory_provider.contract import NewItem
    from kiro_crew.memory_provider.migration import (
        published_lesson_reason,
        redact_model_written,
        screen_refuses,
    )

    # At the cap as written; the redaction marker is longer than the password.
    head = "Fetch from https://user:abcdefghijk@example.com/x before the build. "
    rule = head + "x" * (MAX_SHORT_STRING - len(head))
    item = NewItem(kind="rule", text=rule)
    assert not screen_refuses(item)
    assert published_lesson_reason(redact_model_written(item)) == "rule_too_long"
    assert extracted_items({"lessons": [{"rule": rule}]}) == []


def test_a_stored_over_cap_lesson_still_retiers_and_deletes(tmp_path) -> None:
    store = _main_store(tmp_path)
    try:
        value = {"rule": _OVER, "category": "knowledge", "negative": None}
        assert store.set_semantic(_lesson_key(_OVER, None), value, 1.0, "user_explicit") is None
        assert store.update_lesson_applies(_OVER, current="always", applies="on_topic") == (
            "updated"
        )
        assert _lesson_rows(store)[0]["applies"] == "on_topic"
        assert store.delete_lesson(_OVER, exact=True)
        assert _lesson_rows(store) == []
    finally:
        store.close()


def test_the_legacy_jsonl_import_keeps_an_over_cap_lesson(tmp_path) -> None:
    store = _main_store(tmp_path)
    try:
        assert store.write_lesson(_OVER, "knowledge", None, source="migration")
        assert [row["rule"] for row in _lesson_rows(store)] == [_OVER]
    finally:
        store.close()
