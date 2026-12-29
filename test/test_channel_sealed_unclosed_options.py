"""A reply that ends on an unclosed ``[OPTIONS:`` line keeps that line when it seals.

``split_options_trailer(hide_partial=True)`` holds a trailing ``[OPTIONS: …``
fragment back from a LIVE frame, because the next frame re-renders it. The sealed
answer is the end of the stream: nothing re-renders it, so a fragment still there
is the assistant's own text, the reading the buffered surfaces already take (the
helper's default, Webex's final answer, the dashboard's final segment) and the
reading these renderers already take for a partial control tag at the same seal.

Each case drives the real ``TurnDriver`` into the channel's real renderer, with a
fake platform client, and reads what the client was asked to show.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import FakeClient as DiscordFakeClient
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeClient as TelegramFakeClient
from test_wecom_renderer import FakeClient as WeComFakeClient
from test_wecom_renderer import _renderer as wecom_renderer

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging import TurnDriver
from kiro_crew.teams.renderer import TeamsRenderer
from kiro_crew.teams.transport import TEAMS_CAPABILITIES
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

QUESTION = "I can deploy now or wait for the review. Which do you want?"
UNCLOSED = "[OPTIONS: Deploy now | Wait for review"


class _Provider:
    def __init__(self, chunks: list[str]) -> None:
        self.events = [AcpEvent(kind=EVENT_TEXT_CHUNK, text=c) for c in chunks]
        self.events.append(AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"))

    async def stream(self, message: str) -> Any:
        for event in self.events:
            yield event

    async def approve_tool(self, request_id: Any, *, always: bool = False) -> None:
        return None

    async def reject_tool(self, request_id: Any) -> None:
        return None


class _TeamsClient:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.cards: list[dict] = []

    async def send_typing(self, conversation_id: str, service_url: str) -> None:
        return None

    async def send_message(self, conversation_id: str, content: str, service_url: str) -> str:
        self.texts.append(content)
        return f"mid-{len(self.texts)}"

    async def update_message(self, conversation_id, activity_id, content, service_url) -> bool:
        self.texts.append(content)
        return True

    async def send_card(self, conversation_id: str, card: dict, service_url: str) -> str:
        self.cards.append(card)
        return f"card-{len(self.cards)}"

    async def update_card(self, conversation_id, activity_id, card, service_url) -> bool:
        self.cards.append(card)
        return True


# Each factory returns the renderer and a reader of what the client was asked to
# show: the message texts, and every control payload (keyboard, components, card)
# attached to them.
Shown = tuple[list[str], list[str]]


def _teams() -> tuple[Any, Any]:
    client = _TeamsClient()
    renderer = TeamsRenderer(client, "conv-1", "https://smba.example/", TEAMS_CAPABILITIES)
    return renderer, lambda: (list(client.texts), [repr(card) for card in client.cards])


def _telegram() -> tuple[Any, Any]:
    client = TelegramFakeClient()
    renderer = TelegramRenderer(client, 55, TELEGRAM_CAPABILITIES, session_key="telegram:1:0")

    def shown() -> Shown:
        sent = [(text, markup) for text, markup in client.sent]
        sent += [(text, markup) for _mid, text, markup in client.edits]
        sent += [(text, markup) for text, markup, _thread in client.rich_sent]
        controls = [repr(markup) for _text, markup in sent if markup]
        controls += [repr(markup) for _mid, markup in client.markup_edits if markup]
        return [str(text) for text, _markup in sent], controls

    return renderer, shown


def _discord() -> tuple[Any, Any]:
    client = DiscordFakeClient()
    renderer = DiscordRenderer(client, "chan1", DISCORD_CAPABILITIES, session_key="sk")

    def shown() -> Shown:
        sent = list(client.sent) + [(text, comps) for _mid, text, comps in client.edits]
        controls = [repr(comps) for _text, comps in sent if comps]
        controls += [repr(comps) for _mid, comps in client.component_edits if comps]
        return [str(text) for text, _comps in sent], controls

    return renderer, shown


def _wecom() -> tuple[Any, Any]:
    client = WeComFakeClient()
    return wecom_renderer(client), lambda: ([f["content"] for f in client.frames], [])


WIDGET_CHANNELS = {"teams": _teams, "telegram": _telegram, "discord": _discord}
# WeCom draws no controls: a complete marker becomes a numbered list
# (test_wecom_renderer.py), so it joins only the unclosed-marker case.
CHANNELS = {**WIDGET_CHANNELS, "wecom": _wecom}


async def _run(channel: str, chunks: list[str]) -> Shown:
    renderer, shown = CHANNELS[channel]()
    await TurnDriver(_Provider(chunks), renderer, approval_mode="auto").run("hi")
    return shown()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", sorted(CHANNELS))
async def test_a_sealed_reply_keeps_its_unclosed_options_line(channel: str) -> None:
    texts, controls = await _run(
        channel, [QUESTION + "\n\n", "[OPTIONS: Deploy now ", "| Wait for review"]
    )
    # The sealed message keeps the line the model wrote, as text, and offers no
    # controls: an unclosed marker is not a marker.
    assert any(QUESTION in t and UNCLOSED in t for t in texts), texts
    assert controls == [], controls


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", sorted(WIDGET_CHANNELS))
async def test_a_closed_trailer_still_becomes_choices_not_text(channel: str) -> None:
    """Control: a complete marker leaves the body and becomes the channel's controls."""
    texts, controls = await _run(
        channel, [QUESTION + "\n\n", "[OPTIONS: Deploy now | Wait for review]"]
    )
    assert not any("[OPTIONS" in t for t in texts), texts
    assert any("Deploy now" in c and "Wait for review" in c for c in controls), controls
