"""The events shim: plain code that polls one channel server for one bot.

It plays the part a harness plays once it speaks MCP Events. It long-polls the
server's ``events_poll`` tool (the SEP-3415 ``events/poll`` shape: ``{name,
cursor, timeoutMs}`` in, ``{events, cursor, hasMore, nextPollMs}`` out) with the
bot's events key, and hands each new event to ``deliver``. No model runs here.

Nothing is lost on a restart of either side:

* the server keeps an event until this bot polls with a later cursor;
* this shim stores the cursor on disk only after ``deliver`` took the event,
  so a crash between the two re-delivers that event once, and ``eventId``
  drops it if this process already delivered it.

A ``deliver`` that answers False (the session cannot take it now) stops the
batch: the cursor stays before that event and the next poll returns it again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient

logger = logging.getLogger(__name__)

POLL_TIMEOUT_MS = 20_000
#: Wait after a failed poll or a refused delivery; doubles to the cap.
RETRY_FIRST_SECS = 0.5
RETRY_CAP_SECS = 30.0
#: Event ids remembered per shim to drop a re-delivery.
SEEN_MAX = 2_000
_EVENT_NAME = "message.received"
#: The side query a held poll asks: this bot's Stop presses only, with no ack.
STOP_QUERY = "message.stop"
#: Stop pages read per held poll; the rest wait for the next one.
STOP_PAGES_MAX = 20
_CURSOR = re.compile(r"^[0-9]{1,20}$")

Deliver = Callable[[dict[str, Any]], Awaitable[bool]]


class CursorStore:
    """One owner-only JSON file per server: ``{bot: cursor}``.

    Blocking file I/O: callers on the event loop run it in a thread. The lock keeps
    one server's bots, each saving from its own thread, from losing each other's
    read-modify-write.
    """

    def __init__(
        self,
        path: Path,
        *,
        pattern: re.Pattern[str] | _PrintableCursor = _CURSOR,
        default: str = "0",
    ):
        self.path = path
        self.pattern, self.default = pattern, default
        self._lock = threading.Lock()

    def load(self, bot: str) -> str:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8")).get(bot, self.default)
        except (OSError, ValueError, AttributeError):
            return self.default
        ok = isinstance(value, str) and self.pattern.fullmatch(value)
        return value if ok else self.default

    def save(self, bot: str, cursor: str) -> None:
        with self._lock:
            try:
                current = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(current, dict):
                    current = {}
            except (OSError, ValueError):
                current = {}
            current[bot] = cursor
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(current), restrict_to_owner=True)


#: The string fields each event kind must carry.
_FIELDS = {
    _EVENT_NAME: ("channel_type", "conversation_id", "message_id", "user_id", "text"),
}


def valid_event(event: object) -> bool:
    """Shape check on untrusted server output: flat string data, a numeric cursor."""
    if not isinstance(event, dict) or event.get("name") not in _FIELDS:
        return False
    data = event.get("data")
    if not isinstance(data, dict) or not isinstance(event.get("eventId"), str):
        return False
    if not isinstance(event.get("cursor"), str) or not _CURSOR.fullmatch(event["cursor"]):
        return False
    return all(isinstance(data.get(k), str) for k in _FIELDS[event["name"]])


class EventsShim:
    def __init__(
        self,
        server: str,
        bot: str,
        url: Callable[[], str],
        events_key: str,
        cursors: CursorStore,
        deliver: Deliver,
        *,
        timeout_ms: int = POLL_TIMEOUT_MS,
    ):
        self.server, self.bot, self.url, self.key = server, bot, url, events_key
        self.cursors, self.deliver, self.timeout_ms = cursors, deliver, timeout_ms
        #: The event ``run`` polls for.
        self.event_name = _EVENT_NAME
        # Read from the store when ``run`` starts, off the event loop.
        self.cursor = "0"
        self._seen: OrderedDict[str, None] = OrderedDict()

    def _remember(self, event_id: str) -> None:
        self._seen[event_id] = None
        while len(self._seen) > SEEN_MAX:
            self._seen.popitem(last=False)

    async def _answer_held_stops(self, client: Any) -> None:
        """Deliver this bot's Stop presses past a held message, keeping the cursor.

        The running turn a Stop cancels may be what keeps the session from taking the
        held message, so the Stop must not wait behind it, however many messages sit
        in between: the server answers this query with Stop presses only and acks
        nothing.
        """
        # Its own page position, from the held cursor on: the message cursor itself
        # stays put, so nothing before the held message is acked.
        after = self.cursor
        for _ in range(STOP_PAGES_MAX):
            out = await self._poll(client, STOP_QUERY, after, 0)
            for event in out.get("events") or []:
                if (
                    valid_event(event)
                    and event["data"].get("kind") == "stop"
                    and event["eventId"] not in self._seen
                    and await self.deliver(event)
                ):
                    # Remembered, so the replay from the held cursor skips it.
                    self._remember(event["eventId"])
            nxt = out.get("cursor")
            if not out.get("hasMore") or not isinstance(nxt, str) or not _CURSOR.fullmatch(nxt):
                return
            if int(nxt) <= int(after):
                return
            after = nxt

    async def _take(self, out: dict[str, Any]) -> bool:
        """Deliver one page; True when every event in it was taken."""
        delivered_message = False
        for event in out.get("events") or []:
            if not valid_event(event):
                logger.warning(
                    "channel host: %s/%s dropped a malformed event", self.server, self.bot
                )
                continue
            if event["eventId"] in self._seen:
                self.cursor = event["cursor"]
                continue
            is_stop = event["data"].get("kind") == "stop"
            if is_stop and delivered_message:
                # Pressed before the message ahead of it on this page started its
                # turn (a replay after a restart, whose held-time answer was not
                # kept): it cannot mean that turn, so it stops nothing.
                self._remember(event["eventId"])
                self.cursor = event["cursor"]
                await self._save_cursor()
                continue
            if not await self.deliver(event):
                return False
            delivered_message = delivered_message or not is_stop
            self._remember(event["eventId"])
            self.cursor = event["cursor"]
            await self._save_cursor()
        cursor = out.get("cursor")
        if isinstance(cursor, str) and _CURSOR.fullmatch(cursor) and int(cursor) > int(self.cursor):
            # Past events this bot may not see: nothing was delivered for them.
            self.cursor = cursor
            await self._save_cursor()
        return True

    async def _wait_held(self, client: Any, held_for: float) -> None:
        """Wait *held_for* seconds before the held message is tried again, answering
        this bot's Stop presses on the short timer meanwhile: the turn a Stop ends
        may be what holds the message."""
        loop = asyncio.get_running_loop()
        end = loop.time() + held_for
        while True:
            await self._answer_held_stops(client)
            left = end - loop.time()
            if left <= 0:
                return
            await asyncio.sleep(min(RETRY_FIRST_SECS, left))

    def _connect(self) -> Any:
        """The connection ``run`` polls on, as an async context manager."""
        return McpHttpClient(self.url(), self.key)

    async def _poll(self, client: Any, name: str, cursor: str, timeout_ms: int) -> dict[str, Any]:
        """One ``events_poll`` page (the SEP-3415 ``events/poll`` shape, as a tool)."""
        return await client.call_tool(
            "events_poll",
            {"name": name, "cursor": cursor, "timeoutMs": timeout_ms},
            timeout=timeout_ms / 1000 + 30,
        )

    async def _save_cursor(self) -> None:
        await asyncio.to_thread(self.cursors.save, self.bot, self.cursor)

    async def run(self) -> None:
        self.cursor = await asyncio.to_thread(self.cursors.load, self.bot)
        delay = RETRY_FIRST_SECS
        held_for = 0.0
        while True:
            try:
                async with self._connect() as client:
                    while True:
                        out = await self._poll(
                            client, self.event_name, self.cursor, self.timeout_ms
                        )
                        if not await self._take(out):
                            # A held message is tried again on a growing wait, so a
                            # long hold (a closed session, a live YOLO grant) costs
                            # little; a Stop press past it is answered
                            # on the short timer meanwhile.
                            if not held_for:
                                logger.info(
                                    "channel host: %s/%s holds a message the session "
                                    "cannot take yet",
                                    self.server,
                                    self.bot,
                                )
                            held_for = min(max(held_for * 2, RETRY_FIRST_SECS), RETRY_CAP_SECS)
                            await self._wait_held(client, held_for)
                            continue
                        held_for = 0.0
                        delay = RETRY_FIRST_SECS
            except (ChannelServerError, OSError) as exc:
                logger.info(
                    "channel host: %s/%s poll failed (%s); retrying", self.server, self.bot, exc
                )
            except Exception:  # noqa: BLE001 - one bot's failure must not stop the host
                logger.exception("channel host: %s/%s poll failed; retrying", self.server, self.bot)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_CAP_SECS)


class _PrintableCursor:
    """The ``fullmatch`` of a pattern, for a rule ``str.isprintable`` states better."""

    def fullmatch(self, value: object) -> bool:
        return isinstance(value, str) and 0 < len(value) <= 4096 and value.isprintable()


#: A SEP-3415 cursor is opaque to the client: any printable string of 1 to 4,096
#: characters, spaces and non-ASCII letters included (``{"offset": 2}``, ``café``);
#: a control or format character is never one.
SPEC_CURSOR = _PrintableCursor()
#: Bounds on the server's ``nextPollMs`` between two quiet polls.
SPEC_POLL_MIN_SECS = 10.0
SPEC_POLL_MAX_SECS = 300.0
_EVENT_ID_MAX = 200


class SpecPage:
    """A stream's page in progress: the held rest of a page and the ``eventId``s
    taken. One per checkpoint, so a shim replaced on the same stream (a chat
    rebound with the entry and dir unchanged) resumes where the last one stopped
    instead of polling the page again from the saved cursor."""

    def __init__(self) -> None:
        self.held: dict[str, Any] | None = None
        self.seen: OrderedDict[str, None] = OrderedDict()


class SpecEventsShim(EventsShim):
    """The shim for any MCP server with the Events extension, on ``events/poll`` itself.

    The auto events shim runs one per (Bot session, server, subscription): it plays
    the part a harness with MCP events plays, and everything about holding and
    retrying a delivery is :class:`EventsShim`'s. What differs: the poll is the
    ``events/poll`` method with the subscription's ``name`` and ``arguments``; the
    cursor is the page's, opaque, and ``null`` the first time (start from now);
    a quiet poll waits the server's ``nextPollMs``; and the events carry any
    data, so they are only shape-checked. There is no Stop side query.

    The page cursor moves only once every event on the page was taken. A delivery
    refused midway keeps it and keeps the rest of the page, so the next try resumes
    at the held event rather than polling the page again; after a restart the page
    comes again from the saved cursor, and the events already taken come once more.
    """

    def __init__(
        self,
        server: str,
        bot: str,
        connect: Callable[[], Any],
        name: str,
        arguments: dict[str, Any],
        cursors: CursorStore,
        deliver: Deliver,
        page: SpecPage | None = None,
    ):
        super().__init__(server, bot, lambda: "", "", cursors, deliver)
        self._open = connect
        self.event_name = name
        self.arguments = arguments
        self.cursor = ""
        self._wait = 0.0
        self.page = page if page is not None else SpecPage()
        self._seen = self.page.seen

    @property
    def _held(self) -> dict[str, Any] | None:
        """A page whose delivery was held: the events not yet taken and its cursor.
        The next try resumes there instead of polling the page again, so a page
        longer than the ``eventId`` memory is never replayed from its start."""
        return self.page.held

    @_held.setter
    def _held(self, value: dict[str, Any] | None) -> None:
        self.page.held = value

    def _connect(self) -> Any:
        return self._open()

    async def _answer_held_stops(self, client: Any) -> None:
        return None

    async def _poll(self, client: Any, name: str, cursor: str, timeout_ms: int) -> dict[str, Any]:
        if self._held is not None:
            return self._held
        if self._wait:
            await asyncio.sleep(self._wait)
        out = await client.request(
            "events/poll",
            {"name": name, "arguments": self.arguments, "cursor": cursor or None},
            timeout=60,
        )
        wait_ms = out.get("nextPollMs")
        wait = wait_ms / 1000 if isinstance(wait_ms, int) and wait_ms > 0 else SPEC_POLL_MIN_SECS
        # ``hasMore`` asks for the next page now, but only while the cursor moves: a
        # server that repeats its cursor is waited on like a quiet one.
        nxt = out.get("cursor")
        moving = isinstance(nxt, str) and bool(SPEC_CURSOR.fullmatch(nxt)) and nxt != cursor
        self._wait = (
            0.0
            if out.get("hasMore") and moving
            else min(max(wait, SPEC_POLL_MIN_SECS), SPEC_POLL_MAX_SECS)
        )
        return out

    def _valid(self, event: object) -> bool:
        return (
            isinstance(event, dict)
            and event.get("name") == self.event_name
            and isinstance(event.get("eventId"), str)
            and 0 < len(event["eventId"]) <= _EVENT_ID_MAX
        )

    async def _take(self, out: dict[str, Any]) -> bool:
        events = list(out.get("events") or [])
        for index, event in enumerate(events):
            if not self._valid(event):
                logger.warning(
                    "auto events: %s/%s dropped a malformed event", self.server, self.bot
                )
                continue
            if event["eventId"] in self._seen:
                continue
            if not await self.deliver(event):
                # Held: the rest of this page, from this event on, is tried next.
                self._held = {**out, "events": events[index:]}
                return False
            self._remember(event["eventId"])
        cursor = out.get("cursor")
        if isinstance(cursor, str) and SPEC_CURSOR.fullmatch(cursor) and cursor != self.cursor:
            # Saved before it is used. Until the write succeeds the page is held with
            # nothing left to deliver, so the next try saves again instead of polling
            # the old cursor and replaying events the ``eventId`` memory has dropped.
            self._held = {**out, "events": []}
            await asyncio.to_thread(self.cursors.save, self.bot, cursor)
            self.cursor = cursor
        elif cursor not in (None, self.cursor):
            # Kept, not saved: the next poll resumes from the last good cursor.
            logger.warning(
                "auto events: %s/%s sent a cursor that is not a SEP-3415 cursor; kept the last one",
                self.server,
                self.bot,
            )
        self._held = None
        return True
