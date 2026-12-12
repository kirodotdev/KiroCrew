"""A WhatsApp turn cut short by a cancel does not leave the working reaction on the message.

The dispatcher marks the operator's message with an hourglass when the turn starts and
swaps it for a tick or a warning sign when the turn ends. A cancel that unwinds the
turn (the client disconnecting on a channel reload or a gateway stop) must still reach
that swap: the renderer's teardown posts its error line, so the message ends on the
warning sign, never on the hourglass.
"""

from __future__ import annotations

import asyncio

import pytest
from test_whatsapp_dispatch import FakeProvider, _make, _react_msg

from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.whatsapp.transport_dispatch import REACTION_FAILED, REACTION_WORKING


class _HeldProvider(FakeProvider):
    """Streams nothing and holds the turn open until it is cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.streaming = asyncio.Event()

    async def stream(self, message: str):
        self.prompts.append(message)
        self.streaming.set()
        await asyncio.Event().wait()
        yield  # pragma: no cover - an async generator, like the real stream


async def _cancelled_turn(*, muted: bool = False) -> list[str]:
    d, _client, _sessions, transport = _make(provider=_HeldProvider())
    if muted:
        d.sessions.is_mirror_paused = lambda key, *, origin=False: True
    task = asyncio.ensure_future(d.handle_message(_react_msg(d, "do the thing")))
    await async_wait_until(
        lambda: _held_provider(d).streaming.is_set(),
        describe=lambda: "the turn never started",
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, default_timeout())
    return [e for _, e in transport.reactions]


def _held_provider(d) -> _HeldProvider:
    return d.sessions.provider


def test_a_muted_conversation_stays_unmarked_when_its_turn_is_cancelled() -> None:
    assert asyncio.run(_cancelled_turn(muted=True)) == []


def test_a_cancelled_turn_does_not_leave_the_working_reaction() -> None:
    reactions = asyncio.run(_cancelled_turn())
    assert reactions[0] == REACTION_WORKING
    assert reactions[-1] != REACTION_WORKING, f"the message still reads as working: {reactions}"
    assert reactions[-1] == REACTION_FAILED, reactions
