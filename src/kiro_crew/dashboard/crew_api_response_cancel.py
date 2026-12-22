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
from collections.abc import Awaitable, Callable
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.chat_handlers import (
    _cancel_target,
    _compaction_in_flight,
    stop_slot_turn,
)
from kiro_crew.dashboard.crew_api_app_turn import grant_of
from kiro_crew.dashboard.crew_api_approvals import (
    _file_step,
    gateway_approval_index,
    stop_turn_refusing_its_approvals,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_conversations import caller_of, refused
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_reads import _find, _missing, _unreadable, _Unreadable
from kiro_crew.dashboard.crew_api_response_records import (
    STOP_ASKED,
    STORE_KEY,
    ResponseStore,
    belongs_to,
    entry_task,
)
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
        # Read by a turn between its attempts: a ``json_schema`` turn starts no more
        # attempt once a stop was asked for (``crew_api_responses._answer_turn``).
        running[STOP_ASKED] = True
        state = request.app["state"]
        slot = running["slot"]
        await _stop_entry(
            state,
            request,
            running,
            functools.partial(stop_slot_turn, state, slot, source="crew_api", escalate=False),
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


async def _stop_entry(
    state: Any,
    request: web.Request | None,
    entry: dict[str, Any],
    stop: Callable[[], Awaitable[Any]],
) -> None:
    """Stop only the entry's turn, never a successor in its shared chat slot.

    A turn in a chat's session is stopped while it holds that session (``entry_task``),
    through its own recoveries; a later turn there, the owner's included, is left alone.
    """
    if "turn" in entry:
        task = entry_task(entry)
        if task is None or task.done():
            return
        # The first approval-index read can yield. Load before checking identity;
        # the stop helper's cached load then cannot hand the slot to another turn.
        loaded = await _file_step(gateway_approval_index(state).load, "read")
        task = entry_task(entry)
        if task is None or task.done():
            return
        if not loaded:
            # Match the approval helper's unreadable-record path: only send Stop.
            await stop()
            return
    # A request's own session and a wake's run no other turn: stopped whatever task
    # holds them, a recovery's included.
    stream = entry["stream"]
    await stop_turn_refusing_its_approvals(
        state,
        request,
        entry["slot"].key,
        stop,
        refused=stream.ended_by_cancel if stream is not None else None,
    )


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


def _running(state: Any, store: ResponseStore | None) -> list[dict[str, Any]]:
    """Snapshot response turns, wake turns and current turns in grant-owned chats.

    A chat successor replaces its stale response entry. Its lineage pins the sweep
    to this turn, and an entry that already covers it keeps its stream callback.
    """
    from kiro_crew.dashboard.crew_api_bot_wake import running_entries
    from kiro_crew.dashboard.crew_api_work_chat_terms import SLOT_PREFIX

    entries = [*(store.live.values() if store is not None else ()), *running_entries(state)]
    for slot in getattr(state, "_slots", {}).values():
        if not slot.key.startswith(SLOT_PREFIX) or not grant_of(slot):
            continue
        task = slot.task
        if task is None or task.done():
            continue
        if any(entry["slot"] is slot and entry_task(entry) is task for entry in entries):
            continue
        entries = [entry for entry in entries if entry["slot"] is not slot]
        entries.append(
            {
                "slot": slot,
                "turn": slot._turn_lineage_generation(),
                "ended": task,
                "stream": None,
            }
        )
    return entries


async def stop_turns_of_grant(request: web.Request, grant_id: str) -> int:
    """Stop every running turn whose session belongs to local grant *grant_id*.

    This includes later turns in chats the app opened, whoever typed the message.
    Each is stopped by :func:`_stop_grant_turn`, and a tool approval it waits on is
    refused in the step that starts the stop and cannot be allowed afterwards. A
    stop that raises is logged and the next turn is stopped all the same. The wait
    for all of them to be kept is one cancel-acknowledgement budget. Returns how
    many were running.

    The grant's running workflow runs are cancelled too
    (``crew_api_workflows.cancel_runs_of_grant``) and counted with its turns.

    The owner's revoke route calls this with the grant it revoked. The routes where a
    grant ends another way call :func:`stop_turns_of_ended_grants`.
    """
    from kiro_crew.dashboard.crew_api_workflows import cancel_runs_of_grant, settle

    state = request.app.get("state")
    # Every run is told to stop first and the turns stop next; only then is there a wait.
    stopped, ending = await cancel_runs_of_grant(state, grant_id)
    store: ResponseStore | None = request.app.get(STORE_KEY)
    stopped += await _stop_turns_of_grant(state, store, grant_id, request)
    await settle(ending)
    return stopped


async def _stop_turns_of_grant(
    state: Any,
    store: ResponseStore | None,
    grant_id: str,
    request: web.Request | None = None,
    entries: list[dict[str, Any]] | None = None,
) -> int:
    """Stop *grant_id*'s running turns: those in *entries* when given (the sweep's
    snapshot), else every one live now."""
    pool = _running(state, store) if entries is None else entries
    running = [entry for entry in pool if belongs_to(entry, grant_id)]
    # Every turn is marked before any stop is awaited: a turn whose attempt ends while
    # another's stop runs must not start a retry that admission then refuses.
    for entry in running:
        entry[STOP_ASKED] = True
    for entry in running:
        slot = entry["slot"]
        try:
            await _stop_entry(
                state, request, entry, functools.partial(_stop_grant_turn, state, slot)
            )
        except Exception:  # noqa: BLE001 - one turn's failed stop must not skip the others
            logger.warning("could not stop a turn of a revoked local grant", exc_info=True)
    if running:
        await asyncio.wait(
            {entry["ended"] for entry in running}, timeout=native_cancel_ack_timeout_secs()
        )
    return len(running)


async def stop_turns_of_ended_grants(request: web.Request) -> int:
    """Request wrapper for the gateway's ended-grant sweep."""
    return await stop_ended_grant_turns(request.app.get("state"), request)


async def stop_ended_grant_turns(state: Any, request: web.Request | None = None) -> int:
    """Stop the running turns of every local grant that does not work now.

    For the routes where a grant ends without the owner's revoke: the app gives it up
    (``POST /oauth/revoke``), or the store revokes it because an authorization code
    or a rotated-out refresh token came back (``POST /oauth/token``). Those calls do
    not say which grant ended, so each running turn's grant is asked for again
    (``LocalAuthorization._working_grant``). An installed grant must also be active,
    its App admitted now, and keep a scope the owner approves (:func:`_withdrawn`).
    Local grants keep the ``works_now`` check unchanged.
    Returns how many turns were running under an ended grant. Background app updates
    use the same gateway store without an HTTP request; their approval refusals are
    attributed to Unknown.

    The turns include successors in grant-owned chats, with or without response entries.
    The turns stopped are those live when the sweep starts, before it reads the
    grants: every one of them that belongs to an ended grant is stopped, however
    slowly an earlier one acknowledges its cancel. A turn registered later is not in
    that snapshot. If its grant ended, its own admission refuses it: the turn's task
    asks ``bots_a_turn_may_run`` after it is registered (``runs_listed_bot``), and a
    grant that is not active or whose App is off runs no Bot. If its App was enabled
    again meanwhile, it runs under the resumed grant and this sweep leaves it alone.
    """
    from kiro_crew.dashboard.crew_api_workflows import (
        cancel_runs_of_grant,
        running_grants,
        settle,
    )

    store: ResponseStore | None = getattr(state, "_crew_api_response_store", None)
    snapshot = _running(state, store)
    # A grant's running workflow runs end with it, as its turns do.
    running = ({grant_of(entry["slot"]) for entry in snapshot} | running_grants(state)) - {""}
    if not running:
        return 0
    from kiro_crew.dashboard import local_authorization

    def ended() -> list[str]:
        grants = local_authorization.gateway_local_authorization()
        ended_ids = []
        for grant_id in sorted(running):
            grant = grants._working_grant(grant_id)
            if grant is None or (
                grant.get("kind") == local_authorization.KIND_INSTALLED
                and (
                    grant["status"] != local_authorization.ACTIVE
                    or local_authorization._app_off(grant)
                    or _withdrawn(grant)
                )
            ):
                ended_ids.append(grant_id)
        return ended_ids

    stopped = 0
    # Off the loop: one read of the grant record.
    ending: set[asyncio.Future[Any]] = set()
    for grant_id in await asyncio.to_thread(ended):
        count, futures = await cancel_runs_of_grant(state, grant_id)
        stopped += count
        ending |= futures
        stopped += await _stop_turns_of_grant(state, store, grant_id, request, snapshot)
    await settle(ending)
    return stopped


def _withdrawn(grant: dict[str, Any]) -> bool:
    """Whether the owner's approval, read and settled now, keeps none of installed
    *grant*'s stored scopes: the grant a narrowing write that failed left active.
    Never while the approval cannot be told (``crew_api_grant.settled_scopes``)."""
    # Deferred: the apps package imports dashboard modules.
    from kiro_crew.apps.crew_api_grant import settled_scopes

    approved = settled_scopes(str(grant.get("app", "")))
    try:
        return approved is not None and not set(grant.get("scopes", ())) & set(approved)
    except TypeError:  # a damaged stored record withdraws nothing
        return False


async def stop_ended_grant_turns_after(
    state: Any, change: str, request: web.Request | None = None
) -> None:
    """:func:`stop_ended_grant_turns` after a committed *change* that turned an App off
    outside the disable route (a trust revoke, the blanket-trust sweep, the session
    approval reconcile). *request* is the owner's, when one made the change, so a
    refused approval names them. Never raises: the change is already committed."""
    try:
        await stop_ended_grant_turns(state, request)
    except Exception as exc:  # noqa: BLE001 - the change is already committed
        logger.warning("%s: could not stop ended Crew API turns (%s)", change, type(exc).__name__)


#: POST /v1/responses/{response_id}/cancel. Served by the owner gate, which judges an
#: app credential by the route's scope row, then by the handler's own caller check.
api_response_cancel = owner_route(
    _cancel, OWNER_ONLY_PUBLIC_ROUTES[CANCEL_PATH], app_route=("POST", CANCEL_PATH)
)
