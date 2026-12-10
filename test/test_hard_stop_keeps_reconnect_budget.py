"""A process death that a person's Stop caused is not charged to the chat's reconnect budget.

A hard Stop (the second press) kills the session's runtime, so the running
turn sees ``AcpProcessDied`` while ``_stop_state`` is ``"killing"``. The turn
ends unreplayed and never lands, so the landed-turn reset that hands back
``_acp_pipe_death_retries`` never runs. If that death were charged, each hard
Stop would spend one of the chat's ``SESSION_RECOVERY_MAX_ATTEMPTS`` automatic
reconnects, and after three of them the next genuine process death would be
answered "Session stuck — please start a new chat." with no reconnect at all.

The test counts prompts sent and the rows the turn writes; it never reads a clock.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from chat_test_helpers import drain_background_tasks
from test_chat_requeue_resolved_stop import _client, _state, _wire

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import AcpProcessDied

# The typed runtime death, and the same death arriving as a plain AcpError
# (``_on_acp_retryable``'s pipe-death arm), which shares the budget.
_DEATHS = {
    "process-died": lambda: AcpProcessDied("kiro-cli exited"),
    "pipe-death": lambda: AcpError("ACP process exited unexpectedly"),
}


def _contents(slot):
    return [str(m.get("content", "")) for m in slot.messages]


@pytest.mark.asyncio
@pytest.mark.parametrize("death", sorted(_DEATHS))
async def test_hard_stops_leave_the_next_message_its_reconnects(tmp_path, monkeypatch, death):
    from kiro_crew import runtime_death
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.gateway_notice import GATEWAY_SESSION_STUCK_TEXT
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.recovery.ladder import SESSION_RECOVERY_MAX_ATTEMPTS

    # The verdict reads max(own, shared streak): start from no shared streak.
    monkeypatch.setattr(runtime_death, "_shared_streaks", {})
    sent: list[str] = []

    async def _stream(msg):
        sent.append(msg)
        if msg.startswith("stopped"):
            # The person's second Stop press hard-kills the runtime mid-turn.
            slot._stop_state = "killing"
            raise _DEATHS[death]()
        if sent.count(msg) == 1:
            # One genuine runtime death on the next message: it should reconnect.
            raise _DEATHS[death]()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        for n in range(SESSION_RECOVERY_MAX_ATTEMPTS):
            await _run_chat(state, slot, f"stopped {n}")
            await drain_background_tasks(state)
            assert slot._queue == []  # the Stop queued no replay
            slot._stop_state = "idle"  # the hard Stop resolves
        charged = slot._acp_pipe_death_retries
        await _run_chat(state, slot, "next")
        await drain_background_tasks(state)

    rows = _contents(slot)
    assert sent.count("next") == 2, (
        f"prompts sent for the next message: {sent.count('next')}; "
        f"{SESSION_RECOVERY_MAX_ATTEMPTS} hard Stops left {charged} reconnects charged; "
        f"last rows: {rows[-2:]}"
    )
    assert GATEWAY_SESSION_STUCK_TEXT not in rows


@pytest.mark.asyncio
@pytest.mark.parametrize("death", sorted(_DEATHS))
async def test_a_shared_runtimes_death_during_a_hard_stop_still_counts(
    tmp_path, monkeypatch, death
):
    """The Stop spares only the chat's own budget: the death of a runtime it
    shared still advances the shared-death streak that bounds its recovery."""
    from kiro_crew import runtime_death
    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setattr(runtime_death, "_shared_streaks", {})
    monkeypatch.setattr(runtime_death, "caused_by_this_session", lambda _target: False)

    async def _stream(msg):
        slot._stop_state = "killing"
        raise _DEATHS[death]()
        yield  # pragma: no cover - makes this an async generator

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    await _run_chat(state, slot, "stopped")
    await drain_background_tasks(state)

    assert slot._queue == []
    assert slot._acp_pipe_death_retries == 0
    assert runtime_death.shared_deaths(slot.key) == 1
