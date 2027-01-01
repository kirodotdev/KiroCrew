"""One ``events/poll`` answer read the same way for every holder (RFC ``rfc-mcp-events.md``
§4.3 "Poll", §4.4): the local events holder over its stdio connection
(:class:`~kiro_crew.mcp_gateway.event_holder.EventHolder`) and the remote holder over its
Streamable HTTP link (:mod:`~kiro_crew.mcp_gateway.remote_event_poll`).

The caller sends the request; :func:`poll_page` hands the page to the listener, which stores
it before it answers, and says how long to wait before the next poll, or None to stop.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Protocol

from kiro_crew.mcp_gateway.event_holder import (
    _ENDING_CODES,
    CLIENT_META,
    ENDING,
    MAX_AGE_MS,
    PAGES_IN_A_ROW,
    POLL_MAX_SECS,
    RECONNECT_MAX_SECS,
    REFUSED,
    RETRY_MAX_SECS,
    STOP,
    STORED,
    TEMPORARY,
    _error_text,
    event_key,
    ms_secs,
    temporary_error,
    valid_cursor,
)
from kiro_crew.mcp_gateway.resource_holder import bound_reason

logger = logging.getLogger(__name__)


class PageListener(Protocol):
    """What :func:`poll_page` tells: the part of ``event_holder.EventListener`` it uses."""

    async def on_page(
        self, row_id: str, events: list[dict[str, Any]], cursor: Optional[str], truncated: bool
    ) -> str: ...

    async def on_trouble(self, row_ids: list[str], reason: str) -> None: ...

    async def on_error(
        self, row_id: str, reason: str, kind: str, provider: str = "", provider_reason: str = ""
    ) -> bool: ...


def poll_params(name: str, arguments: dict[str, Any], cursor: Optional[str]) -> dict[str, Any]:
    """The ``events/poll`` params of one subscription from *cursor*."""
    return {
        "name": name,
        "arguments": arguments,
        "cursor": cursor,
        "maxAgeMs": MAX_AGE_MS,
        "_meta": CLIENT_META,
    }


async def report(listener: PageListener, row_ids: list[str], reason: str) -> None:
    """Tell *listener* of trouble; a failure to record it never ends a poll."""
    import asyncio

    try:
        await listener.on_trouble(row_ids, reason)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the next round tries again
        logger.warning("event holder: could not record trouble for %s", row_ids, exc_info=True)


async def poll_page(
    reply: dict[str, Any],
    listener: PageListener,
    row_id: str,
    poll: Any,
    pages: int,
    poll_min: float,
    *,
    server: str = "",
) -> Optional[float]:
    """Read *reply*, the answer to one ``events/poll`` of *row_id*: how long to wait before
    the next poll, or None to stop (the row ended, or its listener said stop). *poll* has
    ``cursor`` (moved here once the page is stored), ``failures`` (temporary errors in a
    row, which double the wait) and ``first`` (set once the subscribe
    that waits has its answer)."""
    error = reply.get("error")
    if isinstance(error, dict):
        reason = bound_reason(f"{server!r} answered: {_error_text(reply)}")
        # SEP-3415: an invalid subscription is refused on its first poll, with any
        # code (``InvalidParams``, a server's own such as ``already_ended``). That
        # refusal is the subscribe's answer, so the row ends and the subscribe that
        # waits for it tells the agent why. Only a failure that says it is temporary
        # (a rate limit, a provider fault) is tried again.
        # The listener decides by meaning, from what the row owns: whether a subscribe
        # waits for this answer and whether the row ever stored a page.
        temporary = temporary_error(error)
        kind = ENDING if error.get("code") in _ENDING_CODES else TEMPORARY if temporary else REFUSED
        found = error.get("data")
        data: dict[str, Any] = found if isinstance(found, dict) else {}
        provider, said = data.get("kind"), data.get("reason")
        ended = await listener.on_error(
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
            return None
        # A server's own retry delay is kept even past the quiet-poll ceiling.
        if temporary:
            poll.failures += 1
            doubled = poll_min * 2 ** min(poll.failures - 1, 16)
            wait = max(temporary, min(doubled, RECONNECT_MAX_SECS))
            return min(max(wait, poll_min), RETRY_MAX_SECS)
        return min(poll_min, POLL_MAX_SECS)
    result = reply.get("result")
    listed = result.get("events") if isinstance(result, dict) else None
    result_type = result.get("resultType", "complete") if isinstance(result, dict) else None
    if not isinstance(listed, list) or result_type != "complete":
        # Every SEP-3415 result is ``complete``; any other is not a page of events.
        await report(listener, [row_id], "events/poll answered without a complete events list")
        return poll_min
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
    answer = await listener.on_page(row_id, events, cursor, truncated)
    if answer == STOP:
        return None
    if answer != STORED:
        # Not stored: the same page again later, from the same cursor.
        return poll_min
    poll.first.set()
    moved = cursor is not None and cursor != poll.cursor
    poll.cursor = cursor
    if result.get("hasMore") is True and moved and pages + 1 < PAGES_IN_A_ROW:
        return 0.0
    wait = ms_secs(result.get("nextPollMs"))
    return min(max(wait, poll_min), POLL_MAX_SECS)
