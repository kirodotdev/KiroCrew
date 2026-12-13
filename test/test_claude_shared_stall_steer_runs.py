"""A watchdog cancel of a shared claude turn reports the steers the model already ran.

claude keeps a steer a model cycle has started on through ``session/cancel``
(``acp.steering_wire.ClaudeSteerRuns``), so a stopped claude turn reports such a
steer consumed and the dashboard does not queue it to run again. The dispatch
loop's own cancels end the turn too: the tool-stall recovery (answered:
``tool_stall``; unanswered in the grace: ``stale_recover``) and the stale probe
the agent never answered (``stale_recover``). Each must report the steers the
turn ran, as the probe whose cancel the agent answered already does; otherwise
the steer is queued back and the worker runs it a second time. A steer the turn
never started on is still not reported, so it is delivered once from the queue,
and a codex steer is still reported only at a clean end.

Counts the ``EVENT_STEER_CONSUMED`` events the real dispatch loop yields. No
clock is waited on: the liveness oracle's verdict is handed in, an empty queue
read is the loop's watchdog tick, a spent grace is a negative one, and the
cancel's answer is queued the moment the cancel is sent.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_card_handshake_fields import live_init
from test_claude_shared_runtime import harness  # noqa: F401 - the fixture below
from test_claude_shared_runtime import _claude_runtime, _Plane

from kiro_crew.acp.liveness import VERDICT_DEAD
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    METHOD_CANCEL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    JsonRpcMessage,
    wrap_user_message,
)

pytestmark = pytest.mark.usefixtures("harness")

_STEER = "use the staging config"
_RAN = [wrap_user_message(_STEER)]


def _update(sid: str, update: dict[str, Any]) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": sid, "update": update})


def _cycle_result(sid: str) -> JsonRpcMessage:
    """The ``usage_update`` claude-agent-acp sends at a model cycle's result."""
    return _update(
        sid,
        {
            "sessionUpdate": "usage_update",
            "used": 15172,
            "size": 1000000,
            "cost": {"amount": 0.065472, "currency": "USD"},
        },
    )


def _answer_text(sid: str) -> JsonRpcMessage:
    return _update(
        sid,
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Switching to staging."},
            "messageId": "msg-1",
        },
    )


def _tool_call(sid: str) -> JsonRpcMessage:
    return _update(
        sid,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "toolu_fetch",
            "title": "Fetch",
            "kind": "fetch",
            "status": "pending",
            "rawInput": {"url": "https://example.invalid/"},
        },
    )


async def _injected(
    method: str, params: dict, on_registered: Any = None, on_answered: Any = None
) -> Any:
    """``send_request_for_answer``: the steer is answered ``injected`` at once."""
    fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    if on_registered is not None:
        on_registered(fut)
    fut.set_result({"outcome": "injected"})
    if on_answered is not None:
        on_answered()
    return fut


async def _steered_claude_turn(tmp_path: Any, sid: str) -> AcpSessionHandle:
    """A running shared claude turn that took a steer answered ``injected``.

    The steer's answer-read marker is on the session queue, where the reader puts it.
    """
    rt = _claude_runtime(_Plane({"sessionId": sid, "modes": {"currentModeId": "default"}}))
    handle = await rt.create_session(cwd=str(tmp_path), agent="kirocrew")
    rt._initialize_result = {"_meta": {"steering": {"supported": True}}}
    rt._session_harness_states[sid]._agent_version = "0.107.0"
    rt.send_request_for_answer = _injected  # type: ignore[method-assign]
    handle._turn_done.clear()
    handle._prompt_written = True
    assert await handle.steer(_STEER) is True
    return handle


async def _steered_codex_turn(tmp_path: Any, sid: str) -> AcpSessionHandle:
    """The same running turn on a shared codex runtime, its steer answered ``injected``."""
    rt = _claude_runtime(_Plane({}))  # a live fake process; no session is created on it
    rt._acp_backend = ACP_BACKEND_CODEX
    rt._initialize_result = live_init("codex/steering-live.jsonl")
    rt.send_request_for_answer = _injected  # type: ignore[method-assign]
    handle = AcpSessionHandle(sid, asyncio.Queue(), rt)
    handle._turn_done.clear()
    handle._prompt_starts += 1
    handle._prompt_written = True
    assert await handle.steer(_STEER) is True
    return handle


def _consumed(events: list[Any]) -> list[str]:
    return [e.text for e in events if e.kind == EVENT_STEER_CONSUMED]


def _stops(events: list[Any]) -> list[str]:
    return [e.stop_reason for e in events if e.kind == EVENT_COMPLETE]


class _ReadQueue:
    """The session queue, read without a clock: an empty read times out at once,
    which is the dispatch loop's empty-queue arm (its watchdog tick)."""

    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)

    async def get(self) -> Any:
        await asyncio.sleep(0)
        if self._items:
            return self._items.pop(0)
        raise asyncio.TimeoutError

    def get_nowait(self) -> Any:
        if not self._items:
            raise asyncio.QueueEmpty
        return self._items.pop(0)

    def put_nowait(self, item: Any) -> None:
        self._items.append(item)

    def qsize(self) -> int:
        return len(self._items)

    def empty(self) -> bool:
        return not self._items


async def _stalled_turn(
    handle: AcpSessionHandle, frames: list[JsonRpcMessage], *, answered: bool
) -> list[Any]:
    """Drive the real dispatch loop over *frames*, then read the open call DEAD.

    The watchdog cancels; with *answered* the agent answers ``cancelled`` at once,
    otherwise the grace is already spent when the stall waits for that answer.
    """
    req_id = 7
    queued = []
    while not handle._queue.empty():
        queued.append(handle._queue.get_nowait())  # the steer's answer-read marker
    handle._queue = _ReadQueue(queued + frames)  # type: ignore[assignment]
    # Judge the call on the first quiet tick; the oracle says what it read.
    handle._watchdog = WatchdogSettings(check_after_secs=-1.0)

    async def oracle(*, model_wait: bool) -> tuple[str, str]:
        return VERDICT_DEAD, "dead: the call's process is gone"

    handle._consult_oracle_offloaded = oracle  # type: ignore[method-assign]

    async def cancel(method: str, params: dict) -> None:
        if method != METHOD_CANCEL:
            return
        if answered:
            handle._queue.put_nowait(JsonRpcMessage(id=req_id, result={"stopReason": "cancelled"}))
        else:
            # Sent from inside cancel(), after it set the grace: spend it now.
            handle._cancel_grace_secs = -1.0

    handle._runtime.send_notification = cancel  # type: ignore[method-assign]
    events: list[Any] = []

    async def drive() -> None:
        async for ev in handle._dispatch_events(req_id, 120.0):
            events.append(ev)

    await asyncio.wait_for(drive(), 60.0)
    handle._turn_done.set()
    return events


@pytest.mark.parametrize(
    ("before_stall", "answered", "stop", "consumed"),
    [
        pytest.param(("cycle", "text", "tool"), True, STOP_REASON_TOOL_STALL, _RAN, id="ran"),
        pytest.param(("cycle", "tool"), True, STOP_REASON_TOOL_STALL, _RAN, id="ran-tool-only"),
        pytest.param(
            ("cycle", "text", "tool"), False, STOP_REASON_STALE_RECOVER, _RAN, id="unanswered"
        ),
        pytest.param(("tool",), True, STOP_REASON_TOOL_STALL, [], id="never-ran"),
    ],
)
def test_a_tool_stall_reports_the_steer_the_model_ran(
    tmp_path, before_stall, answered, stop, consumed
):
    """The model called a tool and the liveness oracle reads the call DEAD: the
    watchdog cancels and the turn ends. A claude call has no per-call silence
    class, so this oracle arm is the stall path it takes. A tool call before any
    cycle result means no cycle started on the steer: it stays unreported and is
    delivered once from the queue."""
    sid = "s-31"
    build = {"cycle": _cycle_result, "text": _answer_text, "tool": _tool_call}

    async def scenario() -> list[Any]:
        handle = await _steered_claude_turn(tmp_path, sid)
        events = await _stalled_turn(
            handle, [build[k](sid) for k in before_stall], answered=answered
        )
        await handle._runtime.terminate_session(sid)
        return events

    events = asyncio.run(scenario())
    assert _stops(events) == [stop]
    assert _consumed(events) == consumed, (
        f"reported consumed {_consumed(events)}, expected {consumed}: a steer the model "
        "ran and left unreported is queued and run again; one it never ran must stay queued"
    )
    complete = next(i for i, e in enumerate(events) if e.kind == EVENT_COMPLETE)
    assert all(e.kind != EVENT_STEER_CONSUMED for e in events[complete:])


def test_a_codex_steer_is_not_reported_on_a_tool_stall(tmp_path):
    """codex drops what was steered into a cancelled turn: its proven steer is
    reported only at a clean end, so the stall leaves it to the queue."""
    sid = "s-33"

    async def scenario() -> list[Any]:
        handle = await _steered_codex_turn(tmp_path, sid)
        assert handle._steers_accepted == _RAN, "the steer entered the turn"
        return await _stalled_turn(handle, [_tool_call(sid)], answered=True)

    events = asyncio.run(scenario())
    assert _stops(events) == [STOP_REASON_TOOL_STALL]
    assert _consumed(events) == []


async def _probed_turn(tmp_path: Any, sid: str, *, answered: bool) -> list[Any]:
    """The steer ran a cycle (cycle result, then text); then the watchdog's stale
    probe, as the stale arm sends it, answered at once or with its grace spent."""
    handle = await _steered_claude_turn(tmp_path, sid)
    for frame in (_cycle_result(sid), _answer_text(sid)):
        handle._queue.put_nowait(frame)
    sent: list[str] = []

    async def cancel(method: str, params: dict) -> None:
        sent.append(method)

    handle._runtime.send_notification = cancel  # type: ignore[method-assign]
    events: list[Any] = []

    async def drive() -> None:
        async for ev in handle._dispatch_events(9, 120.0):
            events.append(ev)
            if ev.kind == EVENT_TEXT_CHUNK and not sent:
                await handle.cancel(_stale_probe=True)
                if answered:
                    handle._queue.put_nowait(
                        JsonRpcMessage(id=9, result={"stopReason": "cancelled"})
                    )
                else:
                    # The loop's next pass reads the probe unanswered.
                    handle._cancel_grace_secs = -1.0

    await asyncio.wait_for(drive(), 60.0)
    handle._turn_done.set()
    await handle._runtime.terminate_session(sid)
    return events


@pytest.mark.parametrize("answered", [False, True], ids=["unanswered", "answered"])
def test_a_stale_probe_reports_the_steer_the_model_ran(tmp_path, answered):
    """The probe whose cancel the agent answered reports the steer (the prompt's
    own terminal); the one it never answered ends from the loop's
    unresponsive-cancel arm and must report it too."""
    events = asyncio.run(_probed_turn(tmp_path, "s-32", answered=answered))
    assert _stops(events) == [STOP_REASON_STALE_RECOVER]
    assert _consumed(events) == _RAN, (
        f"the steer the model already ran was reported consumed {len(_consumed(events))} "
        "times, not once; unreported, the dashboard queues it and the worker runs it again"
    )
