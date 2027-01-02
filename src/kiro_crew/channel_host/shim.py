"""The events shim: plain code that reads one channel server's events for one bot.

It plays the part a harness plays once it speaks MCP Events. With the bot's events
key it streams the server's SEP-3415 ``events/stream`` (every Kiro Crew channel
server speaks the Events extension) and hands each new event to ``deliver``. No
model runs here. :class:`SpecEventsShim`, the auto events shim, reads any MCP
server's ``events/poll`` the same way.

Nothing is lost on a restart of either side:

* the server keeps an event until this bot polls, or opens a stream, with a later
  cursor (a stream ends itself after a page, so the next open acks it);
* this shim stores the cursor on disk only after ``deliver`` took the event,
  so a crash between the two re-delivers that event once, and ``eventId``
  drops it if this process already delivered it.

A ``deliver`` that answers False (the session cannot take it now) stops the
batch: the cursor stays before that event and the next open returns it again.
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
from typing import Any, NamedTuple

from kiro_crew.atomic_write import atomic_write
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.channel_host.stream_frames import (
    ACTIVE,
    END,
    EVENT,
    HEARTBEAT,
    TERMINATED,
    StreamPosition,
    idle_bound_secs,
    read_frame,
    valid_cursor,
)
from kiro_crew.owner_only_files import ensure_directory

logger = logging.getLogger(__name__)

#: Wait after a failed poll or a refused delivery; doubles to the cap.
RETRY_FIRST_SECS = 0.5
RETRY_CAP_SECS = 30.0
#: Event ids remembered per shim to drop a re-delivery.
SEEN_MAX = 2_000
#: Answered Stop presses kept on disk per bot (``CursorStore.answer_stop``).
STOPS_KEPT = 200
_EVENT_NAME = "message.received"
#: The side query a held poll asks: this bot's Stop presses only, with no ack.
STOP_QUERY = "message.stop"
#: Stop pages read per held poll; the rest wait for the next one.
STOP_PAGES_MAX = 20
#: The heartbeat a push stream asks for; three missed ones end the stream as dead.
HEARTBEAT_MS = 15_000
#: What a server says in a stream frame's or a poll result's ``_meta``
#: (``kirocrew_channel_kit.events``, ``kirocrew_channel_kit.inbox_events``). Believed only
#: under the MAC, and only while the start that made it runs (:meth:`EventsShim._stream`).
NONCE_META = "io.kirocrew/nonce"
MAC_META = "io.kirocrew/mac"
READ_META = "io.kirocrew/read"
LIVE_META = "io.kirocrew/live"
WORKSPACE_META = "io.kirocrew/workspace"
#: The ``_meta`` keys a server's MAC covers (:func:`frame_mac`).
_OWN_META = "io.kirocrew/"
_CURSOR = re.compile(r"^[0-9]{1,20}$")

#: What a ``Deliver`` returns for an event it took off the queue without delivering.
DROPPED = "dropped"
#: True when delivered, False to retry later, or :data:`DROPPED`.
Deliver = Callable[[dict[str, Any]], Awaitable[bool | str]]

#: A message of more than this many characters (its text after the 8,000 cut
#: ``deliver._TEXT_MAX`` makes) never shares a turn: it runs alone.
JOIN_LARGE_CHARS = 2_000
#: The most message text one joined turn holds, framing not counted: what one
#: message may hold today (``deliver._TEXT_MAX``).
JOIN_TEXT_MAX = 8_000
#: The most frames one gathering holds: one server read (``kirocrew_channel_kit``'s
#: ``PAGE``). A server that sends more first delivers what was gathered.
JOIN_FRAMES_MAX = 50


class Joined(NamedTuple):
    """What a ``DeliverGroup`` did with the messages it was handed, front first."""

    #: How many of them are taken off the queue: dropped, or in the turn that started.
    consumed: int
    #: The messages the turn that started holds; empty when none started.
    started: tuple[dict[str, Any], ...]
    #: The message after the consumed ones cannot be taken now: the shim holds it.
    held: bool


#: Starts one turn with the front of *events* (one sender's messages of one thread),
#: see ``boot.deliver_group``.
DeliverGroup = Callable[[list[dict[str, Any]]], Awaitable[Joined]]

#: How long the secret is that a server makes and hands the host, once per start.
SECRET_BYTES = 32


def frame_mac(secret: bytes, nonce: str, n: int, method: str, params: Mapping[str, Any]) -> str:
    """The MAC a server puts in an events answer's ``_meta`` (:data:`MAC_META`).

    Over the request's nonce, *n* (0 for a poll result, else the notification's
    number in its stream, from 1), the method and the whole params or result, of whose
    ``_meta`` only the server's own ``io.kirocrew/`` keys but the MAC itself (the SDK
    adds its own envelope keys after the server signed). So a frame from another
    stream, a replayed or reordered one, or one whose record changed fails. Built once through JSON, then keys sorted, no
    spaces, ASCII only, so both sides build the same text.
    """
    meta = {
        k: v
        for k, v in (params.get("_meta") or {}).items()
        if k.startswith(_OWN_META) and k != MAC_META
    }
    body = {**{k: v for k, v in params.items() if k != "_meta"}, "_meta": meta}
    plain = json.loads(json.dumps(body, allow_nan=False))
    text = json.dumps(
        [nonce, n, method, plain], sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hmac.new(secret, text.encode("ascii"), hashlib.sha256).hexdigest()


def _mac_ok(secret: bytes, nonce: str, n: int, method: str, params: Mapping[str, Any]) -> bool:
    given = (params.get("_meta") or {}).get(MAC_META) if isinstance(params, Mapping) else None
    if not isinstance(given, str):
        return False
    try:
        expected = frame_mac(secret, nonce, n, method, params)
    except (TypeError, ValueError, AttributeError):
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("ascii"))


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

    @property
    def _stops_path(self) -> Path:
        return self.path.with_name(self.path.stem + ".stops.json")

    def answered_stops(self, bot: str) -> list[str]:
        """The ``eventId``s of the Stop presses already answered for *bot*, and of the
        messages they took off the queue, oldest first."""
        try:
            value = json.loads(self._stops_path.read_text(encoding="utf-8")).get(bot, [])
        except (OSError, ValueError, AttributeError):
            return []
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

    def answer_stop(self, bot: str, *event_ids: str) -> None:
        """Record that a Stop of *bot* was answered, before it is acked: a press
        answered while a message was held stays in the server's queue, and a shim that
        replaces this one must not answer it again. *event_ids* are the messages it
        took off the queue, if any, then the Stop: one write, so neither is kept
        without the other."""
        with self._lock:
            path = self._stops_path
            try:
                current = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(current, dict):
                    current = {}
            except (OSError, ValueError):
                current = {}
            kept = [v for v in current.get(bot) or [] if isinstance(v, str) and v not in event_ids]
            # shortcut: the newest STOPS_KEPT only; a press older than that has long
            # been acked past, so the cursor alone keeps it from coming again.
            current[bot] = [*kept, *event_ids][-STOPS_KEPT:]
            ensure_directory(path.parent)
            atomic_write(path, json.dumps(current), restrict_to_owner=True)


#: The string fields each event kind must carry.
_FIELDS = {
    _EVENT_NAME: ("channel_type", "conversation_id", "message_id", "user_id", "text"),
    # The Stop side query's own event type, where the server names it so.
    STOP_QUERY: ("channel_type", "conversation_id", "message_id", "user_id", "text"),
}


def valid_event(event: object, cursor: bool = True) -> bool:
    """Shape check on untrusted server output: flat string data, a numeric cursor.

    *cursor* False: an ``events/poll`` occurrence, whose cursor is the answer's."""
    if not isinstance(event, dict) or event.get("name") not in _FIELDS:
        return False
    data = event.get("data")
    if not isinstance(data, dict) or not isinstance(event.get("eventId"), str):
        return False
    if cursor and not (isinstance(event.get("cursor"), str) and _CURSOR.fullmatch(event["cursor"])):
        return False
    return all(isinstance(data.get(k), str) for k in _FIELDS[event["name"]])


def _thread_of(event: dict[str, Any]) -> tuple[str, str]:
    """The conversation and thread of *event*: a top-level message's thread is the one a
    reply to it opens, and a Stop names the thread it was pressed in."""
    data = event["data"]
    return data["conversation_id"], data.get("thread_id") or data["message_id"]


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
        proof: Callable[[], tuple[int, bytes]] = lambda: (0, b""),
        turn: Callable[[], asyncio.Future[Any] | None] = lambda: None,
        push: bool = True,
        stops: bool = True,
        may_stop: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
        join: Callable[[], int] | None = None,
        deliver_group: DeliverGroup | None = None,
    ):
        self.server, self.bot, self.url, self.key = server, bot, url, events_key
        self.cursors, self.deliver = cursors, deliver
        #: The running server's start number, and the secret that start handed the
        #: host (empty for none): see :meth:`_stream`.
        self.proof = proof
        #: The turn the bot's session runs now, or None: see ``_wait_held``.
        self.turn = turn
        #: The event ``run`` polls for.
        self.event_name = _EVENT_NAME
        #: ``run`` streams ``events/stream``; :class:`SpecEventsShim` polls instead.
        self.push = push
        #: The server offers the Stop side query (``message.stop``): every Slack
        #: server does; Bot messaging, which has no Stop button, does not.
        self.stops = stops
        #: Whether a Stop may act now, by the checks its delivery asks: see ``_withdraw``.
        self.may_stop = may_stop
        #: Whether a message on the current page started its turn (``_take``). A
        #: poll's page is its answer; a stream's is one of the server's reads.
        self._page_delivered = False
        #: How many waiting messages one turn may join, read per stream open (1 or
        #: less: one per turn), and what starts such a turn: see :meth:`_stream`.
        self.join = join
        self.deliver_group = deliver_group
        #: Whether the next stream may open on messages that waited: at the start,
        #: and after a hold. Only then is the backlog asked for (:meth:`_waiting`).
        self._backlog = True
        #: The threads of the messages the last turn started here held: empty before
        #: one did, and for a reaction or a button press, whose event does not name
        #: it. A joined turn of top-level messages names each message's own thread,
        #: the one the Bot's reply to it opens.
        self._last_threads: frozenset[tuple[str, str]] = frozenset()
        #: The messages a Stop took off the queue that the held cursor has not passed.
        self._withdrawn: set[str] = set()
        # Read from the store when ``run`` starts, off the event loop.
        self.cursor = "0"
        self._seen: OrderedDict[str, None] = OrderedDict()
        #: Held while a page is delivered and its cursor saved. Whoever replaces
        #: this shim cancels it under this lock, so never between the two.
        self.taking = asyncio.Lock()

    async def _load_answered(self) -> None:
        """The Stop presses an earlier shim of this bot answered, read as :meth:`run`
        starts, before the first page."""
        for event_id in await asyncio.to_thread(self.cursors.answered_stops, self.bot):
            self._remember(event_id)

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
        if not self.stops:
            return
        # Its own page position, from the held cursor on: the message cursor itself
        # stays put, so nothing before the held message is acked.
        after = self.cursor
        for _ in range(STOP_PAGES_MAX):
            # Its own event type, by poll only; the server acks nothing for it.
            # Nothing here is believed, so no nonce: a Stop is never the owner's.
            out = await client.request(
                "events/poll", {"name": STOP_QUERY, "arguments": {}, "cursor": after}, 30
            )
            for event in out.get("events") or []:
                if not valid_event(event, cursor=False):
                    continue
                # A Stop is never the owner's message, and names no workspace.
                event["data"]["live"], event["vouched"] = "false", None
                event["data"]["workspace"] = ""
                if event["data"].get("kind") != "stop" or event["eventId"] in self._seen:
                    continue
                withdrawn = await self._withdraw(client, event)
                if withdrawn is not None or await self.deliver(event):
                    # Remembered, so the replay from the held cursor skips it, also
                    # in a shim that replaces this one: a press stops at most the
                    # turn it was pressed for.
                    answered = [*(withdrawn or []), event["eventId"]]
                    await asyncio.to_thread(self.cursors.answer_stop, self.bot, *answered)
                    for event_id in answered:
                        self._remember(event_id)
            nxt = out.get("cursor")
            if not out.get("hasMore") or not isinstance(nxt, str) or not _CURSOR.fullmatch(nxt):
                return
            if int(nxt) <= int(after):
                return
            after = nxt

    async def _withdraw(self, client: Any, stop: dict[str, Any]) -> list[str] | None:
        """The waiting messages *stop* was pressed for, which start no turn; None when it
        means the running turn, so it is delivered.

        It means a waiting message when one of its thread waits ahead of it and the
        running turn is another thread's, or no turn runs any more. That turn goes on, also
        when Stop is pressed twice. The running turn counts as the thread's whose message
        started a turn last, never by its task: a turn that retries itself and the turn
        that reports finished sub-agents are new tasks that go on with that thread's work.
        With no such thread known the press stops what runs, so it is never without effect.
        """
        thread = _thread_of(stop)
        if self.turn() is not None and (not self._last_threads or thread in self._last_threads):
            return None
        if self.may_stop is not None and not await self.may_stop(stop):
            return None
        # The held cursor's own page once more: it acks nothing new.
        page = await client.request(
            "events/poll", {"name": self.event_name, "arguments": {}, "cursor": self.cursor}, 30
        )
        queued = [e for e in page.get("events") or [] if valid_event(e, cursor=False)]
        ahead: list[str] = []
        for event in queued:
            if event["eventId"] == stop["eventId"]:
                break
            if event["data"].get("kind") == "message" and _thread_of(event) == thread:
                ahead.append(event["eventId"])
        waiting = [e for e in ahead if e not in self._seen]
        if not waiting and not self._withdrawn.intersection(ahead):
            return None
        self._withdrawn.intersection_update(e["eventId"] for e in queued)
        self._withdrawn.update(waiting)
        logger.info(
            "channel host: %s/%s: a Stop took %d waiting message(s) off the queue",
            self.server,
            self.bot,
            len(waiting),
        )
        return waiting

    async def _take(self, out: dict[str, Any], keep_page: bool = False) -> bool:
        """Deliver one page; True when every event in it was taken.

        *keep_page*: *out* is part of a stream's page (:meth:`_stream` starts each),
        so a message delivered on an earlier frame of it still counts.

        ``out["vouched"]`` asks whether the server start that vouched for this page
        still runs, set by :meth:`_stream` only, under the MAC; a page without one
        (JSON carries no call) is believed in nothing it says of itself.
        """
        if not keep_page:
            self._page_delivered = False
        for event in self._marked(out):
            if event["eventId"] in self._seen:
                # Taken before (a Stop answered while a message was held, say): saved,
                # so a later open does not bring it again to a shim that forgot it.
                self.cursor = event["cursor"]
                await self._save_cursor()
                continue
            is_stop = event["data"].get("kind") == "stop"
            if is_stop and self._page_delivered:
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
            if not is_stop and taken is not DROPPED:
                self._page_delivered = True
                named = event["data"].get("kind") == "message"
                self._last_threads = frozenset({_thread_of(event)} if named else ())
            self._remember(event["eventId"])
            self.cursor = event["cursor"]
            await self._save_cursor()
        cursor = out.get("cursor")
        if isinstance(cursor, str) and _CURSOR.fullmatch(cursor) and int(cursor) > int(self.cursor):
            # Past events this bot may not see: nothing was delivered for them.
            self.cursor = cursor
            await self._save_cursor()
        return True

    async def _take_joined(self, outs: list[dict[str, Any]]) -> bool:
        """Deliver the gathered frames of one server read as few turns as they make
        (``deliver_group``); True when every message in them was taken.

        A turn takes the front of what is left, so order holds; the cursor moves past
        each turn's messages once it started, and a held message keeps it before.
        """
        assert self.deliver_group is not None
        events = [e for out in outs for e in self._marked(out)]
        rest = [e for e in events if e["eventId"] not in self._seen]
        while rest:
            joined = await self.deliver_group(rest)
            if joined.started:
                # Before the save, so a failed save leaves the running turn named.
                self._page_delivered = True
                self._last_threads = frozenset(_thread_of(e) for e in joined.started)
            for event in rest[: joined.consumed]:
                self._remember(event["eventId"])
                self.cursor = event["cursor"]
            if joined.consumed:
                await self._save_cursor()
            if joined.held or not joined.consumed:
                return False
            rest = rest[joined.consumed :]
        if events and int(events[-1]["cursor"]) > int(self.cursor):
            # Past events taken before (``_seen``) behind the last turn's messages.
            self.cursor = events[-1]["cursor"]
            await self._save_cursor()
        return True

    async def _waiting(self, client: Any, most: int) -> set[str]:
        """The ``eventId``s of up to *most* messages that wait now from the saved
        cursor, when two or more do: what the first server read of a stream opened now
        sends (§12 Q1 of the RFC on Slack v2 busy chats).

        It only names which frames :meth:`_stream` gathers before it delivers any of
        them; nothing in it is believed, and a frame it names that never comes is
        waited for until the stream's next frame of another kind. Empty when the poll
        fails; a Stop, a reaction or a press in the queue ends the list there.
        """
        try:
            out = await client.request(
                "events/poll",
                {
                    "name": self.event_name,
                    "arguments": {},
                    "cursor": self.cursor,
                },
                30,
            )
        except (ChannelServerError, OSError, TimeoutError):
            return set()
        found = out.get("events") if isinstance(out, dict) else None
        ids: list[str] = []
        for event in found if isinstance(found, list) else []:
            if not valid_event(event, cursor=False) or event["eventId"] in self._seen:
                continue
            if event["data"].get("kind") != "message":
                # A Stop, a reaction or a press never joins a turn, and what waits
                # behind it is asked for again when the stream after it opens.
                break
            ids.append(event["eventId"])
        # All of them, not *most*: one the host drops takes no place of a turn, and
        # ``deliver_group`` applies the count to the messages a turn takes.
        return set(ids) if len(ids) > 1 else set()

    def _marked(self, out: dict[str, Any]) -> list[dict[str, Any]]:
        """The well-formed events of *out*, each marked with what the page proves of it."""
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
        kept: list[dict[str, Any]] = []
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
            kept.append(event)
        return kept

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

    async def _poll(self, client: Any, name: str, cursor: str) -> dict[str, Any]:
        """One page on the poll path (:class:`SpecEventsShim`'s ``events/poll``)."""
        raise NotImplementedError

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
        params: dict[str, Any] = {
            "name": self.event_name,
            "cursor": self.cursor,
            "heartbeatMs": HEARTBEAT_MS,
        }
        # Read before the open: what the stream says is checked against this start.
        start, secret = self.proof()
        nonce = secrets.token_hex(16) if secret else ""
        if nonce:
            params["_meta"] = {NONCE_META: nonce}
        vouched = (lambda: self.proof()[0] == start) if secret else None
        beat = [idle_bound_secs(HEARTBEAT_MS)]
        position = StreamPosition()
        framed = False
        count = 0
        read: object = None
        self._page_delivered = False
        # The messages that waited, gathered from the first read's frames into as
        # few turns as they make (``deliver_group``) before any of them is delivered.
        most = self.join() if self.join is not None and self.deliver_group is not None else 0
        expected = await self._waiting(client, most) if most > 1 and self._backlog else set()
        self._backlog = False
        gathered: list[dict[str, Any]] = []

        async def flush() -> bool:
            if not gathered:
                return True
            async with self.taking:
                taken = await self._take_joined(gathered)
            gathered.clear()
            if not taken:
                # Closed here, so no later frame is read past the held event.
                position.not_stored()
            return taken

        async with client.stream("events/stream", params, lambda: beat[0]) as frames:
            async for message in frames:
                method = message.get("method")
                body = message.get("params") if isinstance(message.get("params"), dict) else {}
                frame = read_frame(message)
                if frame.kind == END:
                    if frame.error is not None:
                        error = frame.error
                        raise ChannelServerError(str(error.get("message", "stream error"))[:200])
                    return await flush()
                if not isinstance(method, str):
                    continue
                count += 1
                if nonce and not _mac_ok(secret, nonce, count, method, body):
                    # Not this stream's next frame from the start that holds the
                    # secret: forged, replayed, reordered or another stream's. Nothing
                    # on it is acted on; the next open from the saved cursor asks again.
                    raise ChannelServerError(f"{method} failed its MAC")
                found = body.get("_meta")
                meta: dict[str, Any] = found if isinstance(found, dict) else {}
                if frame.kind == EVENT:
                    event = frame.event
                    if meta.get(READ_META) != read:
                        if read is not None:
                            # What the last read gathered goes before this one starts.
                            expected.clear()
                            if not await flush():
                                return False
                        # Another read of the server's queue: a new page.
                        read = meta.get(READ_META)
                        self._page_delivered = False
                    workspace = meta.get(WORKSPACE_META)
                    out: dict[str, Any] = {
                        "events": [event],
                        "cursor": frame.cursor,
                        "live": [meta.get(LIVE_META) is True],
                        "workspace": workspace if isinstance(workspace, str) else "",
                        "vouched": vouched,
                    }
                    found_id = event.get("eventId") if isinstance(event, dict) else None
                    data = event.get("data") if isinstance(event, dict) else None
                    # By the frame's own kind, never the poll's: a Stop is never gathered,
                    # but one taken before (a press answered while a message was held)
                    # is passed over with the rest.
                    message = isinstance(data, dict) and data.get("kind") == "message"
                    if isinstance(found_id, str) and (
                        (message and found_id in expected) or (expected and found_id in self._seen)
                    ):
                        # One of the messages that waited: delivered with the rest,
                        # once the last of them came.
                        expected.discard(found_id)
                        gathered.append(out)
                        framed = True
                        if len(gathered) >= JOIN_FRAMES_MAX:
                            expected.clear()
                        if not expected and not await flush():
                            return False
                        continue
                elif frame.kind in (ACTIVE, HEARTBEAT):
                    if frame.heartbeat_ms is not None:
                        beat[0] = idle_bound_secs(frame.heartbeat_ms)
                    if not position.may_save(frame):
                        framed = True
                        continue
                    # Rows the server looked at: saved once everything before was taken.
                    out = {"events": [], "cursor": frame.cursor}
                elif frame.kind == TERMINATED:
                    error = frame.error or {}
                    raise ChannelServerError(str(error.get("message", "terminated"))[:200])
                else:
                    continue  # ``events/error`` and the like: the stream goes on
                framed = True
                # Anything else but the stream's opening frame ends what was gathered:
                # it goes first, in order.
                if frame.kind != ACTIVE:
                    expected.clear()
                if not await flush():
                    return False
                async with self.taking:
                    if not await self._take(out, keep_page=True):
                        # Closed here, so no later frame is read past the held event.
                        position.not_stored()
                        return False
        if not await flush():
            return False
        return True if framed else None

    async def run(self) -> None:
        self.cursor = await asyncio.to_thread(self.cursors.load, self.bot)
        await self._load_answered()
        delay = RETRY_FIRST_SECS
        held_for = 0.0
        while True:
            try:
                async with self._connect() as client:
                    push = self.push
                    while True:
                        newest = next(reversed(self._seen), None)
                        if push:
                            ended = await self._stream(client)
                            if ended is None:
                                # Closed before a frame: not a page end, so wait.
                                await asyncio.sleep(RETRY_FIRST_SECS)
                                continue
                            taken = ended
                        else:
                            out = await self._poll(client, self.event_name, self.cursor)
                            async with self.taking:
                                taken = await self._take(out)
                        if not taken:
                            # What waits behind the held message is joined when it
                            # is tried again (``_stream``).
                            self._backlog = True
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
                self._backlog = True
            except Exception:  # noqa: BLE001 - one bot's failure must not stop the host
                logger.exception("channel host: %s/%s poll failed; retrying", self.server, self.bot)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_CAP_SECS)


class _PrintableCursor:
    """The ``fullmatch`` of a pattern, for the one SEP-3415 cursor rule
    (:func:`~kiro_crew.channel_host.stream_frames.valid_cursor`)."""

    def fullmatch(self, value: object) -> bool:
        return valid_cursor(value)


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
        super().__init__(server, bot, lambda: "", "", cursors, deliver, turn=turn, push=False)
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

    async def _poll(self, client: Any, name: str, cursor: str) -> dict[str, Any]:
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

    async def _take(self, out: dict[str, Any], keep_page: bool = False) -> bool:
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
