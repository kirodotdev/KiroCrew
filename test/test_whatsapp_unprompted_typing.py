"""An unprompted WhatsApp group turn shows no "composing" presence.

An unprompted rules-mode group turn is one nobody addressed to the agent, and it
may end in silence. The channel keeps it invisible until it speaks: no phase
reaction (``_react``), no streamed bubble (``_schedule_flush``), no threshold
notice. The "composing" presence is a mark the whole group sees, so it follows
the same rule; a turn that stays silent must leave the group with nothing to
show it ran.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.whatsapp.group_gate import SILENCE_SENTINEL, GroupVerdict
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

CAPS = TransportCapabilities(max_message_chars=4096, max_buttons=0)
CHAT = "group-1@g.us"


class _Transport:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send_message(self, jid: str, content: str) -> str:
        self.sent.append((jid, content))
        return f"ID{len(self.sent)}"

    send_rendered = send_message


class _Client:
    """Records every presence update sent to the chat."""

    def __init__(self) -> None:
        self.typing: list[bool] = []

    async def send_typing(self, jid: str, active: bool) -> None:
        self.typing.append(active)


def _renderer(*, unprompted: bool) -> tuple[WhatsAppRenderer, _Transport, _Client]:
    transport, client = _Transport(), _Client()
    renderer = WhatsAppRenderer(
        transport,  # type: ignore[arg-type]
        client,  # type: ignore[arg-type]
        CHAT,
        CAPS,
        unprompted=unprompted,
    )
    return renderer, transport, client


@pytest.mark.asyncio
async def test_a_silent_unprompted_turn_sends_no_presence() -> None:
    renderer, transport, client = _renderer(unprompted=True)

    await renderer.on_turn_start()
    await asyncio.sleep(0)  # let the presence task, if one was armed, run its first send
    await renderer.on_tool_call("t1", "read file")
    await renderer.on_text_chunk(SILENCE_SENTINEL)
    await renderer.on_done()

    assert transport.sent == []
    assert client.typing == [], "the group must not see the agent compose a reply it withholds"


@pytest.mark.asyncio
async def test_an_unprompted_turn_that_speaks_shows_no_presence_before_the_reply() -> None:
    renderer, transport, client = _renderer(unprompted=True)

    await renderer.on_turn_start()
    await asyncio.sleep(0)  # let the presence task, if one was armed, run its first send
    await renderer.on_text_chunk("Actually, the answer is 42.")
    await renderer.on_done()

    assert len(transport.sent) == 1
    assert client.typing == []


@pytest.mark.asyncio
async def test_close_without_on_done_sends_no_presence_either() -> None:
    renderer, _, client = _renderer(unprompted=True)

    await renderer.on_turn_start()
    await asyncio.sleep(0)  # let the presence task, if one was armed, run its first send
    await renderer.close()

    assert client.typing == []


@pytest.mark.asyncio
async def test_a_prompted_turn_still_shows_and_clears_presence() -> None:
    renderer, _, client = _renderer(unprompted=False)

    await renderer.on_turn_start()
    await asyncio.sleep(0)  # let the presence task, if one was armed, run its first send
    await renderer.on_text_chunk("hello")
    await renderer.on_done()

    assert client.typing[0] is True
    assert client.typing[-1] is False


# -- through the real dispatcher -------------------------------------------------


def test_a_silent_unprompted_group_message_leaves_no_presence_in_the_group() -> None:
    from test_whatsapp_dispatch import _GROUP, FakeProvider, _make, _msg

    provider = FakeProvider(SILENCE_SENTINEL)
    d, client, _sessions, transport = _make(provider=provider)
    inbound = _msg("off-topic chatter", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, unprompted=True, rules="Only answer python.", may_steer=False
    )
    asyncio.run(d.handle_message(inbound))

    assert transport.sent == []
    assert client.typing == []


def test_an_addressed_group_message_still_shows_presence() -> None:
    from test_whatsapp_dispatch import _GROUP, FakeProvider, _make, _msg

    provider = FakeProvider("here is help")
    d, client, _sessions, transport = _make(provider=provider)
    inbound = _msg("@bot what is 6*7?", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(respond=True, unprompted=False)
    asyncio.run(d.handle_message(inbound))

    assert [t for _, t in transport.sent] == ["here is help"]
    assert client.typing and client.typing[-1] is False
