"""A steered Discord turn that fails on a tool call says so instead of showing its tool frame.

After a steer, a tool call posts the transient ``-# 🔧 {tool}…`` bubble. When the turn then
fails with no text of its own, ``on_done``'s early return for "earlier segments carried the
turn" must not leave that bubble as the last message with no error line. The no-steer path
edits the live bubble into the failure text; a failed steered turn takes the same path,
an ``error:`` stop the ACP layer synthesises (a tool stall) included.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeClient

from kiro_crew.acp.types import (
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    STOP_REASON_TOOL_STALL,
)
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES

_ERROR = "⚠️ Error — please try again"


class _Channel(FakeClient):
    """Keeps what each message id currently shows."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: dict[str, str] = {}

    async def send_message(self, channel_id: str, text: str, **kwargs: Any) -> Any:
        mid = await super().send_message(channel_id, text, **kwargs)
        if mid is not None:
            self.shown[mid] = text
        return mid

    async def edit_message(
        self, channel_id: str, message_id: str, text: str, **kwargs: Any
    ) -> bool:
        ok = await super().edit_message(channel_id, message_id, text, **kwargs)
        if ok:
            self.shown[message_id] = text
        return ok

    def visible(self) -> list[str]:
        return [self.shown[mid] for mid in sorted(self.shown)]


async def _steered_then_tool(cli: _Channel) -> DiscordRenderer:
    r = DiscordRenderer(cli, "chan1", DISCORD_CAPABILITIES, session_key="sk")  # type: ignore[arg-type]
    await r.on_turn_start()
    await r.on_text_chunk("first answer")
    await r.on_steer_consumed("do it differently")
    await r.on_tool_call("t1", "grep")
    return r


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["error", STOP_REASON_TOOL_STALL])
async def test_a_failed_steered_turn_on_a_tool_call_shows_the_failure(stop_reason: str) -> None:
    cli = _Channel()
    r = await _steered_then_tool(cli)
    await r.on_done(stop_reason=stop_reason)
    assert not any("🔧" in text for text in cli.visible())
    assert any(_ERROR in text for text in cli.visible())
    assert any("first answer" in text for text in cli.visible())


@pytest.mark.asyncio
async def test_a_closed_steered_turn_on_a_tool_call_shows_the_failure() -> None:
    cli = _Channel()
    r = await _steered_then_tool(cli)
    await r.close()
    assert not any("🔧" in text for text in cli.visible())
    assert any(_ERROR in text for text in cli.visible())


@pytest.mark.asyncio
async def test_a_steered_turn_that_ends_well_with_text_is_unchanged() -> None:
    cli = _Channel()
    r = await _steered_then_tool(cli)
    await r.on_text_chunk("second answer")
    await r.on_done()
    assert not any("🔧" in text or _ERROR in text for text in cli.visible())
    assert any("second answer" in text for text in cli.visible())


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["", STOP_REASON_END_TURN, STOP_REASON_CANCELLED])
async def test_a_steered_turn_that_ends_well_on_a_tool_call_posts_no_error(
    stop_reason: str,
) -> None:
    cli = _Channel()
    r = await _steered_then_tool(cli)
    await r.on_done(stop_reason=stop_reason)
    assert not any(_ERROR in text for text in cli.visible())
    assert any("first answer" in text for text in cli.visible())


@pytest.mark.asyncio
async def test_a_failed_turn_with_no_steer_is_settled_as_before() -> None:
    cli = _Channel()
    r = DiscordRenderer(cli, "chan1", DISCORD_CAPABILITIES, session_key="sk")  # type: ignore[arg-type]
    await r.on_turn_start()
    await r.on_tool_call("t1", "grep")
    await r.on_done(stop_reason="error")
    assert [t for t in cli.visible() if _ERROR in t]
    assert not any("🔧" in text for text in cli.visible())
