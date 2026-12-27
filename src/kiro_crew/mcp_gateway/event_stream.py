"""Push delivery for the events holder: one SEP-3415 ``events/stream`` per row.

``rfc-mcp-events.md`` §4.3, push. The holder's connection is stdio through the gateway
daemon, so a stream is a request whose id tags every notification it brings
(``_meta["io.modelcontextprotocol/subscriptionId"]``); the daemon routes those frames
to this connection under the holder's own id. Several rows stream side by side on the
one connection, each with its own id.

What a frame means and when a cursor may be saved are
:mod:`kiro_crew.channel_host.stream_frames`'s, shared with the channel host's HTTP
stream. What is this transport's:

* :class:`Stream`: the frames of one open stream, in a bounded queue the connection's
  pump fills. When it is full the pump drops later frames and marks the stream; its
  row's reader takes what is queued (all of it earlier than anything dropped), cancels
  the stream and opens a new one from the cursor stored last. However slow the store,
  a row holds at most :data:`QUEUE_MAX` frames in memory.
* :func:`run_stream`: one row's read. Each event goes to the listener alone
  (``on_page(row, [event], cursor)``), the same one-transaction take into the row's
  outbox a polled page uses: one event, one send, one wake. As a poll does, the
  stream takes an event only once the outbox owes nothing (``wait_room``, woken by the
  row's sender) and the policy, read and recorded then, says yes (``may_stream``);
  later frames wait in the queue, and an owed wake never closes the stream. Its cursor is
  used only after the listener answered :data:`STORED`; an ``active`` or heartbeat
  cursor only while nothing before it on the stream was refused. A stream ends with
  ``terminated`` (the row ends), with its final answer (a new one opens), with silence
  for three heartbeats (dead: a new one opens), or with the connection.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.channel_host import stream_frames as sf

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.event_holder import EventHolder, _Poll
    from kiro_crew.mcp_gateway.resource_holder import _Connection

logger = logging.getLogger(__name__)

#: Frames one stream may hold unread; past it the stream is cancelled and reopened.
QUEUE_MAX = 64
#: The heartbeat each stream asks for, in ms. On stdio the connection's ping already
#: tells a dead daemon; this bounds a server that keeps the connection but stops a stream.
HEARTBEAT_MS = 30_000
#: How often an open stream asks again whether the row may still read (``may_stream``).
CHECK_SECS = 60.0
#: The least time between two opens of one row's stream, so a server that ends every
#: stream at once cannot turn a row into a busy loop.
STREAM_REOPEN_MIN_SECS = 1.0
#: The first and the longest wait before a failed check is asked again, the event held.
RETRY_FIRST_SECS, RETRY_MAX_SECS = 1.0, 30.0
#: Why :func:`run_stream` returned.
ENDED, REOPEN, WAIT = "ended", "reopen", "wait"


class Stream:
    """One open ``events/stream``: its request id and the frames the pump queued."""

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE_MAX)
        #: Set when a frame did not fit: every later frame is dropped.
        self.overflowed = False

    def offer(self, message: dict[str, Any]) -> None:
        """Queue *message* (called by the pump, never awaited)."""
        if self.overflowed:
            return
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            self.overflowed = True


async def _cancel(
    conn: "_Connection", stream: Stream, send: Callable[..., Awaitable[None]]
) -> None:
    """End *stream* on the server (stdio has no connection to close per stream)."""
    try:
        await send(
            conn.writer,
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": stream.request_id, "reason": "unsubscribed"},
            },
        )
    except (OSError, ConnectionError):
        pass  # the connection is going: the stream goes with it


async def run_stream(
    holder: "EventHolder",
    conn: "_Connection",
    row_id: str,
    poll: "_Poll",
    open_stream: Callable[[dict[str, Any]], Awaitable[Stream]],
    close_stream: Callable[[Stream], None],
    send: Callable[..., Awaitable[None]],
    *,
    max_age_ms: int,
    meta: dict[str, Any],
    clock: Callable[[], float],
) -> str:
    """Read one stream for *row_id*: :data:`ENDED` when the row is done,
    :data:`REOPEN` to open the next one now, :data:`WAIT` to open it after the floor."""
    from kiro_crew.mcp_gateway.event_holder import (
        ENDING,
        STOP,
        STORED,
        _error_text,
        bound_reason,
        event_key,
    )
    from kiro_crew.mcp_gateway.resource_holder import lost_backend

    listener = holder._listener

    async def ended_by(reason: str, kind: str) -> str:
        """The listener's word on an error: the row ends (stored), or the next stream
        opens after the floor. The subscribe that waits hears it either way."""
        ended = await listener.on_error(row_id, reason, kind)
        poll.first.set()
        if ended:
            if holder._polls.get(row_id) is poll:
                del holder._polls[row_id]
            return ENDED
        return WAIT

    params: dict[str, Any] = {
        "name": poll.name,
        "arguments": poll.arguments,
        "cursor": poll.cursor,
        "maxAgeMs": max_age_ms,
        "heartbeatMs": HEARTBEAT_MS,
        "_meta": meta,
    }
    stream = await open_stream(params)
    cancelled = False
    #: An event taken off the queue and not stored yet.
    held = False
    position = sf.StreamPosition()
    idle = sf.idle_bound_secs(HEARTBEAT_MS)
    heard = checked = clock()
    framed = False
    try:
        while holder._polls.get(row_id) is poll:
            if stream.overflowed and stream.queue.empty():
                # Everything queued was earlier than what was dropped, and is taken:
                # the stored cursor is right, so the next stream starts there.
                logger.info("event holder: %s fell behind its stream; reopening", row_id)
                return REOPEN
            now = clock()
            if now - checked >= CHECK_SECS:
                checked = now
                # The policy alone: an owed wake never closes a stream or drops a frame.
                if not await listener.may_stream(row_id) and holder._polls.get(row_id) is not poll:
                    return ENDED
            if stream.queue.empty():
                # Silence counts only while nothing waits: a frame that came while the
                # last one was being stored is the stream's, not a dead one.
                left = min(idle - (now - heard), CHECK_SECS - (now - checked))
                if now - heard >= idle:
                    await holder._report([row_id], "the event stream went silent")
                    return REOPEN
                try:
                    message = await asyncio.wait_for(stream.queue.get(), max(left, 0.0))
                except asyncio.TimeoutError:
                    continue
            else:
                message = stream.queue.get_nowait()
            heard = clock()
            frame = sf.read_frame(message)
            if frame.kind == sf.END:
                error = frame.error
                if error is None:
                    return REOPEN if framed else WAIT
                if lost_backend(message):
                    # The daemon's answer, not the server's: reconnect, keep the row.
                    raise ConnectionError("events/stream: the backend went away")
                reason = bound_reason(f"{holder.spec.server!r} answered: {_error_text(message)}")
                return await ended_by(reason, error_kind(error))
            framed = True
            if frame.kind == sf.TERMINATED:
                # SEP-3415: the subscription is over, whatever the code.
                text = (frame.error or {}).get("message") or "the server ended the subscription"
                return await ended_by(bound_reason(f"{holder.spec.server!r}: {text}"), ENDING)
            if frame.kind == sf.ERROR:
                text = (frame.error or {}).get("message") or "error"
                await holder._report([row_id], bound_reason(f"{holder.spec.server!r}: {text}"))
                continue
            if frame.kind in (sf.ACTIVE, sf.HEARTBEAT):
                if frame.heartbeat_ms is not None:
                    idle = sf.idle_bound_secs(frame.heartbeat_ms)
                # ``active`` is stored even with no cursor: the row then has no replay,
                # and the subscribe that waits for its first answer gets it here.
                if frame.kind == sf.HEARTBEAT and not position.may_save(frame):
                    continue
                events: list[dict[str, Any]] = []
            elif frame.kind == sf.EVENT and frame.event is not None:
                event_id = frame.event.get("eventId")
                if not (isinstance(event_id, str) and event_id):
                    continue
                # Kept as the poll path keeps it: a long id under a stable digest.
                frame.event["eventId"] = event_key(event_id)
                events = [frame.event]
                held = True
                if not await _may_take(holder, row_id, poll):
                    return ENDED
            else:
                continue
            answer = await listener.on_page(
                row_id, events, frame.cursor, frame.kind == sf.ACTIVE and frame.truncated
            )
            if answer == STOP:
                if holder._polls.get(row_id) is poll:
                    del holder._polls[row_id]
                return ENDED
            held = held and answer != STORED
            if answer != STORED:
                # Not stored: nothing later on this stream counts; the next stream
                # starts from the cursor stored last and brings this event again.
                position.not_stored()
                return WAIT
            poll.first.set()
            poll.cursor = frame.cursor
        return ENDED
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        close_stream(stream)
        await _cancel(conn, stream, send)
        if (
            poll.cursor is None
            and not cancelled
            and holder._polls.get(row_id) is poll
            and (held or stream.overflowed or _unread_event(stream))
        ):
            # No replay, so an event this stream brought and did not store is gone,
            # however it ended (a cancel or a row the policy or the server ended
            # aside). The row records the gap; its next wake says events may have
            # been skipped.
            try:
                await listener.on_page(row_id, [], None, True)
            except Exception:  # noqa: BLE001 - a store fault: the gap is logged instead
                logger.warning("event holder: could not record a gap for %s", row_id, exc_info=True)


async def _may_take(holder: "EventHolder", row_id: str, poll: "_Poll") -> bool:
    """Hold one event until it may be taken: the row's outbox owes nothing (as a poll
    waits for its next page; the sender's signal wakes this), then the policy says yes,
    read and recorded now. While the outbox owes, the stream stays open and its queue
    as it is, and the policy is asked every :data:`CHECK_SECS`. A store fault is asked
    again in place, with backoff. False once the holder stops carrying the row (the policy
    said no, or the row ended): the stream ends."""
    listener = holder._listener
    delay = RETRY_FIRST_SECS
    while holder._polls.get(row_id) is poll:
        try:
            if not await listener.wait_room(row_id, CHECK_SECS):
                await listener.may_stream(row_id)
                continue
            if await listener.may_stream(row_id, audit=True):
                return True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a store fault: the event is held and asked again
            logger.warning("event holder: could not check %s; holding its event", row_id)
            await holder._sleep(delay)
            delay = min(delay * 2, RETRY_MAX_SECS)
            continue
        if holder._polls.get(row_id) is poll:
            await holder._sleep(delay)  # No answer from the policy yet: ask again.
            delay = min(delay * 2, RETRY_MAX_SECS)
    return False


def _unread_event(stream: Stream) -> bool:
    """Whether *stream*'s queue still holds an event frame (it is emptied here)."""
    unread = False
    while not stream.queue.empty():
        unread = unread or sf.read_frame(stream.queue.get_nowait()).kind == sf.EVENT
    return unread


def stream_ids() -> Callable[[], str]:
    """Request ids for streams, apart from the connection's own ``kc-holder-N``."""
    count = [0]

    def next_id() -> str:
        count[0] += 1
        return f"kc-holder-stream-{count[0]}"

    return next_id


def route(streams: dict[str, Stream], message: dict[str, Any]) -> bool:
    """Hand *message* to the open stream it belongs to; False when it is none's."""
    method = message.get("method")
    if method is None:
        stream = streams.get(str(message.get("id")))
    elif isinstance(method, str) and method.startswith("notifications/events/"):
        sub = sf.read_frame(message).subscription
        stream = streams.get(str(sub)) if sub is not None else None
    else:
        return False
    if stream is None:
        return False
    stream.offer(message)
    return True


def stream_opener(
    conn: "_Connection",
    streams: dict[str, Stream],
    next_id: Callable[[], str],
    send: Callable[..., Awaitable[None]],
) -> tuple[Callable[[dict[str, Any]], Awaitable[Stream]], Callable[[Stream], None]]:
    """The open and close calls :func:`run_stream` uses on *conn*."""

    async def open_stream(params: dict[str, Any]) -> Stream:
        stream = Stream(next_id())
        # In the table before the request is written, so no frame can come first.
        streams[stream.request_id] = stream
        try:
            await send(
                conn.writer,
                {
                    "jsonrpc": "2.0",
                    "id": stream.request_id,
                    "method": "events/stream",
                    "params": params,
                },
            )
        except BaseException:
            streams.pop(stream.request_id, None)
            raise
        return stream

    def close_stream(stream: Stream) -> None:
        streams.pop(stream.request_id, None)

    return open_stream, close_stream


def error_kind(error: dict[str, Any]) -> str:
    """What a stream's error means for its subscription, as the holder's poll reads one:
    ending, temporary or refused (the listener decides the rest)."""
    from kiro_crew.mcp_gateway.event_holder import (
        _ENDING_CODES,
        ENDING,
        REFUSED,
        TEMPORARY,
        temporary_error,
    )

    if error.get("code") in _ENDING_CODES:
        return ENDING
    return TEMPORARY if temporary_error(error) else REFUSED


async def push_names(holder: "EventHolder", conn: "_Connection") -> frozenset[str]:
    """The names the server's ``events/list`` offers by push (``delivery`` holds
    ``push``); empty when it cannot be read, so every row polls."""
    from kiro_crew.mcp_gateway.event_holder import CLIENT_META, LIST_PAGES_MAX, valid_cursor

    names: set[str] = set()
    cursor: Optional[str] = None
    for _ in range(LIST_PAGES_MAX):
        params: dict[str, Any] = {"_meta": CLIENT_META}
        if cursor:
            params["cursor"] = cursor
        reply = await holder._request(conn, "events/list", params)
        result = reply.get("result")
        if not isinstance(result, dict):
            break
        for entry in result.get("events") or []:
            delivery = entry.get("delivery") if isinstance(entry, dict) else None
            if isinstance(delivery, list) and "push" in delivery:
                if isinstance(entry.get("name"), str):
                    names.add(entry["name"])
        cursor = result.get("nextCursor")
        if not valid_cursor(cursor):
            break
    return frozenset(names)


async def push_loop(holder: "EventHolder", conn: "_Connection", row_id: str, poll: "_Poll") -> None:
    """Stream for *row_id* while the holder carries it, one ``events/stream`` at a time;
    a stream that ends opens the next from the stored cursor."""
    from kiro_crew.mcp_gateway.event_holder import CLIENT_META, MAX_AGE_MS, bound_reason
    from kiro_crew.mcp_gateway.resource_holder import _send_line

    loop = asyncio.get_running_loop()
    open_stream, close_stream = stream_opener(
        conn, holder._streams, holder._next_stream_id, _send_line
    )
    opened = 0.0
    while holder._polls.get(row_id) is poll:
        try:
            may = await holder._listener.may_stream(row_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a store fault: this row waits and asks again
            logger.warning("event holder: could not ask whether %s may read", row_id, exc_info=True)
            await holder._report([row_id], bound_reason(f"events/stream: {exc!r}"))
            await holder._sleep(holder._poll_min)
            continue
        if not may:
            if holder._polls.get(row_id) is not poll:
                return
            await holder._sleep(holder._poll_min)
            continue
        gap = STREAM_REOPEN_MIN_SECS - (loop.time() - opened)
        if opened and gap > 0:
            await holder._sleep(gap)
        opened = loop.time()
        try:
            outcome = await run_stream(
                holder,
                conn,
                row_id,
                poll,
                open_stream,
                close_stream,
                _send_line,
                max_age_ms=MAX_AGE_MS,
                meta=CLIENT_META,
                clock=loop.time,
            )
        except (OSError, ConnectionError) as exc:
            await holder._report([row_id], bound_reason(f"events/stream: {exc!r}"))
            conn.writer.close()
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bad frame or a store fault, this row only
            logger.warning("event holder: a stream of %s failed", row_id, exc_info=True)
            await holder._report([row_id], bound_reason(f"events/stream: {exc!r}"))
            outcome = WAIT
        if outcome == ENDED:
            return
        if outcome != REOPEN:
            await holder._sleep(holder._poll_min)
