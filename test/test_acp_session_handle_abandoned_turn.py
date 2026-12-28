"""A prompt whose consumer leaves before its turn ends is closed before the next turn.

The case that matters is a ``/compact`` cut off by the caller's timeout (the Claude
compaction branch runs ``compact()`` under ``asyncio.wait_for`` and keeps the session).
The backend is still running that turn, and ``session/update`` frames carry no request id,
so without a fence its late output lands in the next turn's reply.

A runtime double that behaves like a real ACP backend: it answers turns in order, so an
unanswered turn ends before the next one starts, and ``session/cancel`` ends it at once.
No child process.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import aclosing
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    METHOD_CANCEL,
    METHOD_METADATA,
    METHOD_SESSION_UPDATE,
    UPDATE_SESSION_INFO,
    JsonRpcMessage,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, finished


class _Backend:
    """Answers each prompt with ``pong``; a ``/compact`` either ends at once or hangs.

    With ``hold_first_cancel`` the first ``session/cancel`` does not end the open turn:
    its answer is still on the way when the next cancel arrives, which ends it. With
    ``open_tool_call`` a prompt starts that tool call and stays open. ``frame_age`` is
    how long ago the session last received a frame, or ``None`` for never.
    """

    def __init__(
        self,
        queue: asyncio.Queue,
        *,
        compact_ends: bool,
        hold_first_cancel: bool = False,
        open_tool_call: str = "",
    ) -> None:
        self.pid = None
        self.is_alive = MagicMock(return_value=True)
        self.supports_image_prompt = False
        self.acp_backend = ""
        self._last_activity = time.monotonic()
        self.wire: list[str] = []
        self._queue = queue
        self._compact_ends = compact_ends
        self._hold_first_cancel = hold_first_cancel
        self._open_tool_call = open_tool_call
        self._open: int | None = None
        self._next_id = 0
        self.cancel_seen = asyncio.Event()
        self.frame_age: float | None = None

    def session_activity_at(self, session_id: str) -> float | None:
        # Computed when the handle reads it, so the age the cut line prints is
        # ``frame_age`` whatever the turn took.
        return None if self.frame_age is None else time.monotonic() - self.frame_age

    def mark_turn_active(self, session_id: str, active: bool) -> None:
        pass

    def _chunk(self, text: str) -> JsonRpcMessage:
        return JsonRpcMessage(
            method=METHOD_SESSION_UPDATE,
            params={
                "sessionId": "sA",
                "update": {"sessionUpdate": "agent_message_chunk", "text": text},
            },
        )

    def _end_open_turn(self, stop_reason: str) -> None:
        if self._open is None:
            return
        self._queue.put_nowait(self._chunk("LATE "))
        self._queue.put_nowait(JsonRpcMessage(id=self._open, result={"stopReason": stop_reason}))
        self._open = None

    async def send_request(self, method: str, params: dict, **_kwargs: object) -> int:
        self._next_id += 1
        req_id = self._next_id
        is_compact = "/compact" in json.dumps(params)
        self.wire.append("compact" if is_compact else "prompt")
        if is_compact:
            self._queue.put_nowait(self._chunk("compacting "))
            if self._compact_ends:
                self._queue.put_nowait(JsonRpcMessage(id=req_id, result={"stopReason": "end_turn"}))
            else:
                self._open = req_id
            return req_id
        # One turn at a time: a turn still running ends before this one starts.
        self._end_open_turn("end_turn")
        if self._open_tool_call:
            update = {
                "sessionUpdate": "tool_call",
                "toolCallId": self._open_tool_call,
                "title": "Writing notes.md",
                "kind": "edit",
                "_meta": {"kiro": {"toolName": "write"}},
            }
            self._queue.put_nowait(
                JsonRpcMessage(
                    method=METHOD_SESSION_UPDATE, params={"sessionId": "sA", "update": update}
                )
            )
            self._open = req_id
            return req_id
        self._queue.put_nowait(self._chunk("pong"))
        self._queue.put_nowait(JsonRpcMessage(id=req_id, result={"stopReason": "end_turn"}))
        return req_id

    async def send_notification(self, method: str, params: dict) -> None:
        self.wire.append(method)
        if method == METHOD_CANCEL:
            held = self._hold_first_cancel and not self.cancel_seen.is_set()
            self.cancel_seen.set()
            if not held:
                self._end_open_turn("cancelled")


def _make(
    *, compact_ends: bool, hold_first_cancel: bool = False
) -> tuple[AcpSessionHandle, _Backend]:
    queue: asyncio.Queue = asyncio.Queue()
    backend = _Backend(queue, compact_ends=compact_ends, hold_first_cancel=hold_first_cancel)
    return AcpSessionHandle("sA", queue, backend), backend


async def _reply(handle: AcpSessionHandle) -> str:
    events = [ev async for ev in handle.prompt("hello", timeout=5.0)]
    return "".join(ev.text or "" for ev in events if ev.kind == EVENT_TEXT_CHUNK)


@pytest.mark.asyncio
async def test_a_compact_abandoned_by_its_timeout_is_cancelled_before_the_next_turn():
    handle, backend = _make(compact_ends=False)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(handle.compact(), timeout=0.2)
    reply = await _reply(handle)

    assert reply == "pong", f"the next turn's reply carried the abandoned turn's output: {reply!r}"
    assert backend.wire == ["compact", METHOD_CANCEL, "prompt"]


@pytest.mark.asyncio
async def test_a_compact_that_ends_in_time_sends_no_cancel():
    handle, backend = _make(compact_ends=True)

    await finished(handle.compact(), "the compact that ends in time")
    reply = await _reply(handle)

    assert reply == "pong"
    assert backend.wire == ["compact", "prompt"]


@pytest.mark.asyncio
async def test_a_turn_cancelled_while_it_closes_the_abandoned_compact_leaves_the_fence():
    """The next turn's own caller gives up while that turn waits for the abandoned
    compact's answer. The turn after it must still close the compact first."""
    handle, backend = _make(compact_ends=False, hold_first_cancel=True)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(handle.compact(), timeout=0.2)
    closing = asyncio.ensure_future(_reply(handle))
    await await_until(backend.cancel_seen, what="the backend seeing the cancel")
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    reply = await finished(_reply(handle), "the turn after the cancelled one")

    assert (
        reply == "pong"
    ), f"the abandoned compact's output reached a later turn: {reply!r}; wire={backend.wire}"
    assert backend.wire == ["compact", METHOD_CANCEL, METHOD_CANCEL, "prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frame_age", "frame_note"),
    [(None, "no frame"), (3600.0, "last frame 3600s ago")],
)
async def test_a_turn_cut_mid_tool_names_the_open_call_the_session_and_the_last_frame(
    caplog, frame_age, frame_note
):
    """The next prompt clears the open-call map, so the cut is the one moment that can
    tie a later "prompt already in progress" on this session to the call still running.
    The last frame's age tells a backend still streaming at the cut from a silent one."""
    queue: asyncio.Queue = asyncio.Queue()
    backend = _Backend(queue, compact_ends=True, open_tool_call="tc-write-1")
    backend.frame_age = frame_age
    handle = AcpSessionHandle("sA", queue, backend, session_key="dashboard:slot-a")
    tool_seen = asyncio.Event()

    async def _consume_until_cut() -> None:
        async with aclosing(
            handle.prompt("write the notes", timeout=FALLBACK_TIMEOUT_SECS)
        ) as events:
            async for event in events:
                if event.kind == EVENT_TOOL_CALL:
                    tool_seen.set()
                    await asyncio.Event().wait()

    consumer = asyncio.ensure_future(_consume_until_cut())
    with caplog.at_level("WARNING", logger="kiro_crew.acp.session_handle"):
        await await_until(tool_seen, what="the tool call reaching the consumer")
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(consumer, what="the cut consumer unwinding")

    assert "cut before its terminal" in caplog.text
    assert "[session=dashboard:slot-a sid=sA]" in caplog.text
    assert "open tool calls: 'tc-write-1' ('write', open " in caplog.text
    assert f"s); {frame_note}" in caplog.text


class _BillingBackend(_Backend):
    """A backend that bills the open prompt as it ends: ``late`` goes out before its answer."""

    def __init__(self, queue: asyncio.Queue, late: list[JsonRpcMessage]) -> None:
        super().__init__(queue, compact_ends=True, open_tool_call="tc-write-1")
        self._late = late

    def _end_open_turn(self, stop_reason: str) -> None:
        if self._open is not None:
            for frame in self._late:
                self._queue.put_nowait(frame)
        super()._end_open_turn(stop_reason)


def _metadata(credits: float, *, ownerless: bool = False) -> JsonRpcMessage:
    frame = JsonRpcMessage(
        method=METHOD_METADATA,
        params={"sessionId": "sA", "meteringUsage": [{"unit": "credit", "value": credits}]},
    )
    frame.fanout_no_owner = ownerless
    return frame


def _kas_turn_completion(credits: float) -> JsonRpcMessage:
    update = {
        "sessionUpdate": UPDATE_SESSION_INFO,
        "_meta": {
            "kiro": {
                "kind": "turn_completion",
                "promptTurnSummaries": [{"usage": credits, "unit": "credit"}],
            }
        },
    }
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": "sA", "update": update}
    )


async def _cut_mid_tool(handle: AcpSessionHandle) -> None:
    """Leave a prompt at its first tool call, as a caller's timeout does."""
    tool_seen = asyncio.Event()

    async def _consume() -> None:
        async with aclosing(handle.prompt("write", timeout=FALLBACK_TIMEOUT_SECS)) as events:
            async for event in events:
                if event.kind == EVENT_TOOL_CALL:
                    tool_seen.set()
                    await asyncio.Event().wait()

    consumer = asyncio.ensure_future(_consume())
    await await_until(tool_seen, what="the tool call reaching the consumer")
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(consumer, what="the cut consumer unwinding")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend_id", "late", "billed"),
    [
        ("", [_metadata(1.0), _metadata(0.5)], 1.5),
        ("", [_metadata(1.5, ownerless=True)], 0.0),
        ("", [], 0.0),
        (ACP_BACKEND_KAS, [_kas_turn_completion(1.5)], 1.5),
    ],
    ids=["metadata", "co-tenant-metadata", "nothing-billed", "kas-turn-completion"],
)
async def test_closing_a_cut_turn_bills_what_its_close_reads_to_that_turn(backend_id, late, billed):
    queue: asyncio.Queue = asyncio.Queue()
    backend = _BillingBackend(queue, late)
    backend.acp_backend = backend_id
    handle = AcpSessionHandle("sA", queue, backend)
    await _cut_mid_tool(handle)
    cut_turn_stats = handle.last_prompt_stats

    await finished(handle.close_abandoned_turn(), "the cut turn's close")

    assert handle.last_prompt_stats is cut_turn_stats
    assert cut_turn_stats.credits == billed
    backend._open_tool_call = ""
    reply = await _reply(handle)
    assert reply == "pong"
    assert backend.wire == ["prompt", METHOD_CANCEL, "prompt"], "the next prompt closed it again"
    assert handle.last_prompt_stats.credits == 0.0, "the next turn was billed the cut one's credits"


@pytest.mark.asyncio
async def test_closing_with_no_cut_turn_sends_nothing():
    handle, backend = _make(compact_ends=True)
    await _reply(handle)

    await finished(handle.close_abandoned_turn(), "a close with nothing to close")

    assert backend.wire == ["prompt"]
