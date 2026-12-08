"""One compaction posts one "Compacting context…" message on Telegram and Discord.

kiro-cli reports an automatic mid-turn compaction as two
``_kiro.dev/compaction/status`` frames, ``started`` and then ``completed``
(``test/fixtures/acp_frames/kiro/compaction-live.jsonl``), and a failed one as
``started`` then ``failed``. The Telegram and Discord renderers post
"🗜 Compacting context…" as a new message for each ``COMPACTION`` event, so the
channel ``TurnDriver`` hands them one per compaction: it holds back an end whose
previous compaction status was a start. A start with no end of its own (the
Claude backend settles an automatic compaction only at turn end, and a native
cancel sends no end) does not hide the next one, and a backend that reports
only a terminal status still gets its one notice. The real ``TurnDriver``
drives each bridge's real renderer against its fake client; the test counts
the notices the client was asked to send.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from discord_helpers import FakeClient as DiscordFake
from telegram_helpers import FakeClient as TelegramFake

from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    AcpEvent,
)
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging import TurnDriver
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

_NOTICE = "Compacting context…"


class _Provider:
    """A turn that answers, compacts with *statuses* mid-turn, then answers on."""

    def __init__(self, statuses: tuple[str, ...]) -> None:
        self.statuses = statuses

    async def stream(self, message: str, **kw: Any):
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Reading the logs first. ")
        for status in self.statuses:
            yield AcpEvent(kind=EVENT_COMPACTION_STATUS, text=status)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="The build broke at step 3.")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


class _SettledAtTurnEndProvider:
    """A compaction reported as ``started`` mid-turn and settled by one end at
    turn end, after the text and tool events between, as the Claude backend
    (``completed``) and the codex runtime (``failed``) synthesize it."""

    def __init__(self, end: str) -> None:
        self.end = end

    async def stream(self, message: str, **kw: Any):
        yield AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Reading the logs first. ")
        yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="grep", tool_final=False)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="The build broke at step 3.")
        yield AcpEvent(kind=EVENT_COMPACTION_STATUS, text=self.end, synthesized=True)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _telegram() -> tuple[Any, Callable[[], list[str]]]:
    client = TelegramFake()
    renderer = TelegramRenderer(
        client, 55, TELEGRAM_CAPABILITIES, session_key="telegram:1:0"  # type: ignore[arg-type]
    )
    return renderer, lambda: [text for text, *_ in client.sent]


def _discord() -> tuple[Any, Callable[[], list[str]]]:
    client = DiscordFake()
    renderer = DiscordRenderer(
        client, "chan1", DISCORD_CAPABILITIES, session_key="sk"  # type: ignore[arg-type]
    )
    return renderer, lambda: [text for text, *_ in client.sent]


_BRIDGES = {"telegram": _telegram, "discord": _discord}


def _notices(bridge: str, statuses: tuple[str, ...]) -> tuple[int, list[str]]:
    return _notices_from(bridge, _Provider(statuses))


def _notices_from(bridge: str, provider: Any) -> tuple[int, list[str]]:
    renderer, sent = _BRIDGES[bridge]()
    driver = TurnDriver(provider, renderer, approval_mode="auto")

    async def turn() -> None:
        try:
            await driver.run("why did the build fail?")
        finally:
            await renderer.close()

    asyncio.run(turn())
    messages = sent()
    return sum(_NOTICE in text for text in messages), messages


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize(
    "statuses",
    [("started", "completed"), ("started", "failed")],
    ids=["completed", "failed"],
)
def test_one_compaction_posts_one_notice(bridge: str, statuses: tuple[str, ...]) -> None:
    count, messages = _notices(bridge, statuses)
    assert count == 1, messages


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize("end", ["completed", "failed"])
def test_an_end_settled_at_turn_end_posts_no_second_notice(bridge: str, end: str) -> None:
    count, messages = _notices_from(bridge, _SettledAtTurnEndProvider(end))
    assert count == 1, messages


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize("first_end", ["completed", "failed"])
def test_two_compactions_post_two_notices(bridge: str, first_end: str) -> None:
    count, messages = _notices(bridge, ("started", first_end, "started", "completed"))
    assert count == 2, messages


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize(
    "statuses",
    [("started", "started", "completed"), ("started", ""), ("", "started", "completed")],
    ids=["start-without-end", "bare-after-start", "bare-before-start"],
)
def test_a_start_whose_end_never_came_does_not_hide_the_next(
    bridge: str, statuses: tuple[str, ...]
) -> None:
    # The Claude backend reports an automatic compaction as ``started`` alone and
    # settles it with one ``completed`` at turn end, and a native ``cancelled``
    # leaves a ``started`` with no end, so a later start is a new compaction.
    count, messages = _notices(bridge, statuses)
    assert count == 2, messages


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize("statuses", [("completed",), ("",)], ids=["terminal-only", "bare"])
def test_a_compaction_reported_once_still_posts_its_notice(
    bridge: str, statuses: tuple[str, ...]
) -> None:
    count, messages = _notices(bridge, statuses)
    assert count == 1, messages
