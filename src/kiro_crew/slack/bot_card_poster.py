"""Post, redraw and answer a permissions card through a Bot's own Slack app.

``slack.permission_cards`` posts a card with the built-in Slack's client. On a Bot
that has its own Slack app (a channel server), the owner's message came through
that app, so the card goes back through it too: the server's Kiro Crew-only tools
``card_post``, ``card_update`` and ``card_notice`` (``kirocrew_channel_slack``),
called with the bot's events key, which the model never holds. This adapter gives
them the three calls the card code makes on a Slack client.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

Call = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any] | None]]


class BotCardPoster:
    """The card calls of a Slack client, made through one bot's own server."""

    def __init__(self, call: Call) -> None:
        #: ``ChannelHost.call_as_harness`` bound to the server and the bot.
        self._call = call

    async def post_blocks(
        self, channel: str, blocks: list[dict[str, Any]], text: str, *, thread_ts: str | None = None
    ) -> str:
        """The posted card's message id, or "" when it was not posted."""
        out = await self._call(
            "card_post",
            {
                "conversation": channel,
                "thread_id": thread_ts or "",
                "text": text,
                "blocks": json.dumps(blocks),
            },
        )
        posted = str((out or {}).get("message_id") or "")
        if posted:
            # Guarded by the gateway too, so the model cannot edit it through any
            # server this app's entries run on later (``channel_host.card_guard``).
            # A guard not on disk fails the post: no card waits that is not guarded.
            import asyncio

            from kiro_crew.channel_host import card_guard

            if not await asyncio.to_thread(card_guard.remember, channel, posted):
                return ""
        return posted

    async def update_message(
        self, channel: str, ts: str, text: str, blocks: list[dict[str, Any]]
    ) -> None:
        out = await self._call(
            "card_update",
            {"conversation": channel, "message_id": ts, "text": text, "blocks": json.dumps(blocks)},
        )
        if out is None:
            raise RuntimeError("the card was not redrawn")

    async def post_ephemeral(
        self, channel: str, user: str, text: str, *, thread_ts: str | None = None
    ) -> None:
        await self._call(
            "card_notice",
            {"conversation": channel, "user": user, "text": text, "thread_id": thread_ts or ""},
        )
