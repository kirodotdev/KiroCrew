"""``/api/shared-crew/capacity``, ``/api/shared-crew/work`` and work cancellation.

Read and write access follows the existing dashboard auth: these handlers run
behind ``token_auth_middleware`` like every other ``/api`` route, and the owner
and every admitted Shared Crew teammate have equal rights. These routes refuse:
a dashboard session that is neither, on the work list and on work cancellation
(403 ``owner_only``, as ``/api/chat/slots/{slot}/stop`` does; 401
``stale_session_reauth`` for a bootstrap session from before an owner id was
set); an app token that cancels work or lists another session's work (403
``app_token_not_allowed``); Start now is the machine owner's alone, teammates
included. Cancellation is compare-and-set on the record's ``revision``; a stale
or illegal request answers 409 with the server's ``current`` record.

Shapes:

``GET /api/shared-crew/capacity``
    ``CapacityResponse.to_dict()`` for the viewer's principal, plus
    ``effective`` (every enforced limit with ``auto`` resolved), ``containment``
    (``ContainmentReport.to_dict()``) and ``fairness`` (algorithm, quantum and
    the starvation bound).
``GET /api/shared-crew/work?session_key=<key>``
    ``{"items": [AcceptedWork.to_public_dict(), ...]}`` for that session, or for
    the viewer's own work when ``session_key`` is absent. The key may be the
    session key or the dashboard tab's slot key (what the chat holds): a slot
    key is read as the session its turns run on. 403 ``owner_only`` for a
    dashboard session that is neither the owner's nor a teammate's (401
    ``stale_session_reauth`` for a bootstrap session from before an owner id was
    set).
``POST /api/shared-crew/work/{work_id}/cancel`` ``{"expected_revision": int}``
    200 with the next public record; 404 ``not_found``; 409 ``stale_revision``
    or ``invalid_transition`` with ``current``; 403 ``owner_only`` for a dashboard
    session that is neither the owner's nor a teammate's (401
    ``stale_session_reauth`` for a bootstrap session from before an owner id was
    set), before the body or the work id is read.
``POST /api/chat/slots/{slot}/start-now`` ``{work_id}``
    The machine owner starts the tab's queued chat turn ahead of fair admission
    (``admission_start_now``). 200 ``{"started", "forced", "work", ...}``, also
    for a turn already admitted; 409 ``not_queued``; 429 ``start_now_limit``;
    503 ``memory_floor``; 500 ``runtime_error``; 403 ``owner_only`` for any non-owner
    and ``app_token_not_allowed`` for an app token; 404 ``slot_not_found``. The
    path is in ``teammate_access.START_NOW_PATHS``.
"""

from __future__ import annotations

import dataclasses
import logging
import re
from typing import Any

from aiohttp import web

from kiro_crew.config.sections_shared_crew import NO_CREW_LIMIT
from kiro_crew.shared_crew import admission_gate, admission_start_now
from kiro_crew.shared_crew.admission import (
    InvalidTransition,
    ReasonCode,
    StaleRevision,
    error_body,
    http_status,
)
from kiro_crew.shared_crew.admission_gate import coded_json_response
from kiro_crew.shared_crew.contracts import ActionOutcome, ActionType
from kiro_crew.shared_crew.scheduler import DEFAULT_QUANTUM

logger = logging.getLogger(__name__)
_WORK_ID = re.compile(r"w_[0-9a-f]{32}")  # new_work_id()'s shape

CAPACITY_PATH = "/api/shared-crew/capacity"
WORK_PATH = "/api/shared-crew/work"
CANCEL_PATH = "/api/shared-crew/work/{work_id}/cancel"
START_NOW_PATH = "/api/chat/slots/{slot}/start-now"
_START_NOW_ERRORS = admission_start_now.START_NOW_ERRORS

FAIRNESS_DESCRIPTION: dict[str, Any] = {
    "algorithm": "deficit_round_robin",
    "quantum": DEFAULT_QUANTUM,
    "max_weight": 1,
    "within_session": "fifo",
    "starvation_bound": (
        "a continuously eligible principal is admitted within (P - 1) * (quantum + "
        "max_weight - 1) admissions of others, P = principals with eligible queued work"
    ),
}


async def api_capacity(request: web.Request) -> web.Response:
    service = await admission_gate.current_service()
    # Durable work a restart left is reconciled before capacity is read, so a
    # runtime still alive is counted rather than reported as free.
    await service.ensure_ready()
    budget = admission_gate.actor_budget(request)
    body = service.capacity(budget).to_dict()
    body["start_now"] = admission_start_now.forced_in_use(service)  # read with the counts
    # Only a set Crew limit is shared, so only then can a forced turn delay someone else's.
    body["crew_concurrency_set"] = service.limits.crew_active < NO_CREW_LIMIT
    body["effective"] = service.limits.to_dict()
    report = await service.containment_report() if service.enabled else None
    body["containment"] = None if report is None else report.to_dict()
    body["fairness"] = FAIRNESS_DESCRIPTION
    return web.json_response(body)


def work_session_keys(state: Any, key: str) -> list[str]:
    """The stored session keys a work-list *key* names: itself, plus a slot's session.

    Chat work is keyed by the session its turns run on (``dashboard:<slot>``,
    or a channel key for a channel-born tab) while the chat addresses the tab
    by its slot key. Reads in-memory state only.
    """
    from kiro_crew.dashboard.chat_utils import _history_key_for, effective_session_key

    keys = [key]
    slots = getattr(state, "_slots", None)
    slot = slots.get(key) if isinstance(slots, dict) else None
    if slot is not None:
        keys.append(effective_session_key(slot))
    elif ":" not in key:
        keys.append(_history_key_for(key))
    return list(dict.fromkeys(k for k in keys if k))


def _app_refusal(request: web.Request) -> web.Response | None:
    """An app token may not read or cancel other sessions' work.

    The app-ownership checks that guard ``/stop`` and ``/interrupt`` are not on
    these routes, so an app caller gets only its own work list and no cancellation.
    """
    if not request.get("app"):
        return None
    return web.json_response(
        {"error": "apps cannot use this route", "code": "app_token_not_allowed"}, status=403
    )


async def _person_refusal(request: web.Request, operation: str) -> web.Response | None:
    """Refuse a dashboard session that is neither the owner's nor a teammate's.

    A messaging allow-list link holds such a session.
    ``/api/chat/slots/{slot}/stop`` refuses it (``slot_ownership``), so these
    routes do too: the list names work ids and revisions, which is all a cancel
    needs. App and internal callers pass untouched; :func:`_app_refusal` judges
    the app.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    return await require_owner_for_dashboard_caller(request, operation)


async def api_work(request: web.Request) -> web.Response:
    session_key = request.query.get("session_key") or None
    if session_key is not None and (denied := _app_refusal(request)) is not None:
        return denied
    if (denied := await _person_refusal(request, "shared_crew.work_list")) is not None:
        return denied
    service = await admission_gate.current_service()
    if session_key is not None and len(session_key) > 512:
        return web.json_response(
            {"error": "session_key too long", "code": "invalid_filter"}, status=400
        )
    if session_key is None:
        items = await service.list_work(budget_key=admission_gate.actor_budget(request))
    else:
        found: dict[str, Any] = {}
        for key in work_session_keys(request.app.get("state"), session_key):
            for work in await service.list_work(session_key=key):
                found.setdefault(work.work_id, work)
        items = sorted(found.values(), key=lambda w: (w.accepted_at, w.work_id))
    return web.json_response({"items": [w.to_public_dict() for w in items]})


async def api_work_cancel(request: web.Request) -> web.Response:
    if (denied := _app_refusal(request)) is not None:
        return denied
    if (denied := await _person_refusal(request, "shared_crew.work_cancel")) is not None:
        return denied
    service = await admission_gate.current_service()
    work_id = request.match_info.get("work_id", "")
    try:
        body = await request.json()
    except Exception:
        body = None
    expected = body.get("expected_revision") if isinstance(body, dict) else None
    if not isinstance(expected, int) or isinstance(expected, bool):
        return web.json_response(
            {"error": "expected_revision must be an integer", "code": "invalid_request"},
            status=400,
        )
    try:
        work = await service.cancel(work_id, expected_revision=expected)
    except KeyError:
        reason = ReasonCode.NOT_FOUND
        return coded_json_response(error_body(reason, "no such work"), status=http_status(reason))
    except (StaleRevision, InvalidTransition) as exc:
        reason = (
            ReasonCode.STALE_REVISION
            if isinstance(exc, StaleRevision)
            else ReasonCode.INVALID_TRANSITION
        )
        current = await service.current_work(work_id)
        _audit_cancel(request, work_id, current, ActionOutcome.CONFLICT)
        return coded_json_response(
            error_body(reason, str(exc), current=current), status=http_status(reason)
        )
    _audit_cancel(request, work_id, work, ActionOutcome.APPLIED)
    return web.json_response(work.to_public_dict())


def _audit_cancel(request: web.Request, work_id: str, work: Any, outcome: ActionOutcome) -> None:
    """Record a cancellation attempt on the Shared Crew audit trail. Never raises."""
    try:
        from kiro_crew.shared_crew.audit import schedule_action_audit
        from kiro_crew.shared_crew.identity import actor_of

        schedule_action_audit(
            ActionType.CANCEL,
            session_key=str(getattr(work, "session_key", "") or ""),
            initiator=actor_of(request),
            outcome=outcome,
            target=work_id,
        )
    except Exception:
        logger.debug("shared crew cancel audit failed", exc_info=True)


def _slot_of(request: web.Request) -> Any:
    slots = getattr(request.app.get("state"), "_slots", None)
    return slots.get(request.match_info.get("slot", "")) if isinstance(slots, dict) else None


def _record_start_now(request: web.Request, refusal: str = "", **kw: Any) -> None:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.shared_crew.contracts import Principal
    from kiro_crew.shared_crew.identity import INTERNAL_COMPONENT, actor_of, app_principal

    if "session_key" not in kw:  # a refusal before the handler still names its tab
        slot = _slot_of(request)
        kw["session_key"] = effective_session_key(slot) if slot is not None else ""
    actor, app = actor_of(request), str(request.get("app") or "")
    if actor.principal.is_unknown and (app or request.get("internal_auth") is True):
        who = app_principal(app) if app else Principal.system(INTERNAL_COMPONENT)
        actor = dataclasses.replace(actor, principal=who)
    caller = admission_start_now.caller_of(request)
    admission_start_now.record_attempt(actor=actor, caller=caller, refusal=refusal, **kw)


def record_checkpoint_refusal(request: web.Request) -> bool:
    """Record a Start now request a gate refused before the handler; True if it was one."""
    resource = getattr(getattr(request.match_info, "route", None), "resource", None)
    if request.method != "POST" or getattr(resource, "canonical", "") != START_NOW_PATH:
        return False
    sn = admission_start_now
    app_caller = sn.caller_of(request) == sn.CALLER_APP
    _record_start_now(request, sn.REASON_APP_TOKEN if app_caller else sn.REASON_OWNER_ONLY)
    return True


async def api_slot_start_now(request: web.Request) -> web.Response:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers import _shared
    from kiro_crew.dashboard.slot_ownership import slot_not_found
    from kiro_crew.shared_crew.admission_entry import startable_work_id

    if request.get("app"):
        _record_start_now(request, admission_start_now.REASON_APP_TOKEN)
        return web.json_response(
            {"error": "apps cannot use this route", "code": "app_token_not_allowed"}, status=403
        )
    if request.get("internal_auth") is True:
        _record_start_now(request, admission_start_now.REASON_OWNER_ONLY)
        return web.json_response(
            {"error": "owner authorization required", "code": "owner_only"}, status=403
        )
    denied = await _shared.require_owner_dashboard_request(request, "shared_crew.start_now")
    if denied is not None:
        _record_start_now(request, admission_start_now.REASON_OWNER_ONLY)
        return denied
    slot = _slot_of(request)
    if slot is None:
        outcome = admission_start_now.StartNowOutcome(
            False, reason=ReasonCode.NOT_QUEUED, detail=dict(admission_start_now.SLOT_NOT_FOUND)
        )
        _record_start_now(request, outcome=outcome)
        return slot_not_found()
    try:  # the client names the turn it showed, so a stale retry cannot force its successor
        named = (await request.json()).get("work_id")
    except Exception:  # noqa: BLE001 -- a body that is no JSON object names no turn
        named = None
    target = named if isinstance(named, str) and _WORK_ID.fullmatch(named) else ""
    work_id = startable_work_id(slot, target)

    def record(outcome: admission_start_now.StartNowOutcome) -> None:
        session_key = outcome.work.session_key if outcome.work else effective_session_key(slot)
        _record_start_now(request, session_key=session_key, target=target, outcome=outcome)

    try:
        service = await admission_gate.current_service()
    except Exception:  # noqa: BLE001 -- a service that cannot load is a failed attempt
        logger.warning("shared crew: start now could not load admission", exc_info=True)
        outcome = admission_start_now.StartNowOutcome(False, reason=ReasonCode.RUNTIME_ERROR)
    else:
        outcome = await admission_start_now.start_now(service, work_id, record=record)
    if not outcome.recorded:
        record(outcome)
    usage = outcome.start_now_usage()
    if outcome.started:
        return web.json_response(admission_start_now.outcome_body(outcome)[0])
    reason = outcome.reason if outcome.reason in _START_NOW_ERRORS else ReasonCode.NOT_QUEUED
    error, status = _START_NOW_ERRORS[reason]
    if reason is ReasonCode.MEMORY_FLOOR and outcome.detail.get("memory") == "unreadable":
        error = "the host memory reading is unavailable"
    if reason is ReasonCode.START_NOW_LIMIT:
        return web.json_response(
            {"error": error, "code": "start_now_limit", "start_now": usage}, status=429
        )
    return web.json_response({"error": error, "code": reason.value}, status=status)


def register(app: web.Application) -> None:
    """Register the Shared Crew admission routes on *app* (wired by integration)."""
    app.router.add_get(CAPACITY_PATH, api_capacity)
    app.router.add_get(WORK_PATH, api_work)
    app.router.add_post(CANCEL_PATH, api_work_cancel)
    app.router.add_post(START_NOW_PATH, api_slot_start_now)


__all__ = [
    "CANCEL_PATH",
    "CAPACITY_PATH",
    "START_NOW_PATH",
    "WORK_PATH",
    "register",
    "work_session_keys",
]
