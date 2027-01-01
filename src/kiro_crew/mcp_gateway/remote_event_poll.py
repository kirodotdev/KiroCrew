"""The poll loop of one remote event row: ``events/poll`` over the server's shared link.

``rfc-mcp-events.md`` §4.3 "Poll" and §12.1, for a remote (Streamable HTTP) server's event
that the server offers by poll only. One loop per row, from the row's own stored cursor:
each answer is read by :func:`~kiro_crew.mcp_gateway.event_poll.poll_page`, as the local
holder reads it, and the next poll carries the page's cursor only once the row stored the
page. So a crash replays the page, and the row's seen ids drop what it had.

A row asks only while its outbox is empty (as a local row) and while it owes fewer than
:data:`~kiro_crew.mcp_gateway.remote_event_holder.OUTBOX_MAX` events, held texts included.
One page can still carry more new events than the room left: what fits is stored, the rest
of the page is lost for this row, its cursor moves past the page with a gap, and the row
says how many were dropped, as a streamed row does past the cap. While a row waits the
server may drop old events or expire the cursor: an answer that says ``truncated``, or a
refusal that names the cursor sent, is stored as a gap, so the chat's next wake says events
may have been missed.

Nothing the server writes in an error reaches the row or the chat: a polled row's reasons
name the error's code only, as a streamed row's do.

The loop lives while the row is this holder's poll. A link that is reconnecting, a request
that fails, or a sign-in refused marks only this row and is tried again with a backoff; a
real pause stops the loop through the holder (``on_paused``), and its revive starts a new
one from the stored cursor. Every request goes through the link's one request client, one at
a time: a row whose poll is due waits behind the others', each bounded by
``REQUEST_TIMEOUT_SECS``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.mcp_gateway.event_holder import (
    _TEMPORARY_KINDS,
    FORBIDDEN,
    POLL_MAX_SECS,
    STOP,
    STORED,
)
from kiro_crew.mcp_gateway.event_poll import poll_page, poll_params, report
from kiro_crew.mcp_gateway.remote_held_texts import HELD_FLAG
from kiro_crew.mcp_gateway.resource_holder import HolderPaused, bound_reason

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.remote_event_holder import RemoteEventHolder

logger = logging.getLogger(__name__)

#: JSON-RPC ``InvalidParams``: with the word "cursor" in it, the cursor sent is refused.
INVALID_PARAMS = -32602
#: What the link answers for an HTTP 403 on one request (``_RemoteLink.request``): access to
#: this event is gone, which ends this row only.
HTTP_FORBIDDEN = "the server answered HTTP 403"

#: How a row says it dropped events past its room: said instead of :data:`WAITS` while
#: it waits, until it stores events again, since it says what was lost.
DROPPED = "events were dropped: the chat has not taken the"
#: What a row that waits for its chat says, once per wait.
WAITS = (
    "waits: the chat has not taken the events it was sent yet; the server is asked again "
    "once it has"
)

__all__ = ["RowPoll", "plain_error"]


class _Down(Exception):
    """The request did not get an answer: the server or the way to it is down, or the
    link is reconnecting. The gateway's own words only."""


class RowPoll:
    """The poll of one row of *holder*: :meth:`run` while it is the row's poll."""

    def __init__(
        self,
        holder: "RemoteEventHolder",
        row_id: str,
        name: str,
        arguments: dict[str, Any],
        cursor: Optional[str],
        first: asyncio.Event,
        *,
        gap: bool = False,
    ) -> None:
        self._holder = holder
        self.row_id = row_id
        self.name = name
        self.arguments = arguments
        #: The stored cursor the next poll carries (moved by ``poll_page`` once stored).
        self.cursor = cursor
        #: The row's answer event: set once its first page was stored, or refused.
        self.first = first
        #: Temporary errors in a row (``poll_page`` doubles the wait by them).
        self.failures = 0
        #: A gap owed to the first stored page: a row that read before and has no cursor
        #: to resume from cannot cover the time it was not polled.
        self.gap = gap
        #: The rounds in a row its outbox still owed (one is a send in flight, not a wait).
        self._owing = 0
        #: Events dropped past the room since the row last stored some.
        self.dropped = 0
        self._down = 0

    # -- the loop -------------------------------------------------------------

    async def run(self) -> None:
        holder = self._holder
        owner = holder._owner
        pages = 0
        while holder.polls(self.row_id, self):
            try:
                wait = await self._once(pages)
            except asyncio.CancelledError:
                raise
            except (_Down, HolderPaused) as exc:
                # Tried again from the stored cursor; a real pause ends this loop through
                # the holder, whose revive starts a new one. With no cursor to resume from,
                # a row that read before cannot cover the time it was not polled.
                if self.cursor is None and self.first.is_set():
                    self.gap = True
                self._down += 1
                await report(self._listener, [self.row_id], bound_reason(str(exc)))
                wait = min(owner.poll_min * 2 ** min(self._down - 1, 5), POLL_MAX_SECS)
            except Exception as exc:  # noqa: BLE001 - a bad page or a store fault, this row only
                logger.warning("events: a poll of %s failed", self.row_id, exc_info=True)
                why = f"events/poll of {holder.server!r} failed here: {type(exc).__name__}"
                await report(self._listener, [self.row_id], why)
                wait = owner.poll_min
            else:
                self._down = 0
            if wait is None:
                holder.poll_ended(self.row_id, self)
                return
            pages = pages + 1 if wait == 0 else 0
            if wait:
                await owner.poll_sleep(wait)

    async def _once(self, pages: int) -> Optional[float]:
        """One request: how long to wait before the next, or None to stop."""
        holder = self._holder
        source = holder._source
        poll_min = holder._owner.poll_min
        if not await source.may_poll(self.row_id):
            # A policy no stops the row; an outbox the inbox has not taken yet waits, and
            # says so once it still owes a round later.
            if await asyncio.to_thread(source._events.outbox_size, self.row_id):
                self._owing += 1
                if self._owing > 1:
                    await self._say_waiting()
            return poll_min
        self._owing = 0
        if await holder.full(self.row_id):
            await self._say_waiting()
            return poll_min
        link = holder._link()
        member = holder._res
        if link is None or member is None or not link.is_live:
            raise _Down(f"{holder.server!r} is reconnecting; its events are asked for again")
        sent = self.cursor
        try:
            reply = await link._request_fresh_on_401(
                "events/poll",
                poll_params(self.name, self.arguments, sent),
                still_wanted=lambda: not link._left(member),
            )
        except (asyncio.CancelledError, HolderPaused):
            raise
        except Exception as exc:  # noqa: BLE001 - no answer: tried again with a backoff
            raise _Down(
                f"{holder.server!r} did not answer events/poll: {type(exc).__name__}"
            ) from None
        error = reply.get("error")
        if isinstance(error, dict):
            if sent is not None and _names_the_cursor(error) and await self._accepted():
                return await self._cursor_refused()
            reply = {**reply, "error": plain_error(error)}
        return await poll_page(
            reply, self._listener, self.row_id, self, pages, poll_min, server=holder.server
        )

    def wait_text(self) -> str:
        """What the row says while it waits: how many it dropped, if it did."""
        if not self.dropped:
            return WAITS
        from kiro_crew.mcp_gateway import remote_event_holder

        return f"{self.dropped} {DROPPED} {remote_event_holder.OUTBOX_MAX} before them yet"

    async def _say_waiting(self) -> None:
        """Say the row waits, unless its stored reason already says so (a paused or denied
        row keeps its own: ``on_trouble`` writes an ok or retrying row only)."""
        text = self.wait_text()
        stored = await asyncio.to_thread(self._holder._source._events.get, self.row_id)
        if stored is not None and stored["reason"] != text:
            await report(self._listener, [self.row_id], text)

    async def _accepted(self) -> bool:
        stored = await asyncio.to_thread(self._holder._source._events.get, self.row_id)
        return stored is not None and bool(stored["state"].get("accepted"))

    async def _cursor_refused(self) -> Optional[float]:
        """The server refused the cursor sent (it expired while the row waited, say): the
        row keeps a gap, and the next poll starts from now."""
        answer = await self._holder._source.on_page(self.row_id, [], None, True)
        if answer == STOP:
            return None
        if answer == STORED:
            self.cursor = None
        return self._holder._owner.poll_min

    # -- what poll_page tells (``PageListener`` for one row) ------------------

    @property
    def _listener(self) -> "_RowListener":
        return _RowListener(self)


def _names_the_cursor(error: dict[str, Any]) -> bool:
    """Whether *error* refuses the cursor sent: ``InvalidParams`` whose message or
    ``data.reason`` names it. Read only to decide; never kept."""
    if error.get("code") != INVALID_PARAMS:
        return False
    data = error.get("data")
    said = [error.get("message"), data.get("reason") if isinstance(data, dict) else None]
    return any(isinstance(text, str) and "cursor" in text.lower() for text in said)


def plain_error(error: dict[str, Any]) -> dict[str, Any]:
    """*error* with the gateway's own words: its code (HTTP 403 as the events extension's
    ``Forbidden``, which ends only this row), and of its ``data`` only what decides a retry
    (``retryAfterMs``, a temporary ``kind``). The server's message and the rest of its data
    are dropped: they are outside text."""
    code = error.get("code")
    found = error.get("data")
    data: dict[str, Any] = found if isinstance(found, dict) else {}
    if code == -32600 and error.get("message") == HTTP_FORBIDDEN:
        code = FORBIDDEN
    if not isinstance(code, int) or isinstance(code, bool):
        code = -32603
    kept: dict[str, Any] = {}
    after = data.get("retryAfterMs")
    if isinstance(after, (int, float)) and not isinstance(after, bool):
        kept["retryAfterMs"] = after
    kind = data.get("kind")
    if isinstance(kind, str) and kind in _TEMPORARY_KINDS:
        kept["kind"] = kind
    plain: dict[str, Any] = {"code": code, "message": f"error {code}"}
    if kept:
        plain["data"] = kept
    return plain


class _RowListener:
    """The row's listener as ``poll_page`` calls it: the MCP source, with each polled event
    held as a streamed remote event is, and the page held to the room the row has left."""

    # shortcut: a page's events past the room left are dropped with a gap, not kept for a
    # later poll (the cursor is the page's, and the seen ids are a bounded window); keep
    # them once the events extension gives each polled event its own cursor.

    def __init__(self, poll: RowPoll) -> None:
        self._poll = poll
        self._holder = poll._holder
        self._source = poll._holder._source

    async def on_page(
        self, row_id: str, events: list[dict[str, Any]], cursor: Optional[str], truncated: bool
    ) -> str:
        from kiro_crew.mcp_gateway import remote_event_holder

        stored = await asyncio.to_thread(self._source._events.get, row_id)
        if stored is None:
            return STOP
        poll = self._poll
        truncated = truncated or poll.gap
        dropped = 0
        if events:
            seen = set(stored["state"].get("seen") or [])
            new = list({e["eventId"]: e for e in events if e["eventId"] not in seen}.values())
            owed = await asyncio.to_thread(self._holder._owed, row_id)
            room = max(remote_event_holder.OUTBOX_MAX - owed, 0)
            events, dropped = new[:room], max(len(new) - room, 0)
            if events:
                # Held whatever the switches say when it is sent, and by its own flag too.
                await self._holder._marked(row_id, float(stored["created"]))
                events = [{**e, HELD_FLAG: True} for e in events]
        if dropped:
            # What fits, at the cursor sent; then the page's cursor with a gap, so the next
            # wake says events were skipped. A crash between the two replays the page.
            answer: str = await self._source.on_page(row_id, events, poll.cursor, truncated)
            if answer != STORED:
                return answer
            answer = await self._source.on_page(row_id, [], cursor, True)
            poll.dropped += dropped
            if answer == STORED:
                poll.gap = False
                await self._source.on_trouble([row_id], poll.wait_text())
            else:
                poll.gap = True  # the tail is gone either way: the next stored page says so
            return answer
        answer = await self._source.on_page(row_id, events, cursor, truncated)
        if answer == STORED:
            poll.gap = False
            if events:
                poll.dropped = 0  # the chat made room and took new ones
        return answer

    async def on_error(
        self, row_id: str, reason: str, kind: str, provider: str = "", provider_reason: str = ""
    ) -> bool:
        # The server's words are never kept: its data's ``reason`` is dropped.
        ended: bool = await self._source.on_error(row_id, reason, kind, provider, "")
        return ended

    async def on_trouble(self, row_ids: list[str], reason: str) -> None:
        await self._source.on_trouble(row_ids, reason)
