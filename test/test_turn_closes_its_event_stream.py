"""A dashboard turn closes its provider's event stream when it ends.

The client holds a lock while its stream is open, so one left for the garbage collector
kept the next prompt, and every frame between turns, unread (Claude background Agents).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from turn_harness import Raise, ScriptedProvider, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.dashboard import chat_runner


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
