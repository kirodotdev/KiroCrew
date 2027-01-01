"""SEP-3415 events on a remote Streamable HTTP MCP server, held like a resource subscription.

``rfc-mcp-events.md`` §4.2 to §4.5, first slice. An event subscription rides the
remote resource holder (:mod:`kiro_crew.mcp_gateway.resource_holder_http`): its
"URI" is an event key, ``mcp-event:<name>?<arguments JSON>`` (:func:`event_uri`),
so the resource subscription service, its store, budget, coalescer and wake path
carry it unchanged. On the shared link each event key is held by its own
``events/stream`` request instead of ``resources/subscribe``:

- the server must declare ``capabilities.extensions["io.modelcontextprotocol/events"]``
  at ``initialize``, and ``events/list`` must name the event type with ``push``
  among its delivery modes; otherwise the subscribe is refused;
- ``notifications/events/event`` becomes one update for the key, dropped when its
  ``eventId`` was already delivered (the last :data:`MAX_SEEN` per key);
- the latest cursor (from events and heartbeats) and the delivered ids are kept on
  the record, so a restart resumes from the cursor with no replay of a seen event;
- ``active`` with ``truncated: true``, or a reconnect of an event type with no
  replay, is a gap; ``terminated`` refuses the key with the server's reason.

shortcut: for a resource holder the cursor moves when an event is dispatched, not
when a turn takes its wake (RFC §4.4 "delivered means a turn took it"); a wake lost to
a restart is made up by one "may have changed" for each restored key that delivered an
event (it may be spurious). Upgrade when the event store tracks consumed wakes.

A holder whose listener has ``on_event`` (an Event row's,
:mod:`kiro_crew.mcp_gateway.remote_event_holder`) is handed each event with its data and the
cursor after it, and stores both in one write before the shared position moves (RFC
§12, "received means stored"). It drops a repeat by its own record, so it gets every
frame; a resource holder still reads the key's shared seen list.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import quote, unquote

from kiro_crew.channel_host import stream_frames as sf
from kiro_crew.mcp_gateway.backend_wire import _log_safe_identifier
from kiro_crew.mcp_gateway.resource_holder import (
    RECONNECT_DELAY_MAX_SECS,
    REQUEST_TIMEOUT_SECS,
    HolderPaused,
    bound_reason,
)

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.mcp_gateway.resource_holder_http import _RemoteLink

logger = logging.getLogger(__name__)

#: The SEP-3415 extension key a server declares under ``capabilities.extensions``.
EVENTS_EXTENSION = "io.modelcontextprotocol/events"
#: The prefix of an event key held as a subscription URI.
EVENT_URI_PREFIX = "mcp-event:"
#: Delivered ``eventId``s kept per key for duplicate detection.
MAX_SEEN = 256
#: Longest cursor kept; a longer one is not stored (the stream starts from now).
MAX_CURSOR_CHARS = sf.CURSOR_MAX
#: Longest ``eventId`` kept for duplicate detection; a longer one is delivered, not kept.
MAX_EVENT_ID_CHARS = 256
#: ``maxAgeMs`` sent with every stream, so a long outage does not replay days of events.
MAX_AGE_MS = 24 * 3600 * 1000
#: Largest non-stream answer to ``events/stream`` read (a refusal), whole, before parsing.
MAX_ANSWER_BYTES = 64 * 1024
#: The heartbeat interval each stream asks for.
HEARTBEAT_MS = 30_000
#: A stream with no frame for this long is reopened from its cursor.
#: shortcut: three times the longest heartbeat the hosted server grants (60 s), not
#: the interval each ``active`` grants; read the grant once a server grants longer.
STREAM_READ_SECS = 180.0
#: An event name, also sent as the ``Mcp-Name`` routing header.
_HEADER_SAFE_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
#: A server's ending reason kept on a paused key; any other text is not stored.
_SAFE_REASON = re.compile(r"[a-z_]{1,40}")
#: ``notifications/cancelled`` posts no caller waits for, referenced until they finish.
_CANCELLING: set["asyncio.Future[None]"] = set()


def event_uri(name: str, arguments: Optional[dict[str, Any]] = None) -> str:
    """The canonical subscription URI of event *name* with *arguments*."""
    args = json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"))
    return f"{EVENT_URI_PREFIX}{quote(name, safe='._-')}?{quote(args, safe='')}"


def parse_event_uri(uri: str) -> Optional[tuple[str, dict[str, Any]]]:
    """``(name, arguments)`` of an event key, ``None`` for any other URI or a malformed key."""
    if not uri.startswith(EVENT_URI_PREFIX):
        return None
    name, _, raw = uri[len(EVENT_URI_PREFIX) :].partition("?")
    name = unquote(name)
    try:
        args = json.loads(unquote(raw)) if raw else {}
    except (ValueError, RecursionError):  # nested too deep is no key either
        return None
    if not name or not isinstance(args, dict):
        return None
    return name, args


@dataclass
class EventState:
    """Where one event key stands: the latest cursor, the ids already delivered, and
    how many events this key's stream has delivered (its position, since a bounded
    id list cannot say which of two states is further along)."""

    cursor: Optional[str] = None
    seen: list[str] = field(default_factory=list)
    delivered: int = 0
    #: The cursor this key's stream started from (its first ``active``): two
    #: states' delivered counts compare only when they share it.
    origin: Optional[str] = None

    def to_json(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor,
            "seen": list(self.seen),
            "delivered": self.delivered,
            "origin": self.origin,
        }

    @classmethod
    def from_json(cls, raw: Any) -> "EventState":
        if not isinstance(raw, dict):
            return cls()
        cursor = raw.get("cursor")
        seen = raw.get("seen")
        delivered = raw.get("delivered")
        if isinstance(delivered, bool) or not isinstance(delivered, int) or delivered < 0:
            delivered = 0
        origin = raw.get("origin")
        return cls(
            delivered=delivered,
            origin=origin if isinstance(origin, str) and len(origin) <= MAX_CURSOR_CHARS else None,
            cursor=cursor if isinstance(cursor, str) and len(cursor) <= MAX_CURSOR_CHARS else None,
            seen=(
                [s for s in seen if isinstance(s, str) and len(s) <= MAX_EVENT_ID_CHARS][-MAX_SEEN:]
                if isinstance(seen, list)
                else []
            ),
        )

    def move(self, cursor: Any) -> bool:
        """Take *cursor* as the latest one; whether it changed.

        One too long to keep clears the cursor rather than leave an older one in
        use: replaying from there would resend events past the seen-id window.
        """
        if not isinstance(cursor, str) or cursor == self.cursor:
            return False
        if len(cursor) > MAX_CURSOR_CHARS:
            if self.cursor is None:
                return False
            self.cursor = None
            return True
        self.cursor = cursor
        return True


class _StreamEnded(ConnectionError):
    """The stream ended without a refusal: reopened from its cursor, like a dropped connection."""


class EventStreams:
    """The ``events/stream`` requests one remote link holds, one per event key."""

    def __init__(self, link: "_RemoteLink") -> None:
        self._link = link
        self.state: dict[str, EventState] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        #: The id of each key's open ``events/stream`` request.
        self._req_ids: dict[str, str] = {}
        self._types: Optional[dict[str, Any]] = None
        #: Set at ``initialize``: whether the server declared the events extension.
        self.declared = False
        #: Keys whose stream reported a gap before any holder held a ref on them.
        self.gap_owed: set[str] = set()
        #: Keys the server ended before their subscribe landed a ref, with the reason.
        self.ended: dict[str, str] = {}
        #: Keys whose reopen already renewed a refused bearer, until active again.
        self._renewing: set[str] = set()
        #: Keys whose stream reached ``active`` since their last reconnect wait.
        self._active: set[str] = set()
        #: Keys whose position an Event row seeded (:meth:`adopt_rows`).
        self._row_keys: set[str] = set()
        #: Event types an Event row's holder found in the server's whole listing.
        self.known: dict[str, Any] = {}
        #: Keys a row seeded while their stream ran, with the row's cursor and its holder:
        #: reopened from it once that holder is on the key, so the replay reaches it.
        self.reopen_owed: dict[str, tuple[Optional[str], Any]] = {}

    # -- per session -----------------------------------------------------------

    def new_session(self, capabilities: Any) -> None:
        extensions = capabilities.get("extensions") if isinstance(capabilities, dict) else None
        self.declared = isinstance(extensions, dict) and EVENTS_EXTENSION in extensions
        self._types = None
        # Request ids name requests of the session that ended: none is cancelled here.
        self._req_ids.clear()

    def adopt(self, states: dict[str, Any]) -> list[str]:
        """Seed the state of keys restored from a record; the keys whose missed
        events the shared stream cannot replay for that session (its gap is owed).

        Sessions sharing a key may stand at different positions (one was restored
        later, or one write of a shared event failed). Within one stream (the same
        origin) the one with fewer delivered events wins, so the stream resumes
        where every session is still owed events: a session that already had one
        may get it again, none loses it; one restored behind an open stream
        reopens it from its own cursor. Positions on streams that started apart
        do not compare (cursors are opaque), so neither replaces the other: the
        held one stands, and the restored session is owed a gap, as is one
        joining an open stream with no cursor of its own.
        """
        owed: list[str] = []
        for uri, raw in states.items():
            restored = EventState.from_json(raw)
            held = self.state.get(uri)
            if held is None:
                self.state[uri] = restored
                if restored.delivered:
                    # The wake of its last event may have been lost with the restart.
                    owed.append(uri)
                continue
            if uri in self._row_keys:
                # A row's position stands (it must not miss events): this record
                # keeps its own ids out of a replay, and is owed what it may miss.
                held.seen = (held.seen + [s for s in restored.seen if s not in held.seen])[
                    -MAX_SEEN:
                ]
                owed.append(uri)
                continue
            if restored.origin != held.origin or restored.cursor is None:
                # No replay from here can be shown to cover it: two missing
                # cursors are no shared position.
                owed.append(uri)
                continue
            if restored.delivered >= held.delivered:
                # Not behind on the same stream: the held position serves it too, but
                # its own last wake may have gone with the restart as well.
                if restored.delivered:
                    owed.append(uri)
                continue
            self.state[uri] = restored
            if restored.delivered:
                # Behind, but its own last wake may have gone with the restart too.
                owed.append(uri)
            if self.running(uri):
                self._reopen(uri)
        return owed

    def running(self, uri: str) -> bool:
        task = self._tasks.get(uri)
        return task is not None and not task.done()

    async def stop_all(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        self._req_ids.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _reopen(self, uri: str) -> None:
        """Replace *uri*'s open stream with one from its current cursor; the open
        request is cancelled upstream first (:meth:`_stream_once`), so one key never
        holds two of the server's stream slots."""
        parsed = parse_event_uri(uri)
        if parsed is None:
            return
        self._cancel(uri)
        ready: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        ready.set_result({"jsonrpc": "2.0", "result": {}})  # its subscribe was answered
        self._tasks[uri] = asyncio.create_task(
            self._hold(uri, parsed[0], parsed[1], ready, resumed=True),
            name=f"mcp-remote-event-{parsed[0]}",
        )

    def _cancel(self, uri: str) -> None:
        task = self._tasks.pop(uri, None)
        if task is not None:
            task.cancel()

    def cancel_upstream_soon(self, req_id: str, reason: str) -> None:
        """Tell the server, without waiting, that request *req_id* is over."""
        task = asyncio.ensure_future(self._cancel_upstream(req_id, reason))
        _CANCELLING.add(task)
        task.add_done_callback(_CANCELLING.discard)

    async def _cancel_upstream(self, req_id: str, reason: str, *, replacing: bool = False) -> None:
        """Send ``notifications/cancelled`` for *req_id*. With *replacing*, a cancel
        that did not land (a throttle, a refused bearer, a dropped connection) is
        raised: the request stays the server's to cancel, and its retry loop asks
        again before any replacement goes out."""
        from kiro_crew.mcp_gateway.resource_holder_http import _SessionEnded

        if self._link._posts is None:
            return  # no session: its end freed the request
        try:
            await self._link._post(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": req_id, "reason": reason},
                }
            )
        except _SessionEnded:
            return  # the server ended the session, and the request with it
        except Exception as exc:  # noqa: BLE001 - the session's end frees it as well
            if replacing:
                raise
            logger.info("remote holder: could not cancel an event stream: %s", type(exc).__name__)

    def stop(self, uri: str) -> Optional[str]:
        """Stop and forget *uri*; the id of its open request, for ``notifications/cancelled``."""
        self._cancel(uri)
        self.state.pop(uri, None)
        self.gap_owed.discard(uri)
        self.reopen_owed.pop(uri, None)
        self.ended.pop(uri, None)
        self._active.discard(uri)
        self._row_keys.discard(uri)
        return self._req_ids.pop(uri, None)

    # -- subscribe ---------------------------------------------------------------

    async def _refusal(self, name: str) -> Optional[dict[str, Any]]:
        """An error reply when the server cannot hold event *name* as a push stream, else ``None``."""
        if not self.declared:
            return _error(f"{self._link.server!r} does not declare {EVENTS_EXTENSION}")
        if not _HEADER_SAFE_NAME.fullmatch(name):
            return _error(
                "an event name must be 1 to 128 letters, digits, '.', '_', ':', '/' or '-'"
            )
        # A cached listing that lacks *name* as a push type is read again once:
        # the server may have added it since this session's first subscribe.
        for cached in (True, False):
            if self._types is None or not cached:
                reply = await self._link.request("events/list", {})
                if isinstance(reply.get("error"), dict):
                    return reply  # the server refused the listing: only this key is refused
                events = _obj(reply.get("result")).get("events")
                if not isinstance(events, list):
                    return _error(f"{self._link.server!r} answered events/list without a list")
                self._types = {
                    e["name"]: e
                    for e in events
                    if isinstance(e, dict) and isinstance(e.get("name"), str)
                }
                break
            if _pushes(self._types.get(name)) or _pushes(self.known.get(name)):
                break
        # An Event row's holder read the whole listing (past the first page) and names
        # the entry it found, which wins over a first page read earlier; the resource path
        # reads the first page as before.
        kind = self.known.get(name) or (self._types or {}).get(name)
        if kind is None:
            return _error(f"{self._link.server!r} lists no event type {name!r}")
        if not _pushes(kind):
            return _error(
                f"unsupported_delivery: {name!r} on {self._link.server!r} offers no push stream"
            )
        return None

    async def start(self, uri: str) -> dict[str, Any]:
        """Open the stream for *uri*; its ``active`` answer as a result, or the refusal as an error."""
        parsed = parse_event_uri(uri)
        if parsed is None:
            return _error("not an event subscription")
        refused = await self._refusal(parsed[0])
        if refused is not None:
            return refused
        if self.running(uri):
            return {"jsonrpc": "2.0", "result": {}}
        ready: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        # A failure no caller waits for any more (a cancelled start) is still retrieved.
        ready.add_done_callback(lambda f: f.cancelled() or f.exception())
        # A key with a position already (restored, or held in an earlier session)
        # resumes: its stream says whether it missed events while it was down.
        resumed = uri in self.state
        self._tasks[uri] = asyncio.create_task(
            self._hold(uri, parsed[0], parsed[1], ready, resumed=resumed),
            name=f"mcp-remote-event-{parsed[0]}",
        )
        try:
            return await asyncio.wait_for(asyncio.shield(ready), REQUEST_TIMEOUT_SECS)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if ready.cancelled() and task is not None and not task.cancelling():
                # This key alone was withdrawn (unsubscribed, or its stream replaced)
                # while its start was awaited: the caller goes on with its other keys.
                return {"jsonrpc": "2.0", "result": {}}
            self._cancel(uri)
            self._forget_unowned(uri)
            raise
        except BaseException:
            # The cursor a restore seeded (a held key) stays for the next try.
            self._cancel(uri)
            self._forget_unowned(uri)
            raise

    # -- the stream ----------------------------------------------------------------

    async def _hold(
        self,
        uri: str,
        name: str,
        args: dict[str, Any],
        ready: "asyncio.Future[dict[str, Any]]",
        *,
        resumed: bool = False,
    ) -> None:
        """Keep one ``events/stream`` open for *uri* while the link's session lives."""
        try:
            await self._hold_loop(uri, name, args, ready, resumed=resumed)
        finally:
            self._active.discard(uri)  # however the stream ended, its mark ends with it

    async def _hold_loop(
        self,
        uri: str,
        name: str,
        args: dict[str, Any],
        ready: "asyncio.Future[dict[str, Any]]",
        *,
        resumed: bool,
    ) -> None:
        delay = self._link._reconnect_delay
        first = not resumed
        while True:
            try:
                await self._stream_once(uri, name, args, ready, resumed=not first)
                return  # terminated: the key was refused
            except asyncio.CancelledError:
                if not ready.done():
                    ready.cancel()
                raise
            except Exception as exc:  # noqa: BLE001 - a dropped stream is retried
                if not ready.done():
                    # A transport fault (a throttle, a dropped connection) is the
                    # link's to retry, never a refusal of the key.
                    ready.set_exception(exc)
                    return
                if isinstance(exc, HolderPaused):
                    # A redirect on reopen does not go away with a retry: the
                    # key is refused, so its holders are told.
                    await self._ended_retrying(uri, bound_reason(str(exc)), ready, delay)
                    return
                from kiro_crew.mcp_gateway.resource_holder_http import _Unauthorized

                if isinstance(exc, _Unauthorized):
                    # One fresh bearer per reopen sequence (reset once the stream is
                    # active again); a second refusal pauses the link.
                    if uri in self._renewing:
                        self._renewing.discard(uri)
                        self._exhaust()
                        return
                    if not await self._renewed(exc.revision):
                        return  # none to retry with: the link pauses, every key with it
                    self._renewing.add(uri)
                logger.info(
                    "remote holder: event stream on %r ended: %s",
                    _log_safe_identifier(self._link.server),
                    type(exc).__name__,
                )
                # A wait the server named is a floor under the local backoff.
                floor = getattr(exc, "wait", 0.0)
            first = False
            if self._link._make_connector is None:
                return  # the session ended; its reconnect opens the stream again
            if uri in self._active:
                # It was live: an isolated drop waits the base delay, not a doubled one.
                self._active.discard(uri)
                delay = self._link._reconnect_delay
            await asyncio.sleep(max(delay, floor if isinstance(floor, (int, float)) else 0.0))
            delay = min(delay * 2, RECONNECT_DELAY_MAX_SECS)

    async def _stream_once(
        self,
        uri: str,
        name: str,
        args: dict[str, Any],
        ready: "asyncio.Future[dict[str, Any]]",
        *,
        resumed: bool,
    ) -> None:
        import aiohttp

        from kiro_crew.mcp_gateway.resource_holder_http import _is_event_stream, _sse_events

        link = self._link
        state = self.state.setdefault(uri, EventState())
        make_connector = link._make_connector
        if make_connector is None:
            raise ConnectionError("the link has no open session")
        # Nothing goes out during a wait the server asked for on this link.
        link._may_send()
        previous = self._req_ids.get(uri)
        if previous is not None:
            # A reopen or retry: the request this key had open is over first, so the
            # key never holds two of the server's stream slots. A cancel that did
            # not land keeps its id and goes to the retry loop (with any wait the
            # server named, or a bearer renewal on 401).
            await self._cancel_upstream(previous, "replaced", replacing=True)
            if self._req_ids.get(uri) == previous:
                del self._req_ids[uri]
            link._may_send()  # the cancel may have heard a wait: none goes out in it
        link._next_id += 1
        req_id = f"kc-remote-ev-{link._next_id}"
        self._req_ids[uri] = req_id
        # A reopen with no cursor to replay from cannot cover the time it was down.
        blind = resumed and state.cursor is None
        params: dict[str, Any] = {
            "name": name,
            "arguments": args,
            "cursor": state.cursor,
            "maxAgeMs": MAX_AGE_MS,
            "heartbeatMs": HEARTBEAT_MS,
        }
        frame = {"jsonrpc": "2.0", "id": req_id, "method": "events/stream", "params": params}
        sent = link._sent_revision()  # the bearer these headers present
        headers = link._headers(accept="application/json, text/event-stream")
        headers["Mcp-Name"] = name  # the SEP's routing header; checked by _refusal
        async with aiohttp.ClientSession(
            connector=make_connector(), cookie_jar=link._cookies
        ) as session:
            async with session.post(
                link.url,
                data=json.dumps(frame),
                headers=headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=None, sock_read=STREAM_READ_SECS),
            ) as resp:
                if resp.status == 403:
                    # Access to this key is gone; the session's other keys stay live.
                    await self._refused(uri, _error(f"{link.server!r} forbade the stream"), ready)
                    return
                if resp.status != 400:  # a 400 is read below: the server's own refusal
                    link._check_status(resp.status, resp.headers, sent)
                if resp.status == 400 or not _is_event_stream(resp.headers):
                    body = bytearray()
                    async for chunk in resp.content.iter_any():
                        body += chunk
                        if len(body) > MAX_ANSWER_BYTES:
                            if resp.status == 400:  # still this key's refusal, unread
                                refusal = _error(f"{link.server!r} answered HTTP 400 to the stream")
                                await self._refused(uri, refusal, ready)
                                return
                            raise _StreamEnded("events/stream answer is too large")
                    try:
                        answer = json.loads(bytes(body).decode("utf-8"))
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        answer = {}
                    if isinstance(answer, dict) and "error" in answer:
                        await self._refused(uri, answer, ready)
                        return
                    if resp.status == 400:
                        refusal = _error(f"{link.server!r} answered HTTP 400 to the stream")
                        await self._refused(uri, refusal, ready)
                        return
                    raise _StreamEnded("events/stream answered without a stream")
                # A dropped (oversize or malformed) frame may have been an event:
                # the session is told it may have missed one.
                events = _sse_events(resp.content, on_skip=lambda: self._gap(uri))
                while True:
                    # The deadline is on the next decoded message, so SSE comment
                    # bytes (keep-alives) cannot hold a stalled stream open.
                    try:
                        event = await asyncio.wait_for(anext(events), STREAM_READ_SECS)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        raise _StreamEnded("no event-stream message in time") from None
                    for msg in event:
                        if await self._on_message(uri, msg, ready, resumed=resumed, blind=blind):
                            return
        raise _StreamEnded()

    async def _on_message(
        self,
        uri: str,
        msg: dict[str, Any],
        ready: "asyncio.Future[dict[str, Any]]",
        *,
        resumed: bool,
        blind: bool = False,
    ) -> bool:
        """Act on one message of a stream; whether the stream is over for good."""
        # Which message it is, as every events client reads it; the cursor and the
        # ``eventId`` stay as sent, for this key's own length rules.
        frame = sf.read_frame(msg)
        params = _obj(msg.get("params"))
        state = self.state.setdefault(uri, EventState())
        if frame.kind == sf.END:
            if "error" in msg:
                await self._refused(uri, msg, ready)
                return True
            raise _StreamEnded("the server answered the stream request")
        if frame.kind == sf.ACTIVE:
            self._renewing.discard(uri)  # accepted: the next refusal may renew again
            self._active.add(uri)
            if state.origin is None and state.cursor is None and not state.delivered:
                # A key's first stream: later counts are measured from here.
                start = params.get("cursor")
                if isinstance(start, str) and len(start) <= MAX_CURSOR_CHARS:
                    state.origin = start
            moved = state.move(params.get("cursor"))
            if not ready.done():
                ready.set_result({"jsonrpc": "2.0", "result": {}})
            # Missed events: the server says so, or the type cannot replay a reconnect's gap.
            if blind or frame.truncated or (resumed and params.get("cursor") is None):
                self._gap(uri)
            if moved:
                await self._save(uri, state)  # a cursor alone: kept on the next write if lost
            return False
        if frame.kind == sf.HEARTBEAT:
            if state.move(params.get("cursor")):
                await self._save(uri, state)
            return False
        if frame.kind == sf.EVENT:
            event_id = _seen_key(params.get("eventId"))
            # A holder that takes the event itself (an Event row's) drops repeats by
            # its own record, so it is handed every frame; the others read this
            # key's shared seen list, as before.
            holders = list(self._link._refs.get(uri, ()))
            # A taker whose subscribe is not answered yet stores it too: its rows wait
            # for this stream, and its position is the stream's from its start.
            waiting = [h for h in self._link._pending.get(uri, {}) if takes_events(h)]
            takers = [h for h in holders if takes_events(h)]
            takers += [h for h in waiting if h not in takers]
            holders = [h for h in holders if not takes_events(h)]
            repeat = event_id is not None and event_id in state.seen
            if repeat and not takers:
                return False
            after = EventState(state.cursor, list(state.seen), state.delivered + 1, state.origin)
            after.move(params.get("cursor"))
            if event_id is not None:
                after.seen = (after.seen + [event_id])[-MAX_SEEN:]
            if repeat:
                holders = []  # already recorded and woken for each of them
            # Persist before the wake: an event whose id is not on disk is not
            # reported, and the stream reopens from the cursor that is, so the
            # server sends it again. Every write is made before anyone is woken,
            # and the shared position moves only once all held: a resend after one
            # failed wakes no one twice (a taker drops it by its own record).
            # Only the holders this write reached are woken: one whose subscribe
            # lands meanwhile has not checkpointed the event.
            stored = await self._take(uri, takers, dict(params), after.cursor)
            if not await self._save(uri, after, holders) or not stored:
                raise _StreamEnded("could not record the event's cursor")
            if repeat:
                return False
            self.state[uri] = after
            for holder in holders:
                if holder in self._link._refs.get(uri, ()):
                    holder._listener.on_update(uri)
            # An event between ``active`` and the subscribe's ref: reported once it lands.
            pending = self._link._pending.get(uri)
            if pending:
                for holder in pending:
                    if not takes_events(holder):  # a taker stored it above
                        pending[holder] = pending[holder] or "updated"  # a gap stays
            return False
        if frame.kind == sf.TERMINATED:
            error = frame.error or {}
            data = _obj(error.get("data"))
            code = data.get("reason")
            why = code if isinstance(code, str) and _SAFE_REASON.fullmatch(code) else "terminated"
            reason = bound_reason(f"{self._link.server!r} ended the event stream: {why}")
            await self._ended(uri, reason, ready)
            return True
        if msg.get("method") is not None:
            # A server request or other notification on this stream: the link's own handling.
            await self._link._dispatch(msg)
        return False

    async def _renewed(self, used: str) -> bool:
        """After a stream request was refused (``401``) on bearer revision *used*:
        whether a fresh bearer is there to retry with. A fresh one refused too, or
        none, pauses the link as a refused request does."""
        link = self._link
        refused = getattr(link._tokens, "refused", None)
        if callable(refused):
            refused(used)
        try:
            link._token = await link._read_token()
        except Exception:  # noqa: BLE001 - the link's reconnect reads the sign-in again
            link._kick.set()
            return False
        if link._token.revision != used:
            return True
        self._exhaust()
        return False

    def _exhaust(self) -> None:
        """A fresh bearer was refused too: the link pauses ``sign_in_required``."""
        link = self._link
        link._auth_exhausted = (
            f"{link.server!r} did not accept its sign-in, and a fresh one was refused "
            "too; subscribe again once it is signed in"
        )
        link._kick.set()

    def _gap(self, uri: str) -> None:
        holders = list(self._link._refs.get(uri, ()))
        if not holders:
            # Its subscribe is not answered yet: reported once the ref lands.
            self.gap_owed.add(uri)
        for holder in holders:
            holder._listener.on_gap([uri])

    async def _refused(
        self, uri: str, answer: dict[str, Any], ready: "asyncio.Future[dict[str, Any]]"
    ) -> None:
        """The server answered the stream request with an error: a refusal of the key."""
        if not ready.done():
            ready.set_result(answer)  # the first request: the subscribe's own answer
            self._forget_unowned(uri)
            return
        await self._ended(
            uri, bound_reason(f"{self._link.server!r} refused to reopen the event stream"), ready
        )

    async def _ended_retrying(
        self, uri: str, reason: str, ready: "asyncio.Future[dict[str, Any]]", delay: float
    ) -> None:
        """:meth:`_ended`, with its refusal write retried while this stream owns *uri*:
        stopped once it saves, or the key is withdrawn, replaced or its session over."""
        while True:
            try:
                await self._ended(uri, reason, ready)
                return
            except Exception:  # noqa: BLE001 - the refusal did not save
                if self._tasks.get(uri) is not asyncio.current_task():
                    return
                if self._link._make_connector is None:
                    raise  # the session's reconnect opens the stream again
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_DELAY_MAX_SECS)

    async def _ended(self, uri: str, reason: str, ready: "asyncio.Future[dict[str, Any]]") -> None:
        """The server ended *uri* for good; its holders are told, or its pending subscribe is."""
        if not ready.done():
            ready.set_result(_error(reason))
            self._forget_unowned(uri)
            return
        own = self._tasks.get(uri) is asyncio.current_task()
        if own:
            # Not running from here on (the server ended its request): a resubscribe
            # while the refusal is saved opens a new stream instead of joining this one.
            self._tasks.pop(uri, None)
            self._req_ids.pop(uri, None)
        if not self._link._refs.get(uri):
            # Its subscribe has not landed its ref yet: it answers with this instead.
            self.ended[uri] = reason
        else:
            try:
                await self._link._refuse_uri(uri, {}, reason)
            except Exception:
                # The refusal did not save: this stream's retry loop goes on, so it
                # stays the key's task (a newer stream, if any, ends this one).
                if uri in self._tasks:
                    return
                if own:
                    self._tasks[uri] = asyncio.current_task()  # type: ignore[assignment]
                raise
            await self._link._retire_empty()  # a holder left holding nothing frees its pin
        if own and uri not in self._tasks:
            self.state.pop(uri, None)  # no newer stream resumes from it

    def _forget_unowned(self, uri: str) -> None:
        """Drop what a refused first request left, when no holder holds *uri*."""
        if not self._link._refs.get(uri):
            self._tasks.pop(uri, None)
            self._req_ids.pop(uri, None)
            self.state.pop(uri, None)

    async def _take(
        self, uri: str, takers: list[Any], event: dict[str, Any], cursor: Optional[str]
    ) -> bool:
        """Hand *event* and the *cursor* after it to each holder that stores events
        itself; whether every one stored it. Each is called, so one that failed does
        not keep the event from the others (a resend is dropped by those)."""
        stored = True
        for holder in takers:
            if not await holder._listener.on_event(uri, event, cursor):
                stored = False
        return stored

    def adopt_rows(self, uri: str, cursor: Optional[str], holder: Any = None) -> bool:
        """Seed *uri*'s position from an Event row's stored *cursor*, before the row's
        holder subscribes it; whether the row must be told it may have missed events.

        A row must not miss events, so its cursor wins over a position a resource
        record restored (that holder is owed a gap, and keeps its seen ids, so a
        replay wakes it for nothing it had). The first row to seed a key sets it; a
        later row on another cursor is told, and drops a replay by its own ids. A stream
        already running is reopened once *holder* (the row's) subscribes the key.
        """
        held = self.state.get(uri)
        if held is None or uri not in self._row_keys:
            # The first row on the key: its position wins, also over a resource-only
            # stream already running elsewhere (reopened from the row's cursor, so the
            # row is replayed what it missed; the resource holders keep their seen ids).
            seen = list(held.seen) if held is not None else []
            self.state[uri] = EventState(cursor if isinstance(cursor, str) else None, seen)
            self._row_keys.add(uri)
            if held is not None and held.cursor != cursor:
                for other in list(self._link._refs.get(uri, ())):
                    if not takes_events(other):
                        other._listener.on_gap([uri])
                if self.running(uri):
                    self.reopen_owed[uri] = (self.state[uri].cursor, holder)
            return False
        return held.cursor != cursor

    def reopen_if_owed(self, uri: str, holder: Any) -> None:
        """Reopen *uri* from its seeded cursor if *holder*'s row asked for it
        (:meth:`adopt_rows`): called once *holder* is pending or on the key, never sooner,
        and never for another subscriber of the key."""
        owed = self.reopen_owed.get(uri)
        if owed is None or owed[1] is not holder:
            return
        cursor = self.reopen_owed.pop(uri)[0]
        if self.running(uri):
            # The stream ran on meanwhile: back to the row's cursor, keeping the ids seen
            # since, so a resource holder is woken for none of them again.
            held = self.state.get(uri)
            self.state[uri] = EventState(cursor, list(held.seen) if held is not None else [])
            self._reopen(uri)

    async def _save(self, uri: str, state: EventState, holders: Optional[list[Any]] = None) -> bool:
        """Write *state* to every holder's record (*holders*, else those on *uri* now);
        whether all of them kept it."""
        saved = True
        for holder in list(self._link._refs.get(uri, ())) if holders is None else holders:
            keep = getattr(holder._listener, "on_event_state", None)
            if keep is not None and not await keep(uri, state.to_json()):
                saved = False
        return saved


def _seen_key(event_id: Any) -> Optional[str]:
    """How *event_id* is kept in a seen list: as is, or a tagged digest when too long."""
    if not isinstance(event_id, str):
        return None
    if len(event_id) <= MAX_EVENT_ID_CHARS:
        return event_id
    return "sha256:" + hashlib.sha256(event_id.encode("utf-8", "surrogatepass")).hexdigest()


def takes_events(holder: Any) -> bool:
    """Whether *holder* stores each event itself (an Event row's holder): its listener
    has ``on_event``. A resource holder's has not, and is woken as before."""
    return callable(getattr(holder._listener, "on_event", None))


def _pushes(kind: Any) -> bool:
    """Whether an ``events/list`` entry offers a push stream."""
    delivery = kind.get("delivery") if isinstance(kind, dict) else None
    return isinstance(delivery, list) and "push" in delivery


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _error(message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "error": {"code": -32602, "message": message}}


def _gap_resources(holder: Any) -> None:
    """Tell a remote holder its resource URIs may have changed unseen. Its event
    keys are left out: each stream says whether it missed events (no cursor to
    replay from, a truncated replay, a lost frame on that stream)."""
    uris = [u for u in holder._uris if parse_event_uri(u) is None]
    if uris:
        holder._listener.on_gap(uris)
