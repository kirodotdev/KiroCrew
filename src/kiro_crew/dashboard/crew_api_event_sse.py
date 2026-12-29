"""``GET /v1/crew/events`` as Server-Sent Events: the frames and the loop that sends them.

The route (``crew_api_events``) decides who may read and which cursor the stream
starts from, then hands the open stream to :func:`serve`. Every frame comes from
:func:`event_frame`, :func:`start_frame`, :func:`error_frame` or :data:`KEEPALIVE`:

* an event: ``id:`` is its ``seq``, ``event:`` its type, and one ``data:`` line holds
  the event as JSON. ``json.dumps`` escapes every control character, CR and LF
  included, and every character outside ASCII, so no text an event carries can end
  its line or start another frame. A type or an id that holds a line end is never
  written.
* the start frame: only ``id:``, the cursor the stream starts from. It sets the
  client's last event id and is no event, so a client that drops before its first
  event reconnects from where it started. The same frame follows a read that looked
  at events past the last one it sent, which a filtered read does
  (``crew_api_events``, :data:`SCANNED`): it holds the last ``seq`` the read looked
  at, so a reconnect starts past the events this reader is not sent and is never
  told to resync for one of them that a full stream dropped.
* the error frame: ``event: error`` with the error body of ``410 resync_required``
  and no ``id:``, sent when the stream cannot be continued from what it sent.
  The stream closes after it, and a reconnect is answered 410.
* a comment every :data:`HEARTBEAT_SECS` while nothing is sent.

The stream ends when the client leaves or stops reading (``write_sse_or_abort``),
when the gateway stops (``EventLog.close``), when its conversation is deleted, when
an event cannot be written as a frame or the stream cannot be read (both logged, no
frame sent), and when the credential it was opened with fails its check. The
credential is checked again at each keepalive, before each batch of events, and
before each write: a batch leaves in writes of at most
``crew_api_response_stream.WRITE_BYTES``, or one event, so a credential that failed is
sent at most the write under way. A stream whose credential
failed closes with no frame, and the reconnect is answered 401 by token auth, or
``403 grant_paused`` for an app credential whose grant the owner paused. The check
includes the scopes that chose the stream's events, so a conversation or instance stream whose
credential lost one of them closes too, and the reconnect is judged by those left. A
request admitted without a credential of its own (no app credential and
``request["auth_token"]`` empty:
the owner's implicit local session, and the admissions that publish none, such as the
tailnet direct listener and the Kiro relay) has nothing to check again, and its stream
keeps the behaviour that admission has on every other route.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Collection
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard.chat_handlers import write_sse_or_abort
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    error_type,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_event_records import EventLog, Resync
from kiro_crew.dashboard.crew_api_response_stream import writes
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.crew_api_stream_pool import stream_ask

logger = logging.getLogger(__name__)

#: The RFC's keepalive interval for an idle stream (rfc-crew-api.md, section 5, SSE),
#: and the longest a check of the stream's credential serves the write after it.
HEARTBEAT_SECS: Final = 15.0
#: The clock that times those checks. Tests replace it.
clock: Callable[[], float] = time.monotonic
KEEPALIVE: Final = b": keepalive\n\n"
#: The most events read from disk and sent at once: the contract's largest page.
BATCH: Final = 1000
#: The frame name of an error inside a stream, as the Responses stream names its own.
ERROR_EVENT: Final = "error"

#: The page key of the last ``seq`` a filtered read looked at, when it is past the
#: last event the page holds. Never sent as a field.
SCANNED: Final = "scanned_seq"

#: A page after a cursor, or ``None`` when the conversation is gone. Blocks.
Reader = Callable[[str, int, int], "dict[str, Any] | None"]


def _one_line(value: str) -> str:
    if "\r" in value or "\n" in value:
        raise ValueError("an SSE field value holds a line end")
    return value


def event_frame(event: dict[str, Any]) -> bytes:
    """*event* as one SSE frame. ``ValueError`` for a type or id that is no one line."""
    seq = event["seq"]
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise ValueError("an event's seq is not a whole number")
    kind = _one_line(str(event["type"]))
    return f"id: {seq}\nevent: {kind}\ndata: {json.dumps(event)}\n\n".encode("ascii")


def start_frame(cursor: int) -> bytes:
    """A frame of only the cursor: the one a stream starts from, or the one a read
    moved it to past events it does not send. No event."""
    return f"id: {cursor}\n\n".encode("ascii")


def error_frame(resync: Resync, request_id: str) -> bytes:
    """The frame that ends a stream that cannot be continued from what it sent."""
    body = {
        "error": {
            "oldest_seq": resync.oldest_seq,
            "latest_seq": resync.latest_seq,
            "type": error_type(410, "resync_required"),
            "code": "resync_required",
            "message": "the stream cannot be continued from the last event sent; read the "
            "current state, then continue from latest_seq",
            "param": None,
            "request_id": request_id,
        }
    }
    return f"event: {ERROR_EVENT}\ndata: {json.dumps(body)}\n\n".encode("ascii")


async def heard_within(future: asyncio.Future[None], secs: float) -> bool:
    """Whether *future* is done within *secs*. Tests replace it: the clock of a wait."""
    try:
        await asyncio.wait_for(asyncio.shield(future), secs)
    except asyncio.TimeoutError:
        return False
    return True


async def credential_still_valid(request: web.Request, needs: Collection[str]) -> bool:
    """Whether the credential the request was let in with would be let in now.

    On a Crew API path token auth takes the credential from the session cookie or
    from ``Authorization: Bearer``, judges both as a session
    (``use_session_exp=True``), and publishes it as ``request["auth_token"]``;
    :func:`crew_api_auth.verify_bearer` is that same judgement.

    An app credential of local authorization publishes no ``auth_token``: it is
    judged again by :func:`crew_api_auth.app_credential_refusal_for`, so a grant the
    owner revoked or paused, a token past its expiry, and a credential that lost one
    of *needs*, the scopes that choose the stream's events, end the stream.
    """
    if request.get(CREDENTIAL_KEY) is not None:
        return await crew_api_auth.app_credential_refusal_for(request, needs) is None
    token = str(request.get("auth_token") or "")
    if not token:
        return True
    valid, _user, _reason, _app = await crew_api_auth.verify_bearer(token)
    return valid


def stream_response(request: web.Request) -> web.StreamResponse:
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    # The owner gate adds these after the handler returns, when the headers have left.
    resp.headers[REQUEST_ID_HEADER] = request_id_for(request)
    resp.headers[VERSION_HEADER] = CREW_API_VERSION
    return resp


async def serve(
    request: web.Request,
    log: EventLog,
    conversation_id: str,
    read: Reader,
    page: dict[str, Any],
    cursor: int,
    heard: asyncio.Future[None],
    needs: Collection[str],
) -> web.StreamResponse:
    """Send the stream from *cursor* on. *page* is what comes after it, read after
    *heard* began to listen, so an event written since that read ends the first wait.
    The caller counts the stream and gives *heard* back. *needs* names the scopes that
    chose what *read* gives (:func:`credential_still_valid`)."""
    resp = stream_response(request)

    async def write(data: bytes) -> None:
        await write_sse_or_abort(request, resp, data)

    checked_at = clock()

    async def still_valid() -> bool:
        nonlocal checked_at
        checked_at = clock()
        return await credential_still_valid(request, needs)

    async def waited() -> bool:
        """Wait for the next event or one keepalive. False: the stream ends. The read
        after a keepalive also finds a conversation that went without a wake."""
        # Due a keepalive interval after the last check, not after the last write: a
        # write a slow reader held up has already used part of it.
        due = max(0.0, checked_at + HEARTBEAT_SECS - clock())
        if await heard_within(listening, due):
            return not log.closed
        if not await still_valid():
            return False
        await write(KEEPALIVE)
        return True

    listening = heard
    try:
        await resp.prepare(request)
        await write(start_frame(cursor))
        while True:
            if page["events"]:
                if not await still_valid():
                    break
                try:
                    frames = [event_frame(event) for event in page["events"]]
                except ValueError as exc:
                    logger.warning("Crew API event was not sent: %s", exc)
                    break
                revoked = False
                for first, _end, data in writes(frames):
                    # The first write has the check above, unless a keepalive interval has
                    # passed since; each later one is checked again.
                    due = first > 0 or clock() - checked_at >= HEARTBEAT_SECS
                    if due and not await still_valid():
                        revoked = True
                        break
                    await write(data)
                if revoked:
                    break
                cursor = page["events"][-1]["seq"]
            scanned = page.get(SCANNED)
            if scanned is not None and scanned > cursor:
                # Like every frame after the start, only on a credential that still holds.
                if not await still_valid():
                    break
                await write(start_frame(scanned))
                cursor = scanned
            if log.closed or (not page["has_more"] and not await waited()):
                break
            log.unlisten(conversation_id, listening)
            # Listening before the read, as the route does for the first page.
            listening = log.listen(conversation_id)
            try:
                next_page = await stream_ask(None, read, conversation_id, cursor, BATCH)
            except Resync as resync:
                # Like every frame after the start, only on a credential that still holds.
                if await still_valid():
                    await write(error_frame(resync, request_id_for(request)))
                break
            except OSError as exc:
                logger.warning("Crew API event stream was not read: %s", type(exc).__name__)
                break
            if next_page is None:
                break
            page = next_page
    except OSError:
        # The client left or stopped reading (``write_sse_or_abort``), or the socket
        # failed: the headers have left, so the stream just ends.
        pass
    finally:
        log.unlisten(conversation_id, listening)
    return resp
