"""The events shim: plain code that reads one channel server's events for one bot.

It plays the part a harness plays once it speaks MCP Events. With the bot's events
key it either streams the server's SEP-3415 ``events/stream`` (a server whose
``ServerSpec.push_events`` is set: it speaks the Events extension) or long-polls its
``events_poll`` tool (the Slack servers until they move: the ``events/poll`` shape,
``{name, cursor, timeoutMs}`` in, ``{events, cursor, hasMore, nextPollMs}`` out),
and hands each new event to ``deliver``. No model runs here.

Nothing is lost on a restart of either side:

* the server keeps an event until this bot polls, or opens a stream, with a later
  cursor (a stream ends itself after a page, so the next open acks it);
* this shim stores the cursor on disk only after ``deliver`` took the event,
  so a crash between the two re-delivers that event once, and ``eventId``
  drops it if this process already delivered it.

A ``deliver`` that answers False (the session cannot take it now) stops the
batch: the cursor stays before that event and the next poll returns it again.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.owner_only_files import ensure_directory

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
#: The heartbeat a push stream asks for; three missed ones end the stream as dead.
HEARTBEAT_MS = 15_000
#: The fields of a pushed event the shim keeps (``_meta`` is the stream's own).
_OCCURRENCE = ("eventId", "name", "timestamp", "data", "cursor")
_CURSOR = re.compile(r"^[0-9]{1,20}$")

#: What a ``Deliver`` returns for an event it took off the queue without delivering.
DROPPED = "dropped"
#: True when delivered, False to retry later, or :data:`DROPPED`.
Deliver = Callable[[dict[str, Any]], Awaitable[bool | str]]

#: How long the secret is that a server makes and hands the host, once per start.
SECRET_BYTES = 32


def answer_mac(secret: bytes, nonce: str, answer: Mapping[str, Any]) -> str:
    """The MAC a server puts beside a poll answer (``mac``), which the shim checks.

    Over the poll's nonce and the whole answer but ``mac`` itself: every event
    record, the ``live`` list, the workspace and the cursor. Both sides build the
    same text from it: once through JSON, then keys sorted, no spaces, ASCII only.
    ``ValueError`` or ``TypeError`` for an answer JSON cannot carry.
    """
    body = {k: v for k, v in answer.items() if k != "mac"}
    plain = json.loads(json.dumps(body, allow_nan=False))
    text = json.dumps([nonce, plain], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hmac.new(secret, text.encode("ascii"), hashlib.sha256).hexdigest()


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
            ensure_directory(self.path.parent)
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
        proof: Callable[[], tuple[int, bytes]] = lambda: (0, b""),
        turn: Callable[[], asyncio.Future[Any] | None] = lambda: None,
        push: bool = False,
    ):
        self.server, self.bot, self.url, self.key = server, bot, url, events_key
        self.cursors, self.deliver, self.timeout_ms = cursors, deliver, timeout_ms
        #: The running server's start number, and the secret that start handed the
        #: host (empty for none): see ``_vouched``.
        self.proof = proof
        #: The turn the bot's session runs now, or None: see ``_wait_held``.
        self.turn = turn
        #: The event ``run`` polls for.
        self.event_name = _EVENT_NAME
        #: The server speaks the Events extension (``ServerSpec.push_events``): ``run``
        #: streams ``events/stream``. Otherwise it calls the ``events_poll`` tool.
        self.push = push
        # Read from the store when ``run`` starts, off the event loop.
        self.cursor = "0"
        self._seen: OrderedDict[str, None] = OrderedDict()
        #: Held while a page is delivered and its cursor saved. Whoever replaces
        #: this shim cancels it under this lock, so never between the two.
        self.taking = asyncio.Lock()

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
        if self.push:
            # Bot messaging, the one server on the Events extension, has no Stop
            # button; the Slack servers bring ``message.stop`` as an event type.
            return
        # Its own page position, from the held cursor on: the message cursor itself
        # stays put, so nothing before the held message is acked.
        after = self.cursor
        for _ in range(STOP_PAGES_MAX):
            out = await self._poll(client, STOP_QUERY, after, 0)
            for event in out.get("events") or []:
                if not valid_event(event):
                    continue
                # A Stop is never the owner's message.
                event["data"]["live"], event["vouched"] = "false", None
                if (
                    event["data"].get("kind") == "stop"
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

    def _vouched(
        self, out: dict[str, Any], start: int, secret: bytes, nonce: str
    ) -> Callable[[], bool] | None:
        """A call that asks whether the server that vouched for *out* still runs, or None.

        The server of start *start* vouches for an answer with a MAC under the secret
        it handed the host, over this poll's own nonce and the whole answer
        (:func:`answer_mac`). Whatever else answers on that port holds no such
        secret, a MAC for another poll names another nonce, and a changed record is
        another answer. None without a secret, a nonce or that MAC.

        The call answers whether *start* is still the server's running start: what a
        server said counts only for a message taken before the host has seen it exit
        or be replaced.
        """
        given = out.get("mac")
        if not secret or not nonce or not isinstance(given, str):
            return None
        try:
            expected = answer_mac(secret, nonce, out).encode("ascii")
            if not hmac.compare_digest(given.encode("utf-8"), expected):
                return None
        except (TypeError, ValueError):
            return None
        return lambda: self.proof()[0] == start

    async def _take(self, out: dict[str, Any]) -> bool:
        """Deliver one page; True when every event in it was taken.

        ``out["vouched"]`` is :meth:`_vouched`'s call for this page, set by
        :meth:`_poll_vouched` only; a page without one (JSON carries no call) is
        believed in nothing it says of itself.
        """
        delivered_message = False
        events = out.get("events") or []
        vouched = out.get("vouched") if callable(out.get("vouched")) else None
        # Which events the server took off its own connection in this process: a
        # list beside the events, in their order, that the server answers from its
        # memory. The mark is written from it over whatever an event's own data
        # holds, which a server may have read back from a file; no list, or one of
        # another length, marks none.
        live = out.get("live")
        marks = live if vouched and isinstance(live, list) and len(live) == len(events) else []
        # The workspace (or organization) the server signed in to, written the same way.
        workspace = out.get("workspace")
        workspace = workspace if vouched and isinstance(workspace, str) else ""
        for n, event in enumerate(events):
            if not valid_event(event):
                logger.warning(
                    "channel host: %s/%s dropped a malformed event", self.server, self.bot
                )
                continue
            is_live = bool(marks) and marks[n] is True
            event["data"]["live"] = "true" if is_live else "false"
            event["data"]["workspace"] = workspace
            # Asked when the message is taken (``boot.proven_listed``).
            event["vouched"] = vouched if is_live else None
            # The page's own origin proof, live or read back alike (``boot.heard``).
            event["page_vouched"] = vouched or None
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
            taken = await self.deliver(event)
            if not taken:
                return False
            # A dropped message started no turn, so a Stop after it may still mean one.
            delivered_message = delivered_message or (not is_stop and taken is not DROPPED)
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
        may be what holds the message.

        The wait ends early when the turn the session ran as it refused the message
        ends: the session may be free then, whatever is left of *held_for*. Any other
        hold (a closed or paused session, a live grant) has no such turn and waits
        *held_for* out.
        """
        loop = asyncio.get_running_loop()
        end = loop.time() + held_for
        # Read before anything is awaited, so it is the turn that refused the message.
        turn = self.turn()
        while True:
            await self._answer_held_stops(client)
            left = end - loop.time()
            if left <= 0 or (turn is not None and turn.done()):
                return
            if turn is None:
                await asyncio.sleep(min(RETRY_FIRST_SECS, left))
            else:
                # Never cancels the turn: ``asyncio.wait`` only stops waiting.
                await asyncio.wait({turn}, timeout=min(RETRY_FIRST_SECS, left))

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

    async def _poll_vouched(self, client: Any, start: int, secret: bytes) -> dict[str, Any]:
        """One page of messages from a server that handed the host *secret*.

        The poll carries a nonce of its own, so no other poll's answer passes for
        this one, and the page comes back with ``vouched`` set (:meth:`_vouched`).
        """
        nonce = secrets.token_hex(16)
        out = await client.call_tool(
            "events_poll",
            {
                "name": self.event_name,
                "cursor": self.cursor,
                "timeoutMs": self.timeout_ms,
                "nonce": nonce,
            },
            timeout=self.timeout_ms / 1000 + 30,
        )
        out["vouched"] = self._vouched(out, start, secret, nonce)
        return out

    async def _save_cursor(self) -> None:
        await asyncio.to_thread(self.cursors.save, self.bot, self.cursor)

    async def _stream(self, client: Any) -> bool | None:
        """One ``events/stream`` from the saved cursor, each frame taken as it comes.

        True when the stream ended (a page sent, or closed with or without its final
        result: the next open from the saved cursor is the same step), None when it
        ended before any frame, False when a delivery was held: the stream is closed
        then, so no later frame (a heartbeat cursor) is read past the held event, and
        the next open from the saved cursor brings it again.
        """
        # From the saved cursor, never one only held in memory: the open acks it, so
        # a save that failed must not be acked (an event taken twice is dropped by
        # ``eventId``).
        self.cursor = await asyncio.to_thread(self.cursors.load, self.bot)
        params = {"name": self.event_name, "cursor": self.cursor, "heartbeatMs": HEARTBEAT_MS}
        beat = [HEARTBEAT_MS / 1000]
        framed = False
        async with client.stream("events/stream", params, lambda: 3 * beat[0]) as frames:
            async for message in frames:
                method = message.get("method")
                body = message.get("params") if isinstance(message.get("params"), dict) else {}
                if "id" in message and method is None:
                    if "error" in message:
                        err = message.get("error") or {}
                        raise ChannelServerError(str(err.get("message", "stream error"))[:200])
                    return True
                if method == "notifications/events/event":
                    event = {k: body.get(k) for k in _OCCURRENCE}
                    out: dict[str, Any] = {"events": [event], "cursor": body.get("cursor")}
                elif method in ("notifications/events/active", "notifications/events/heartbeat"):
                    granted = body.get("heartbeatMs")
                    if isinstance(granted, int) and granted > 0:
                        beat[0] = granted / 1000
                    # Rows the server looked at: saved once everything before was taken.
                    out = {"events": [], "cursor": body.get("cursor")}
                elif method == "notifications/events/terminated":
                    found = body.get("error")
                    err = found if isinstance(found, dict) else {}
                    raise ChannelServerError(str(err.get("message", "terminated"))[:200])
                else:
                    continue  # ``events/error`` and the like: the stream goes on
                framed = True
                async with self.taking:
                    if not await self._take(out):
                        return False
        return True if framed else None

    async def run(self) -> None:
        self.cursor = await asyncio.to_thread(self.cursors.load, self.bot)
        delay = RETRY_FIRST_SECS
        held_for = 0.0
        while True:
            try:
                async with self._connect() as client:
                    push = self.push
                    while True:
                        # Read before the poll: the answer is checked against the
                        # start that was running when it was asked for.
                        start, secret = self.proof()
                        if push:
                            newest = next(reversed(self._seen), None)
                            ended = await self._stream(client)
                            if ended is None:
                                # Closed before a frame: not a page end, so wait.
                                await asyncio.sleep(RETRY_FIRST_SECS)
                                continue
                            taken = ended
                        elif secret:
                            out = await self._poll_vouched(client, start, secret)
                        else:
                            out = await self._poll(
                                client, self.event_name, self.cursor, self.timeout_ms
                            )
                        if not push:
                            newest = next(reversed(self._seen), None)
                            async with self.taking:
                                taken = await self._take(out)
                        if not taken:
                            # A held message is tried again on a growing wait, so a
                            # long hold (a closed session, a live YOLO grant) costs
                            # little; a Stop press past it is answered
                            # on the short timer meanwhile.
                            if next(reversed(self._seen), None) != newest:
                                # An event of this page was taken off the queue
                                # before the held one, so this is a new hold: its
                                # wait starts from the short value.
                                held_for = 0.0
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
        *,
        turn: Callable[[], asyncio.Future[Any] | None] = lambda: None,
    ):
        super().__init__(server, bot, lambda: "", "", cursors, deliver, turn=turn)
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
