"""A dashboard turn closes its provider's event stream when it ends.

The client holds a lock while its stream is open, so one left for the garbage collector
kept the next prompt, and every frame between turns, unread (Claude background Agents).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_acp_client_agent_started_turns import (
    _client,
    _feed,
    _stop_restarted_reader,
    _update,
)
from test_acp_session_handle_abandoned_turn import _make
from turn_harness import Raise, ScriptedProvider, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_KNOWN
from kiro_crew.dashboard import chat_runner
from kiro_crew.testing.wait import async_wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["completion", "error"])
async def test_a_turn_closes_its_event_stream(ending: str, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Any] = []  # what the runner reads, held so no garbage collector closes it
    read_by: list[Any] = []
    closed_by: list[Any] = []  # the loop's shutdown closes a leaked one, in another task
    wrap = chat_runner._disarming_first_event_notice

    def _held(turn: Any, events: Any) -> Any:
        opened.append(wrap(turn, events))
        return opened[-1]

    monkeypatch.setattr(chat_runner, "_disarming_first_event_notice", _held)

    class _Provider(ScriptedProvider):
        async def _watched(self, events: AsyncIterator[AcpEvent]) -> AsyncIterator[AcpEvent]:
            read_by.append(asyncio.current_task())
            try:
                async for event in events:
                    yield event
            finally:
                closed_by.append(asyncio.current_task())

        def stream(self, message: str, *, allow_image: bool = True) -> AsyncIterator[AcpEvent]:
            return self._watched(super().stream(message, allow_image=allow_image))

    last = (
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
        if ending == "completion"
        else Raise(RuntimeError("stream lost"))
    )
    events = [AcpEvent(kind=EVENT_TEXT_CHUNK, text="hi"), last]
    await run_turn(TurnScript(events=events, provider=_Provider))
    assert len(opened) == 1 and closed_by == read_by


@pytest.mark.asyncio
async def test_a_cancel_during_the_close_still_hands_the_session_back() -> None:
    """The turn's deadline or a closed tab can land while the stream's teardown waits."""
    landed: list[bool] = []
    turns: list[asyncio.Task[Any]] = []

    class _Provider(ScriptedProvider):
        async def _slow_to_close(self, events: AsyncIterator[AcpEvent]) -> AsyncIterator[AcpEvent]:
            try:
                async for event in events:
                    yield event
            finally:
                task = asyncio.current_task()
                assert task is not None
                turns.append(task)
                task.cancel()
                try:
                    await asyncio.sleep(0)
                except asyncio.CancelledError:
                    landed.append(True)
                    raise

        def stream(self, message: str, *, allow_image: bool = True) -> AsyncIterator[AcpEvent]:
            return self._slow_to_close(super().stream(message, allow_image=allow_image))

    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    events = [AcpEvent(kind=EVENT_TEXT_CHUNK, text="hi"), done]
    record = await run_turn(TurnScript(events=events, provider=_Provider))
    assert landed == [True]
    assert [turn.cancelled() for turn in turns] == [True]  # held, not swallowed
    assert [call.name for call in record.session_calls].count("release") == 1
    assert [frame.kind for frame in record.ws_frames].count("chat_done") == 1


# What such a close finds on each harness: one client holds a process of its own, the
# other a session of a shared one, and every harness's stream is one of the two.


async def _read_to_completion(stream: AsyncGenerator[AcpEvent, None]) -> str:
    """Read *stream* as the runner does: leave at the completion, then close it."""
    text = ""
    async for event in stream:
        if event.kind == EVENT_COMPLETE:
            break
        text += event.text or ""
    await stream.aclose()
    return text


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN), ids=lambda name: name or "kiro")
async def test_a_closed_stream_leaves_a_session_ready_for_the_next_prompt(backend: str) -> None:
    client, reader, _proc = _client(backend)
    client._session_id = "s1"
    client.ensure_ready = AsyncMock()
    streams = []  # held, so the garbage collector has no part in it
    for req_id in (1, 2):
        client._send_prompt = AsyncMock(return_value=req_id)
        chunk = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}}
        _feed(reader, _update(chunk))
        _feed(reader, {"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        streams.append(client.stream_events("go"))
        assert await _read_to_completion(streams[-1]) == "hi"
        await async_wait_until(lambda: not client._turn_lock.locked())
        assert client._turn_done.is_set()
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN), ids=lambda name: name or "kiro")
async def test_a_closed_stream_leaves_a_shared_session_ready_too(backend: str) -> None:
    handle, runtime = _make(compact_ends=True)
    runtime.acp_backend = backend
    for _ in range(2):
        assert "pong" in await _read_to_completion(handle.prompt("go"))
        # Not taken for a reader that left early, whose turn the next prompt would cancel.
        assert handle._turn_done.is_set() and handle._abandoned_prompt_id is None
    assert runtime.wire == ["prompt", "prompt"]
