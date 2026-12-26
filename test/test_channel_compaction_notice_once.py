"""Telegram and Discord post one "Compacting context…" notice per compaction.

A backend reports a compaction as ``started`` and then ``completed`` or
``failed`` (kiro-cli's ``_kiro.dev/compaction/status`` frames in
``test/fixtures/acp_frames/kiro/compaction-live.jsonl``), and both renderers
post a new message for every ``COMPACTION`` event. Here the real
``TurnDriver`` drives each bridge's real renderer over its fake client, with
answer text between the statuses as in a live turn, and the test counts the
notices the client was asked to send.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import FakeClient as FakeDiscordClient
from telegram_helpers import FakeClient as FakeTelegramClient

from kiro_crew.acp.types import EVENT_COMPACTION_STATUS, EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging.driver import APPROVAL_AUTO, TurnDriver
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

_NOTICE = "Compacting context…"


class _Provider:
    """One turn: a line of text before each compaction status, then a last line."""

    def __init__(self, statuses: tuple[str, ...]) -> None:
        self._statuses = statuses

    async def stream(self, message: str, **kw: Any) -> Any:
        for status in self._statuses:
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Reading the logs. ")
            yield AcpEvent(kind=EVENT_COMPACTION_STATUS, text=status)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="The build broke at step 3.")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _telegram() -> tuple[Any, Any]:
    client = FakeTelegramClient()
    return client, TelegramRenderer(client, 42, TELEGRAM_CAPABILITIES, session_key="telegram:1")


def _discord() -> tuple[Any, Any]:
    client = FakeDiscordClient()
    return client, DiscordRenderer(client, "chan", DISCORD_CAPABILITIES, session_key="sk")


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", [_telegram, _discord], ids=["telegram", "discord"])
@pytest.mark.parametrize(
    ("statuses", "notices"),
    [
        pytest.param(("started", "completed"), 1, id="started-completed"),
        pytest.param(("started", "failed"), 1, id="started-failed"),
        pytest.param(("started", "completed", "started", "failed"), 2, id="two-compactions"),
        # A start whose end never came (a cancelled one sends none) leaves the
        # next start its own notice.
        pytest.param(("started", "started", "completed"), 2, id="start-without-end"),
        # A backend that reports only the end still gets one notice.
        pytest.param(("completed",), 1, id="end-only"),
    ],
)
async def test_each_compaction_posts_one_notice(
    bridge: Any, statuses: tuple[str, ...], notices: int
) -> None:
    client, renderer = bridge()
    driver = TurnDriver(_Provider(statuses), renderer, approval_mode=APPROVAL_AUTO)
    try:
        await driver.run("why did the build fail?")
    finally:
        await renderer.close()
    sent = [text for text, *_ in client.sent]
    assert sum(_NOTICE in text for text in sent) == notices, sent
