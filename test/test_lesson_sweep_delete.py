"""What a contradiction-sweep delete tells the dashboard, and what it never deletes.

Split from ``test_lesson_contradiction.py`` (file line cap); same helper under test,
``_resolve_and_supersede``.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.vector_memory import VectorMemoryStore

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("announce", [True, False])
async def test_a_sweep_delete_announces_lessons_changed(tmp_path, announce):
    """The sweep deletes after learn_add returned: its delete gets its own frames."""
    from kiro_crew import lesson_events
    from kiro_crew.dashboard.handlers.cron import _resolve_and_supersede

    vs = VectorMemoryStore(db_path=tmp_path / "memory.db")
    await asyncio.to_thread(vs.init)
    frames: list[dict] = []
    lesson_events.set_lessons_changed_hook(frames.append)
    state = MagicMock()
    try:
        value = {"rule": "Use X", "category": "tool"}
        await asyncio.to_thread(vs.set_semantic, "lesson.old", value, 1.0, "consolidation")
        seen_body = (await asyncio.to_thread(vs.get_lessons))[0]["value_json"]
        candidates = [{"key": "lesson.old", "rule": "Use X", "similarity": 0.6}]
        with (
            patch(
                "kiro_crew.dashboard.handlers.cron._resolve_contradictions",
                new=AsyncMock(return_value=[("lesson.old", seen_body)]),
            ),
            patch("kiro_crew.dashboard.handlers.cron._sel"),
        ):
            await _resolve_and_supersede(
                state, "dashboard:ui", "Do NOT use X", candidates, vs, announce=announce
            )
        assert await asyncio.to_thread(vs.get_semantic, "lesson.old") is None
        expected = [{"action": "removed", "source": "user_explicit", "count": 1}]
        assert frames == (expected if announce else [])
        # The open Memory tab re-reads on the refresh frame, on every store.
        state.push_refresh.assert_called_once_with("lessons")
    finally:
        lesson_events.set_lessons_changed_hook(None)
        await asyncio.to_thread(vs.close)


async def test_a_same_body_re_save_by_a_person_during_the_verdict_is_kept(tmp_path):
    """The source filter is a write-time snapshot: the delete re-checks it."""
    from kiro_crew.dashboard.handlers.cron import _resolve_and_supersede

    vs = VectorMemoryStore(db_path=tmp_path / "memory.db")
    await asyncio.to_thread(vs.init)
    value = {"rule": "Use X", "category": "tool"}
    state = MagicMock()
    try:
        await asyncio.to_thread(vs.set_semantic, "lesson.old", value, 1.0, "consolidation")
        seen_body = (await asyncio.to_thread(vs.get_lessons))[0]["value_json"]

        async def verdict_while_person_re_saves(*_args, **_kwargs):
            await asyncio.to_thread(vs.set_semantic, "lesson.old", value, 1.0, "user_explicit")
            return [("lesson.old", seen_body)]

        candidates = [{"key": "lesson.old", "rule": "Use X", "similarity": 0.6}]
        with (
            patch(
                "kiro_crew.dashboard.handlers.cron._resolve_contradictions",
                new=verdict_while_person_re_saves,
            ),
            patch("kiro_crew.dashboard.handlers.cron._sel"),
        ):
            await _resolve_and_supersede(state, "dashboard:ui", "Do NOT use X", candidates, vs)
        row = await asyncio.to_thread(vs.get_semantic, "lesson.old")
        assert row is not None and row["source"] == "user_explicit"
        state.push_refresh.assert_not_called()
    finally:
        await asyncio.to_thread(vs.close)


# A ``|`` inside a field (a rule about a shell pipe) is just text in that field.
_FULL_VERDICT = (
    '{"verdict": "CONTRADICTORY", "situation": "indenting a file", '
    '"old": "pipe through `unexpand -a | sponge`", '
    '"new": "pipe through `expand -t 4 | sponge`"}'
)
# The prompt's own sample object, word for word (pinned against the prompt below).
_SAMPLE = '{"verdict": "CONTRADICTORY", "situation": "", "old": "", "new": ""}'
_FILLED = '"situation": "indenting", "old": "use tabs", "new": "no tabs"'


@pytest.mark.parametrize(
    "reply",
    [
        # No "new" at all: the pipe in "old" cannot stand in for it.
        '{"verdict": "CONTRADICTORY", "situation": "listing files", "old": "use `ls | sort`"}',
        '{"verdict": "CONTRADICTORY", "situation": " ", "old": "use tabs", "new": "no tabs"}',
        '{"verdict": "CONTRADICTORY", "situation": "indenting", "old": "use tabs", "new": 4}',
        "CONTRADICTORY",
        "CONTRADICTORY | indenting a file | use tabs | do not use tabs",
        # The prompt's sample object, alone or after KEEP: its values are blank.
        _SAMPLE,
        f"KEEP\n{_SAMPLE}",
        '{"verdict": "CONTRADICTORY", "situation": " ", "old": " ", "new": " "}',
        # A repeated verdict, in either order, is two answers, not one.
        f'{{"verdict": "KEEP", "verdict": "CONTRADICTORY", {_FILLED}}}',
        f'{{"verdict": "CONTRADICTORY", "verdict": "KEEP", {_FILLED}}}',
        f'{{"verdict": "CONTRADICTORY", {_FILLED}, "reason": "they disagree"}}',
        f'{{"verdict": "contradictory", {_FILLED}}}',
        # A full object with any other text around it: the model's last word may reverse it.
        f"```json\n{_FULL_VERDICT}\n```\nKEEP",
        f"{_FULL_VERDICT}\nKEEP",
        f"These rules contradict.\n{_FULL_VERDICT}",
        "KEEP",
        "",
    ],
)
async def test_a_verdict_that_names_no_shared_situation_keeps_the_lesson(reply):
    """Only a reply naming the situation both rules cover, and what each says, deletes."""
    from kiro_crew.dashboard.handlers import cron_lesson_supersede as supersede

    candidates = [
        {
            "key": "lesson.old",
            "rule": "Always indent: pipe through `unexpand -a | sponge`.",
            "similarity": 0.6,
        }
    ]
    new_rule = "Never use tabs; pipe through `expand -t 4 | sponge`."
    deleted = [("lesson.old", None)]
    fenced = f"```json\n{_FULL_VERDICT}\n```"
    for answer, expected in ((reply, []), (_FULL_VERDICT, deleted), (fenced, deleted)):
        model = AsyncMock(return_value=answer)
        with patch.object(supersede, "run_bg_oneliner", new=model):
            assert await supersede._resolve_contradictions(MagicMock(), new_rule, candidates) == (
                expected
            )
    prompt = model.call_args.args[1]
    assert f"OLD: {candidates[0]['rule']}" in prompt and f"NEW: {new_rule}" in prompt
    assert all(f'"{field}"' in prompt for field in ("verdict", "situation", "old", "new"))
    assert _SAMPLE in prompt and "<" not in prompt


@pytest.mark.parametrize(
    ("setting", "show_in_chat", "turn_running"),
    [
        (True, True, False),
        (True, False, False),
        (True, True, True),
        (None, True, False),
        (False, True, False),
    ],
    ids=["shown", "not-shown", "after-the-running-turn", "off-by-default", "turned-off"],
)
async def test_a_sweep_removal_is_shown_in_the_chat_that_saved_the_rule(
    tmp_path, setting, show_in_chat, turn_running
):
    """No later lesson call is needed: the saving chat gets a row when the delete lands.

    Only with ``memory.show_lesson_sweep_notice`` on (off by default); the agent's own
    notice for its next ``learn_add`` / ``learn_list`` is kept either way. While the chat
    runs a turn the row waits for that turn to end: under the turn's open rows it would
    strand them (``_flush_segment``).
    """
    from kiro_crew.config.loader import config_dir
    from kiro_crew.dashboard.handlers.cron import (
        _resolve_and_supersede,
        _take_contradiction_notices,
    )
    from kiro_crew.testing.synthetic_credentials import github_classic

    if setting is not None:
        (config_dir() / "config.json").write_text(
            json.dumps({"memory": {"show_lesson_sweep_notice": setting}}), encoding="utf-8"
        )

    token = github_classic(seed=55636)
    removed = f"Always indent with tabs {token}"
    cause = "Never use tabs; indent with 4 spaces."
    rows: list[tuple] = []
    slot = MagicMock(key="dashboard:chat-1", _has_reader=False)
    slot.append.side_effect = lambda role, content, cls, meta=None: rows.append(
        (role, content, cls, meta)
    )
    turn_ends = asyncio.Event()
    slot.task = asyncio.ensure_future(turn_ends.wait()) if turn_running else None
    state = MagicMock()
    state.get_slot.return_value = slot
    state._background_tasks = set()
    vs = VectorMemoryStore(db_path=tmp_path / "memory.db")
    await asyncio.to_thread(vs.init)
    try:
        value = {"rule": removed, "category": "tool"}
        await asyncio.to_thread(vs.set_semantic, "lesson.old", value, 1.0, "consolidation")
        seen_body = (await asyncio.to_thread(vs.get_lessons))[0]["value_json"]
        candidates = [{"key": "lesson.old", "rule": removed, "similarity": 0.6}]
        with (
            patch(
                "kiro_crew.dashboard.handlers.cron._resolve_contradictions",
                new=AsyncMock(return_value=[("lesson.old", seen_body)]),
            ),
            patch("kiro_crew.dashboard.handlers.cron._sel"),
            patch(
                "kiro_crew.dashboard.session_control.caller_slot_key",
                return_value="dashboard:chat-1",
            ),
            patch("kiro_crew.dashboard.chat_cards.load_conversation_window", new=AsyncMock()),
        ):
            await _resolve_and_supersede(
                state, "dashboard:chat-1", cause, candidates, vs, show_in_chat=show_in_chat
            )
            if turn_running:
                assert rows == [] and state._background_tasks == set()
                turn_ends.set()
                # The turn's done callbacks run in order, so the helper's runs first.
                await slot.task
                (after_turn,) = state._background_tasks
                await after_turn
        assert await asyncio.to_thread(vs.get_semantic, "lesson.old") is None
        request = MagicMock(app={"state": state})
        request.get = {"internal_auth": True}.get
        assert _take_contradiction_notices(request, "dashboard:chat-1") == {
            "swept": [{"removed": removed, "cause": cause}]
        }
        if not (show_in_chat and setting):
            assert rows == []
            return
        state.get_slot.assert_called_with("dashboard:chat-1")
        assert [(role, cls, meta) for role, _, cls, meta in rows] == [
            ("notice", "msg msg-warn", {"kind": "lesson_contradiction_removed"})
        ]
        text = rows[0][1]
        assert '"Always indent with tabs ' in text and f'new: "{cause}"' in text
        # Stored text leaving the process is redacted, as the ``swept`` notice is.
        assert token not in text
    finally:
        await asyncio.to_thread(vs.close)


@pytest.mark.parametrize(
    ("internal", "silo", "shown"),
    [(True, "", True), (False, "", False), (True, "crew-a", False)],
    ids=["agent-default-store", "browser-or-app", "named-store"],
)
async def test_only_the_agents_own_save_on_the_default_store_draws_the_chat_row(
    internal, silo, shown
):
    """A browser or app call may carry another chat's key; a named store's lessons stay
    off the transcript."""
    from body_stream_helpers import attach_body

    from kiro_crew.dashboard.handlers import cron
    from kiro_crew.history import ConversationLog
    from kiro_crew.lesson_events import LESSON_SOURCE_CONSOLIDATION
    from kiro_crew.lesson_validation import LESSON_APPLIES_ON_TOPIC
    from kiro_crew.vector_memory import LessonWriteOutcome, LessonWriteResult

    state = MagicMock()
    state._background_tasks = set()
    state.conversation_log = ConversationLog()
    state._slots = {"chat-1": MagicMock()}
    state._restricted_keys = set()
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:chat-1"}
    request.query = {}
    request.get = {"internal_auth": internal}.get
    attach_body(request, {"rule": "Never use tabs; indent with 4 spaces.", "category": "tool"})
    vs = MagicMock()
    vs.algorithm_version = "v1"
    vs.embed_lesson.return_value = [0.1] * 4
    vs.write_lesson.return_value = LessonWriteResult(LessonWriteOutcome.INSERTED)
    vs.find_contradiction_candidates.return_value = [
        {
            "key": "lesson.old",
            "rule": "Always indent with tabs.",
            "similarity": 0.6,
            "applies": LESSON_APPLIES_ON_TOPIC,
            "source": LESSON_SOURCE_CONSOLIDATION,
        }
    ]
    memory = MagicMock(vector_store=vs)
    sweep = AsyncMock()
    with (
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=(silo, None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=memory),
        patch.object(cron.ContextBuilder, "get_memory_for", return_value=memory),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_sel"),
        patch.object(cron, "_resolve_and_supersede", new=sweep),
    ):
        resp = await cron.api_lessons_create(request)
        for task in list(state._background_tasks):
            await task
    assert resp.status == 200, resp.text
    sweep.assert_awaited_once()
    assert sweep.await_args.kwargs.get("show_in_chat") is shown
