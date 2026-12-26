"""The SEP-3415 Events extension for a channel server: ``events/list``, ``events/poll``
and ``events/stream``, served from the server's own queue.

A channel server hands :class:`ChannelEvents` a :class:`Source` (its queue) and a
call that names the bot behind a request's events key. Everything else is here:

* Only a bot's events key (Kiro Crew's channel host) may use ``events/*``; any other
  caller gets ``Forbidden``, and :func:`gate` takes the extension out of the
  ``server/discover`` answer it gets. The model reaches a channel server with its
  action key only, so a harness with its own MCP events, or the auto events shim,
  never subscribes, and each message is delivered once.
* ``Mcp-Name`` must equal ``params.name`` on ``events/poll`` and ``events/stream``
  over HTTP (``HeaderMismatch`` otherwise), as the extension's routing rule says.
* The ack is a cursor the client opens with: the client sends only a cursor it has
  stored, so a poll or a stream opened with it acks every event up to it. A cursor
  sent on a stream is never one: the server cannot know the client stored it. So a
  stream ends itself once it has sent one page (:data:`PAGE` events) or has been
  open :data:`STREAM_MAX_S`, and the client's next open acks what it stored.
* ``truncated`` is True when delivery starts later than the cursor sent: the bot's
  stored ack floor is past it, the queue dropped events (:meth:`Source.start`), or
  ``maxAgeMs`` moved the start.

Event data is the source's own flat strings, untouched here; it reaches the host's
delivery path, which treats it as outside text, as the ``events_poll`` tool's did.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

import anyio
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParams
from pydantic import BaseModel, ConfigDict, Field

EVENTS_EXTENSION = "io.modelcontextprotocol/events"
SUBSCRIPTION_ID = "io.modelcontextprotocol/subscriptionId"

INVALID_PARAMS = -32602
HEADER_MISMATCH = -32020
NOT_FOUND = -32023
FORBIDDEN = -32024

#: Events per poll answer and per stream before it ends itself (see the module text).
PAGE = 50
#: What a quiet poller is asked to wait; push is the host's own mode.
NEXT_POLL_MS = 1_000
#: The heartbeat granted when the client suggests none, and its bounds.
HEARTBEAT_MS = 15_000
HEARTBEAT_MIN_MS = 1_000
HEARTBEAT_MAX_MS = 60_000
#: The longest cursor text accepted: a decimal row number.
CURSOR_DIGITS = 18
#: How often a waiting stream reads the source again, for rows another process wrote.
TICK_S = 0.25
#: The longest one stream stays open before it ends itself, as the tool's long poll
#: did (20 s): a bound on a stream whose shutdown check (:func:`_gone`) missed.
STREAM_MAX_S = 20.0


async def _gone(ctx: Any) -> bool:
    """Whether the server is shutting down or the client left. Checked without waiting.

    The HTTP server, told to stop, waits for every open request to end, so a stream
    must end itself then, or the host's restart of the server (a Bot added or removed)
    waits on it. ``sse_starlette``, the MCP SDK's own SSE dependency, records the
    stop signal uvicorn received (``AppStatus.should_exit``), as its own streams use.
    """
    from sse_starlette.sse import AppStatus

    if AppStatus.should_exit:
        return True
    request = getattr(ctx, "request", None)
    check = getattr(request, "is_disconnected", None)
    return bool(check is not None and await check())


#: No subscription arguments: the bot is the key, never an argument.
NO_ARGUMENTS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}


def payload_schema(fields: Sequence[str]) -> dict[str, Any]:
    """A ``payloadSchema`` for flat string data that always carries *fields*."""
    return {
        "type": "object",
        "properties": {f: {"type": "string"} for f in fields},
        "required": list(fields),
        "additionalProperties": {"type": "string"},
    }


class Source(Protocol):
    """A channel server's queue, as this extension reads it. Cursors are row numbers."""

    def event_types(self) -> list[dict[str, Any]]:
        """``events/list`` entries, without ``delivery`` (set here)."""

    def known(self, name: str) -> bool: ...

    def ack(self, bot: str, name: str, cursor: int) -> None:
        """*bot* stored every *name* event up to *cursor* (one floor per subscription)."""

    def start(self, bot: str, name: str, cursor: int, oldest_ts: float | None) -> tuple[int, bool]:
        """Where delivery starts for a client that sent *cursor*, and whether that
        skips events (``truncated``). *oldest_ts*: skip rows older than it."""

    def head(self) -> int:
        """The position now, for a ``null`` cursor."""

    def page(self, bot: str, name: str, after: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        """Up to *limit* events after *after*, each with its own ``cursor``, and the
        last row looked at."""

    async def wait(self, timeout: float) -> None:
        """Return when a row may have been added, or after *timeout* seconds."""


def _error(code: int, message: str, data: dict[str, Any] | None = None) -> MCPError:
    return MCPError(code, message, data)


def _headers(ctx: Any) -> Mapping[str, str] | None:
    request = getattr(ctx, "request", None)
    headers = getattr(request, "headers", None)
    return headers if headers is not None else getattr(ctx, "headers", None)


def gate(
    ctx: ServerRequestContext[Any, Any], call_next: CallNext, is_events_key: bool
) -> Any | None:
    """The part of a server's guard middleware for this extension.

    None when the request is not this extension's business. Otherwise an awaitable
    of the answer: ``Forbidden`` for ``events/*`` from any key but an events key, a
    ``server/discover`` answer without the extension for such a key, and the
    ``Mcp-Name`` check on a named request.
    """
    method = ctx.method
    if method == "server/discover":
        return None if is_events_key else _discover_without_events(ctx, call_next)
    if not method.startswith("events/"):
        return None
    if not is_events_key:
        raise _error(FORBIDDEN, "only Kiro Crew's channel host may use this server's events")
    if method in ("events/poll", "events/stream"):
        headers = _headers(ctx)
        name = (ctx.params or {}).get("name")
        if headers is not None and headers.get("mcp-name") != name:
            raise _error(HEADER_MISMATCH, "mcp-name header does not match params.name")
    return call_next(ctx)


async def _discover_without_events(
    ctx: ServerRequestContext[Any, Any], call_next: CallNext
) -> HandlerResult:
    result = await call_next(ctx)
    body = (
        result.model_dump(by_alias=True, mode="json", exclude_none=True)
        if isinstance(result, BaseModel)
        else dict(result or {})
    )
    caps = dict(body.get("capabilities") or {})
    extensions = dict(caps.get("extensions") or {})
    if EVENTS_EXTENSION not in extensions:
        return result
    extensions.pop(EVENTS_EXTENSION)
    caps["extensions"] = extensions
    return {**body, "capabilities": caps}


class _ListParams(RequestParams):
    model_config = ConfigDict(extra="allow")
    cursor: str | None = None


class _SubParams(RequestParams):
    # Read raw and checked below, so a wrong type gets the same InvalidParams.
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    name: Any = None
    arguments: Any = None
    cursor: Any = None
    max_events: Any = Field(default=None, alias="maxEvents")
    max_age_ms: Any = Field(default=None, alias="maxAgeMs")
    heartbeat_ms: Any = Field(default=None, alias="heartbeatMs")


def _cursor(value: Any) -> int | None:
    """A sent cursor as a row number, None for ``null``; InvalidParams otherwise."""
    if value is None:
        return None
    if not (isinstance(value, str) and value.isascii() and value.isdigit()):
        raise _error(INVALID_PARAMS, "cursor must be a cursor this server gave")
    if len(value) > CURSOR_DIGITS:
        raise _error(INVALID_PARAMS, "cursor must be a cursor this server gave")
    return int(value)


def _whole(value: Any, what: str, least: int) -> int | None:
    """A JSON integer (``2`` or ``2.0``) of at least *least*, None when absent."""
    if value is None:
        return None
    whole = isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    if isinstance(value, bool) or not whole or value < least:
        raise _error(INVALID_PARAMS, f"{what} must be a whole number of at least {least}")
    return int(value)


class ChannelEvents(Extension):
    """The Events extension's three request methods, served from one :class:`Source`.

    *bot_of* names the bot behind a request's events key, or None; :func:`gate` has
    already refused every other key, so None here is a server bug and refused too.
    """

    identifier = EVENTS_EXTENSION

    def __init__(self, source: Source, bot_of: Callable[[Any], str | None]) -> None:
        self._source = source
        self._bot_of = bot_of

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding("events/list", _ListParams, self._list),
            MethodBinding("events/poll", _SubParams, self._poll),
            MethodBinding("events/stream", _SubParams, self._stream),
        )

    def _bot(self, ctx: Any) -> str:
        bot = self._bot_of(ctx)
        if not bot:
            raise _error(FORBIDDEN, "only Kiro Crew's channel host may use this server's events")
        return bot

    def _check(self, params: _SubParams) -> str:
        name = params.name
        if not isinstance(name, str) or not self._source.known(name):
            raise _error(NOT_FOUND, f"no event {name!r}", {"kind": "event"})
        if "arguments" in params.model_fields_set and params.arguments != {}:
            raise _error(INVALID_PARAMS, f"{name} takes no arguments: send {{}} or none")
        _whole(params.max_events, "maxEvents", 1)
        _whole(params.heartbeat_ms, "heartbeatMs", 1)
        _whole(params.max_age_ms, "maxAgeMs", 0)
        return name

    def _open(self, bot: str, name: str, params: _SubParams) -> tuple[int, bool]:
        """Where delivery starts, and ``truncated``; acks the sent cursor."""
        sent = _cursor(params.cursor)
        max_age = _whole(params.max_age_ms, "maxAgeMs", 0)
        if sent is None:
            # ``null`` is "from now"; maxAgeMs is ignored with it, as the spec says.
            return self._source.head(), False
        oldest = None if max_age is None else time.time() - max_age / 1000
        # Read before the ack, which moves the stored floor up to *sent*.
        begin = self._source.start(bot, name, sent, oldest)
        self._source.ack(bot, name, sent)
        return begin

    async def _list(self, ctx: Any, params: _ListParams) -> dict[str, Any]:
        self._bot(ctx)
        # One page holds every event type, so a pagination cursor is ignored.
        events = [{**t, "delivery": ["poll", "push"]} for t in self._source.event_types()]
        return {"resultType": "complete", "events": events}

    async def _poll(self, ctx: Any, params: _SubParams) -> dict[str, Any]:
        bot = self._bot(ctx)
        name = self._check(params)
        limit = _whole(params.max_events, "maxEvents", 1) or PAGE
        start, truncated = self._open(bot, name, params)
        evs, last = self._source.page(bot, name, start, min(limit, PAGE))
        more = len(evs) == min(limit, PAGE) and bool(self._source.page(bot, name, last, 1)[0])
        return {
            "resultType": "complete",
            # The cursor is at the answer's level in a poll.
            "events": [{k: v for k, v in e.items() if k != "cursor"} for e in evs],
            "cursor": str(last),
            "truncated": truncated,
            "hasMore": more,
            "nextPollMs": NEXT_POLL_MS,
        }

    async def _stream(self, ctx: Any, params: _SubParams) -> dict[str, Any]:
        bot = self._bot(ctx)
        name = self._check(params)
        asked = _whole(params.heartbeat_ms, "heartbeatMs", 1)
        beat_ms = min(max(asked or HEARTBEAT_MS, HEARTBEAT_MIN_MS), HEARTBEAT_MAX_MS)
        after, truncated = self._open(bot, name, params)
        sub = {SUBSCRIPTION_ID: ctx.request_id}
        # Pinned SDK: the request's own outbound rides this request's SSE response.
        out = ctx.session._request_outbound

        async def send(method: str, body: dict[str, Any]) -> None:
            await out.notify(method, {**body, "_meta": sub})

        await send(
            "notifications/events/active",
            {"cursor": str(after), "truncated": truncated, "heartbeatMs": beat_ms},
        )
        sent = 0
        quiet_since = opened = time.monotonic()
        while sent < PAGE and time.monotonic() - opened < STREAM_MAX_S:
            evs, last = self._source.page(bot, name, after, PAGE - sent)
            for e in evs:
                await send("notifications/events/event", e)
            sent += len(evs)
            if evs:
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since >= beat_ms / 1000:
                # The rows looked at, events or not: the client may store this.
                await send("notifications/events/heartbeat", {"cursor": str(last)})
                quiet_since = time.monotonic()
            after = last
            if sent >= PAGE or await _gone(ctx):
                break
            left = min(
                beat_ms / 1000 - (time.monotonic() - quiet_since),
                STREAM_MAX_S - (time.monotonic() - opened),
            )
            with anyio.move_on_after(max(0.0, min(left, TICK_S))):
                await self._source.wait(TICK_S)
        # One page sent, or the stream's time is up: the client's next open acks it.
        return {"resultType": "complete", "_meta": sub}
