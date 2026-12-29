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
import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew import runtime_death
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import AcpProcessDied, AcpPromptBusy
from kiro_crew.acp.types import (
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.recovery_replays import ReplayFamily
from kiro_crew.llm_helpers import PromptBusyExhaustedError
from kiro_crew.session import SessionManager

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
    # The poisoned-reset arm is the subject: the chat's automatic resume after an
    # exhausted 5xx (dashboard/transient_resume.py) would hold _drain on its timer.
    from kiro_crew.dashboard import worker_recovery

    monkeypatch.setattr(worker_recovery, "auto_resume_on", lambda: False)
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


# The counters the arms above charge a retry to. Each allows more than two attempts.
_RETRY_COUNTERS = (
    "_acp_pipe_death_retries",
    "_prompt_busy_retries",
    "_stale_recovery_retries",
    "_tool_stall_retries",
    "_compaction_failed_retries",
)


async def _run_with_teardown(
    tmp_path, monkeypatch, arm, during_teardown, *, notice="", blank="", spent=0, **run_kwargs
):
    """A turn ending on *arm*, with *during_teardown(slot, sessions)* run before its retry drains.

    ``sessions`` is a real :class:`SessionManager` that holds no session for the chat, as
    in the teardown: whether a linked channel's Stop is counted there is its own rule.
    """
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    calls: list[str] = []

    async def _stream(msg):
        calls.append(msg)
        if len(calls) == 1:
            if notice:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=notice, control_notice=True)
            if arm in _RESETTING_ERRORS:
                raise _RESETTING_ERRORS[arm]()
            if blank:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=blank)
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=_RESETTING_ENDINGS[arm])
            return
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="replayed and answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    client = _client(_stream)
    client.last_compaction_transient = True
    _wire(state, client)
    sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    state.sessions.stop_generation = sessions.stop_generation
    state.sessions.keep_stops_recordable = sessions.keep_stops_recordable
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    for counter in _RETRY_COUNTERS:
        setattr(slot, counter, spent)

    landed: list[bool] = []

    def _teardown(*_a, **_kw):
        # The retry is already queued: this is the wait the Stop lands in.
        if not landed:
            landed.append(bool(slot._queue))
            return during_teardown(slot, sessions)

    async def _reset(*_a, **_kw):
        pressed = _teardown()
        if inspect.isawaitable(pressed):
            await pressed

    if arm in _NO_RESET:
        state.sessions.release = MagicMock(side_effect=_teardown)
    else:
        state.sessions.reset = AsyncMock(side_effect=_reset)
    slot.append("user", _MESSAGE, "msg msg-u")
    # A task of its own, as in the gateway: a press waits for the turn's runner to end.
    await asyncio.create_task(_run_chat(state, slot, _MESSAGE, **run_kwargs))
    await _drain(state)
    assert landed == [True]
    return calls, slot


def _slot_stop(slot, _sessions):
    slot._stopping = True
    slot._stopping = False


def _session_stop(slot, sessions):
    # A linked channel's ``!stop`` moves the session's count alone,
    # and the reset has already taken the live session away.
    assert not sessions.has_session(effective_session_key(slot))
    sessions.note_stop(effective_session_key(slot))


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
    calls, slot = await _run_with_teardown(tmp_path, monkeypatch, arm, stop, spent=1)

    assert len(calls) == 1
    assert slot._queue == []
    assert not slot.replays.armed(ReplayFamily.ENGINE_RETRY)
    # The one attempt the retry was charged is handed back, and nothing else moves.
    assert {counter: getattr(slot, counter) for counter in _RETRY_COUNTERS} == dict.fromkeys(
        _RETRY_COUNTERS, 1
    )
    # The request stays in the chat, to be sent again, and one row says it did not run.
    assert [m["content"] for m in slot.messages if m.get("role") == "user"] == [_MESSAGE]
    notices = [m["content"] for m in slot.messages if m.get("role") == "notice"]
    assert notices == ["ℹ️ Auto-continue cancelled — the turn was stopped, nothing was run."]


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True], ids=["run-now", "run-now-then-stop"])
@pytest.mark.parametrize("arm", ["process-died", "compaction-failed"])
async def test_a_run_now_during_the_teardown_is_no_stop_of_the_queued_retry(
    tmp_path, monkeypatch, arm, stopped
):
    """The chat still reads as running, so Run now sends a stop, and that moves both counts."""
    from kiro_crew.dashboard import chat_handlers

    presses: list[asyncio.Task] = []

    async def _press(slot, sessions):
        key = effective_session_key(slot)
        sent = asyncio.Event()

        async def _stop_turn(_key, **_kw):
            sessions.note_stop(key)
            sent.set()
            return "idle"

        state = slot._on_message.__self__
        state.sessions.stop_turn = _stop_turn
        claim = chat_handlers._claim_run_now(slot)
        assert slot.queue_promote_by_id(slot._queue[0]["id"])
        press = chat_handlers._interrupt_claimed_turn(state, slot, key, claim, {})
        presses.append(asyncio.create_task(press))
        await sent.wait()
        if stopped:
            _session_stop(slot, sessions)

    calls, slot = await _run_with_teardown(tmp_path, monkeypatch, arm, _press)
    await asyncio.wait_for(asyncio.gather(*presses), 30)

    assert len(calls) == (1 if stopped else 2)
    assert slot._queue == []
    dropped = [m for m in slot.messages if "Auto-continue cancelled" in str(m.get("content"))]
    assert bool(dropped) is stopped


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["process-died", "pipe-death", "stream-died"])
@pytest.mark.parametrize("stopped", [True, False])
async def test_a_stopped_retry_of_a_shared_death_gives_its_attempt_back(
    tmp_path, monkeypatch, arm, stopped
):
    """That death is counted on the shared streak, which bounds the retries as well."""
    monkeypatch.setattr(runtime_death, "_shared_streaks", {"s1": 1})
    monkeypatch.setattr(runtime_death, "caused_by_this_session", lambda _client: False)
    counted: list[int] = []

    def _teardown(slot, sessions):
        counted.append(runtime_death.shared_deaths(slot.key))
        if stopped:
            _slot_stop(slot, sessions)

    calls, slot = await _run_with_teardown(tmp_path, monkeypatch, arm, _teardown, spent=1)

    assert counted == [2]
    assert len(calls) == (1 if stopped else 2)
    # A landed turn forgets the streak; a cancelled retry takes back only its own death.
    assert runtime_death.shared_deaths(slot.key) == (1 if stopped else 0)


@pytest.mark.asyncio
async def test_a_message_typed_during_the_teardown_runs_after_the_retry(tmp_path, monkeypatch):
    calls, slot = await _run_with_teardown(
        tmp_path,
        monkeypatch,
        "process-died",
        lambda slot, _sessions: slot.queue_append("and then list the tags"),
    )

    assert len(calls) == 3
    assert calls[1] == _MESSAGE
    assert "and then list the tags" in calls[2]


def _hold_reports(slot, sessions):
    """A person's Stop: it moves the count and sets the sub-agent reports aside."""
    from kiro_crew.dashboard import stop_report_hold

    _slot_stop(slot, sessions)
    assert stop_report_hold.hold(MagicMock(), slot) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("callback", [True, False], ids=["owed", "restored"])
@pytest.mark.parametrize("said", [{}, {"notice": "Compacting..."}], ids=["silent", "notice-only"])
@pytest.mark.parametrize("arm", [arm for arm in _RESETTING if arm != "tool-stall"])
async def test_a_stop_during_the_teardown_keeps_an_unread_subagent_completion(
    tmp_path, monkeypatch, arm, said, callback
):
    """The model has not read it: a backend's own notice is not an answer to it.

    The Stop starts no turn for it. It waits aside, whole, for the chat's next turn.
    """
    taken: list[bool] = []
    owed = {"_on_consumed": lambda consumed=True: taken.append(consumed)} if callback else {}

    calls, slot = await _run_with_teardown(
        tmp_path, monkeypatch, arm, _hold_reports, _turn_actor="subagent", **said, **owed
    )

    assert taken == []
    assert calls == [_MESSAGE]
    assert [item["content"] for item in slot._held_reports] == [_MESSAGE]
    assert not slot.replays.armed(ReplayFamily.ENGINE_RETRY)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["process-died", "compaction-failed"])
async def test_an_unread_completion_is_reported_read_once_by_its_retry(tmp_path, monkeypatch, arm):
    taken: list[bool] = []

    calls, _slot = await _run_with_teardown(
        tmp_path,
        monkeypatch,
        arm,
        _slot_stop,
        notice="Compacting...",
        _turn_actor="subagent",
        _on_consumed=lambda consumed=True: taken.append(consumed),
    )

    assert calls == [_MESSAGE, _MESSAGE]
    assert taken == [True]


@pytest.mark.asyncio
async def test_a_stop_drops_the_retry_of_a_completion_the_model_already_read(tmp_path, monkeypatch):
    taken: list[bool] = []

    calls, slot = await _run_with_teardown(
        tmp_path,
        monkeypatch,
        "compaction-failed",
        _hold_reports,
        # The model's own output, though too blank to count as an answer.
        blank="\n",
        _turn_actor="subagent",
        _on_consumed=lambda consumed=True: taken.append(consumed),
    )

    assert taken == [True]
    assert calls == [_MESSAGE]
    assert slot._queue == [] and slot._held_reports == []
