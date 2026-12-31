"""A sub-agent completion whose turn hits "Session not found" is still owed to the Bot.

The lost-session arm re-runs the turn once on a fresh runtime. An unread
completion is queued again as the completion it is, with no recovery-ledger
record, as the image-history, thinking-binding and model-access arms queue it,
so a person's message waiting in the queue runs after it instead of revoking it
("Session reconnect cancelled -- nothing was run"). The arm's Stop gate is
unchanged: a Stop on the turn, a hard kill included, still drops it.

Counted: the model prompts that carry the completion, the cancellation notices,
and the completion's consumption reports.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from test_chat_session_not_found_recovery import (
    _NOT_FOUND,
    _client,
    _drain,
    _state,
    _wire,
)

from kiro_crew.acp.client import AcpError
from kiro_crew.dashboard.chat_runner import (
    SESSION_NOT_FOUND_CANCELLED_TEXT,
    SESSION_NOT_FOUND_GIVE_UP_TEXT,
)
from kiro_crew.dashboard.recovery_replays import ReplayFamily

_COMPLETION = "[Subagent completion event] the child finished: tests pass on branch fix-1"


@pytest.mark.asyncio
async def test_an_owed_completion_hit_by_a_lost_session_reaches_the_bot_before_the_person(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        if len(prompts) == 1:
            raise AcpError(_NOT_FOUND)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    # The person typed while the Bot waited on its worker: the message waits behind
    # the completion, as the sub-agent hold keeps it.
    slot.queue_insert(0, "a newer user message", kind="")
    consumed = MagicMock()

    await asyncio.wait_for(
        _run_chat(
            state,
            slot,
            _COMPLETION,
            _turn_actor="subagent",
            _on_consumed=consumed,
        ),
        timeout=60,
    )
    await _drain(state)

    completion_prompts = sum("the child finished" in p for p in prompts)
    notices = [
        m["content"] for m in slot.messages if m.get("content") == SESSION_NOT_FOUND_CANCELLED_TEXT
    ]
    # The lost-session reset happened, once.
    state.sessions.reset.assert_awaited_once()
    # The completion reached the model twice: the lost attempt and the re-run.
    assert completion_prompts == 2, prompts
    # Nothing told the person the reconnect was cancelled.
    assert notices == [], notices
    # The person's message still ran, after the completion.
    assert sum("a newer user message" in p for p in prompts) == 1, prompts
    assert "the child finished" in prompts[1], prompts
    # The completion was settled as consumed, so nothing re-announces it.
    consumed.assert_any_call(True)
    assert not slot.replays.armed(ReplayFamily.SESSION_NOT_FOUND)


@pytest.mark.asyncio
async def test_a_hard_kill_that_settled_before_the_error_keeps_the_completion_discarded(
    tmp_path, monkeypatch
):
    """A hard kill that took the queue and settled back to idle while the error was
    still unwinding to the arm. Nothing in the arm tells it from a soft Stop, so
    the Stop gate keeps its veto and the completion stays discarded."""
    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        # The kill: the Stop starts, the queue is taken, the posture settles to idle.
        slot._stop_generation = getattr(slot, "_stop_generation", 0) + 1
        slot._queue.clear()
        slot._stopping = False
        raise AcpError(_NOT_FOUND)
        yield  # pragma: no cover

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot.queue_insert(0, "a newer user message", kind="")

    await _run_completion(state, slot, MagicMock())

    assert len(prompts) == 1, prompts
    assert not any(e.get("kind") == "subagent_completion" for e in slot._queue), slot._queue
    assert not slot.replays.armed(ReplayFamily.SESSION_NOT_FOUND)


async def _run_completion(state, slot, consumed):
    from kiro_crew.dashboard.chat import _run_chat

    await asyncio.wait_for(
        _run_chat(
            state,
            slot,
            _COMPLETION,
            _turn_actor="subagent",
            _on_consumed=consumed,
        ),
        timeout=60,
    )
    await _drain(state)


@pytest.mark.asyncio
async def test_a_hard_kill_that_settles_while_the_reply_is_saved_discards_the_completion(
    tmp_path, monkeypatch
):
    """A second Stop press kills the session while the lost-session arm saves the
    partial reply: the kill clears the queue and settles back to idle inside that
    await. Its discard holds; the completion is not queued again after it."""
    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        raise AcpError(_NOT_FOUND)
        yield  # pragma: no cover

    async def _killed_meanwhile(*_a, **_kw):
        slot._stop_state = "soft_pending"
        slot._stop_state = "killing"
        slot._queue.clear()
        slot._stop_state = "idle"

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._record_abnormal_turn_usage", _killed_meanwhile
    )

    await _run_completion(state, slot, MagicMock())

    assert len(prompts) == 1, prompts
    assert slot._queue == []
    assert not slot.replays.armed(ReplayFamily.SESSION_NOT_FOUND)


@pytest.mark.asyncio
async def test_a_completion_hit_by_a_lost_session_during_a_hard_kill_is_discarded(
    tmp_path, monkeypatch
):
    """A hard kill in progress when the error lands discards the completion like
    everything else queued."""
    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        slot._stop_state = "soft_pending"
        slot._stop_state = "killing"
        raise AcpError(_NOT_FOUND)
        yield  # pragma: no cover

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    await _run_completion(state, slot, MagicMock())

    assert len(prompts) == 1, prompts
    assert not any(e.get("kind") == "subagent_completion" for e in slot._queue), slot._queue


@pytest.mark.asyncio
async def test_a_completion_the_model_already_answered_stays_a_cancellable_replay(
    tmp_path, monkeypatch
):
    """A turn that streamed output has read the completion: the arm
    takes its ordinary recovery, which the person's queued message still cancels."""
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        if len(prompts) == 1:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="reading the report")
            raise AcpError(_NOT_FOUND)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot.queue_insert(0, "a newer user message", kind="")

    await _run_completion(state, slot, MagicMock())

    assert sum("the child finished" in p for p in prompts) == 1, prompts
    assert sum("a newer user message" in p for p in prompts) == 1, prompts
    assert SESSION_NOT_FOUND_CANCELLED_TEXT in [m.get("content") for m in slot.messages]


@pytest.mark.asyncio
async def test_a_second_lost_session_on_the_owed_rerun_gives_up_once(tmp_path, monkeypatch):
    """The owed re-run is the turn's one retry: a second loss on it ends on the
    give-up row instead of looping, and the person's message still runs after it."""
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        if "the child finished" in msg:
            raise AcpError(_NOT_FOUND)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot.queue_insert(0, "a newer user message", kind="")

    await _run_completion(state, slot, MagicMock())

    assert sum("the child finished" in p for p in prompts) == 2, prompts
    assert sum("a newer user message" in p for p in prompts) == 1, prompts
    contents = [m.get("content") for m in slot.messages]
    assert contents.count(SESSION_NOT_FOUND_GIVE_UP_TEXT) == 1, contents
