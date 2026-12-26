"""WhatsApp turn renderer: a turn that ends while the first bubble is being sent.

``on_done`` stops the coalescing flush before it finalizes. A send already handed to
the platform cannot be recalled by cancelling the task that awaits it, so cancelling
a flush that is inside ``send_rendered`` leaves the bubble on screen while the
renderer never learns its id. The final pass then opens the reply a second time.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.testing.wait import async_wait_until, await_until, finished
from kiro_crew.whatsapp import turn_renderer
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

CAPS = TransportCapabilities(max_message_chars=4096, max_buttons=0)
CHAT = "chat@s.whatsapp.net"


class WireTransport:
    """A transport whose first new bubble reaches the platform at once but answers late.

    The text is on the platform's side the moment the send starts, as with a send run on
    a worker thread: the awaiting task can be cancelled, the message cannot be recalled.
    """

    def __init__(self) -> None:
        self.screen: dict[str, str] = {}
        self.sends = 0
        self.in_flight = asyncio.Event()
        self.release = asyncio.Event()

    async def send_rendered(self, jid: str, content: str) -> str:
        self.sends += 1
        message_id = f"ID{self.sends}"
        self.screen[message_id] = content
        if self.sends == 1:
            self.in_flight.set()
            await self.release.wait()
        return message_id

    send_message = send_rendered

    async def send_image(self, jid: str, data: bytes, caption: str) -> str:
        return "IMG"

    async def edit_text(self, jid: str, message_id: str, text: str) -> bool:
        if message_id not in self.screen:
            return False
        self.screen[message_id] = text
        return True


class FakeClient:
    async def send_typing(self, jid: str, active: bool) -> None:
        return None


def _renderer() -> tuple[WhatsAppRenderer, WireTransport]:
    transport = WireTransport()
    return WhatsAppRenderer(transport, FakeClient(), CHAT, CAPS), transport


async def _end_turn_during_first_send(
    renderer: WhatsAppRenderer, transport: WireTransport, *, late_text: str = ""
) -> None:
    await await_until(transport.in_flight, what="the first bubble's send to start")
    if late_text:
        await renderer.on_text_chunk(late_text)
    done = asyncio.ensure_future(renderer.on_done())
    # ``on_done`` has stopped the flush (or begun waiting for it) once it is finalizing.
    await async_wait_until(lambda: renderer._finalized, describe=lambda: "on_done to start")
    transport.release.set()
    await finished(done, "on_done to finish")


@pytest.mark.asyncio
async def test_a_reply_that_ends_during_the_first_send_is_shown_once() -> None:
    renderer, transport = _renderer()
    await renderer.on_turn_start()
    await renderer.on_text_chunk("x" * 60)
    await _end_turn_during_first_send(renderer, transport)
    assert list(transport.screen.values()) == ["x" * 60]
    assert transport.sends == 1


@pytest.mark.asyncio
async def test_text_arriving_during_the_first_send_lands_in_that_one_bubble() -> None:
    renderer, transport = _renderer()
    await renderer.on_turn_start()
    await renderer.on_text_chunk("a" * 60)
    await _end_turn_during_first_send(renderer, transport, late_text="b" * 60)
    assert list(transport.screen.values()) == ["a" * 60 + "b" * 60]
    assert transport.sends == 1


@pytest.mark.asyncio
async def test_a_long_reply_ending_during_a_sealed_part_send_is_not_repeated() -> None:
    renderer, transport = _renderer()
    await renderer.on_turn_start()
    part = ("w" * 79 + "\n") * 50
    await renderer.on_text_chunk(part * 3)
    await _end_turn_during_first_send(renderer, transport)
    shown = list(transport.screen.values())
    assert "".join(shown).count("w" * 79) == 150, [len(s) for s in shown]


@pytest.mark.asyncio
async def test_a_reply_that_ends_between_sends_is_shown_once() -> None:
    renderer, transport = _renderer()
    transport.release.set()
    await renderer.on_turn_start()
    await renderer.on_text_chunk("k" * 60)
    await async_wait_until(lambda: transport.sends == 1, describe=lambda: "the first send")
    await renderer.on_done()
    assert list(transport.screen.values()) == ["k" * 60]


@pytest.mark.asyncio
async def test_a_flush_parked_on_its_throttle_is_still_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer, transport = _renderer()
    transport.release.set()
    await renderer.on_turn_start()
    await renderer.on_text_chunk("k" * 60)
    first = renderer._flush_task
    assert first is not None
    await finished(first, "the first flush")
    # A throttle no runner outlasts, so the second flush stays parked however slow
    # the run. Set after the first flush, whose wait is measured from loop time 0.
    monkeypatch.setattr(
        turn_renderer, "_EDIT_INTERVAL_S", 3600.0  # flake-ok: an hour, so the flush stays parked
    )
    await renderer.on_text_chunk("y" * 60)
    parked = renderer._flush_task
    assert parked is not None and parked is not first
    await asyncio.sleep(0)  # one loop turn: the new flush reaches its throttle sleep
    assert not parked.done()
    await finished(renderer.on_done(), "on_done to cancel the parked flush")
    assert parked.cancelled()
    assert list(transport.screen.values()) == ["k" * 60 + "y" * 60]
