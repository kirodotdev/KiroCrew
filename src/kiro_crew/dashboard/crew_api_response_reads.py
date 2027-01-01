"""``GET /v1/responses/{response_id}`` and ``GET /v1/responses/{response_id}/input_items``:
read back a turn ``POST /v1/responses`` ran.

Both read the turn's record (``crew_api_response_records``), or, for a turn still
running, what the route holds in memory. An id that names neither is ``404
not_found``, and so is one whose retention period is over.

What these routes serve:

* The machine owner, and an app credential of local authorization whose scope the
  route's row in ``crew_api_scopes`` admits. Each reads only its own turns: the
  owner the owner's, an app the turns its own grant started. Any other turn reads as
  an id nobody has. A Shared Crew teammate and an internal caller get ``403
  owner_only`` before anything is read.
* ``GET /v1/responses/{response_id}``: the ``Response`` the turn was answered with.
  With ``stream=true`` it sends the turn's stream events again and closes;
  ``starting_after=N`` leaves out the events up to sequence number N; it is never an
  empty stream (:func:`_resumed`): N at the last event sends that event alone, and N
  past it, a cursor the live stream gave after a tool call, sends the whole stream
  again from ``response.created``. No event is
  kept: they are made again from the ``Response`` and, for a turn that was answered
  as a stream, the text of each delta that stream sent, so they come out the same,
  number for number. A turn answered as JSON gets the events of its ``Response``.
  A turn still running reads ``in_progress`` with no output, and its stream is its
  two opening events: the rest of a running stream cannot be followed from here.
  ``starting_after`` is read against those two by the same rule, so a cursor taken
  at a tool item of the live stream gets both again.
* ``GET /v1/responses/{response_id}/input_items``: the turn's input items, paged by
  ``after``, ``limit`` and ``order``. ``instructions`` is not an input item.

A query value outside what the contract allows is ``400 invalid_request``.

Every reply, failure and input text is redacted again here before it is served
(:func:`_redacted`): the file may not be what this build wrote. A file that is not
the one shape the store writes reads as absent. ``metadata`` goes back as the owner
sent it.

A read removes a record whose retention is over and moves a damaged file aside, so
the two actions are ``.resolve``, not ``.read``.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final, TypeVar

from aiohttp import web

from kiro_crew.dashboard.chat_handlers import write_sse_or_abort
from kiro_crew.dashboard.crew_api_auth import (
    OWNER_ONLY_PUBLIC_ROUTES,
    app_credential_refusal_for,
    app_owner_only_routes,
    credential_refusal,
)
from kiro_crew.dashboard.crew_api_conversations import (
    CONVERSATIONS_KEY,
    OWNER,
    Caller,
    ConversationStore,
    caller_of,
    refused,
)
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_idempotency import (
    CUT_SHORT_KEY,
    ResultUnreadable,
    refused_now,
)
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_records import (
    SCHEDULE_FIELD,
    STORE_KEY,
    ResponseStore,
    belongs_to,
    is_response_id,
)
from kiro_crew.dashboard.crew_api_response_stream import encode, opening, rebuilt, writes
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, LAST_CHECK_KEY, Refusal, refusal_for
from kiro_crew.dashboard.crew_api_stream_pool import stream_ask
from kiro_crew.dashboard.openai_compat import _redact
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

READ_PATH: Final = "/v1/responses/{response_id}"
ITEMS_PATH: Final = "/v1/responses/{response_id}/input_items"

_Built = TypeVar("_Built")

#: The contract's ``Limit`` parameter.
LIMIT_DEFAULT: Final = 20
LIMIT_MAX: Final = 100


class _Invalid(Exception):
    """A query value the contract does not allow."""


class _Unreadable(Exception):
    """The record store could not be read."""


class _NotScheduled(Exception):
    """A turn of the caller's grant that no schedule's run started."""


#: The scopes that read any turn of the caller's grant; ``schedules:manage`` reads only
#: the turns of its grant's schedule runs, while the grant holds ``schedules.manage``.
_READS_ANY: Final = ("conversations:read", "responses:write")
_SCHEDULES_SCOPE: Final = "schedules:manage"
_SCHEDULES_ENTITLEMENT: Final = "schedules.manage"
_ONLY_SCHEDULED: Final = (
    f"needs {' or '.join(_READS_ANY)}; {_SCHEDULES_SCOPE} reads only schedule runs"
)

#: The scopes ``POST /v1/responses`` asks an app credential for, asked again of a retry.
_STARTS_A_TURN: Final = frozenset({"responses:write", "bots:chat"})
#: A stream's events, each as its sequence number and its frame.
_Frames = list[tuple[int, bytes]]


def _unreadable(request: web.Request) -> web.Response:
    return contract_error(
        503,
        "instance_unavailable",
        "the response records cannot be read right now",
        request_id_for(request),
    )


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _missing(request: web.Request) -> web.Response:
    # One answer for an id that never existed and one whose time is up.
    return contract_error(
        404, "not_found", "no such response, or it is no longer kept", request_id_for(request)
    )


def _whole_number(request: web.Request, name: str, low: int, high: int | None) -> int | None:
    raw = request.query.get(name)
    if raw is None:
        return None
    if not raw.isascii() or not raw.isdigit() or len(raw) > 9:
        raise _Invalid(f"{name} must be a whole number")
    value = int(raw)
    if value < low or (high is not None and value > high):
        raise _Invalid(f"{name} is out of range")
    return value


def _flag(request: web.Request, name: str) -> bool:
    raw = request.query.get(name)
    if raw is None or raw == "false":
        return False
    if raw != "true":
        raise _Invalid(f"{name} must be true or false")
    return True


async def _audit(
    request: web.Request, operation: str, response_id: str, found: bool | None, denied: str = ""
) -> None:
    """One access row; *denied* is the error code of a refusal the handler answered, and
    *found* is ``None`` when the refusal came before any record was looked up."""
    caller = str(request.get("user") or "unknown")
    # The id is the caller's text until it has this gateway's shape.
    named = response_id if is_response_id(response_id) else "invalid"

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied" if denied else "allowed",
            source="crew_api",
            resources=f"response={named}"
            + ("" if found is None else f" found={'yes' if found else 'no'}")
            + (f" code={denied}" if denied else ""),
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", operation)


async def _find(
    request: web.Request,
    operation: str,
    build: Callable[[dict[str, Any]], _Built],
    named: str | None = None,
    caller: Caller = OWNER,
    scheduled_only: bool = False,
    audited: bool = True,
) -> _Built | None:
    """What *build* makes of the turn the path names, or ``None`` when it names none.

    The turn is its record, else the running turn. The record wins: a turn's record
    is written before the turn stops being a running one. A record that names a
    conversation is the turn's only once that conversation lists it
    (``ConversationStore.kept_turn``); until then the turn reads as running, and a
    record the gateway stopped before listing reads as absent. *build* receives the turn
    with its texts redacted (:func:`_redacted`) and returns the whole answer, so
    nothing about the record is read after this returns.

    A record no answer can be built from is not served in part: it is moved aside,
    like any file that cannot be believed, and the id reads as absent. Only *build*'s
    own :class:`_Invalid` passes through.

    *named* is the turn to read when the path names none (:func:`replay_turn`), and
    *caller* is whose turn it must be: a turn of another caller reads as absent.
    With *scheduled_only*, a turn of *caller* that no schedule's run started raises
    :class:`_NotScheduled`. *audited* false leaves the row of a finished read to a caller
    that judges the credential again first.
    """
    store: ResponseStore = request.app[STORE_KEY]
    response_id = request.match_info["response_id"] if named is None else named
    # Read before the disk is: a turn that ends during the disk read has left the
    # running turns by the time it returns, and its record was not there yet.
    running = store.live.get(response_id)
    conversations: ConversationStore = request.app[CONVERSATIONS_KEY]

    def served(kept: dict[str, Any] | None) -> _Built | None:
        found = kept
        # A running turn is its session's owner's, as its record will be.
        if found is None and running is not None and belongs_to(running, caller.grant):
            found = {**running, "stream": None, "running": True}
        if found is None:
            return None
        if scheduled_only and found.get(SCHEDULE_FIELD) is not True:
            raise _NotScheduled
        try:
            return build(_redacted(found))
        except _Invalid:
            raise
        except Exception as exc:
            logger.warning(
                "Crew API response %s could not be served: %s", response_id, type(exc).__name__
            )
            if kept is not None:
                store.set_aside(response_id)
            return None

    try:
        kept = await stream_ask(request, conversations.kept_turn, store, response_id, caller)
        # Off the loop, and not under the lock the read takes: the redaction and the
        # building of an answer of any size.
        built = await asyncio.to_thread(served, kept)
    except _NotScheduled:
        await _audit(request, operation, response_id, True, "insufficient_scope")
        raise
    except _Invalid:
        # The turn was found and read; only the request's own value was wrong.
        await _audit(request, operation, response_id, True)
        raise
    except OSError as exc:
        # Unreadable is not damaged and not absent: the file stays where it is, as
        # another process may only be holding it for a moment, and the next call
        # reads it again. Nothing of it was served.
        logger.warning(
            "Crew API response record could not be read: %s",
            exc.filename or "the records directory",
        )
        raise _Unreadable from None
    if audited:
        await _audit(request, operation, response_id, built is not None)
    return built


def _texts_redacted(node: Any) -> Any:
    """*node* with every ``text`` and ``message`` string in it redacted.

    ``metadata`` is left as it is: the owner's own pairs go back as they were sent,
    as in the turn's answer.
    """
    if isinstance(node, dict):
        return {
            key: (
                value
                if key == "metadata"
                else (
                    _redact(value)
                    if key in ("text", "message") and isinstance(value, str)
                    else _texts_redacted(value)
                )
            )
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_texts_redacted(item) for item in node]
    return node


def _redacted(found: dict[str, Any]) -> dict[str, Any]:
    """What is served of a kept or running turn: every reply, failure and input text
    passes the route's redaction again on its way out.

    The file is not trusted to hold only what this build wrote. The store hands over
    one shape only (``crew_api_response_records._checked``), whose texts are its
    ``text`` and ``message`` fields and its stream's ``deltas``; a file of another
    shape reads as absent. Text the redaction already passed comes out of it
    unchanged, so a turn reads back as it was answered.

    A stream's deltas are judged joined, as the text they carry, since a credential
    can lie across two of them. They are used only when redaction changes nothing in
    them and the reply they carry; otherwise the stream is made from the redacted
    ``Response`` alone.
    """
    response = _texts_redacted(found["response"])
    stream = found["stream"]
    if stream is not None:
        carried = "".join(stream["deltas"])
        if _redact(carried) != carried or response != found["response"]:
            stream = None
    return {
        "response": response,
        "input": _texts_redacted(found["input"]),
        "stream": stream,
        "running": found.get("running", False),
        "scheduled": found.get(SCHEDULE_FIELD) is True,
    }


def _resumed(events: list[dict[str, Any]], after: int | None) -> list[dict[str, Any]]:
    """The *events* of a turn, sent to a reader that read up to *after*: all of a turn
    that ended, or the opening of one still running (``response.created`` and
    ``response.in_progress``).

    Never an empty stream, and never one without its last event. A cursor the events
    pass leaves out the events up to it. A cursor at the last event is sent that event
    alone. A cursor past it was taken after the live stream sent a tool call, an
    approval or the end of a run of text (``crew_api_response_stream.TOOL_SEQUENCE_START``),
    which the record does not keep: the reader is sent the whole stream again, from
    ``response.created``.
    """
    if after is None:
        return events
    last = events[-1]["sequence_number"]
    if after > last:
        return events
    if after == last:
        return events[-1:]
    return [event for event in events if event["sequence_number"] > after]


async def _refusal_of(request: web.Request, scheduled: bool | None) -> web.Response | None:
    """The refusal of a finished read of a turn, or ``None``: the caller's credential is
    judged again by what this turn needs. Any scope of :data:`_READS_ANY` reads it, and
    ``schedules:manage`` only a turn a schedule's run started (*scheduled*, ``None`` when
    the read gave no turn)."""

    def judge(found: Any) -> Refusal | None:
        refusal = refusal_for(
            ("GET", READ_PATH), found.scopes, app_owner_only_routes(), found.entitlements
        )
        if refusal is not None or any(map(found.allows, _READS_ANY)):
            return refusal
        if _SCHEDULES_ENTITLEMENT not in found.entitlements:
            return Refusal(
                "entitlement_required",
                f"needs the entitlement {_SCHEDULES_ENTITLEMENT}",
                "entitlement_required",
                _SCHEDULES_ENTITLEMENT,
            )
        if scheduled is not False:
            return None
        return Refusal("insufficient_scope", _ONLY_SCHEDULED, "insufficient_scope")

    return await credential_refusal(request, judge, expired_ok=True)


async def _replay(
    request: web.Request,
    frames: _Frames,
    refusal: Callable[[], Awaitable[web.Response | None]] | None = None,
) -> web.StreamResponse:
    """Send *frames* in as few writes as :func:`writes` allows, asking *refusal*, when
    given, before each: a caller refused before the first gets that answer, one refused
    later an ``error`` event in place of the rest, with the number of the first event it
    is not sent."""
    denied = await refusal() if refusal is not None else None
    if denied is not None:
        return denied
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    # The owner gate adds these after the handler returns, when a stream's headers have left.
    resp.headers[REQUEST_ID_HEADER] = request_id_for(request)
    resp.headers[VERSION_HEADER] = CREW_API_VERSION
    try:
        await resp.prepare(request)
        for first, _end, data in writes([frame for _number, frame in frames]):
            denied = await refusal() if first and refusal is not None else None
            if denied is not None:
                resp[CUT_SHORT_KEY] = True
                error = json.loads(denied.text or "")["error"]
                data = encode(
                    {
                        "type": "error",
                        "sequence_number": frames[first][0],
                        "code": error["code"],
                        "message": error["message"],
                        "param": None,
                    }
                )
            await write_sse_or_abort(request, resp, data)
            if denied is not None:
                break
    except ConnectionResetError:
        pass  # the reader left; nothing runs for it
    return resp


async def _read(request: web.Request) -> web.StreamResponse:
    operation = OWNER_ONLY_PUBLIC_ROUTES[READ_PATH]
    denied = await refused(request, operation)
    if denied is not None:
        return denied
    try:
        stream = _flag(request, "stream")
        after = _whole_number(request, "starting_after", 0, None)
    except _Invalid as invalid:
        return _bad(request, str(invalid))

    scheduled: bool | None = None

    def answer(found: dict[str, Any]) -> dict[str, Any] | _Frames:
        nonlocal scheduled
        scheduled = found["scheduled"]
        if not stream:
            return found["response"]
        if found["running"]:
            # The same restart rule as a turn that ended: a cursor the live stream
            # gave at a tool item, while the turn still runs, gets its opening again.
            events = _resumed(opening(found["response"]), after)
        else:
            events = _resumed(rebuilt(found["response"], found["stream"]), after)
        # Every frame is made before the stream's headers leave.
        return [(event["sequence_number"], encode(event)) for event in events]

    credential = request.get(CREDENTIAL_KEY)
    scheduled_only = credential is not None and not any(map(credential.allows, _READS_ANY))
    if (
        scheduled_only
        and credential is not None
        and _SCHEDULES_ENTITLEMENT not in credential.entitlements
    ):
        await _audit(
            request, operation, request.match_info["response_id"], None, "entitlement_required"
        )
        return contract_error(
            403,
            "entitlement_required",
            f"needs the entitlement {_SCHEDULES_ENTITLEMENT}",
            request_id_for(request),
            extra={"entitlement": _SCHEDULES_ENTITLEMENT},
        )
    # Asked of the turn as JSON, and of every failure to read it.
    request[LAST_CHECK_KEY] = lambda: _refusal_of(request, scheduled)
    try:
        built = await _find(
            request, operation, answer, caller=caller_of(request), scheduled_only=scheduled_only
        )
    except _Unreadable:
        return _unreadable(request)
    except _NotScheduled:
        # Its own grant's turn, which only a schedule's run lets this scope read.
        return contract_error(
            403,
            "insufficient_scope",
            _ONLY_SCHEDULED,
            request_id_for(request),
        )
    if built is None:
        return _missing(request)
    if isinstance(built, list):
        return await _replay(request, built, lambda: _refusal_of(request, scheduled))
    return web.json_response(built)


async def replay_turn(
    request: web.Request, response_id: str, stream: bool
) -> web.StreamResponse | None:
    """The kept turn *response_id* answered again as ``POST /v1/responses`` first did.

    As JSON its ``Response``, or with *stream* its stream events, as
    ``GET /v1/responses/{response_id}`` serves them. ``None`` when the turn is not
    kept, and ``crew_api_idempotency`` answers that the first result is gone. A record
    that cannot be read now raises ``ResultUnreadable``: the record is still there, so
    the key is answered ``503`` as the read route answers it. A turn still running is
    found only once its request answered: a background turn, whose key's claim ends
    with its ``queued`` answer. It is answered as JSON as it reads now. An app
    credential is answered its own grant's turn only, as its keys are its grant's, and
    is judged again after the read, its token's expiry aside: one that would not be let in
    now is answered its refusal, which tells nothing of the turn, and the read has no
    ``allowed`` row. Either answer is judged once more as it leaves, by the turn's Bot too:
    the JSON one by ``crew_api_idempotency``, a stream here, whose every write is judged by
    the credential.
    """
    operation = OWNER_ONLY_PUBLIC_ROUTES[READ_PATH]

    def answer(found: dict[str, Any]) -> dict[str, Any] | _Frames | None:
        if found["running"]:
            # A stream is never a background turn's, so its claim still holds.
            return None if stream else found["response"]
        if not stream:
            return found["response"]
        events = rebuilt(found["response"], found["stream"])
        return [(event["sequence_number"], encode(event)) for event in events]

    try:
        built = await _find(
            request, operation, answer, response_id, caller_of(request), audited=False
        )
        unreadable = False
    except _Unreadable:
        built, unreadable = None, True
    denied = await app_credential_refusal_for(request, _STARTS_A_TURN, expired_ok=True)
    if denied is not None:
        return denied
    if unreadable:
        raise ResultUnreadable
    await _audit(request, operation, response_id, built is not None)
    if built is None:
        return None
    if isinstance(built, list):
        # The turn's Bot is asked once, as for a JSON answer, and the credential before
        # each write, as for a read's stream.
        denied = await refused_now(request, expired_ok=True)
        if denied is not None:
            return denied
        judge = functools.partial(
            app_credential_refusal_for, request, _STARTS_A_TURN, expired_ok=True
        )
        return await _replay(request, built, judge)
    return web.json_response(built)


async def _input_items(request: web.Request) -> web.Response:
    operation = OWNER_ONLY_PUBLIC_ROUTES[ITEMS_PATH]
    denied = await refused(request, operation)
    if denied is not None:
        return denied
    try:
        limit = _whole_number(request, "limit", 1, LIMIT_MAX) or LIMIT_DEFAULT
        order = request.query.get("order", "desc")
        if order not in ("asc", "desc"):
            raise _Invalid("order must be asc or desc")
    except _Invalid as invalid:
        return _bad(request, str(invalid))
    after = request.query.get("after")

    def page_of(found: dict[str, Any]) -> dict[str, Any]:
        items: list[dict[str, Any]] = found["input"]
        if order == "desc":
            items = items[::-1]
        if after is not None:
            ids = [item["id"] for item in items]
            if after not in ids:
                raise _Invalid("after names no input item of this response")
            items = items[ids.index(after) + 1 :]
        page = items[:limit]
        return {
            "object": "list",
            "data": page,
            "first_id": page[0]["id"] if page else None,
            "last_id": page[-1]["id"] if page else None,
            "has_more": len(items) > len(page),
        }

    try:
        built = await _find(request, operation, page_of, caller=caller_of(request))
    except _Unreadable:
        return _unreadable(request)
    except _Invalid as invalid:
        return _bad(request, str(invalid))
    if built is None:
        return _missing(request)
    return web.json_response(built)


#: GET /v1/responses/{response_id}. An app credential is judged by its route's row,
#: every other caller by the owner gate and then by the machine-owner check in the handler.
api_response_read = owner_route(
    _read, OWNER_ONLY_PUBLIC_ROUTES[READ_PATH], app_route=("GET", READ_PATH)
)

#: GET /v1/responses/{response_id}/input_items. The same checks.
api_response_input_items = owner_route(
    _input_items, OWNER_ONLY_PUBLIC_ROUTES[ITEMS_PATH], app_route=("GET", ITEMS_PATH)
)
