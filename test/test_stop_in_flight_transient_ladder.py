"""A Stop still in flight when a pre-token 5xx arrives hands back the ladder it spent.

A no-requeue exit of ``_on_acp_transient_retry`` ends the cycle, and the
landed-turn reset in ``_turn_persist_and_settle`` never runs, so the exit must
zero the per-turn transient budget and the fallback walk itself. That holds
for a Stop still in flight (``_should_suppress_requeue``: ``_stop_state`` is
not idle) as much as for one already resolved. Left standing, the attempts
would make the person's NEXT message start its 5xx ladder part-spent: with the
third attempt stopped, its first 5xx would get no retry and end on an error row.

The test counts prompts sent and error rows written; it never reads a clock.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from chat_test_helpers import drain_background_tasks
from test_chat_requeue_resolved_stop import _client, _state, _wire

from kiro_crew.acp.client import AcpError


def _error_rows(slot):
    return [
        m
        for m in slot.messages
        if m.get("role") == "error" and "retrying" not in str(m.get("content", "")).lower()
    ]


@pytest.mark.asyncio
async def test_a_stop_in_flight_on_a_5xx_leaves_the_next_message_a_full_ladder(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    first: list[str] = []
    second: list[str] = []

    async def _stream(msg):
        if msg == "first":
            first.append(msg)
            if len(first) == TRANSIENT_RETRIES:
                # The person presses Stop while this attempt is still waiting on
                # the backend; the 5xx reaches the handler before the Stop resolves.
                slot._stop_state = "soft_pending"
            raise AcpError("InternalServerError: backend hiccup", transient=True)
        second.append(msg)
        if len(second) == 1:
            # One ordinary 5xx on the next message: the ladder should retry it.
            raise AcpError("InternalServerError: backend hiccup", transient=True)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered after one retry")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, "first")
        await drain_background_tasks(state)
        # The first message was retried until the Stop caught it, and no replay is queued.
        assert first == ["first"] * TRANSIENT_RETRIES
        assert slot._queue == []
        # The Stop resolves.
        slot._stop_state = "idle"
        # The stopped cycle ended: it must hand its spent ladder back.
        left_spent = slot._transient_5xx_retries
        assert (slot._turn_retries, slot._infra_retries) == ({}, 0)

        rows_before = len(_error_rows(slot))
        await _run_chat(state, slot, "second")
        await drain_background_tasks(state)

    # The next message's one 5xx is retried once and then answered.
    assert second == ["second", "second"], (
        f"prompts sent for the next message: {second}; the stopped cycle left "
        f"{left_spent} of {TRANSIENT_RETRIES} transient attempts spent"
    )
    assert len(_error_rows(slot)) == rows_before


@pytest.mark.asyncio
async def test_a_stop_in_flight_on_a_fallback_retry_lets_the_next_message_go_back_to_the_primary(
    tmp_path, monkeypatch
):
    """Same exit on a fallback candidate's retry: the walk index left at 1 is the
    restore probe's "mid-cycle replay" signal, so the next message is not moved
    back to the chosen model, and its walk resumes where the stopped one was."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES

    prompts: list[str] = []

    async def _stream(msg):
        prompts.append(msg)
        if msg == "first" and len(prompts) == TRANSIENT_RETRIES + 2:
            # The first retry on the fallback model: the person presses Stop
            # while it waits, and its 5xx arrives before the Stop resolves.
            slot._stop_state = "soft_pending"
        raise AcpError("InternalServerError: backend hiccup", transient=True)
        yield  # pragma: no cover - makes this an async generator

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ("fb-a", "fb-b"))
    # The swap's own pause, through the runner facade (no clock in the test).
    monkeypatch.setattr(chat_runner, "transient_retry_delay", lambda _n: 0)
    client = _client(_stream)

    async def _set_model(model):
        client.served_model = model

    client.set_model = AsyncMock(side_effect=_set_model)
    _wire(state, client)
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, "first")
        await drain_background_tasks(state)
        # The first message moved onto fb-a and was stopped there.
        assert [c.args[0] for c in client.set_model.await_args_list] == ["fb-a"]
        assert slot._active_fallback_model == "fb-a"
        assert slot._queue == []
        # The stopped cycle's walk is handed back with its ladder.
        assert (slot._transient_5xx_retries, slot._fallback_candidate_idx) == (0, 0)
        assert slot._fallback_walked == []
        slot._stop_state = "idle"
        client.set_model.reset_mock()

        await _run_chat(state, slot, "second")
        await drain_background_tasks(state)

    picks = [c.args[0] for c in client.set_model.await_args_list]
    # The next message first goes back to the chosen model, then walks the
    # whole chain again from its start.
    assert picks[:1] == ["test-model"], f"set_model calls for the next message: {picks}"
    assert picks == ["test-model", "fb-a", "fb-b"], f"set_model calls for the next message: {picks}"
