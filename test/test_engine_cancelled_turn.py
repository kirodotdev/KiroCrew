"""A turn the engine ends as ``cancelled`` with nobody pressing Stop.

The transport says who ended it (``AcpEvent.engine_cancelled``). The dashboard runner then
shows the no-reply notice and continues once. Every end that the person or Kiro Crew made
stays silent, and when the cause is not certain only the notice is shown.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from turn_harness import Do, Raise, ScriptedProvider, TurnScript, run_turn

from kiro_crew.acp import types_stop
from kiro_crew.acp.client import AcpClient, AcpError, AcpProcessDied, AcpPromptBusy
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_END_TURN,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner, responsive_chat, turn_credit_cap
from kiro_crew.dashboard.chat_utils import _ACTIVITY_NO_REPLY_CONTINUE_MSG
from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE_AFTER_WORK
from kiro_crew.recovery.ladder import CLASS_CAPACITY, InfraError
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CONTINUING = "continuing once from what already ran."
_ACP = Path(types_stop.__file__).parent


# ── who ended it: the transport ─────────────────────────────────────────────


def _handle() -> AcpSessionHandle:
    runtime = MagicMock(acp_backend=ACP_BACKEND_KAS, _killed=False, pid=None)
    runtime.send_notification = AsyncMock()
    runtime.send_response = AsyncMock()
    return AcpSessionHandle("s1", asyncio.Queue(), runtime)


def _client(tmp_path: Path) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_KAS)
    client._send_response = AsyncMock()  # type: ignore[method-assign]
    client._session_id = "s1"
    return client


def _cancel_of(reader):
    return reader.cancel if isinstance(reader, AcpSessionHandle) else reader.cancel_session


async def _stop(reader) -> None:
    await _cancel_of(reader)()


async def _own_cancel(reader) -> None:
    """A close, a compaction, a credit cap, a stalled tool: no person asked."""
    await _cancel_of(reader)(recovery=True)


async def _refused_permission(reader) -> None:
    await reader.reject_tool(7)


async def _declined_form(reader) -> None:
    reader._pending_elicitations[7] = SimpleNamespace(
        tool_call_id="t", mode="form", method="elicitation/create", is_form=True
    )
    reader._audit_elicitation_decision = (
        MagicMock() if isinstance(reader, AcpSessionHandle) else AsyncMock()
    )
    await reader.answer_elicitation(7, "decline")


async def _ended_process(reader) -> None:
    if isinstance(reader, AcpSessionHandle):
        reader._runtime._killed = True
    else:
        reader._kill_sent = (15, "stop requested")


async def _nothing(_reader) -> None:
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["handle", "client"])
@pytest.mark.parametrize(
    "before, engine",
    [
        (_nothing, True),
        (_stop, False),
        (_own_cancel, False),
        (_ended_process, False),
        (_refused_permission, None),
        (_declined_form, None),
    ],
)
async def test_the_transport_says_who_cancelled(tmp_path, transport, before, engine) -> None:
    reader = _handle() if transport == "handle" else _client(tmp_path)
    await before(reader)
    assert types_stop.engine_cancelled(reader, STOP_REASON_CANCELLED) is engine


async def _ended_session(reader) -> None:
    """Closing the session of a turn that still runs: the engine can answer either way."""
    reader._runtime.terminate_session = AsyncMock()
    reader.keep_transcript = True
    await reader.destroy()


@pytest.mark.asyncio
async def test_closing_the_session_is_never_the_engines_own_cancel() -> None:
    handle = _handle()
    await _ended_session(handle)
    assert types_stop.engine_cancelled(handle, STOP_REASON_CANCELLED) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["handle", "client"])
@pytest.mark.parametrize("can_ask", [True, False])
async def test_a_form_the_transport_declines_itself_is_a_doubt(tmp_path, transport, can_ask):
    reader = _handle() if transport == "handle" else _client(tmp_path)
    reader.accepts_elicitation = can_ask
    reader._audit_elicitation_decision = MagicMock() if transport == "handle" else AsyncMock()
    schema = "not an object" if can_ask else {"type": "object", "properties": {}}
    form = {"sessionId": "s1", "mode": "form", "message": "Which one?", "requestedSchema": schema}
    request = JsonRpcMessage(id=9, method="elicitation/create", params=form)
    assert await reader._handle_elicitation_request(request) is None
    assert types_stop.engine_cancelled(reader, STOP_REASON_CANCELLED) is None


@pytest.mark.asyncio
async def test_a_cancel_for_an_earlier_turn_is_a_doubt_for_the_next_turn_only() -> None:
    handle = _handle()
    handle._abandoned_prompt_id = 3
    handle._wait_for_response = AsyncMock(  # type: ignore[method-assign]
        return_value=JsonRpcMessage(id=3, result={})
    )
    await handle._close_abandoned_turn()
    types_stop.open_cancel_doubt(handle)
    assert types_stop.engine_cancelled(handle, STOP_REASON_CANCELLED) is None
    types_stop.open_cancel_doubt(handle)
    assert types_stop.engine_cancelled(handle, STOP_REASON_CANCELLED) is True


@pytest.mark.asyncio
async def test_a_turns_refusal_is_no_doubt_about_the_next_turn(tmp_path) -> None:
    """The refused turn can end on an error, which never reads the doubt."""
    end = JsonRpcMessage(id=3, result={"stopReason": STOP_REASON_CANCELLED})
    client = _client(tmp_path)
    await _refused_permission(client)
    client.ensure_ready = AsyncMock()  # type: ignore[method-assign]
    client._is_process_alive = lambda: True  # type: ignore[method-assign]
    client._send_prompt = AsyncMock(return_value=3)  # type: ignore[method-assign]
    client._read_message = AsyncMock(return_value=end)  # type: ignore[method-assign]
    events = [e async for e in client.stream_events("go", timeout=FALLBACK_TIMEOUT_SECS)]
    assert [e.engine_cancelled for e in events if e.kind == EVENT_COMPLETE] == [True]

    types_stop.open_cancel_doubt(handle := _handle())
    await _refused_permission(handle)
    types_stop.open_cancel_doubt(handle)
    assert types_stop.engine_cancelled(handle, STOP_REASON_CANCELLED) is True


@pytest.mark.asyncio
async def test_answering_an_old_request_is_no_doubt_about_the_prompt_sent_after_it() -> None:
    handle = _handle()
    asked = {"sessionId": "s1", "toolCall": {"toolCallId": "old", "title": "an old call"}}
    handle._queue.put_nowait(
        JsonRpcMessage(id=8, method="session/request_permission", params=asked)
    )
    handle._audit_handle_reject = MagicMock()  # type: ignore[method-assign]

    async def send(_method, _params, **_kwargs) -> int:
        handle._queue.put_nowait(JsonRpcMessage(id=3, result={"stopReason": "cancelled"}))
        return 3

    handle._runtime.send_request = send
    events = [e async for e in handle.prompt("go", timeout=FALLBACK_TIMEOUT_SECS)]
    assert handle._runtime.send_response.await_count == 1
    assert [e.engine_cancelled for e in events if e.kind == EVENT_COMPLETE] == [True]


@pytest.mark.asyncio
async def test_an_engine_started_again_after_a_failed_start_was_not_ended() -> None:
    runtime = AcpRuntime(sandbox_mode="off")
    await runtime.kill(expected=True, reason="failed start")
    runtime._process_tree_confirmed_dead = True
    assert await runtime._revive_after_failed_start() is True
    assert runtime._killed is False


@pytest.mark.asyncio
async def test_ending_the_process_is_recorded() -> None:
    runtime = AcpRuntime(sandbox_mode="off")
    assert runtime._killed is False
    await runtime.kill(expected=True, reason="memory")
    assert runtime._killed is True


@pytest.mark.asyncio
async def test_both_transports_put_it_on_the_terminal_event(tmp_path) -> None:
    end = JsonRpcMessage(id=3, result={"stopReason": STOP_REASON_CANCELLED})
    handle = _handle()
    handle._turn_done.clear()
    handle._queue.put_nowait(end)
    events = [e async for e in handle._dispatch_events(3, FALLBACK_TIMEOUT_SECS)]
    assert [
        getattr(e, "engine_cancelled", "not said") for e in events if e.kind == EVENT_COMPLETE
    ] == [True]

    client = _client(tmp_path)
    client.ensure_ready = AsyncMock()  # type: ignore[method-assign]
    client._is_process_alive = lambda: True  # type: ignore[method-assign]
    client._send_prompt = AsyncMock(return_value=3)  # type: ignore[method-assign]
    client._read_message = AsyncMock(return_value=end)  # type: ignore[method-assign]
    events = [e async for e in client.stream_events("go", timeout=FALLBACK_TIMEOUT_SECS)]
    assert [
        getattr(e, "engine_cancelled", "not said") for e in events if e.kind == EVENT_COMPLETE
    ] == [True]


def test_every_cancel_sent_for_a_session_is_recorded() -> None:
    """A new ``session/cancel`` sender that records nothing would read as the engine's own."""
    unrecorded = []
    for path in sorted(_ACP.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.parse(source).body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = ast.get_source_segment(source, node) or ""
            # A cancel that names a native child leaves the session's own turn running.
            if "METHOD_CANCEL" not in body or '"sessionId": child_sid' in body:
                continue
            if "_cancelled = True" not in body and "_stray_cancel = True" not in body:
                unrecorded.append(f"{path.name}:{node.name}")
    assert unrecorded == [
        # It is told of a cancel another function sent, and sends none.
        "engine_stuck_fabric.py:note_notification",
        # It repeats a cancel that ``cancel`` recorded, so it only reads the record.
        "session_handle_turn.py:_run_turn",
    ]


# ── what the chat does with it: the runner ──────────────────────────────────


class _Kas(ScriptedProvider):
    """An engine whose conversation keeps a cancelled turn."""

    backend = ACP_BACKEND_KAS

    @property
    def capabilities(self):
        return capabilities_for(self.backend)


class _KiroCli(_Kas):
    """An engine that drops a cancelled turn from its conversation."""

    backend = ACP_BACKEND_KIRO


_WORK = (
    AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="search"),
    AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="timed out", tool_final=True),
)


def _cancelled(engine: bool | None) -> AcpEvent:
    event = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
    event.engine_cancelled = engine
    return event


def _shown(record) -> list[str]:
    return [row["content"] for row in record.window if row["role"] == "notice"]


def _continuations(record) -> int:
    """How many continuations the queue hand-off started: each opens with its own row."""
    return sum(_ACTIVITY_NO_REPLY_CONTINUE_MSG in str(row["content"]) for row in record.window)


_COMPACTED = (
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed"),
)
_NOT_COMPACTED = (_COMPACTED[0], AcpEvent(kind=EVENT_COMPACTION_STATUS, text="failed"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "more", [(), _COMPACTED, _NOT_COMPACTED], ids=["plain", "compacted", "compaction_failed"]
)
async def test_an_engine_cancel_after_work_says_so_and_continues_once(more) -> None:
    question = AcpEvent(kind=EVENT_STEER_CONSUMED, text="and the release notes?")
    events = [*_WORK, question, *more, _cancelled(True)]
    record = await run_turn(TurnScript(events=events, provider=_Kas))
    assert [text for text in _shown(record) if text.endswith(_CONTINUING)] == _shown(record)[-1:]
    assert _continuations(record) == 1
    assert len(record.successors) == 1


def _ended(reason: str) -> AcpEvent:
    event = _cancelled(True)
    event.stop_reason = reason
    return event


async def _continued_slot(budget: int):
    """What the chat holds while the one continuation runs."""
    slots: list = []
    script = TurnScript(
        events=[*_WORK, _cancelled(True)],
        provider=_Kas,
        setup=lambda ctx: slots.append(ctx.slot),
    )
    record = await run_turn(script, config={"session": {"empty_response_max_continues": budget}})
    assert _continuations(record) == 1
    (successor,) = record.successors
    return slots[0], successor.kwargs["_queued_entries"]


def _spend_the_continuation(ctx) -> None:
    ctx.slot._empty_response_retries = 2
    ctx.slot._empty_episode_productive = True


#: How the drain runs the continuation a cancelled turn queued.
_AS_CONTINUATION: dict = {
    "message": _ACTIVITY_NO_REPLY_CONTINUE_MSG,
    "user_row": False,
    "run_kwargs": {
        "_synthetic_payload": True,
        "_queued_entries": ({getattr(turn_credit_cap, "_CANCEL_CONTINUATION_KEY", ""): True},),
    },
    "setup": _spend_the_continuation,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("budget_then", [1, 3])
@pytest.mark.parametrize(
    "events",
    [
        [*_WORK, _ended(STOP_REASON_CANCELLED)],
        [*_WORK, _ended(STOP_REASON_END_TURN)],
        [_ended(STOP_REASON_CANCELLED)],
        [*_WORK, *_COMPACTED, _ended(STOP_REASON_END_TURN)],
    ],
    ids=["cancelled", "no_reply", "cancelled_at_once", "compacted_no_reply"],
)
async def test_one_continuation_is_all_however_it_ends(budget_then, events) -> None:
    """A larger budget, one raised while it runs included, still gives a cancelled turn one,
    and the chat always says that it stopped."""
    continued, entries = await _continued_slot(budget_then)
    left = (continued._empty_response_retries, continued._empty_episode_productive)

    assert left == (2, True)
    script = TurnScript(
        events=events,
        provider=_Kas,
        **{
            **_AS_CONTINUATION,
            "run_kwargs": {"_synthetic_payload": True, "_queued_entries": entries},
        },
    )
    record = await run_turn(script, config={"session": {"empty_response_max_continues": 9}})
    assert _shown(record)[-1:] == [EMPTY_TURN_NOTICE_AFTER_WORK]
    assert not record.successors


class _KasAtCapacity(_Kas):
    """The turn's last tool call was refused for capacity."""

    last_infra_error = InfraError(CLASS_CAPACITY, retry_after_secs=0.01)


class _KasLostItsSummary(_Kas):
    """A compaction failed for a reason that passes."""

    last_compaction_transient = True


class _KasRefusedACall(_Kas):
    """The transport refused a tool call and could not tell the model why."""

    undelivered_host_refusals = (("search", "its name could not be read", "policy"),)


_LATER_RECOVERIES = {
    "capacity_retry": (_KasAtCapacity, [*_WORK, _ended(STOP_REASON_END_TURN)]),
    "promise_only": (
        _Kas,
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="I'll run the tests now."),
            _ended(STOP_REASON_END_TURN),
        ],
    ),
    "refused_call": (_KasRefusedACall, [*_WORK, _ended(STOP_REASON_END_TURN)]),
    "tool_stall": (_Kas, [*_WORK, _ended(STOP_REASON_TOOL_STALL)]),
    "stalled_turn": (_Kas, [*_WORK, _ended(STOP_REASON_STALE_RECOVER)]),
    "unacked_error": (_Kas, [*_WORK, _ended("error: connection lost")]),
    "compaction_failed": (_KasLostItsSummary, [_ended(STOP_REASON_COMPACTION_FAILED)]),
    "process_died": (_Kas, [*_WORK, Raise(AcpProcessDied("pipe broken"))]),
    "busy": (_Kas, [Raise(AcpPromptBusy("a prompt is already in progress"))]),
    "model_error": (_Kas, [Raise(AcpError("the model returned a 5xx", transient=True))]),
    "model_error_after_work": (
        _Kas,
        [*_WORK, Raise(AcpError("the model returned a 5xx", transient=True))],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", list(_LATER_RECOVERIES))
@pytest.mark.parametrize("continued", [True, False])
async def test_no_other_recovery_follows_the_one_continuation(how, continued) -> None:
    """Each of these sends one more prompt after an ordinary turn, and none after the one
    continuation of a turn the engine cancelled."""
    provider, events = _LATER_RECOVERIES[how]
    script = TurnScript(events=events, provider=provider, **(_AS_CONTINUATION if continued else {}))
    record = await run_turn(script)
    assert bool(record.successors) is not continued
    if how == "promise_only" and continued:
        assert any("one automatic retry is already spent" in text for text in _shown(record))


@pytest.mark.asyncio
async def test_an_earlier_requests_error_does_not_stop_the_continuation() -> None:
    """``_request_error`` is the capped request's own, and outlives it on the chat."""

    def continuation(ctx) -> None:
        _spend_the_continuation(ctx)
        ctx.slot._request_error = "an earlier request failed"

    reply = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply")
    script = TurnScript(
        events=[reply, _ended(STOP_REASON_END_TURN)],
        provider=_Kas,
        **{**_AS_CONTINUATION, "setup": continuation},
    )
    record = await run_turn(script)
    assert "the reply" in [row["content"] for row in record.window]


@pytest.mark.asyncio
@pytest.mark.parametrize("synthetic", [False, True], ids=["user", "command_output"])
async def test_a_new_message_has_its_own_recoveries_again(synthetic) -> None:
    script = TurnScript(
        events=[Raise(AcpError("the model returned a 5xx", transient=True))],
        provider=_Kas,
        **_AS_CONTINUATION,
        then=TurnScript(
            events=[*_WORK, _cancelled(True)],
            provider=_Kas,
            user_row=not synthetic,
            run_kwargs={"_synthetic_payload": synthetic},
        ),
    )
    record = await run_turn(script)
    assert not record.successors
    assert record.then is not None and len(record.then.successors) == 1
    assert _continuations(record.then) == 1


@pytest.mark.asyncio
async def test_only_the_unedited_entry_keeps_the_cancel_mark() -> None:
    _, entries = await _continued_slot(1)
    (entry,) = entries
    # An intervening agent turn settles the slot's counters and hands the waiting
    # entry back to the drain. It cannot take the mark with it.
    intervening = TurnScript(
        events=[AcpEvent(kind=EVENT_TEXT_CHUNK, text="agent report"), _ended(STOP_REASON_END_TURN)],
        provider=_Kas,
        user_row=False,
        run_kwargs={"_agent_started": True},
        setup=lambda ctx: ctx.slot._queue.append(dict(entry)),
    )
    (handoff,) = (await run_turn(intervening)).successors
    drained_entries = handoff.kwargs["_queued_entries"]
    for drained in [(), ({**entry, "edit_rev": 1},), drained_entries]:
        script = TurnScript(
            events=[Raise(AcpPromptBusy("a prompt is already in progress"))],
            provider=_Kas,
            run_kwargs={"_synthetic_payload": True, "_queued_entries": drained},
        )
        record = await run_turn(script)
        assert bool(record.successors) is (drained is not drained_entries)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, engine", [(_Kas, None), (_KiroCli, True)])
async def test_without_certainty_or_kept_history_only_the_notice_is_shown(provider, engine) -> None:
    record = await run_turn(TurnScript(events=[*_WORK, _cancelled(engine)], provider=provider))
    assert _shown(record) == [EMPTY_TURN_NOTICE_AFTER_WORK]
    assert not record.successors


def _press_stop(ctx) -> None:
    ctx.slot._stopping = True


def _stop_that_already_ended(ctx) -> None:
    ctx.slot._stop_generation += 1


def _stop_in_a_linked_channel(ctx) -> None:
    ctx.state.sessions.stop_generation.side_effect = lambda *_a, **_k: 1


def _replace_the_turn_with_a_message(ctx) -> None:
    """Run now, or a steer into a running wait: the newer message takes the turn."""
    responsive_chat.turn_state(ctx.slot).interrupted = True


def _close_the_chat(ctx) -> None:
    ctx.slot.begin_close()


def _remove_the_chat(ctx) -> None:
    ctx.state._slots.pop(ctx.slot.key)


def _replace_the_session(ctx) -> None:
    """A compaction's respawn, the memory guard, an idle sweep: the session is another."""
    ctx.state.sessions.get_provider.side_effect = lambda _key: object()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop",
    [
        _press_stop,
        _stop_that_already_ended,
        _stop_in_a_linked_channel,
        _replace_the_turn_with_a_message,
        _close_the_chat,
        _remove_the_chat,
        _replace_the_session,
    ],
)
async def test_every_stop_stays_silent_whatever_the_transport_says(stop) -> None:
    record = await run_turn(TurnScript(events=[*_WORK, Do(stop), _cancelled(True)], provider=_Kas))
    assert _shown(record) == []
    assert not record.successors


@pytest.mark.asyncio
async def test_a_restart_stays_silent(monkeypatch) -> None:
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda _state: True)
    record = await run_turn(TurnScript(events=[*_WORK, _cancelled(True)], provider=_Kas))
    assert _shown(record) == []
    assert not record.successors


@pytest.mark.asyncio
async def test_a_cancel_kiro_crew_sent_stays_silent() -> None:
    record = await run_turn(TurnScript(events=[*_WORK, _cancelled(False)], provider=_Kas))
    assert _shown(record) == []
    assert not record.successors


@pytest.mark.asyncio
async def test_a_cancelled_turn_with_a_reply_or_no_work_is_left_as_it_is() -> None:
    reply = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply")
    for events in ([*_WORK, reply, _cancelled(True)], [_cancelled(True)]):
        record = await run_turn(TurnScript(events=events, provider=_Kas))
        assert _shown(record) == []
        assert not record.successors


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "later",
    [(), _WORK, (AcpEvent(kind=EVENT_STEER_CONSUMED, text="and the release notes?"),)],
    ids=["answered", "tool", "steer"],
)
async def test_compaction_preserves_the_reply_until_new_work(later) -> None:
    reply = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply")
    record = await run_turn(
        TurnScript(events=[*_WORK, reply, *_COMPACTED, *later, _cancelled(True)], provider=_Kas)
    )
    assert "the reply" in [row["content"] for row in record.window]
    if later:
        assert _shown(record)[-1].endswith(_CONTINUING)
    else:
        assert not _shown(record)
    assert len(record.successors) == int(bool(later))


@pytest.mark.asyncio
async def test_a_reply_before_a_compaction_that_never_ended_is_a_reply() -> None:
    reply = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply")
    events = [*_WORK, reply, _COMPACTED[0], _cancelled(True)]
    record = await run_turn(TurnScript(events=events, provider=_Kas))
    assert "the reply" in [row["content"] for row in record.window]
    assert _shown(record) == []
    assert not record.successors


@pytest.mark.asyncio
async def test_the_engines_own_compaction_text_is_no_reply() -> None:
    notice = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Compacting...")
    notice.control_notice = True
    script = TurnScript(events=[*_WORK, notice, *_COMPACTED, _cancelled(True)], provider=_Kas)
    assert len((await run_turn(script)).successors) == 1
