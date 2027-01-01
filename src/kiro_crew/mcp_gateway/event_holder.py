"""The events holder: the gateway connection that reads a local MCP server's events.

``rfc-mcp-events.md`` §4.1 to §4.4, for stdio servers fronted by the gateway, poll
delivery only. A session's event subscriptions must outlive its harness, which can be
stopped at any time (RFC §8.4). So the Kiro Crew server keeps one connection of its own
per (session, server): it registers as the session's caller with the Register the
session's own stub was accepted with (``describe-session``), as the resource holder does
(:func:`~kiro_crew.mcp_gateway.resource_holder.register_holder`), sends the stub's
``initialize``, and then polls ``events/poll`` for each subscription it carries.

The holder keeps nothing lasting about a subscription. The Event service holds the row
and the server's cursor; the holder is handed the cursor when a row is added and hands
each page to its listener, which stores the events before it answers. Only then does the
holder poll from the page's cursor, so a crash replays the page and nothing is lost.

A server whose env was edited has another launch than the one the session's stub
registered with. So each start takes the launch from the overlay the gateway wrote last
(:mod:`~kiro_crew.mcp_gateway.holder_launch`), and the subscription goes on with the
edited server. One whose command, args or folder changed is another server, so it is not
followed, and one whose launch is not approved stays refused.

What a connection needs to register again after a gateway restart (the Register and the
``initialize``) is kept in :class:`HolderSpecStore`, an owner-only file, because the
session's own stub may not come back before its events do.

One holder per (session, server): a slow or broken server fails only its own holder, and
its listener marks only the rows that holder carries.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Optional, Protocol

from kiro_crew.channel_host.auto_detect import advertises_events
from kiro_crew.channel_host.mcp_stdio import EVENTS_EXTENSION
from kiro_crew.channel_host.shim import _EVENT_ID_MAX as EVENT_ID_MAX_CHARS
from kiro_crew.channel_host.shim import SPEC_CURSOR, SPEC_POLL_MAX_SECS, SPEC_POLL_MIN_SECS
from kiro_crew.mcp_gateway.backend_wire import _log_safe_identifier
from kiro_crew.mcp_gateway.event_stream import Stream, push_loop, push_names, route, stream_ids
from kiro_crew.mcp_gateway.resource_holder import (
    REQUEST_TIMEOUT_SECS,
    HolderPaused,
    HolderSpec,
    _connect,
    _Connection,
    _send_line,
    bound_reason,
    describe_session,
    lost_backend,
    register_holder,
)

logger = logging.getLogger(__name__)

#: What the holder declares in the ``_meta`` of each ``events/*`` request (RFC §4.2), so
#: the gateway's ``initialize`` path stays as it is.
CLIENT_META: dict[str, Any] = {
    "io.modelcontextprotocol/clientCapabilities": {"extensions": {EVENTS_EXTENSION: {}}},
}
#: ``server/discover`` is a request of the newest protocol, which names it per request.
DISCOVER_META: dict[str, Any] = {
    **CLIENT_META,
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "kiro-crew-events", "version": "1"},
}
#: The RFC's poll floor and the longest quiet wait between two polls (§4.3), the shim's.
POLL_MIN_SECS = SPEC_POLL_MIN_SECS
POLL_MAX_SECS = SPEC_POLL_MAX_SECS
#: Pages read in a row while the server says it has more (§4.3).
PAGES_IN_A_ROW = 5
#: How far back a reconnect asks the server to replay (§4.4).
MAX_AGE_MS = 24 * 60 * 60 * 1000
#: ``events/list`` pages read for one answer.
LIST_PAGES_MAX = 4
#: How far one lookup of an event by name reads ``events/list`` before it says it could
#: not read the whole list.
FIND_PAGES_MAX = 32
#: The longest a server's own retry delay is waited.
RETRY_MAX_SECS = 24 * 3600.0
#: Reconnect backoff, doubling to the ceiling.
RECONNECT_FIRST_SECS = 1.0
RECONNECT_MAX_SECS = 300.0
PING_INTERVAL_SECS = 60.0
#: SEP-3415 error codes that end a subscription (RFC §4.5).
NOT_FOUND, FORBIDDEN, UNSUPPORTED = -32023, -32024, -32026
_ENDING_CODES = frozenset({NOT_FOUND, FORBIDDEN, UNSUPPORTED})


#: JSON-RPC "method not found": the one error that says a server offers no events.
METHOD_NOT_FOUND = -32601
NO_EVENTS = "does not offer MCP events"


def events_probe(reply: Optional[dict[str, Any]], failure: str = "") -> tuple[Optional[bool], str]:
    """What the fallback ``events/list`` probe says about a server: whether it offers
    events (None: the probe told nothing) and, when not yes, the reason to report. The
    one reader of the probe, so the two never disagree. *reply* None: no answer came,
    for *failure*. An error is named by its code alone: the server's message is outside
    text. Pure.

    It says no events in exactly two cases, "method not found" (-32601) and a result
    object with no ``events`` key, and yes only for a list of events (an empty one too).
    Every other shape falls through to the probe failing."""
    if reply is None:
        return None, f"failed the events/list probe ({failure})"
    result, error = reply.get("result"), reply.get("error")
    if isinstance(error, dict) and type(error.get("code")) is int:
        if error["code"] == METHOD_NOT_FOUND:
            return False, NO_EVENTS
        return None, f"failed the events/list probe (error {error['code']})"
    if error is None and isinstance(result, dict):
        if "events" not in result:
            return False, NO_EVENTS  # It answered, with no events.
        if isinstance(result["events"], list):
            return True, ""
    return None, "failed the events/list probe (a malformed answer)"


def valid_cursor(value: object) -> bool:
    """A SEP-3415 cursor as the shim keeps one (``channel_host.shim.SPEC_CURSOR``)."""
    return SPEC_CURSOR.fullmatch(value)


#: What :meth:`EventListener.on_page` answers.
STORED, AGAIN, STOP = "stored", "again", "stop"
#: What kind of error a poll got, for :meth:`EventListener.on_error`: one that ends any
#: subscription (SEP-3415 NotFound, Forbidden, Unsupported), one that says it is about
#: the moment (a rate limit), and any other refusal of the subscription.
ENDING, TEMPORARY, REFUSED = "ending", "temporary", "refused"


class EventListener(Protocol):
    """Where a holder hands what it reads. Every call is awaited."""

    async def on_page(
        self, row_id: str, events: list[dict[str, Any]], cursor: Optional[str], truncated: bool
    ) -> str:
        """Store *events* and the page's *cursor* for *row_id*: :data:`STORED` to go on
        from *cursor*, :data:`AGAIN` to poll this page again later, :data:`STOP` to end
        this row's poll."""
        ...

    async def on_trouble(self, row_ids: list[str], reason: str) -> None:
        """The holder cannot read for *row_ids* now; it keeps trying."""
        ...

    async def on_error(
        self, row_id: str, reason: str, kind: str, provider: str = "", provider_reason: str = ""
    ) -> bool:
        """A poll for *row_id* got an error of *kind*; True when the row ended (stored),
        so its poll stops, else it is tried again. *provider* and *provider_reason* are
        the error's own ``data.kind`` and ``data.reason`` when it names them
        (``kirocrew-watch``'s provider errors)."""
        ...

    async def may_poll(self, row_id: str, *, fresh: bool = False) -> bool:
        """Whether the next request for *row_id* may be sent now; *fresh* asks the policy
        now instead of reusing a recent answer."""
        ...

    async def may_stream(self, row_id: str) -> bool:
        """Whether *row_id*'s stream may go on: the policy alone, never the outbox, read
        now and recorded (before each event, and at least every idle deadline)."""
        ...

    async def wait_room(self, row_id: str, timeout: float) -> bool:
        """True once *row_id*'s outbox owes nothing; False when *timeout* passes first."""
        ...

    async def keeps(self, session_key: str, server: str) -> bool:
        """Whether a live row of (*session_key*, *server*) may need its Register again."""
        ...


@dataclass
class _Poll:
    name: str
    arguments: dict[str, Any]
    cursor: Optional[str]
    task: Optional["asyncio.Task[None]"] = field(default=None, repr=False)
    #: Set once the first page was stored: from then on, nothing that happens is missed.
    first: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    #: Whether to stream: the subscribe's own lookup, for its first reader; None reads
    #: the connection's push names.
    push: Optional[bool] = None
    #: Whether a stream of this subscription may have run before: a later one with no
    #: cursor stores a gap with its first frame.
    opened: bool = False
    #: Temporary errors in a row, which double the wait before the next poll.
    failures: int = 0


class EventHolder:
    """One session's event subscriptions on one server, kept up across failures."""

    def __init__(
        self,
        spec: HolderSpec,
        socket_path: Callable[[], Optional[Path]],
        listener: EventListener,
        *,
        ping_interval_secs: float = PING_INTERVAL_SECS,
        reconnect_first_secs: float = RECONNECT_FIRST_SECS,
        poll_min_secs: float = POLL_MIN_SECS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.spec = spec
        self._socket_path = socket_path
        self._listener = listener
        self._ping_interval = ping_interval_secs
        self._reconnect_first = reconnect_first_secs
        self._poll_min = poll_min_secs
        self._sleep = sleep
        self._polls: dict[str, _Poll] = {}
        #: The open ``events/stream`` requests of the live connection, by request id.
        self._streams: dict[str, Stream] = {}
        self._next_stream_id = stream_ids()
        #: The event names the live connection's server offers by push.
        self._push: frozenset[str] = frozenset()
        self._conn: Optional[_Connection] = None
        self._live = asyncio.Event()
        #: Set when the server gave a definite answer that it serves no events (such as a
        #: refused initialize), so a caller waiting for live hears it at once.
        self._refused = asyncio.Event()
        #: What the server's last initialize said: whether it offers events (None: no
        #: answer yet), and the reason that goes with a no. Written together only, by
        #: :meth:`_answered`.
        self.offers_events: Optional[bool] = None
        self.offers_reason = ""
        #: Whether the current session reached live: then the reconnect backoff restarts.
        self._went_live = False
        #: Set when a row or a call arrives, to try a start before the backoff ends.
        self._kick = asyncio.Event()
        #: The spec with the launch the server has now (:meth:`EventHolders._current`);
        #: None: the one it was made with.
        self.current: Optional[Callable[[HolderSpec], Awaitable[HolderSpec]]] = None
        #: Asks the calls that hold this holder whether one may still use the server
        #: (:meth:`EventHolders.ensure`); None: no call holds it.
        self.call_check: Optional[Callable[[], Awaitable[bool]]] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._closed = False
        #: Why the latest attempt failed, cleared once live.
        self.trouble = ""

    # -- life -------------------------------------------------------------

    @property
    def is_live(self) -> bool:
        return self._live.is_set()

    @property
    def rows(self) -> list[str]:
        return list(self._polls)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(
                self._run(), name=f"mcp-event-holder-{self.spec.server}"
            )

    async def wait_live(self, timeout: float) -> None:
        """Return once live; :class:`HolderPaused` with the last trouble when not in time,
        or at once when the server answered that it serves no events."""
        live = asyncio.ensure_future(self._live.wait())
        refused = asyncio.ensure_future(self._refused.wait())
        try:
            await asyncio.wait(
                {live, refused}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            live.cancel()
            refused.cancel()
        if self._live.is_set():
            return
        if self._refused.is_set() and self.offers_events is False:
            raise NoEvents(bound_reason(f"{self.spec.server!r} {self.offers_reason}"))
        raise HolderPaused(bound_reason(self.trouble or f"no connection within {timeout:g}s"))

    def _answered(self, offers: Optional[bool], reason: str = "") -> None:
        self.offers_events, self.offers_reason = offers, reason

    async def close(self) -> None:
        self._closed = True
        for poll in self._polls.values():
            if poll.task is not None:
                poll.task.cancel()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._live.clear()

    # -- subscriptions ----------------------------------------------------

    def add(
        self,
        row_id: str,
        name: str,
        arguments: dict[str, Any],
        cursor: Optional[str],
        *,
        push: Optional[bool] = None,
        opened: bool = False,
    ) -> asyncio.Event:
        """Poll *name* with *arguments* for *row_id*, from *cursor* (None: from now). The
        answer is set once the first page is stored."""
        kept = self._polls.get(row_id)
        if kept is not None and (kept.name, kept.arguments) == (name, dict(arguments)):
            if kept.task is None or not kept.task.done():
                # The same subscription (a repeat subscribe that only changes its text):
                # its reader and what it holds unread stay; the row holds the text.
                return kept.first
        old = self._polls.pop(row_id, None)
        if old is not None and old.task is not None and old.task is not asyncio.current_task():
            old.task.cancel()
        poll = _Poll(
            name,
            dict(arguments),
            cursor if valid_cursor(cursor) else None,
            push=push,
            opened=opened,
        )
        self._polls[row_id] = poll
        conn = self._conn
        if conn is not None and self._live.is_set():
            poll.task = self._spawn_poll(conn, row_id, poll)
        else:
            self.kick()
        return poll.first

    def remove(self, row_id: str) -> None:
        """Stop polling for *row_id*. Called from that poll itself, it only lets go: the
        loop sees the row gone and returns, and the caller is never cancelled mid-way."""
        poll = self._polls.pop(row_id, None)
        if poll is not None and poll.task is not None and poll.task is not asyncio.current_task():
            poll.task.cancel()

    async def list_events(
        self,
        *,
        find: Optional[str] = None,
        before_page: Optional[Callable[[], Awaitable[None]]] = None,
        until: Optional[Callable[[list[dict[str, Any]]], bool]] = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """The server's ``events/list`` and whether it was read to its end: up to
        :data:`LIST_PAGES_MAX` pages, or with *find* until an entry of that name is read,
        or with *until* until it says what was read is enough (both up to
        :data:`FIND_PAGES_MAX`). *before_page* runs before each page after the first (the
        caller's policy, asked again); it raises to stop."""
        conn = self._conn
        if conn is None or not self._live.is_set():
            raise HolderPaused(bound_reason(self.trouble or "the holder has no live connection"))
        found: list[dict[str, Any]] = []
        cursor: Optional[str] = None
        searching = find is not None or until is not None
        for page in range(FIND_PAGES_MAX if searching else LIST_PAGES_MAX):
            if page and before_page is not None:
                await before_page()
            params: dict[str, Any] = {"_meta": CLIENT_META}
            if cursor:
                params["cursor"] = cursor
            reply = await self._request(conn, "events/list", params)
            if "error" in reply:
                raise HolderPaused(bound_reason(f"events/list was refused: {_error_text(reply)}"))
            result = reply.get("result")
            listed = result.get("events") if isinstance(result, dict) else None
            found.extend(e for e in listed or [] if isinstance(e, dict))
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not valid_cursor(cursor):
                return found, True
            if find is not None and any(e.get("name") == find for e in found):
                return found, False
            if until is not None and until(found):
                return found, False
        return found, False

    # -- connection -------------------------------------------------------

    async def _request(
        self,
        conn: _Connection,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: float = REQUEST_TIMEOUT_SECS,
    ) -> dict[str, Any]:
        reply = await conn.request(method, params, timeout=timeout)
        if lost_backend(reply):
            conn.writer.close()
            raise ConnectionError(f"{method}: the backend went away")
        return reply

    async def _run(self) -> None:
        delay = self._reconnect_first
        while not self._closed:
            path = self._socket_path()
            if path is None:
                self.trouble = "the MCP gateway is not running"
            else:
                self._went_live = False
                try:
                    await self._session(path)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - every failure reconnects
                    self.trouble = bound_reason(str(exc) or type(exc).__name__)
                    if isinstance(exc, HolderPaused):
                        self._refused.set()
                if self._went_live:
                    # A session that served counts as healthy: only failures in a row
                    # back off further.
                    delay = self._reconnect_first
            if self._closed:
                return
            if self._polls:
                await self._report(list(self._polls), self.trouble)
            logger.info(
                "event holder for %s on %r: %s; again in %.0fs",
                _log_safe_identifier(self.spec.session_key),
                _log_safe_identifier(self.spec.server),
                self.trouble or "connection ended",
                delay,
            )
            await self._wait_to_retry(delay)
            delay = min(delay * 2, RECONNECT_MAX_SECS)

    async def _wait_to_retry(self, delay: float) -> None:
        """Sleep *delay*, or less when a row or a call arrives that may start it now."""
        kicked = asyncio.ensure_future(self._kick.wait())
        slept = asyncio.ensure_future(self._sleep(delay))
        try:
            await asyncio.wait({kicked, slept}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            kicked.cancel()
            slept.cancel()
            await asyncio.gather(kicked, slept, return_exceptions=True)
        self._kick.clear()

    def kick(self) -> None:
        """Try to start again now: a row or a call that may use the server came."""
        if not self._live.is_set():
            self._kick.set()

    async def may_start(self) -> bool:
        """The one rule before this holder registers, starts or reconnects, which launches
        the server: a row ready to poll whose maker the policy allows now, or a call
        holding it whose own policy question says yes now. Nothing else starts it."""
        if await self._any_may_poll():
            return True
        check = self.call_check
        if check is None:
            return False
        try:
            return await check() is True
        except Exception:  # noqa: BLE001 - unknown is not a yes
            logger.warning("event holder: a call's check failed")
            return False

    async def _session(self, path: Path) -> None:
        if not await self.may_start():
            raise ConnectionError("no subscription or call on this server may use it now")
        if self.current is not None:
            # Read at each start: the server may have been edited since the last one.
            self.spec = await self.current(self.spec)
        reader, writer = await _connect(path)
        conn = _Connection(reader, writer)
        tasks: list[asyncio.Task[None]] = []
        try:
            await register_holder(conn, self.spec)
            pump = asyncio.create_task(self._pump(conn))
            tasks.append(pump)
            await self._initialize(conn)
            self._push = await push_names(self, conn)
            self._conn = conn
            self.trouble = ""
            self._refused.clear()
            self._live.set()
            self._went_live = True
            tasks.append(asyncio.create_task(self._ping_loop(conn)))
            for row_id, poll in list(self._polls.items()):
                poll.task = self._spawn_poll(conn, row_id, poll)
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                await task  # A ping that failed raises here.
            raise ConnectionError("the gateway closed the connection")
        finally:
            self._live.clear()
            self._conn = None
            self._streams.clear()
            for poll in self._polls.values():
                if poll.task is not None:
                    poll.task.cancel()
                    poll.task = None
            for task in tasks:
                task.cancel()
            conn.fail_pending(ConnectionError("holder connection closed"))
            writer.close()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _any_may_poll(self) -> bool:
        for row_id in list(self._polls):
            try:
                # Asked fresh: a start launches the server, so a cached yes from before
                # an outage is not enough.
                if await self._listener.may_poll(row_id, fresh=True):
                    return True
            except Exception:  # noqa: BLE001 - unknown is not a yes
                logger.warning("event holder: the check of %s failed", row_id)
        return False

    async def _initialize(self, conn: _Connection) -> None:
        self._answered(None)  # Each attempt's own answer.
        params = self.spec.initialize.get("params")
        reply = await self._request(conn, "initialize", params if isinstance(params, dict) else {})
        if "error" in reply:
            raise HolderPaused(f"{self.spec.server!r} refused initialize: {_error_text(reply)}")
        result = reply.get("result")
        caps = result.get("capabilities") if isinstance(result, dict) else None
        await _send_line(conn.writer, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        if advertises_events(caps):
            self._answered(True)
            return
        # A server on the newest protocol names its extensions in ``server/discover``
        # (RFC §4.2).
        found = await self._request(conn, "server/discover", {"_meta": DISCOVER_META})
        found_result = found.get("result")
        caps = found_result.get("capabilities") if isinstance(found_result, dict) else None
        if advertises_events(caps):
            self._answered(True)
            return
        # shortcut: the pooled backend was initialized by the session's own stub in the
        # handshake era, where a server may refuse ``server/discover`` and name no extension
        # in ``initialize``; an ``events/list`` it answers is taken as the declaration. Drop
        # this once the gateway serves the newest era to the holder.
        try:
            listed = await self._request(conn, "events/list", {"_meta": CLIENT_META})
        except asyncio.TimeoutError:
            self._answered(*events_probe(None, "no answer in time"))
            raise ConnectionError(f"{self.spec.server!r} {self.offers_reason}") from None
        except Exception:
            self._answered(*events_probe(None, "the connection failed"))
            raise ConnectionError(f"{self.spec.server!r} {self.offers_reason}") from None
        self._answered(*events_probe(listed))
        if self.offers_events is not True:
            raise HolderPaused(f"{self.spec.server!r} {self.offers_reason}")

    async def _ping_loop(self, conn: _Connection) -> None:
        while True:
            await self._sleep(self._ping_interval)
            reply = await self._request(conn, "ping")
            if "error" in reply:
                raise ConnectionError(f"ping was refused: {_error_text(reply)}")

    async def _pump(self, conn: _Connection) -> None:
        while True:
            line = await conn.reader.readline()
            if not line:
                return
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(msg, dict):
                continue
            if route(self._streams, msg):
                continue  # an open stream's frame, or its final answer
            msg_id, method = msg.get("id"), msg.get("method")
            if method is None and isinstance(msg_id, str) and msg_id in conn.pending:
                future = conn.pending[msg_id]
                if not future.done():
                    future.set_result(msg)
            elif method is not None and msg_id is not None:
                # A ping is answered; any other server request (roots, sampling) has no
                # person behind this connection to ask, so it is declined.
                answer: dict[str, Any] = (
                    {"result": {}}
                    if method == "ping"
                    else {"error": {"code": -32601, "message": "not supported"}}
                )
                await _send_line(conn.writer, {"jsonrpc": "2.0", "id": msg_id, **answer})

    # -- polls ------------------------------------------------------------

    def _spawn_poll(self, conn: _Connection, row_id: str, poll: _Poll) -> "asyncio.Task[None]":
        push = poll.name in self._push if poll.push is None else poll.push
        poll.push = None  # Used once: a reconnect reads by its own connection's listing.
        if push:
            return asyncio.create_task(
                push_loop(self, conn, row_id, poll), name=f"mcp-event-stream-{row_id}"
            )
        return asyncio.create_task(
            self._poll_loop(conn, row_id, poll), name=f"mcp-event-poll-{row_id}"
        )

    async def _poll_loop(self, conn: _Connection, row_id: str, poll: _Poll) -> None:
        """Poll for *row_id* while it is carried, one supervised round at a time: a round
        that fails marks only this row and the next one starts from the stored cursor."""
        pages = 0
        while self._polls.get(row_id) is poll:
            try:
                wait = await self._poll_once(conn, row_id, poll, pages)
            except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
                # The connection is lost or slow: the session reconnects and polls again.
                await self._report([row_id], bound_reason(f"events/poll: {exc!r}"))
                conn.writer.close()
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a bad page or a store fault, this row only
                logger.warning("event holder: a poll of %s failed", row_id, exc_info=True)
                await self._report([row_id], bound_reason(f"events/poll: {exc!r}"))
                wait = self._poll_min
            if wait is None:
                return
            pages = pages + 1 if wait == 0 else 0
            if wait:
                await self._sleep(wait)

    async def _report(self, row_ids: list[str], reason: str) -> None:
        """Tell the listener of trouble; a failure to record it never ends a poll."""
        try:
            await self._listener.on_trouble(row_ids, reason)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the next round tries again
            logger.warning("event holder: could not record trouble for %s", row_ids, exc_info=True)

    async def _poll_once(
        self, conn: _Connection, row_id: str, poll: _Poll, pages: int
    ) -> Optional[float]:
        """One request for *row_id*: how long to wait before the next, or None to stop."""
        if not await self._listener.may_poll(row_id):
            # No yes from the policy or the row: nothing is sent, and it is asked again.
            return None if self._polls.get(row_id) is not poll else self._poll_min
        params: dict[str, Any] = {
            "name": poll.name,
            "arguments": poll.arguments,
            "cursor": poll.cursor,
            "maxAgeMs": MAX_AGE_MS,
            "_meta": CLIENT_META,
        }
        reply = await self._request(conn, "events/poll", params)
        error = reply.get("error")
        if isinstance(error, dict):
            reason = bound_reason(f"{self.spec.server!r} answered: {_error_text(reply)}")
            # SEP-3415: an invalid subscription is refused on its first poll, with any
            # code (``InvalidParams``, a server's own such as ``already_ended``). That
            # refusal is the subscribe's answer, so the row ends and the subscribe that
            # waits for it tells the agent why. Only a failure that says it is temporary
            # (a rate limit, a provider fault) is tried again.
            # The listener decides by meaning, from what the row owns: whether a subscribe
            # waits for this answer and whether the row ever stored a page.
            temporary = temporary_error(error)
            kind = (
                ENDING
                if error.get("code") in _ENDING_CODES
                else TEMPORARY if temporary else REFUSED
            )
            found = error.get("data")
            data: dict[str, Any] = found if isinstance(found, dict) else {}
            provider, said = data.get("kind"), data.get("reason")
            ended = await self._listener.on_error(
                row_id,
                reason,
                kind,
                provider=provider if isinstance(provider, str) else "",
                provider_reason=said if isinstance(said, str) else "",
            )
            # The subscribe that waits hears it now, either way.
            poll.first.set()
            if ended:
                # Only once the end is stored: a failed write leaves the poll to try again.
                if self._polls.get(row_id) is poll:
                    del self._polls[row_id]
                return None
            # A server's own retry delay is kept even past the quiet-poll ceiling.
            if temporary:
                poll.failures += 1
                doubled = self._poll_min * 2 ** min(poll.failures - 1, 16)
                wait = max(temporary, min(doubled, RECONNECT_MAX_SECS))
                return min(max(wait, self._poll_min), RETRY_MAX_SECS)
            return min(self._poll_min, POLL_MAX_SECS)
        result = reply.get("result")
        listed = result.get("events") if isinstance(result, dict) else None
        result_type = result.get("resultType", "complete") if isinstance(result, dict) else None
        if not isinstance(listed, list) or result_type != "complete":
            # Every SEP-3415 result is ``complete``; any other is not a page of events.
            await self._report([row_id], "events/poll answered without a complete events list")
            return self._poll_min
        events = [
            {**e, "eventId": event_key(e["eventId"])}
            for e in listed
            if isinstance(e, dict) and isinstance(e.get("eventId"), str) and e["eventId"]
        ]
        assert isinstance(result, dict)
        poll.failures = 0
        # Absent, null, or one this client cannot keep (RFC §4.4): no replay, so the next
        # poll sends null. ``truncated`` means nothing without a position (SEP-3415).
        nxt = result.get("cursor")
        cursor = nxt if valid_cursor(nxt) else None
        truncated = cursor is not None and result.get("truncated") is True
        answer = await self._listener.on_page(row_id, events, cursor, truncated)
        if answer == STOP:
            if self._polls.get(row_id) is poll:
                del self._polls[row_id]
            return None
        if answer != STORED:
            # Not stored: the same page again later, from the same cursor.
            return self._poll_min
        poll.first.set()
        moved = cursor is not None and cursor != poll.cursor
        poll.cursor = cursor
        if result.get("hasMore") is True and moved and pages + 1 < PAGES_IN_A_ROW:
            return 0.0
        wait = ms_secs(result.get("nextPollMs"))
        return min(max(wait, self._poll_min), POLL_MAX_SECS)


#: ``data.kind`` values a server gives a failure that is about the moment, not the
#: subscription (kirocrew-watch's provider faults, a rate limit).
_TEMPORARY_KINDS = frozenset({"transient", "rate_limited", "timeout", "unavailable"})


def event_key(event_id: str) -> str:
    """The id an occurrence is kept under: itself, or (past the bound, or not encodable)
    a stable digest of the whole id, so such an id is neither skipped nor stalls a page."""
    try:
        event_id.encode("utf-8")
    except UnicodeEncodeError:
        pass  # An unpaired surrogate: kept under its digest, which every step can encode.
    else:
        if len(event_id) <= EVENT_ID_MAX_CHARS:
            return event_id
    return "sha256:" + hashlib.sha256(event_id.encode("utf-8", "surrogatepass")).hexdigest()


def ms_secs(value: object) -> float:
    """Seconds of a positive, finite JSON number of milliseconds (``60000.0`` too), else 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if isinstance(value, int):
        value = min(value, _MS_MAX)  # A huge integer would overflow the division.
    return value / 1000 if math.isfinite(value) and value > 0 else 0.0


#: More milliseconds than any bound a delay is held to (a day is 8.64e7).
_MS_MAX = 10**12


def temporary_error(error: dict[str, Any]) -> float:
    """Seconds to wait when *error* says it is temporary (its ``data.retryAfterMs``, or
    the floor), else 0: then it is the server's answer about the subscription."""
    data = error.get("data")
    if not isinstance(data, dict):
        return 0.0
    after = ms_secs(data.get("retryAfterMs"))
    if after:
        return after
    return POLL_MIN_SECS if data.get("kind") in _TEMPORARY_KINDS else 0.0


def _error_text(reply: dict[str, Any]) -> str:
    """The error's message, with its ``data`` (such as ``reason: already_ended``)."""
    error = reply.get("error")
    if not isinstance(error, dict):
        return str(error)
    text = str(error.get("message") or error.get("code") or error)
    data = error.get("data")
    if isinstance(data, dict) and data:
        text += " " + json.dumps(data, separators=(",", ":"), default=str)[:600]
    return text


# -- the holders of one gateway ---------------------------------------------


class HolderSpecStore:
    """What each (session, server) connection registers with, in one owner-only file.

    The Register may carry the server's launch environment, so the file is the
    owner's alone, as the resource subscriptions' store is. Blocking.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        """For a lookup: anything unreadable is no Register, so the live stub is asked."""
        try:
            return self._read_strict()
        except (OSError, ValueError):
            return {}

    def _read_strict(self) -> dict[str, Any]:
        """For a rewrite: only a missing file reads as empty. Any other failure raises, so
        a passing read error never publishes an empty file over every saved Register."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError(f"{self.path} does not hold an object")
        return raw

    @staticmethod
    def _key(session_key: str, server: str) -> str:
        return json.dumps([session_key, server], separators=(",", ":"))

    def load(
        self, session_key: str, server: str, conditions: dict[str, Any]
    ) -> Optional[HolderSpec]:
        """The stored Register, or None when it was saved under other *conditions* (such as
        backend sharing): it would then register in a way the gateway does not run now."""
        raw = self._read().get(self._key(session_key, server))
        if not isinstance(raw, dict) or raw.get("conditions") != conditions:
            return None
        register, initialize = raw.get("register"), raw.get("initialize")
        if not isinstance(register, dict) or not isinstance(initialize, dict):
            return None
        return HolderSpec(
            session_key, str(raw.get("channel_id") or ""), server, register, initialize
        )

    def save(self, spec: HolderSpec, conditions: dict[str, Any]) -> None:
        from kiro_crew.atomic_write import atomic_write

        with self._lock:
            current = self._read_strict()
            current[self._key(spec.session_key, spec.server)] = {
                "conditions": conditions,
                "channel_id": spec.channel_id,
                "register": spec.register,
                "initialize": spec.initialize,
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(current), restrict_to_owner=True)

    def drop(self, session_key: str, server: str) -> None:
        self.retain(lambda pair: pair != (session_key, server))

    def retain(self, keep: Callable[[tuple[str, str]], bool]) -> None:
        """Drop every stored Register whose (session, server) *keep* refuses."""
        from kiro_crew.atomic_write import atomic_write

        with self._lock:
            current = self._read_strict()
            kept = {}
            for key, value in current.items():
                try:
                    session_key, server = json.loads(key)
                except (TypeError, ValueError):
                    continue  # Not a key this store writes.
                if keep((str(session_key), str(server))):
                    kept[key] = value
            if kept != current:
                atomic_write(self.path, json.dumps(kept), restrict_to_owner=True)


class NoEvents(HolderPaused):
    """The server answered, and it offers no MCP events."""


class NotAttached(Exception):
    """The session has no live, initialized stub for that server through the gateway.
    *absent*: the daemon said no such stub exists (not only that it would not describe
    one, such as a Register past its size bound)."""

    def __init__(self, message: str, *, absent: bool = False) -> None:
        super().__init__(message)
        self.absent = absent


class EventHolders:
    """The event holders of one gateway, one per (session, server)."""

    def __init__(
        self,
        socket_path: Callable[[], Optional[Path]],
        specs: HolderSpecStore,
        listener: EventListener,
        *,
        describe: Callable[[Path, str, str], Awaitable[dict[str, Any]]] = describe_session,
        holder_factory: Callable[..., EventHolder] = EventHolder,
        servers: Optional[Callable[[], frozenset[str]]] = None,
        shared: Callable[[], bool] = lambda: True,
        current: Callable[[HolderSpec], HolderSpec] = lambda spec: spec,
    ) -> None:
        self._socket_path = socket_path
        self._specs = specs
        self._listener = listener
        self._describe = describe
        self._factory = holder_factory
        #: The servers this gateway fronts now (None: any), and whether it shares backends.
        self._servers = servers
        self._shared = shared
        #: A spec with the launch its server has now, after an edit of it. Blocking.
        self._current_launch = current
        self._holders: dict[tuple[str, str], EventHolder] = {}
        #: Calls that hold a holder up while they use it, before or without a row.
        self._users: dict[tuple[str, str], int] = {}
        #: Holders out of the registry whose close has not ended yet.
        self._closing: set[EventHolder] = set()
        #: Releases still running, each to its end whatever happened to its caller.
        self._releasing: set[asyncio.Task[None]] = set()
        #: The policy questions of the calls holding each holder.
        self._checks: dict[tuple[str, str], list[Callable[[], Awaitable[Optional[bool]]]]] = {}
        self._lock = asyncio.Lock()

    def _conditions(self) -> dict[str, Any]:
        return {"shared": bool(self._shared())}

    async def _current(self, spec: HolderSpec) -> HolderSpec:
        return await asyncio.to_thread(self._current_launch, spec)

    def kick(self, servers: Collection[str]) -> None:
        """Try the waiting holders of *servers* again now: the gateway fronts them again."""
        for (_session_key, server), holder in list(self._holders.items()):
            if server in servers:
                holder.kick()

    def holder(self, session_key: str, server: str) -> Optional[EventHolder]:
        return self._holders.get((session_key, server))

    async def _fresh_spec(self, session_key: str, server: str) -> HolderSpec:
        path = self._socket_path()
        if path is None:
            raise NotAttached("the MCP gateway is not running")
        reply = await self._describe(path, session_key, server)
        if reply.get("type") != "session-described":
            raise NotAttached(
                str(reply.get("reason") or f"{server!r} is not attached here"),
                absent=reply.get("absent") is True,
            )
        register, initialize = reply.get("register"), reply.get("initialize")
        if not isinstance(register, dict) or not isinstance(initialize, dict):
            raise NotAttached("describe-session answered without a Register and an initialize")
        # Kept in memory only: a Register is saved once a row needs it (:meth:`keep`).
        return HolderSpec(
            session_key, str(reply.get("channel_id") or ""), server, register, initialize
        )

    async def keep(self, session_key: str, server: str) -> None:
        """Save the Register of the live holder of (*session_key*, *server*): a row now
        needs it to register again after a restart."""
        holder = self._holders.get((session_key, server))
        if holder is not None:
            await asyncio.to_thread(self._specs.save, holder.spec, self._conditions())

    async def reconcile(self, live: set[tuple[str, str]]) -> None:
        """Drop every stored Register no live row of *live* needs (one a discovery or a
        failed cleanup left behind)."""
        await asyncio.to_thread(self._specs.retain, lambda pair: pair in live)

    async def ensure(
        self,
        session_key: str,
        server: str,
        *,
        fresh: bool = False,
        hold: bool = False,
        check: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
    ) -> EventHolder:
        """The started holder of (*session_key*, *server*).

        *fresh* asks the daemon for the session's Register now (a call from the session's
        own turn), and a holder on another Register is replaced, its rows carried over; a
        live holder serves when the stub cannot be described. Otherwise a stored one does,
        when it was saved under today's conditions and the gateway still fronts *server*;
        else the session's live stub is asked. *hold* keeps it up until :meth:`release`;
        *check* is that call's own policy question, asked again before the holder starts
        or reconnects for it (:meth:`EventHolder.may_start`).
        """
        key = (session_key, server)
        if self._servers is not None and server not in self._servers():
            raise NotAttached(f"{server!r} is not a server this gateway fronts now")
        async with self._lock:
            holder = await self._ensure_locked(session_key, server, fresh)
            # Taken only once the holder is ready: a failure before here holds nothing.
            if hold:
                self._users[key] = self._users.get(key, 0) + 1
                if check is not None:
                    self._checks.setdefault(key, []).append(check)
                    holder.kick()
            return holder

    async def attached(self, session_key: str, server: str) -> bool:
        """Whether *server* is one of this session's servers here now (its stub can be
        described), without starting anything. A name this gateway does not front is
        asked the daemon all the same, so it answers on the path one not attached takes."""
        fronted = self._servers is None or server in self._servers()
        if fronted and (session_key, server) in self._holders:
            return True
        try:
            await self._fresh_spec(session_key, server)
        except NotAttached as exc:
            if exc.absent:
                return False
            raise  # It may exist (a describe refused, the daemon away): no answer.
        return fronted

    def _calls_allow(self, key: tuple[str, str]) -> Callable[[], Awaitable[bool]]:
        async def ask() -> bool:
            for check in list(self._checks.get(key, ())):
                if await check() is True:
                    return True
            return False

        return ask

    async def _ensure_locked(self, session_key: str, server: str, fresh: bool) -> EventHolder:
        key = (session_key, server)
        held = self._holders.get(key)
        if held is not None and not fresh:
            return held
        spec = None
        if not fresh:
            spec = await asyncio.to_thread(
                self._specs.load, session_key, server, self._conditions()
            )
        if spec is None:
            try:
                spec = await self._fresh_spec(session_key, server)
            except NotAttached as exc:
                if held is None or not exc.absent:
                    # A refused or unread description is said: never the old backend.
                    raise
                spec = held.spec  # The session's stub is gone; its holder is not.
            # A chat that has not run since an edit still has the stub of the old launch.
            spec = await self._current(spec)
            await self._save_if_needed(spec, held)
        if held is not None and held.spec == spec:
            return held
        holder = self._factory(spec, self._socket_path, self._listener)
        holder.call_check = self._calls_allow(key)
        holder.current = self._current
        if held is not None:
            # The session's stub registered anew: carry its rows onto the new one.
            for row_id, poll in list(held._polls.items()):
                holder.add(row_id, poll.name, poll.arguments, poll.cursor, opened=poll.opened)
        # The new holder is in place before the old one closes: a caller cancelled
        # here leaves the rows on a running holder, never on none.
        self._holders[key] = holder
        holder.start()
        if held is not None:
            await asyncio.shield(held.close())
        return holder

    async def _save_if_needed(self, spec: HolderSpec, held: Optional[EventHolder]) -> None:
        """Save *spec* when a row needs it (live, or paused with no poll), so a later
        resume never launches an old command, and only when it changed."""
        key = (spec.session_key, spec.server)
        stored = await asyncio.to_thread(self._specs.load, *key, self._conditions())
        if stored == spec:
            return
        if (held is not None and held.rows) or await self._listener.keeps(*key):
            await asyncio.to_thread(self._specs.save, spec, self._conditions())

    async def release(
        self,
        session_key: str,
        server: str,
        *,
        held: bool = False,
        check: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
    ) -> None:
        """End one hold (*held*), then close the holder of (*session_key*, *server*) when it
        carries no row and no call holds it, and drop its Register when no live row needs
        it (also with no holder: a row ended before one started). It runs to its end even
        when the caller is cancelled (a discovery's deadline), so no holder is left
        detached and running."""
        task = asyncio.ensure_future(self._release(session_key, server, held, check))
        self._releasing.add(task)
        task.add_done_callback(self._releasing.discard)
        await asyncio.shield(task)

    async def _release(
        self,
        session_key: str,
        server: str,
        held: bool,
        check: Optional[Callable[[], Awaitable[Optional[bool]]]],
    ) -> None:
        key = (session_key, server)
        async with self._lock:
            if held and self._users.get(key):
                self._users[key] -= 1
                if not self._users[key]:
                    del self._users[key]
                checks = self._checks.get(key, [])
                if check in checks:
                    checks.remove(check)  # This hold's own check, whatever ended first.
                if key in self._checks and not checks:
                    del self._checks[key]
            holder = self._holders.get(key)
            if (holder is not None and holder.rows) or self._users.get(key):
                return
            if holder is not None:
                del self._holders[key]
                self._closing.add(holder)
            # A Register is kept only while a row may need it again (a row paused until
            # tomorrow holds no poll): one a last row left goes now.
            try:
                if not await self._listener.keeps(session_key, server):
                    await asyncio.to_thread(self._specs.drop, session_key, server)
            except Exception:  # noqa: BLE001 - the next start's reconcile drops it
                logger.warning("events: the Register of %s on %s stays", session_key, server)
        if holder is None:
            return  # A row ended before any holder was started for it.
        try:
            await holder.close()
        finally:
            self._closing.discard(holder)

    def remove(self, row_id: str) -> None:
        for holder in self._holders.values():
            holder.remove(row_id)

    async def close(self) -> None:
        # A release still running is stopped here; its holder is closed just below.
        releasing = list(self._releasing)
        for task in releasing:
            task.cancel()
        await asyncio.gather(*releasing, return_exceptions=True)
        holders, self._holders = [*self._holders.values(), *self._closing], {}
        await asyncio.gather(*(h.close() for h in holders), return_exceptions=True)
