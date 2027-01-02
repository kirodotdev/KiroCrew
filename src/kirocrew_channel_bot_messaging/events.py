"""Bot messaging's queue as a SEP-3415 events source (``kirocrew_channel_kit.events``).

The store is the chat: every row is kept, so an event is never dropped before a bot
read it. The per-bot cursor in the store (``Store.ack``) is a floor only, so a host
that lost its own cursor does not replay history; ``truncated`` says so when it
moves the start. ``message.stop`` is not offered: Bot messaging has no Stop button.
"""

from __future__ import annotations

from typing import Any

import anyio

from kirocrew_channel_bot_messaging.feed import (
    LEGACY_NAME,
    MEMBER_CHANGED,
    MESSAGE_POSTED,
    REACTION_ADDED,
    Feed,
    names_for,
)
from kirocrew_channel_kit.events import NO_ARGUMENTS, payload_schema

#: The fields every event carries; each kind adds its own (``feed.occurrence``).
_COMMON = (
    "schema",
    "channel_type",
    "account",
    "conversation_id",
    "thread_id",
    "user_id",
    "raw_ts",
    "kind",
    "message_id",
    "text",
    "home_of",
)

_TYPES: list[tuple[str, str, str, tuple[str, ...]]] = [
    (
        LEGACY_NAME,
        "Message received",
        "Every event below under one name; data.kind is message, reaction or member. "
        "What Kiro Crew's channel host subscribes to.",
        (),
    ),
    (
        MESSAGE_POSTED,
        "Message posted",
        "A message by someone else in a channel the bot is in (in a mentions-only "
        "channel, one that names @bot).",
        ("sender_kind", "is_mention"),
    ),
    (
        REACTION_ADDED,
        "Reaction added",
        "A reaction by someone else in a channel the bot is in.",
        ("emoji",),
    ),
    (
        MEMBER_CHANGED,
        "Member changed",
        "Someone joined or left a channel the bot is in, or the bot was added or removed.",
        ("member", "member_kind", "change"),
    ),
]


def _floor_key(bot: str, name: str) -> str:
    """The store's cursor row for one subscription. ``message.received``, the host's,
    keeps the bot's own row, the one every earlier ack was written to; a bot id holds
    no ':', so a typed name's row cannot be another bot's."""
    return bot if name == LEGACY_NAME else f"{bot}:{name}"


class FeedSource:
    """:class:`~kirocrew_channel_kit.events.Source` over a :class:`Feed`."""

    def __init__(self, feed: Feed) -> None:
        self.feed = feed

    def event_types(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "title": title,
                "description": text,
                "inputSchema": NO_ARGUMENTS,
                "payloadSchema": payload_schema(_COMMON + extra),
            }
            for name, title, text, extra in _TYPES
        ]

    def known(self, name: str) -> bool:
        return any(name == t[0] for t in _TYPES)

    def ack(self, bot: str, name: str, cursor: int) -> None:
        self.feed.store.ack(_floor_key(bot, name), cursor)

    def start(self, bot: str, name: str, cursor: int, oldest_ts: float | None) -> tuple[int, bool]:
        begin = max(cursor, self.feed.store.cursor(_floor_key(bot, name)))
        if oldest_ts is not None:
            begin = max(begin, self.feed.store.last_seq_before(oldest_ts))
        return begin, begin > cursor

    def head(self) -> int:
        return self.feed.store.last_seq()

    def page(self, bot: str, name: str, after: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        wanted = names_for(name)
        assert wanted is not None  # ``known`` was asked first
        names, legacy = wanted
        return self.feed.visible(bot, after, names, legacy, limit)

    async def wait(self, timeout: float) -> None:
        # Rows from this process wake it at once; another process's on the next tick.
        with anyio.move_on_after(timeout):
            await self.feed.changed.wait()
