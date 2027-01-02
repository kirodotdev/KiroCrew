"""One answer per ``request_id`` for session control's and the work ledger's writes.

Session control's are send, create (both also with ``crew``), fork, broadcast,
continue, retry and set-note. A slow gateway can take longer than the MCP client
waits. The client then reports a lost reply (``transport_error``) while the route
goes on to deliver the message, open the session or re-run the failed turn, so a
caller that retries sends the message twice, leaves an empty session behind or runs
the turn twice. The tools for these routes therefore mint one ``request_id`` per
call and, when the reply is lost, send the SAME request again. :func:`once` makes
that second request answer with the first one's reply instead of doing the work
again. ``kirocrew-work``'s writes (``work_report`` and the
record route's ``work_ledger_record`` and ``work_ask_record``) do the same, so a
report the gateway records after the client stopped waiting is not recorded twice:

* the first request with an id runs the route and its reply is kept;
* a request with the same id from the same caller while the first is still running
  waits for that reply, and one after it finished gets the kept reply, once the
  caller passes the route's caller-side gate again (*readmit*, session control's
  :func:`_readmit` by default);
* the same id with a different body is refused ``request_id_reused``;
* a request with no id runs as before.

Every JSON reply to a request that carried an id echoes it as ``request_id`` and
says how it was produced in :data:`REPLAY_FIELD`: ``first`` (this request ran and
its reply is kept), ``unsaved`` (it ran, but no reply could be kept) or ``replayed``
(answered from an earlier request with the same id). Only ``replayed`` proves a
resend did not run the work again, so the client warns about a possible double for
any other answer to a resend: a full table, a gateway restart that lost the kept
replies, or an older gateway that sends neither field.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import _read_session_key
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: The body field the MCP tools put their per-call id in.
REQUEST_ID_FIELD = "request_id"

#: The body field carrying which post of a tool call this is (0 for the first), and
#: the reply field that names the post a ``replayed`` answer came from. A replay of a
#: later post proves nothing about the earlier ones, whose replies were also lost.
ATTEMPT_FIELD = "request_attempt"
REPLAY_ATTEMPT_FIELD = "replay_attempt"

#: The reply field that says how a keyed reply was produced, and its three values.
REPLAY_FIELD = "replay"
REPLAY_FIRST = "first"
REPLAY_UNSAVED = "unsaved"
REPLAY_REPLAYED = "replayed"

#: The id is the tool's ``uuid4().hex``: 32 lowercase hex characters.
_REQUEST_ID_RE = re.compile(r"[0-9a-f]{32}")

#: Seconds a finished reply stays available to a resend. Well past the client's
#: whole retry window (``mcp_session_once.CALL_BUDGET_SECS``, 110 s, shared by every
#: post of one call; a broadcast posts once), so a resend never finds its reply gone.
REPLAY_TTL_SECS = 600.0

#: Most replies kept at once, running or finished, across every caller.
MAX_KEPT_REPLIES = 1024

#: Most replies kept at once for one calling session, so one caller in a loop cannot
#: use up the room every other caller's resends depend on.
MAX_KEPT_REPLIES_PER_CALLER = 128

#: Past either limit a request with a new id still runs, just without a kept reply:
#: memory stays bounded, no kept reply leaves its window early, and no caller is
#: refused because of another caller's traffic. Its reply says ``unsaved``, and a
#: resend of it is not ``replayed``, so the tool warns that the work may have run twice.

#: Longest reply text kept for a resend. A route's refusal can echo caller-chosen
#: text, so without this bound the kept replies could hold up to the request body
#: limit each. A longer reply is answered to its own request in full and kept as
#: :data:`_REPLY_TOO_LARGE`, which still stops a resend from running the work again.
MAX_KEPT_REPLY_CHARS = 64 * 1024

#: The code a resend gets when the first request raised instead of answering. The
#: work may have happened before the failure, so the resend must not run it again.
OUTCOME_UNKNOWN_CODE = "replay_outcome_unknown"

#: The code a resend gets when the first reply was too long to keep.
REPLY_TOO_LARGE_CODE = "replay_reply_too_large"

_FIRST_ATTEMPT_FAILED = {
    "error": (
        "the first attempt of this request failed on the gateway, so whether it "
        "took effect is unknown; it was not run again"
    ),
    "code": OUTCOME_UNKNOWN_CODE,
}

_REPLY_TOO_LARGE = {
    "error": (
        "the first attempt of this request finished, but its reply was too long to "
        "keep, so its outcome cannot be shown again; it was not run again"
    ),
    "code": REPLY_TOO_LARGE_CODE,
}


@dataclass
class _Kept:
    fingerprint: str
    reply: asyncio.Future[tuple[int, str]]
    attempt: int
    #: Whether the first request went down the crew path, so its resends pass the
    #: crew gate even after the switch that chose that path is turned off.
    to_crew: bool
    finished_at: float | None = field(default=None)


_kept: OrderedDict[tuple[str, str, str], _Kept] = OrderedDict()


def reset_for_tests() -> None:
    _kept.clear()


def without_request_fields(body: dict[str, Any]) -> dict[str, Any]:
    """*body* without the two fields :func:`once` reads, for a route that refuses unknown keys."""
    return {k: v for k, v in body.items() if k not in (REQUEST_ID_FIELD, ATTEMPT_FIELD)}


def _fingerprint(body: dict[str, Any]) -> str:
    rest = {k: v for k, v in body.items() if k not in (REQUEST_ID_FIELD, ATTEMPT_FIELD)}
    return hashlib.sha256(json.dumps(rest, sort_keys=True, default=str).encode()).hexdigest()


def _forget_expired(now: float) -> None:
    # Only age removes a kept reply: dropping one inside its window, finished or
    # running, would let its resend run the work again. Room comes from refusing a
    # new id at capacity instead (``once``).
    for key, kept in list(_kept.items()):
        if kept.finished_at is not None and now - kept.finished_at > REPLAY_TTL_SECS:
            del _kept[key]


def _stamped(
    status: int, text: str, request_id: str, replay: str, attempt: int | None = None
) -> tuple[int, str]:
    """*text* with the id and how the reply was produced, when it is a JSON object.

    *attempt* is the post a ``replayed`` answer came from.
    """
    try:
        payload = json.loads(text)
    except ValueError:
        return status, text
    if isinstance(payload, dict):
        stamp: dict[str, Any] = {REQUEST_ID_FIELD: request_id, REPLAY_FIELD: replay}
        if attempt is not None:
            stamp[REPLAY_ATTEMPT_FIELD] = attempt
        text = json.dumps({**payload, **stamp})
    return status, text


def _attempt_of(body: dict[str, Any]) -> int:
    """Which post of a tool call *body* is; an absent or malformed value counts as a resend."""
    attempt = body.get(ATTEMPT_FIELD)
    return (
        attempt
        if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt >= 0
        else 1
    )


def _json_reply(status: int, text: str) -> web.Response:
    return web.Response(status=status, text=text, content_type="application/json")


#: A route's caller-side gate: the refusal for a caller it now refuses, else ``None``.
Readmit = Callable[[web.Request, str, dict[str, Any]], Awaitable["web.Response | None"]]


#: The crew-path decision :func:`once` made for the request it is running, so the
#: route takes the path the kept reply is recorded under (:func:`routed_to_crew`).
_decided_crew_path: ContextVar[bool | None] = ContextVar(
    "session_control_replay_crew_path", default=None
)


async def _goes_to_crew(op: str, body: dict[str, Any]) -> bool:
    """Whether the route sends *body* down its crew path: a crew create or send, or a
    create the hub places. The other routes never go to a crew, so a ``crew`` key in
    their body changes nothing."""
    from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew_routes

    if op not in ("create", "send"):
        return False
    if crew_routes.has_crew(body):
        return True
    return op == "create" and "work_item" in body and await crew_routes.placement_enabled()


async def routed_to_crew(op: str, body: dict[str, Any]) -> bool:
    """Whether the route running now sends *body* down its crew path.

    Inside :func:`once` this is the decision it recorded with the kept reply, so the
    remote dispatch switch is read once per request: a switch flipped between two
    reads cannot run one path while a resend is re-checked as the other.
    """
    decided = _decided_crew_path.get()
    return decided if decided is not None else await _goes_to_crew(op, body)


async def _run_on_path(run: Callable[[], Awaitable[web.Response]], to_crew: bool) -> web.Response:
    token = _decided_crew_path.set(to_crew)
    try:
        return await run()
    finally:
        _decided_crew_path.reset(token)


async def _readmit(
    request: web.Request, op: str, body: dict[str, Any], *, to_crew: bool
) -> web.Response | None:
    """The refusal for a caller the route's caller gate now refuses, before a replay.

    A kept reply carries what the route read for the caller (a session's title). The
    caller can change between the two requests, such as gaining a channel mirror, so
    a replay passes the route's caller-side gate again, which also records the
    audience the reply is admitted under. When the first request went down the crew
    path (*to_crew*, read when it ran), the replay passes the switches and the crew
    caller gate that path runs instead, so turning a switch off after the first
    request refuses its resend as it would a new request. A refused replay carries
    no ``replay`` field, so the tool reports the first request's outcome as unknown.
    """
    # Deferred: the route modules import this one.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew_routes
    from kiro_crew.dashboard.handlers.session_control import _refusal

    caller_session_key = _read_session_key(request)
    if to_crew:
        switched_off = await crew_routes.refuse_if_switched_off(caller_session_key, op)
        if switched_off is not None:
            return switched_off
        try:
            await crew_routes.authorize_remote_dispatch(request, op)
        except crew_routes.CrewCallError as exc:
            return crew_routes._response(exc)
        return None
    deny = sc._deny_factory(caller_session_key=caller_session_key, operation=op, target="")
    # Warmed first, so the identity gate's enabled check reads no config on the loop.
    await sc.prewarm_enabled_check()
    state = request.app["state"]
    try:
        caller_key = sc.refuse_caller_identity(
            state, caller_session_key=caller_session_key, deny=deny
        )
        sc.refuse_caller_surface(state, caller_key=caller_key, deny=deny)
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return None


async def once(
    request: web.Request,
    op: str,
    run: Callable[[], Awaitable[web.Response]],
    *,
    readmit: Readmit | None = None,
) -> web.Response:
    """Answer *request* with :func:`run`'s reply, running it once per ``request_id``.

    *op* names the route, so a send and a create can never share a kept reply.
    A body that is not a JSON object, or carries no id, goes straight to *run*,
    which gives the route's own refusal or behaviour. *readmit* is the route's
    caller-side gate, run again before a kept reply is replayed; ``None`` is session
    control's (:func:`_readmit`).
    """
    try:
        body = await request.json()
    except Exception:
        return await run()
    if not isinstance(body, dict) or body.get(REQUEST_ID_FIELD) is None:
        return await run()
    request_id = body[REQUEST_ID_FIELD]
    if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id):
        return web.json_response(
            {
                "error": f"{REQUEST_ID_FIELD} must be 32 lowercase hex characters",
                "code": "invalid_request_id",
            },
            status=400,
        )
    key = (op, _read_session_key(request), request_id)
    fingerprint = _fingerprint(body)
    # Read before the table lookup: nothing may suspend between finding no kept
    # reply and keeping this one, or two first requests could both run.
    to_crew = await _goes_to_crew(op, body)
    _forget_expired(time.monotonic())
    kept = _kept.get(key)
    if kept is not None:
        if kept.fingerprint != fingerprint:
            return web.json_response(
                {
                    "error": f"this {REQUEST_ID_FIELD} was already used for a different request",
                    "code": "request_id_reused",
                },
                status=409,
            )
        logger.info("replay %s: answered a resend of %s from its first reply", op, key[2])
        # Shielded so a resend whose own client gives up cannot cancel the reply
        # every other resend of this id is waiting on.
        status, text = (
            kept.reply.result() if kept.reply.done() else await asyncio.shield(kept.reply)
        )
        if readmit is None:
            refused = await _readmit(request, op, body, to_crew=kept.to_crew)
        else:
            refused = await readmit(request, op, body)
        if refused is not None:
            return refused
        return _json_reply(*_stamped(status, text, request_id, REPLAY_REPLAYED, kept.attempt))
    if runtime_fabric_on():
        # At its own limit a caller gives up its ledger write that finished first: the one
        # kept reply that leaves inside its window.
        from kiro_crew.ledger_writes_fabric import make_room  # noqa: PLC0415

        make_room(_kept, key[1], MAX_KEPT_REPLIES_PER_CALLER)
    caller_kept = sum(1 for kept_key in _kept if kept_key[1] == key[1])
    if len(_kept) >= MAX_KEPT_REPLIES or caller_kept >= MAX_KEPT_REPLIES_PER_CALLER:
        logger.warning(
            "replay %s: replay table full (%d kept, %d for this caller); "
            "running %s without a kept reply",
            op,
            len(_kept),
            caller_kept,
            request_id,
        )
        response = await _run_on_path(run, to_crew)
        return _json_reply(
            *_stamped(response.status, response.text or "", request_id, REPLAY_UNSAVED)
        )
    kept = _Kept(
        fingerprint, asyncio.get_running_loop().create_future(), _attempt_of(body), to_crew
    )
    _kept[key] = kept
    try:
        response = await _run_on_path(run, to_crew)
    except BaseException:
        kept.reply.set_result((500, json.dumps(_FIRST_ATTEMPT_FAILED)))
        kept.finished_at = time.monotonic()
        raise
    status, text = response.status, response.text or ""
    if len(text) <= MAX_KEPT_REPLY_CHARS:
        kept.reply.set_result((status, text))
    else:
        kept.reply.set_result((409, json.dumps(_REPLY_TOO_LARGE)))
    kept.finished_at = time.monotonic()
    return _json_reply(*_stamped(status, text, request_id, REPLAY_FIRST))


# One seed per dispatched item, with the runtime fabric on (``dispatch_handover_fabric``):
# the gateway finishes a ``work_dispatch`` whose caller died, and the caller's own late
# steps are then told apart from new work. Off, each of these is main's route.


def before_create(state: Any, caller: str, body: dict[str, Any]) -> bool | None:
    """Whether the dispatching turn sends text the owner's crew did not write. Refuses MCP
    servers this gateway cannot give; off, ``mcp_servers`` is ignored."""
    if not runtime_fabric_on():
        return None
    from kiro_crew.dashboard import dispatch_handover_fabric as handover  # noqa: PLC0415

    return handover.before_create(state, caller, body)


def create_asks(body: dict[str, Any]) -> dict[str, Any]:
    """What a create asks for besides the route's own fields: nothing off."""
    if not runtime_fabric_on():
        return {}
    from kiro_crew.dashboard import dispatch_handover_fabric as handover  # noqa: PLC0415

    return handover.create_asks(body)


def create_ended(request: web.Request, state: Any, result: Any) -> None:
    """A create that opened no session (*result* is empty) gives its rate place back."""
    if runtime_fabric_on() and not result:
        from kiro_crew.dashboard import dispatch_handover_fabric as handover  # noqa: PLC0415

        handover.give_back(request, state)


async def noted(
    request: web.Request,
    state: Any,
    body: dict[str, Any],
    result: dict[str, Any],
    outside: bool | None,
    backend: str | None,
) -> dict[str, Any]:
    """*result*, with what its caller must hear about the hand-over; off, as it is."""
    if not runtime_fabric_on():
        return result
    from kiro_crew.dashboard import dispatch_handover_fabric as handover  # noqa: PLC0415

    return await handover.noted(request, state, body, result, outside, backend)


def delivery(body: dict[str, Any]) -> Callable[..., Awaitable[dict[str, Any]]]:
    """What delivers the send *body*: ``send_to_target``, or the one seed of its item."""
    from kiro_crew.dashboard import session_control as sc  # noqa: PLC0415 -- it is a facade

    if runtime_fabric_on() and body.get("ledger_item_id"):
        from kiro_crew.dashboard import dispatch_handover_fabric as handover  # noqa: PLC0415

        return handover.own_seed(str(body["ledger_item_id"]))
    return sc.send_to_target


def answered(result: dict[str, Any], handback: Any) -> Any:
    """*handback*, unless the send delivered nothing because its seed was sent already."""
    if runtime_fabric_on() and result.get("already_sent"):
        return None
    return handback
