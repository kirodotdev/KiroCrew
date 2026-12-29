"""A Stop that already resolved to idle vetoes every runtime-loss requeue in ``_run_chat``.

``_should_suppress_requeue`` reads only a Stop that is in flight. A Stop that
pressed and snapped back to idle before the turn's error reached its handler
leaves ``_stopping`` False and moves only the Stop counters, which
``_stop_pressed()`` reads. The runtime-death arm (``AcpProcessDied``) and the
busy / pipe-death arm (a retry-eligible ``AcpError``) must read both, as the
lost-session arm does, or the prompt the user stopped is queued for replay on a
fresh runtime. The record ``_queue_recovery`` arms sees only a Stop that comes after
the retry was queued, so the arm's gate is the only place an earlier one can be
seen. The image-history recovery (which discards the conversation and replays the
prompt on a fresh session) and the transient-5xx re-prompt read it the same way.

Each case runs twice: once with no Stop, to prove the arm really requeues the
prompt in this harness, and once with the Stop resolved before the error.

The later order is covered too: the retry is queued, then the old session's teardown
is awaited, and a Stop that lands in that wait must drop the retry.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import AcpProcessDied, AcpPromptBusy
from kiro_crew.acp.types import (
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
)
from kiro_crew.dashboard.recovery_replays import ReplayFamily
from kiro_crew.llm_helpers import PromptBusyExhaustedError

_MESSAGE = "delete the old branches"


def _image_history_error():
    exc = AcpError("The model could not process an image", transient=False)
    exc.structural_terminal = True
    exc.image_format_unsupported = True
    return exc


# One factory per arm: the typed runtime death, the pipe death that arrives as a
# plain AcpError, a prompt-busy answer (those two share one gate), the provider
# reset after the busy retries ran out, whose gate is the recovery helper
# ``_requeue_after_prompt_busy``, the image-history recovery, and a transient
# backend 5xx re-prompted on the live session.
_ERRORS = {
    "process-died": lambda: AcpProcessDied("kiro-cli exited"),
    "pipe-death": lambda: AcpError("ACP process exited unexpectedly"),
    "prompt-busy": lambda: AcpPromptBusy("prompt already in progress"),
    "prompt-busy-exhausted": lambda: PromptBusyExhaustedError(),
    "image-history": _image_history_error,
    "transient-5xx": lambda: AcpError("InternalServerError: backend hiccup", transient=True),
}


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.push_refresh = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    return state


def _client(stream):
    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.mcp_session_report = MagicMock(return_value=None)
    client.pop_pending_oauth_requests = MagicMock(return_value=[])
    client.available_models = MagicMock(return_value=[])
    client.client = None
    client.stream = stream
    client.stream_command = stream
    client.served_model = "test-model"
    return client


def _wire(state, client):
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.get_pid = MagicMock(return_value=None)
    state.sessions.check_context_usage = MagicMock()
    state.sessions.record_success = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.discard_conversation = AsyncMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))


async def _drain(state, limit=30):
    for _ in range(limit):
        pending = [t for t in list(state._background_tasks) if not t.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


def _retry_cards(slot):
    return [
        m["content"]
        for m in slot.messages
        if m.get("role") == "error"
        and ("retrying" in str(m.get("content", "")) or "continuing" in str(m.get("content", "")))
    ]


async def _run(tmp_path, monkeypatch, error, *, stop_resolves_first):
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    calls: list[str] = []

    async def _stream(msg):
        calls.append(msg)
        if len(calls) == 1:
            if stop_resolves_first:
                # The user's Stop lands mid-turn and resolves straight back to
                # idle before the runtime's failure reaches the handler.
                slot._stop_generation = getattr(slot, "_stop_generation", 0) + 1
                slot._stopping = False
            raise error()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="replayed and answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    # The runner's own backoff seam, not a process-wide ``asyncio.sleep`` patch.
    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, _MESSAGE)
        await _drain(state)
    return calls, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", sorted(_ERRORS))
async def test_the_arm_requeues_the_prompt_when_nothing_was_stopped(tmp_path, monkeypatch, arm):
    """Positive control: without a Stop, each arm replays the prompt once."""
    calls, slot = await _run(tmp_path, monkeypatch, _ERRORS[arm], stop_resolves_first=False)

    assert calls == [_MESSAGE, _MESSAGE]
    assert _retry_cards(slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", sorted(_ERRORS))
async def test_a_stop_resolved_before_the_error_never_queues_a_replay(tmp_path, monkeypatch, arm):
    """A Stop already back at idle is seen through the Stop counters, so nothing
    is queued and no "retrying" card promises a replay that must not run."""
    calls, slot = await _run(tmp_path, monkeypatch, _ERRORS[arm], stop_resolves_first=True)

    assert calls == [_MESSAGE]
    assert slot._queue == []
    assert _retry_cards(slot) == []


@pytest.mark.asyncio
async def test_a_resolved_stop_on_a_transient_5xx_leaves_the_next_turn_a_full_ladder(
    tmp_path, monkeypatch
):
    """The resolved-Stop gate ends the turn before the backoff, so it must hand
    back the attempt it just counted, as the post-backoff drop arm does: a count
    left standing shortens the next turn's 5xx ladder, raises its backoff seed
    and brings the fallback swap closer."""
    _calls, slot = await _run(
        tmp_path, monkeypatch, _ERRORS["transient-5xx"], stop_resolves_first=True
    )

    assert slot._transient_5xx_retries == 0
    assert slot._infra_retries == 0
    assert slot._fallback_candidate_idx == 0
    assert slot._fallback_walked == []


async def _poisoned_run(tmp_path, monkeypatch, *, stop_resolves_first):
    """Two cycles that each exhaust the pre-stream transient ladder, so the
    second reaches the poisoned-conversation reset arm (canary, discard,
    verbatim replay). With ``stop_resolves_first`` the user's Stop lands on the
    second cycle's last attempt and resolves to idle before its error."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    poisoned_calls = 2 * (TRANSIENT_RETRIES + 1)
    calls: list[str] = []

    async def _stream(msg):
        calls.append(msg)
        if len(calls) <= poisoned_calls:
            if stop_resolves_first and len(calls) == poisoned_calls:
                slot._stop_generation = getattr(slot, "_stop_generation", 0) + 1
                slot._stopping = False
            raise AcpError("InternalServerError: backend hiccup", transient=True)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="replayed on a fresh conversation")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    with (
        patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock),
        patch.object(chat_runner, "run_bg_oneliner", new_callable=AsyncMock, return_value="OK"),
    ):
        await _run_chat(state, slot, "first try")
        await _drain(state)
        await _run_chat(state, slot, _MESSAGE)
        await _drain(state)
    return calls, poisoned_calls, state


@pytest.mark.asyncio
async def test_the_poisoned_reset_arm_replays_the_prompt_when_nothing_was_stopped(
    tmp_path, monkeypatch
):
    """Positive control: the second exhausted cycle discards the conversation
    and replays the prompt once."""
    calls, poisoned_calls, state = await _poisoned_run(
        tmp_path, monkeypatch, stop_resolves_first=False
    )

    assert len(calls) == poisoned_calls + 1
    state.sessions.discard_conversation.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_resolved_stop_vetoes_the_poisoned_reset_replay(tmp_path, monkeypatch):
    """The canary's Stop snapshot is taken after the Stop moved the counter, so
    only the arm's gate can see it: no discard, no replay."""
    calls, poisoned_calls, state = await _poisoned_run(
        tmp_path, monkeypatch, stop_resolves_first=True
    )

    assert len(calls) == poisoned_calls
    state.sessions.discard_conversation.assert_not_awaited()


# How a turn loses its engine: raised by the stream, or named by the terminal event's
# stop reason. The last two leave the runtime to the next claim, with no reset here.
_RESETTING_ERRORS = {
    name: _ERRORS[name]
    for name in ("process-died", "pipe-death", "prompt-busy", "prompt-busy-exhausted")
}
_RESETTING_ENDINGS = {
    "stale": STOP_REASON_STALE_RECOVER,
    "compaction-failed": STOP_REASON_COMPACTION_FAILED,
    "stream-died": "error: process exited",
    "tool-stall": STOP_REASON_TOOL_STALL,
}
_NO_RESET = {"stream-died", "tool-stall"}
_RESETTING = sorted({**_RESETTING_ERRORS, **_RESETTING_ENDINGS})


async def _run_with_teardown(tmp_path, monkeypatch, arm, during_teardown, **run_kwargs):
    """A turn ending on *arm*, with *during_teardown(slot, counts)* run before its retry drains."""
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    calls: list[str] = []

    async def _stream(msg):
        calls.append(msg)
        if len(calls) == 1:
            if arm in _RESETTING_ERRORS:
                raise _RESETTING_ERRORS[arm]()
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=_RESETTING_ENDINGS[arm])
            return
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="replayed and answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    client = _client(_stream)
    client.last_compaction_transient = True
    _wire(state, client)
    counts = {"n": 0}
    state.sessions.stop_generation = lambda _key: counts["n"]
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    landed: list[bool] = []

    def _teardown(*_a, **_kw):
        # The retry is already queued: this is the wait the Stop lands in.
        if not landed:
            landed.append(bool(slot._queue))
            during_teardown(slot, counts)

    if arm in _NO_RESET:
        state.sessions.release = MagicMock(side_effect=_teardown)
    else:
        state.sessions.reset = AsyncMock(side_effect=_teardown)
    await _run_chat(state, slot, _MESSAGE, **run_kwargs)
    await _drain(state)
    assert landed == [True]
    return calls, slot


def _slot_stop(slot, _counts):
    slot._stopping = True
    slot._stopping = False


def _session_stop(_slot, counts):
    # A Stop from a linked channel moves the session's count alone.
    counts["n"] += 1


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", _RESETTING)
async def test_a_retry_queued_before_the_teardown_runs_once_without_a_stop(
    tmp_path, monkeypatch, arm
):
    calls, slot = await _run_with_teardown(tmp_path, monkeypatch, arm, lambda *_: None)

    assert len(calls) == 2
    assert slot._queue == []
    assert not slot.replays.armed(ReplayFamily.ENGINE_RETRY)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [_slot_stop, _session_stop])
@pytest.mark.parametrize("arm", _RESETTING)
async def test_a_stop_during_the_teardown_drops_the_queued_retry(tmp_path, monkeypatch, arm, stop):
    calls, slot = await _run_with_teardown(tmp_path, monkeypatch, arm, stop)

    assert len(calls) == 1
    assert slot._queue == []
    assert not slot.replays.armed(ReplayFamily.ENGINE_RETRY)
    # The turn never lands, so the death it was charged for is handed back.
    assert slot._acp_pipe_death_retries == 0


@pytest.mark.asyncio
async def test_a_message_typed_during_the_teardown_runs_after_the_retry(tmp_path, monkeypatch):
    calls, slot = await _run_with_teardown(
        tmp_path,
        monkeypatch,
        "process-died",
        lambda slot, _counts: slot.queue_append("and then list the tags"),
    )

    assert len(calls) == 3
    assert calls[1] == _MESSAGE
    assert "and then list the tags" in calls[2]


@pytest.mark.asyncio
async def test_a_stop_during_the_teardown_keeps_an_owed_subagent_completion(tmp_path, monkeypatch):
    """The parent is still owed the result, so the ledger never cancels its replay."""
    armed: list[bool] = []

    def _stop(slot, counts):
        armed.append(slot.replays.armed(ReplayFamily.ENGINE_RETRY))
        _slot_stop(slot, counts)

    calls, _slot = await _run_with_teardown(
        tmp_path,
        monkeypatch,
        "process-died",
        _stop,
        _turn_actor="subagent",
        _on_consumed=lambda _consumed=True: None,
    )

    assert armed == [False]
    assert len(calls) == 2
