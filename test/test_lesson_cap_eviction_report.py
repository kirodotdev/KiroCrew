"""An insert into a full ``lessons.jsonl`` store names the older row the cap evicts.

The store, the ``POST /api/lessons`` route and the ``learn_add`` reply each carry
the evicted rule, apart from ``superseded`` (a rule the new one replaced).
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from body_stream_helpers import attach_body

from kiro_crew.history import ConversationLog
from kiro_crew.learn import _MAX_LESSONS_TOTAL, Lesson, LessonStore
from kiro_crew.lesson_validation import LESSON_APPLIES_ALWAYS, LESSON_APPLIES_ON_TOPIC

_NEW_RULE = "Always keep the release checklist beside the changelog"


def _full_store(tmp_path) -> LessonStore:
    store = LessonStore(base_dir=tmp_path)
    store._write_all(
        [
            Lesson(
                ts=f"2026-01-{i % 28 + 1:02d}",
                rule=f"finding number {i} about fixture naming style {i}",
                category="knowledge",
                applies=LESSON_APPLIES_ON_TOPIC,
            )
            for i in range(_MAX_LESSONS_TOTAL)
        ]
    )
    return store


def _new_lesson() -> Lesson:
    return Lesson(
        ts="2026-02-01",
        rule=_NEW_RULE,
        category="knowledge",
        applies=LESSON_APPLIES_ALWAYS,
    )


def test_an_insert_at_the_cap_names_the_evicted_row(tmp_path, caplog):
    store = _full_store(tmp_path)
    superseded: list[str] = []
    evicted: list[str] = []
    with caplog.at_level(logging.INFO, logger="kiro_crew.learn"):
        outcome = store.save_or_enrich(
            _new_lesson(), superseded_out=superseded, evicted_out=evicted
        )

    assert outcome == "inserted"
    assert superseded == []
    assert evicted == ["finding number 0 about fixture naming style 0"]
    rules = [le.rule for le in store.load_all()]
    assert len(rules) == _MAX_LESSONS_TOTAL
    assert _NEW_RULE in rules and evicted[0] not in rules
    messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.learn"]
    assert any(
        m.startswith("Evicted lesson at the row cap:") and "fixture naming style 0" in m
        for m in messages
    )


def test_an_insert_below_the_cap_evicts_nothing(tmp_path):
    store = LessonStore(base_dir=tmp_path)
    evicted: list[str] = []
    assert store.save_or_enrich(_new_lesson(), evicted_out=evicted) == "inserted"
    assert evicted == []


def _route_request(rule: str):
    request = MagicMock()
    state = MagicMock()
    state.conversation_log = ConversationLog()
    state._background_tasks = set()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    attach_body(request, {"rule": rule, "category": "knowledge", "applies": "always"})
    return request, state


@pytest.mark.asyncio
async def test_the_route_answers_with_the_evicted_rule(tmp_path):
    from kiro_crew.dashboard.handlers import cron

    store = _full_store(tmp_path)
    request, state = _route_request(_NEW_RULE)
    state.lessons = store
    with (
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=None)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_sel"),
    ):
        resp = await cron.api_lessons_create(request)

    body = json.loads(resp.text)
    assert body["ok"] is True
    assert body["outcome"] == "inserted"
    assert body["superseded"] == []
    assert body["evicted"] == ["finding number 0 about fixture naming style 0"]


@pytest.mark.asyncio
async def test_the_route_sends_no_evicted_field_below_the_cap(tmp_path):
    from kiro_crew.dashboard.handlers import cron

    request, state = _route_request(_NEW_RULE)
    state.lessons = LessonStore(base_dir=tmp_path)
    with (
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=None)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_sel"),
    ):
        resp = await cron.api_lessons_create(request)

    body = json.loads(resp.text)
    assert body["outcome"] == "inserted"
    assert "evicted" not in body


def _tool_call(response):
    from kiro_crew.mcp_tools import learn

    with (
        patch.object(learn.mcp_core, "_post", return_value=response),
        patch.object(learn.mcp_core, "_resolve_session_key", return_value="dashboard:ui"),
        patch.object(learn.mcp_core, "_vet_memory_writes_governance", return_value=None),
    ):
        return learn.learn_add("learn_add", {"rule": "a rule", "category": "tool"})


def test_learn_add_names_the_evicted_rule():
    text = _tool_call(
        {
            "ok": True,
            "outcome": "inserted",
            "reason": None,
            "superseded": [],
            "evicted": ["finding number 0 about fixture naming style 0"],
        }
    )
    assert "Saved lesson" in text
    assert "row cap" in text and "REMOVED 1 older stored lesson" in text
    assert "finding number 0 about fixture naming style 0" in text


def test_learn_add_ignores_a_malformed_evicted_field():
    for junk in ({"a": 1}, "a string", [None, 3, "  "], 7):
        text = _tool_call({"ok": True, "outcome": "inserted", "reason": None, "evicted": junk})
        assert "REMOVED" not in text, f"rendered a warning for {junk!r}"


def test_remember_and_pin_names_the_evicted_rule():
    from kiro_crew.mcp_tools import learn

    saved = {
        "ok": True,
        "outcome": "inserted",
        "superseded": [],
        "evicted": ["finding number 0 about fixture naming style 0"],
    }
    with patch.object(learn.mcp_core, "_post", side_effect=[{"outcome": "ready"}, saved]):
        text = learn._remember_lesson_and_pin("dashboard:ui", "a rule")
    assert "finding number 0 about fixture naming style 0" in text
