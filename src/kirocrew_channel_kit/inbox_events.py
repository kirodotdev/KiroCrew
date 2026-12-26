"""A channel server's :class:`~kirocrew_channel_kit.inbox.Inbox` as a SEP-3415 events
source (``kirocrew_channel_kit.events``), the same for every chat app.

Two event types, both read with a bot's events key only:

* ``message.received``: every event the queue holds (``data.kind`` tells them
  apart), by poll or push. A poll or a stream opened with a cursor acks the queue
  up to it (``Inbox.ack``).
* ``message.stop``: the host's side query while a message is held, by poll
  only: this bot's Stop presses after the cursor sent, and nothing else. It never
  acks: the cursor it is sent is the held message's, and nothing before that
  message may leave the queue for it. A chat app with no Stop button answers it
  with none.

Each ``message.received`` occurrence carries, in ``_meta`` and so outside
``payloadSchema``, whether this process received the message itself
(:data:`LIVE_META`, ``Inbox.is_live``, from its memory) and the account the
platform signed in to (:data:`WORKSPACE_META`). The host believes both only under a
MAC of this process's start (``kirocrew_channel_kit.events``' *sign*).

Each chat app subclasses :class:`InboxSource` for its own descriptions.
"""

from __future__ import annotations

import calendar
import time
from typing import Any

import anyio

from kirocrew_channel_kit.events import NO_ARGUMENTS, payload_schema
from kirocrew_channel_kit.inbox import Inbox

MESSAGE = "message.received"
STOP = "message.stop"
LIVE_META = "io.kirocrew/live"
WORKSPACE_META = "io.kirocrew/workspace"
_TS = "%Y-%m-%dT%H:%M:%SZ"

#: The string fields every event carries (``Inbox._event``).
_FIELDS = (
    "channel_type",
    "account",
    "user_id",
    "user_name",
    "conversation_id",
    "channel_name",
    "thread_id",
    "message_id",
    "text",
    "files",
    "is_mention",
    "kind",
    "action_id",
    "value",
    "person_origin",
    "sender_is_bot",
    "raw_ts",
)


def _payload() -> dict[str, Any]:
    schema = payload_schema(_FIELDS)
    # The record's version, the one field that is not a string.
    schema["properties"]["schema"] = {"type": "integer"}
    return schema


def _ts(event: dict[str, Any]) -> float:
    """An event's time (its UTC ``timestamp``), 0 when it has none."""
    try:
        return float(calendar.timegm(time.strptime(str(event.get("timestamp")), _TS)))
    except (ValueError, OverflowError):
        return 0.0


class InboxSource:
    """:class:`~kirocrew_channel_kit.events.Source` over a channel server's :class:`Inbox`."""

    #: What each event type is, in this chat app's words.
    RECEIVED = "A message from someone this bot hears. What Kiro Crew's channel host subscribes to."
    STOPPED = (
        "Stop presses after the cursor sent, from people this bot hears. "
        "Acks nothing: Kiro Crew asks it while a message waits for the running turn."
    )

    def __init__(self, inbox: Inbox, workspace: str) -> None:
        self.inbox = inbox
        self.workspace = workspace

    def event_types(self) -> list[dict[str, Any]]:
        return [
            {
                "name": MESSAGE,
                "title": "Message received",
                "description": self.RECEIVED,
                "inputSchema": NO_ARGUMENTS,
                "payloadSchema": _payload(),
            },
            {
                "name": STOP,
                "title": "Stop pressed",
                "description": self.STOPPED,
                "delivery": ["poll"],
                "inputSchema": NO_ARGUMENTS,
                "payloadSchema": _payload(),
            },
        ]

    def known(self, name: str) -> bool:
        return name in (MESSAGE, STOP)

    def ack(self, bot: str, name: str, cursor: int) -> None:
        if name == MESSAGE:
            self.inbox.ack(bot, cursor)

    def start(self, bot: str, name: str, cursor: int, oldest_ts: float | None) -> tuple[int, bool]:
        if name == STOP:
            # Never moved (the side query acks nothing); truncated when an ack has
            # already taken presses after *cursor* out of the queue.
            return cursor, cursor < self.inbox.acked.get(bot, 0)
        acked = self.inbox.acked.get(bot, 0)
        # A cursor past the feed (a host that kept one from another inbox) names no
        # event here: start from this bot's last ack, never past events it never saw.
        sent = cursor if cursor <= self.inbox.fetched else acked
        begin = max(sent, acked, self.inbox.overflowed)
        if oldest_ts is not None:
            for event in self.inbox.events:
                if _ts(event) >= oldest_ts:
                    break
                begin = max(begin, int(event["cursor"]))
        return begin, begin > sent

    def head(self) -> int:
        return self.inbox.fetched

    def page(self, bot: str, name: str, after: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        if name == STOP:
            stops = self.inbox.stops(bot, after)[:limit]
            # The page position is the last Stop's, never an ack.
            last = int(stops[-1]["cursor"]) if stops else after
            return [{**e, "name": STOP} for e in stops], last
        return self.inbox.visible(bot, after, limit)

    def meta(self, bot: str, event: dict[str, Any]) -> dict[str, Any]:
        # Asked of the queue's own object: a copy is never live (``Inbox.is_live``).
        # A Stop press is never marked live, on either event type.
        live = (
            event.get("name") == MESSAGE
            and event["data"].get("kind") != "stop"
            and self.inbox.is_live(event)
        )
        return {LIVE_META: live, WORKSPACE_META: self.workspace}

    async def wait(self, timeout: float) -> None:
        with anyio.move_on_after(timeout):
            await self.inbox.changed.wait()
