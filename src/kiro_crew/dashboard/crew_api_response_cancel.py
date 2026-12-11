"""``POST /v1/responses/{response_id}/cancel``: stop a turn ``POST /v1/responses`` runs.

What this route serves:

* The machine owner, and an app credential of local authorization whose scope the
  route's row in ``crew_api_scopes`` admits (``responses:write``). Each stops only
  its own turns: the owner the owner's, an app the turns its own grant started. Any
  other turn is an id nobody has, ``404 not_found``, and is not stopped. A Shared
  Crew teammate and an internal caller get ``403 owner_only`` before anything is
  read or stopped.
* A turn still running is stopped as a caller that left stops it
  (``stop_slot_turn``), and the answer waits until the request that runs the turn
  has kept it. The answer is then the turn's ``Response`` as a read gives it:
  ``cancelled`` when the stop cut the turn short, or the state the turn reached when
  it ended by itself first.
* A turn that had ended answers its ``Response`` unchanged, so a second call
  answers as the first did.
* Once the stop returns, the wait for the turn's record lasts at most the engine's
  cancel-acknowledgement budget (``agent.soft_stop_budget_secs``, 10 seconds unless
  set). A turn not kept by then answers ``in_progress``: the stop was sent, and the
  caller reads the turn again.
* An id that names no kept or running turn is ``404 not_found``. A turn that is
  not kept (its request or its reply is too large) is one of those, running or
  not.
* A tool approval the running turn waits on is refused in the step that starts the
  stop and reads ``expired`` with reason ``turn_cancelled``
  (``crew_api_approvals.stop_turn_refusing_its_approvals``). A turn that runs in a
  conversation is told of each refusal in that same step, so its event stream
  holds ``approval.requested``, also for a prompt the turn had not announced yet,
  and then ``approval.decided`` with ``turn_cancelled``. The dashboard's Stop is not changed: an approval it
  ends reads ``denied``.

``Idempotency-Key`` is accepted and not used: a repeated call changes nothing. The
request's body is not read.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.chat_handlers import (
    _cancel_target,
    _compaction_in_flight,
    stop_slot_turn,
)
from kiro_crew.dashboard.crew_api_app_turn import grant_of
from kiro_crew.dashboard.crew_api_approvals import stop_turn_refusing_its_approvals
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_conversations import caller_of, refused
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_reads import _find, _missing, _unreadable, _Unreadable
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY, ResponseStore, belongs_to
from kiro_crew.dashboard.turn_dispatch import native_cancel_ack_timeout_secs

logger = logging.getLogger(__name__)

CANCEL_PATH: Final = "/v1/responses/{response_id}/cancel"


def _response(found: dict[str, Any]) -> dict[str, Any]:
    response: dict[str, Any] = found["response"]
    return response


async def _cancel(request: web.Request) -> web.Response:
    operation = OWNER_ONLY_PUBLIC_ROUTES[CANCEL_PATH]
    denied = await refused(request, operation)
    if denied is not None:
        return denied
    caller = caller_of(request)
    store: ResponseStore = request.app[STORE_KEY]
    running = store.live.get(request.match_info["response_id"])
    # Another caller's turn is absent to this route, as it is to the read below. The
    # owner stops a grant's turn by pausing or revoking the grant, or from the
    # dashboard.
    if running is not None and belongs_to(running, caller.grant):
        state = request.app["state"]
        slot = running["slot"]
        stream = running["stream"]
        await stop_turn_refusing_its_approvals(
            state,
            request,
            slot.key,
            functools.partial(stop_slot_turn, state, slot, source="crew_api", escalate=False),
            # The turn's conversation stream is told of each prompt in that same step.
            refused=stream.ended_by_cancel if stream is not None else None,
        )
        # ``wait`` leaves the turn's own future alone when the time is up or this
        # request is cancelled.
        await asyncio.wait({running["ended"]}, timeout=native_cancel_ack_timeout_secs())
    try:
        built = await _find(request, operation, _response, caller=caller)
    except _Unreadable:
        return _unreadable(request)
    if built is None:
        return _missing(request)
    return web.json_response(built)


async def _stop_grant_turn(state: Any, slot: Any) -> dict[str, Any]:
    """Stop the turn on *slot* of a grant that ended or was paused.

    The stop is the cooperative one, except while the turn's session is compacting:
    a cooperative stop is declined then, so this one is forced, as the owner's second
    press is. It cancels the compaction and restarts that one request's session, whose
    agent then keeps only a recent excerpt of the conversation, as after that press.
    """
    compacting = _compaction_in_flight(state, _cancel_target(slot))
    return await stop_slot_turn(
        state, slot, source="crew_api", force=compacting, escalate=compacting
    )


async def stop_turns_of_grant(request: web.Request, grant_id: str) -> int:
    """Stop every running turn whose session belongs to local grant *grant_id*.

    Each is stopped by :func:`_stop_grant_turn`, and a tool approval it waits on is
    refused in the step that starts the stop and cannot be allowed afterwards. A
    stop that raises is logged and the next turn is stopped all the same. The wait
    for all of them to be kept is one cancel-acknowledgement budget. Returns how
    many were running.

    The owner's revoke route calls this with the grant it revoked. The routes where a
    grant ends another way call :func:`stop_turns_of_ended_grants`.
    """
    store: ResponseStore | None = request.app.get(STORE_KEY)
    if store is None:
        return 0
    state = request.app["state"]
    running = [entry for entry in list(store.live.values()) if belongs_to(entry, grant_id)]
    for entry in running:
        slot = entry["slot"]
        stream = entry["stream"]
        try:
            await stop_turn_refusing_its_approvals(
                state,
                request,
                slot.key,
                functools.partial(_stop_grant_turn, state, slot),
                refused=stream.ended_by_cancel if stream is not None else None,
            )
        except Exception:  # noqa: BLE001 - one turn's failed stop must not skip the others
            logger.warning("could not stop a turn of a revoked local grant", exc_info=True)
    if running:
        await asyncio.wait(
            {entry["ended"] for entry in running}, timeout=native_cancel_ack_timeout_secs()
        )
    return len(running)


async def stop_turns_of_ended_grants(request: web.Request) -> int:
    """Stop the running turns of every local grant that does not work now.

    For the routes where a grant ends without the owner's revoke: the app gives it up
    (``POST /oauth/revoke``), or the store revokes it because an authorization code
    or a rotated-out refresh token came back (``POST /oauth/token``). Those calls do
    not say which grant ended, so each running turn's grant is asked for again
    (``LocalAuthorization.works_now``). Returns how many turns were running under an
    ended grant.
    """
    store: ResponseStore | None = request.app.get(STORE_KEY)
    if store is None:
        return 0
    running = {grant_of(entry["slot"]) for entry in list(store.live.values())} - {""}
    if not running:
        return 0
    from kiro_crew.dashboard import local_authorization

    def ended() -> list[str]:
        grants = local_authorization.gateway_local_authorization()
        return [grant_id for grant_id in sorted(running) if not grants.works_now(grant_id)]

    stopped = 0
    # Off the loop: one read of the grant record.
    for grant_id in await asyncio.to_thread(ended):
        stopped += await stop_turns_of_grant(request, grant_id)
    return stopped


#: POST /v1/responses/{response_id}/cancel. Served by the owner gate, which judges an
#: app credential by the route's scope row, then by the handler's own caller check.
api_response_cancel = owner_route(
    _cancel, OWNER_ONLY_PUBLIC_ROUTES[CANCEL_PATH], app_route=("POST", CANCEL_PATH)
)
