"""``/v1/crew/schedules``: list, create, change, delete and run the caller's schedules.

A schedule is one job in the gateway's cron store (``state.crons``), the store the
Schedule page shows; this module adds no scheduler. The job's ``created_by`` is the
caller's tag (``crew_api_schedule_runs.owner_tag``), written by the gateway from the
verified credential and never from a body, and its id is the job's with ``sch_`` in
front. Each run is a Crew API turn for that caller (``crew_api_schedule_runs.fire``).

Who may call:

* The machine owner, and an app credential whose grant holds the entitlement
  ``schedules.manage`` and the scope ``schedules:manage`` (``owner_route`` judges the
  credential by the route's row in ``crew_api_scopes.ROUTES``, entitlement first).
* Each caller sees and changes only its own: an app the schedules of its grant, the
  owner the ones the owner made here. Any other id, a job the Schedule page made
  included, is ``404 not_found``, as an id no job has. The owner pauses or deletes an
  app's schedule on the Schedule page.
* ``model`` follows ``POST /v1/responses``: an app names a Bot its grant may run a turn
  with (``bots:chat``; else ``403 insufficient_scope``, and ``404 model_not_found`` for
  any other name), the owner any model ``GET /v1/models`` lists. Judged again at every
  run.
* An app's grant keeps at most :data:`GRANT_SCHEDULES_MAX` schedules; past it the create
  is ``403 schedule_limit_reached`` and writes nothing. A proposal: it bounds the turns
  an app can start unattended while per-grant quota is not built. The owner has none.

``POST`` of a schedule and of a run honour ``Idempotency-Key``
(``crew_api_idempotency``). A run's key is on disk before the run is claimed
(``keep_first``), so one key starts at most one run, a restart included. A revoke of the
grant deletes its schedules (:func:`remove_grant_schedules`).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Final

from aiohttp import web

from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.removed_runs import end_removed_runs
from kiro_crew.cron_service.schedule import (
    compute_next_run_ts,
    is_valid_timezone,
    never_fires,
    pin_random_cron_fields,
    validate_cron_expr,
)
from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_auth import (
    OWNER_ONLY_PUBLIC_ROUTES,
    refused_again,
    route_refusal_now,
)
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, WORKSPACE_FIELD, Caller
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_models import usable_models_off_loop
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_records import MAX_REQUEST_BYTES, request_bytes
from kiro_crew.dashboard.crew_api_responses import Refusal, parse_request
from kiro_crew.dashboard.crew_api_schedule_runs import (
    ScheduleRuns,
    new_response_id,
    owner_tag,
    readable_run,
    runs_of,
)
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, LAST_CHECK_KEY
from kiro_crew.dashboard.crew_api_stream_pool import stream_ask
from kiro_crew.host_timezone import is_local_timezone
from kiro_crew.shared_crew.admission_entry import run_initiator
from kiro_crew.validation import MAX_CRON_MESSAGE

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/schedules"
ITEM_PATH: Final = "/v1/crew/schedules/{schedule_id}"
RUN_PATH: Final = "/v1/crew/schedules/{schedule_id}/run"

CREATE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
UPDATE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[ITEM_PATH]
RUN_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[RUN_PATH]
#: ``OWNER_ONLY_PUBLIC_ROUTES`` names a path once, so these have their own names.
LIST_OPERATION: Final = "crew_api.schedules.list"
DELETE_OPERATION: Final = "crew_api.schedules.delete"

ID_PREFIX: Final = "sch_"
#: The most schedules one app's grant keeps. A proposal with no measured data behind
#: it: what it guards is unattended turns while per-grant quota is not built.
GRANT_SCHEDULES_MAX: Final = 20
#: The contract's ``ScheduleSpec`` minimum interval, the cron store's own.
EVERY_SECS_MIN: Final = 60
CREATE_FIELDS: Final = frozenset({"name", "model", "message", "schedule", "conversation"})
UPDATE_FIELDS: Final = frozenset({"name", "message", "schedule", "status"})
SPEC_FIELDS: Final = frozenset({"every_secs", "cron", "at", "timezone"})
STATUSES: Final = ("active", "paused")
#: A body holds a message no larger than a turn's input, its other fields and the
#: JSON around them, each character at most a 12-byte escape.
BODY_MAX: Final = MAX_REQUEST_BYTES * 12 + 64 * 1024
#: A message's JSON-escaped length at most: 56 KiB under the 256 KiB idempotency
#: record (``crew_api_idempotency.MAX_BODY_BYTES``) leaves room for the rest of the
#: schedule the create answers. A proposal in the contract.
MESSAGE_JSON_MAX: Final = 200 * 1024


class _Bad(Exception):
    """A body the contract does not allow; ``param`` names the field."""

    def __init__(self, message: str, param: str = "") -> None:
        super().__init__(message)
        self.param = param


@dataclass(frozen=True)
class _Who:
    """The caller: the machine owner (``grant_id`` ``None``) or an app's grant."""

    grant_id: str | None
    credential: Any = None

    @property
    def tag(self) -> str:
        return owner_tag(self.grant_id)


async def _audit(request: web.Request, op: str, resources: str, error: str = "") -> None:
    """One audit row; never the name or the message."""
    from kiro_crew.sel import sel

    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=op,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", op)


async def _refused(
    request: web.Request,
    op: str,
    status: int,
    code: str,
    message: str,
    *,
    param: str = "",
    headers: dict[str, str] | None = None,
) -> web.Response:
    await _audit(request, op, f"status={status}", code)
    response = contract_error(status, code, message, request_id_for(request), headers=headers)
    if param and isinstance(response.body, (bytes, bytearray)):
        body = json.loads(response.body)
        body["error"]["param"] = param
        response.body = json.dumps(body).encode()
    return response


async def _caller(request: web.Request, op: str) -> _Who | web.Response:
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        # Not a verified app credential: the caller must be the machine owner.
        denied = await _host_owner_refusal(request, op)
        return denied if denied is not None else _Who(None)
    return _Who(str(credential.grant_id), credential)


def _crons(request: web.Request) -> Any:
    return request.app["state"].crons


def _unavailable(request: web.Request, op: str) -> Any:
    return _refused(
        request,
        op,
        503,
        "instance_unavailable",
        "the schedules cannot be read or written right now; retry",
        headers={"Retry-After": "1"},
    )


def _spec(job: Any) -> dict[str, Any]:
    """The contract's ``ScheduleSpec`` of *job*."""
    kind = job.schedule.kind
    if kind == "every":
        spec: dict[str, Any] = {"every_secs": int(job.schedule.every_secs or 0)}
    elif kind == "at":
        spec = {"at": int(job.schedule.at_ts or 0)}
    else:
        spec = {"cron": job.schedule.cron_expr or ""}
    # Not the cron store's "local" alias: it names no IANA key, so an update refuses it.
    if job.timezone and not is_local_timezone(job.timezone):
        spec["timezone"] = job.timezone
    return spec


def served(job: Any, waiting_until: float | None = None, spent: bool = False) -> dict[str, Any]:
    """The contract's ``Schedule`` for *job*.

    *waiting_until* is the job's ``CronService.run_waiting_until``: a due run waiting
    out its start delay starts then, so that is its next run, not the next match.
    *spent* is ``CronService.delivered_one_shot_spent``: a one-shot a cloud scheduler
    decided that nothing runs again has no next run, as the Schedule page shows.
    """
    next_at = None
    if job.enabled and not spent:
        next_at = waiting_until if waiting_until is not None else compute_next_run_ts(job)
    last_run: dict[str, Any] | None = None
    if job.crew_api_run_at and job.crew_api_status:
        # One record, written together (``crew_api_schedule_runs.set_outcome``):
        # ``last_status`` is not this run's when a stop handed back the previous one's.
        last_run = {
            "at": int(job.crew_api_run_at),
            "status": "ok" if job.crew_api_status == "ok" else "error",
        }
        if job.crew_api_response:
            last_run["response"] = job.crew_api_response
    return {
        "id": ID_PREFIX + job.id,
        "object": "schedule",
        "name": job.name,
        "model": job.agent_id,
        "message": job.message,
        "schedule": _spec(job),
        "status": "active" if job.enabled else "paused",
        "next_run_at": None if next_at is None else int(next_at),
        "last_run": last_run,
        "created_at": int(job.created_ts),
    }


async def _own(request: web.Request, who: _Who) -> Any:
    """The job the path names when it is the caller's, else ``None``. Fresh from disk:
    the owner may have changed or removed it on the Schedule page."""
    raw = request.match_info["schedule_id"]
    if not raw.startswith(ID_PREFIX) or len(raw) > 64:
        return None
    job = await _crons(request).get_job_async(raw[len(ID_PREFIX) :], strict=True)
    if job is None or job.created_by != who.tag:
        return None
    return job


def _not_found(request: web.Request, op: str) -> Any:
    return _refused(request, op, 404, "not_found", "no such schedule")


async def _body(request: web.Request) -> dict[str, Any]:
    length = request.content_length
    if length is None:
        raise _Bad("the body must carry its length")
    if length > BODY_MAX:
        raise _Bad("the body is too large")
    raw = await request.read()
    if len(raw) > BODY_MAX:
        raise _Bad("the body is too large")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _Bad("the body must be JSON") from exc
    if not isinstance(body, dict):
        raise _Bad("the body must be a JSON object")
    return body


def _text(body: dict[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise _Bad(f"{name} must be a non-empty string", name)
    return value


def _whole(value: Any) -> int | None:
    """*value* as an int when it is a whole JSON number (``60`` or ``60.0``), else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _schedule_kwargs(given: Any, *, update: bool, seed: str | None = None) -> dict[str, Any]:
    """The cron store's arguments for the ``ScheduleSpec`` *given*. Raises :class:`_Bad`.

    *seed* pins a random cron field; without one a fresh seed is drawn."""
    if not isinstance(given, dict):
        raise _Bad("schedule must be an object", "schedule")
    extra = sorted(set(given) - SPEC_FIELDS)
    if extra:
        raise _Bad("schedule takes every_secs, cron, at and timezone only", f"schedule.{extra[0]}")
    kinds = [name for name in ("every_secs", "cron", "at") if name in given]
    if len(kinds) != 1:
        raise _Bad("schedule must hold exactly one of every_secs, cron and at", "schedule")
    kwargs: dict[str, Any] = {}
    kind = kinds[0]
    value = given[kind]
    if kind == "every_secs":
        secs = _whole(value)
        if secs is None or not EVERY_SECS_MIN <= secs <= 10**9:
            raise _Bad(
                f"every_secs must be a whole number from {EVERY_SECS_MIN}", "schedule.every_secs"
            )
        kwargs["every_secs"] = secs
    elif kind == "cron":
        # Checked here rather than left to the store: this answer names schedule.cron
        # (a store ValueError is answered with no param) and takes no @ alias the store would.
        if (
            not isinstance(value, str)
            or len(value.split()) != 5
            or len(value) > 100
            or not validate_cron_expr(value)
        ):
            raise _Bad("cron must be a five-field cron expression", "schedule.cron")
        # A random field is pinned here and the pinned expression is the one saved
        # (the store leaves an expression without R as it is), so the check judges
        # exactly what will run. The seed spreads jobs as the store's job id does.
        pinned = pin_random_cron_fields(value, seed or uuid.uuid4().hex[:8])
        if never_fires(CronSchedule(kind="cron", cron_expr=pinned)):
            # 0 0 31 2 * is valid syntax that matches no date: a schedule that
            # would never run is refused rather than saved as active.
            raise _Bad("cron matches no calendar date, so it would never run", "schedule.cron")
        kwargs["cron_expr"] = pinned
    else:
        if update:
            # The cron store changes a schedule to every or cron only.
            raise _Bad("at cannot be set by an update; create a new schedule", "schedule.at")
        at = _whole(value)
        if at is None or at <= int(time.time()) or at > 10**11:
            raise _Bad("at must be a time in the future, in Unix seconds", "schedule.at")
        kwargs["at_ts"] = float(at)
    if "timezone" in given:
        zone = given["timezone"]
        # The cron store's "local" alias names no IANA key, so the API does not take it.
        if (
            not isinstance(zone, str)
            or not zone
            or len(zone) > 50
            or is_local_timezone(zone)
            or not is_valid_timezone(zone)
        ):
            raise _Bad("timezone must be an IANA time zone", "schedule.timezone")
        kwargs["timezone"] = zone
    return kwargs


def _message(model: str, message: str) -> None:
    """Refuse a message the run could not send or keep, as ``POST /v1/responses`` would."""
    if len(message) > MAX_CRON_MESSAGE:
        raise _Bad(f"message exceeds max length {MAX_CRON_MESSAGE}", "message")
    try:
        parsed = parse_request({"model": model, "input": message})
    except Refusal as refusal:
        raise _Bad(refusal.message, "message") from None
    if request_bytes([text for _role, text in parsed.items], []) > MAX_REQUEST_BYTES:
        raise _Bad("message is too large", "message")
    # JSON escapes can use twelve bytes for one character. This bound keeps the
    # create response within the idempotency record so a retry replays it.
    if len(json.dumps(message)) > MESSAGE_JSON_MAX:
        raise _Bad("message is too large once JSON-escaped", "message")


def _store_error(exc: Exception) -> bool:
    """Whether *exc* is the cron store refusing to be read or written now."""
    from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable

    return isinstance(exc, (CronStoreBusy, CronStoreUnreadable, OSError))


# ── list ────────────────────────────────────────────────────────────────────


async def _list(request: web.Request) -> web.Response:
    op = LIST_OPERATION
    who = await _caller(request, op)
    if isinstance(who, web.Response):
        return who
    try:
        limit = _limit(request)
        crons = _crons(request)
        jobs = await crons.list_jobs_async(include_disabled=True)
        # An unreadable store lists no jobs: answer that, not an empty page.
        crons.raise_if_store_unreadable()
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except Exception as exc:
        if not _store_error(exc):
            raise
        return await _unavailable(request, op)
    mine = sorted(
        (job for job in jobs if job.created_by == who.tag),
        key=lambda job: (job.created_ts, job.id),
        reverse=True,
    )
    by_id = {ID_PREFIX + job.id: job for job in mine}
    try:
        page, has_more = _page(list(by_id), request.query.get("after"), limit)
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    listed = [by_id[schedule_id] for schedule_id in page]
    rows = [
        served(job, crons.run_waiting_until(job.id), crons.delivered_one_shot_spent(job) is True)
        for job in listed
    ]
    await _audit(request, op, f"grant={who.grant_id or '-'} schedules={len(rows)}")
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": rows[0]["id"] if rows else None,
            "last_id": rows[-1]["id"] if rows else None,
            "has_more": has_more,
        }
    )


# ── create ──────────────────────────────────────────────────────────────────


async def _bot_refusal(request: web.Request, op: str, who: _Who, model: str) -> web.Response | None:
    """The answer for a *model* the app *who* may not run a turn with now, else ``None``.
    Once it may, a later refusal of the request is judged by the Bot again before it
    leaves (:data:`crew_api_scopes.LAST_CHECK_KEY`)."""
    try:
        await asyncio.to_thread(crew_api_grant_turn.admit, who.credential, model)
    except crew_api_grant_turn.TurnRefused as refused:
        # Asked of this very answer already: not again as it leaves.
        request.pop(LAST_CHECK_KEY, None)
        if refused.status < 500:
            return await refused_again(request, refused.status, refused.code, refused.message)
        return await _refused(request, op, refused.status, refused.code, refused.message)
    request[LAST_CHECK_KEY] = functools.partial(_bot_refusal, request, op, who, model)
    return None


async def _model_refusal(request: web.Request, who: _Who, model: str) -> web.Response | None:
    """The answer for a *model* this caller may not schedule, else ``None``."""
    op = CREATE_OPERATION
    if who.credential is not None:
        return await _bot_refusal(request, op, who, model)
    if model not in {row["id"] for row in await usable_models_off_loop()}:
        return await _refused(request, op, 404, "model_not_found", "no agent or Bot has that name")
    return None


async def _create(request: web.Request) -> web.StreamResponse:
    op = CREATE_OPERATION
    who = await _caller(request, op)
    if isinstance(who, web.Response):
        return who
    try:
        body = await _body(request)
        extra = sorted(set(body) - CREATE_FIELDS)
        if extra:
            raise _Bad(
                "the body takes name, model, message, schedule and conversation only", extra[0]
            )
        name = _text(body, "name")
        model = _text(body, "model")
        message = _text(body, "message")
        schedule = _schedule_kwargs(
            body.get("schedule"), update=False, seed=_keyed_seed(request, who)
        )
        _message(model, message)
        conversation = body.get("conversation")
        if conversation is not None and (
            not isinstance(conversation, str) or not conversation.startswith("conv_")
        ):
            raise _Bad("conversation must be a conv_ id", "conversation")
    except _Bad as bad:
        return await _refused(request, op, 400, "invalid_request", str(bad), param=bad.param)
    if (refusal := await _model_refusal(request, who, model)) is not None:
        return refusal
    # The conversation is looked up in ``_create_now``, for a create about to run, so a
    # keyed retry of an accepted create replays even after the conversation is deleted.
    fields = {
        "name": name,
        "model": model,
        "message": message,
        "schedule": body["schedule"],
        "conversation": conversation,
    }
    return await idempotency.run_once(
        request,
        fields,
        lambda: _create_now(request, who, name, model, message, schedule, conversation or ""),
    )


def _keyed_seed(request: web.Request, who: _Who) -> str | None:
    """The random-field seed of a keyed create: the same caller and key draw the same
    fields, so a retry judges the expression the first create saved and can replay it."""
    sent = request.headers.getall(idempotency.HEADER, [])
    if len(sent) != 1 or not idempotency.valid_key(sent[0]):
        # No key, or one ``run_once`` refuses: a fresh seed, then that refusal.
        return None
    return hashlib.sha256(f"{who.tag}\0{sent[0]}".encode()).hexdigest()[:8]


async def _create_now(
    request: web.Request,
    who: _Who,
    name: str,
    model: str,
    message: str,
    schedule: dict[str, Any],
    conversation: str,
) -> web.Response:
    op = CREATE_OPERATION
    if conversation:
        store = request.app.get(CONVERSATIONS_KEY)
        try:
            record = (
                None
                if store is None
                else await stream_ask(request, store.load, conversation, Caller(who.grant_id))
            )
        except OSError:
            return await _unavailable(request, op)
        if record is None:
            # An unknown conversation and another caller's answer alike.
            return await _refused(
                request, op, 400, "invalid_request", "no such conversation", param="conversation"
            )
        if WORKSPACE_FIELD in record:
            # A scheduled run does not bind the conversation's working directory.
            return await _refused(
                request,
                op,
                400,
                "invalid_request",
                "a conversation made with crew cannot run on a schedule",
                param="conversation",
            )
    runs = runs_of(request.app["state"])
    if runs is None:
        return await _unavailable(request, op)
    # The authoring gate every other way of making a cron job passes (cron_add, the
    # CLI): a policy that turns cron off refuses the schedule before it is written.
    from kiro_crew import mcp_cron

    denied = await asyncio.to_thread(
        mcp_cron._vet_cron_capability_governance, "cron:crew_api_schedules"
    )
    if denied:
        return await _refused(
            request, op, 403, "cron_disabled", "this machine's policy turns scheduled jobs off"
        )
    async with runs.create_lock:
        return await _count_and_add(request, who, name, model, message, schedule, conversation)


async def _count_and_add(
    request: web.Request,
    who: _Who,
    name: str,
    model: str,
    message: str,
    schedule: dict[str, Any],
    conversation: str,
) -> web.Response:
    """Count the caller's schedules and add one. Under ``ScheduleRuns.create_lock``:
    only this gateway's routes make a schedule, so no two creates share the last place,
    and a revoke's cleanup (:func:`remove_grant_schedules`) waits for the write."""
    op = CREATE_OPERATION
    crons = _crons(request)
    if who.grant_id is not None:
        # The credential and its Bot were judged before the wait for the lock: what the
        # owner took away meanwhile is refused here as the app's next request is.
        refused = await route_refusal_now(request, ("POST", PATH))
        if refused is None:
            refused = await _model_refusal(request, who, model)
        if refused is not None:
            return refused
    try:
        if who.grant_id is not None:
            jobs = await crons.list_jobs_async(include_disabled=True)
            # An unreadable store lists no jobs: refuse rather than count none.
            crons.raise_if_store_unreadable()
            if sum(1 for job in jobs if job.created_by == who.tag) >= GRANT_SCHEDULES_MAX:
                # 403 and not 429: only a delete makes room.
                return await _refused(
                    request,
                    op,
                    403,
                    "schedule_limit_reached",
                    f"this grant already keeps {GRANT_SCHEDULES_MAX} schedules; delete one first",
                )
        job = await crons.add_job_async(
            name,
            message,
            **schedule,
            created_by=who.tag,
            agent_id=model,
            # A run is a Crew API turn on a session of its own, with no chat tab.
            persistent_session=False,
            hide_in_chat=True,
            crew_api_conversation=conversation,
        )
    except Exception as exc:
        # Before ValueError: the store's own unreadable refusal is one.
        if _store_error(exc):
            return await _unavailable(request, op)
        if isinstance(exc, ValueError):
            return await _refused(request, op, 400, "invalid_request", str(exc))
        raise
    request.app["state"].push_refresh("crons")
    await _audit(request, op, f"grant={who.grant_id or '-'} schedule={ID_PREFIX}{job.id}")
    return web.json_response(served(job), status=201)


# ── update ──────────────────────────────────────────────────────────────────


async def _set_active(
    crons: Any, job_id: str, active: bool, owner: str, edits: dict[str, Any]
) -> bool:
    from kiro_crew.cron import CronOwnershipError, CronTurnOnRefused

    try:
        return bool(
            await crons.enable_job_async(job_id, enabled=active, expected_owner=owner, edits=edits)
        )
    except CronOwnershipError:
        # The job changed hands under the store's lock: not this caller's now.
        return False
    except CronTurnOnRefused:
        # A Dashboard refresh job today's policy would not run is not turned on.
        return False


async def _update(request: web.Request) -> web.Response:
    op = UPDATE_OPERATION
    who = await _caller(request, op)
    if isinstance(who, web.Response):
        return who
    try:
        body = await _body(request)
        extra = sorted(set(body) - UPDATE_FIELDS)
        if extra:
            raise _Bad("the body takes name, message, schedule and status only", extra[0])
        if not body:
            raise _Bad("the body must change at least one field")
        kwargs: dict[str, Any] = {}
        if "name" in body:
            kwargs["name"] = _text(body, "name")
        if "message" in body:
            kwargs["message"] = _text(body, "message")
        if "schedule" in body:
            kwargs.update(_schedule_kwargs(body["schedule"], update=True))
        status = body.get("status")
        if "status" in body and status not in STATUSES:
            raise _Bad("status must be active or paused", "status")
    except _Bad as bad:
        return await _refused(request, op, 400, "invalid_request", str(bad), param=bad.param)
    crons = _crons(request)
    try:
        job = await _own(request, who)
        # An unreadable store finds no job: answer that, not a 404.
        crons.raise_if_store_unreadable()
        if job is None:
            return await _not_found(request, op)
        if "message" in kwargs:
            try:
                _message(job.agent_id, kwargs["message"])
            except _Bad as bad:
                return await _refused(
                    request, op, 400, "invalid_request", str(bad), param=bad.param
                )
        # One write saves the edit with the status, so a refused or failed save
        # changes neither, and new fields never run on a job this request pauses.
        if status is None:
            if await crons.update_job_async(job.id, **kwargs) is None:
                return await _not_found(request, op)
        elif not await _set_active(crons, job.id, status == "active", who.tag, kwargs):
            return await _not_found(request, op)
        job = await crons.get_job_async(job.id, strict=True)
    except Exception as exc:
        # Before ValueError: the store's own unreadable refusal is one.
        if _store_error(exc):
            return await _unavailable(request, op)
        if isinstance(exc, ValueError):
            return await _refused(request, op, 400, "invalid_request", str(exc))
        raise
    if job is None:
        return await _not_found(request, op)
    request.app["state"].push_refresh("crons")
    await _audit(request, op, f"grant={who.grant_id or '-'} schedule={ID_PREFIX}{job.id}")
    return web.json_response(
        served(job, crons.run_waiting_until(job.id), crons.delivered_one_shot_spent(job) is True)
    )


# ── delete ──────────────────────────────────────────────────────────────────


async def _delete(request: web.Request) -> web.Response:
    op = DELETE_OPERATION
    who = await _caller(request, op)
    if isinstance(who, web.Response):
        return who
    crons = _crons(request)
    try:
        job = await _own(request, who)
        # An unreadable store finds no job: answer that, not a 404.
        crons.raise_if_store_unreadable()
        if job is None:
            return await _not_found(request, op)
        removed = await crons.remove_job_async(
            job.id, actor=str(request.get("user") or who.tag), source="crew_api"
        )
    except Exception as exc:
        if not _store_error(exc):
            raise
        return await _unavailable(request, op)
    if not removed:
        return await _not_found(request, op)
    # The store's removal leaves a run in flight alone; end it as Cancel run does.
    await end_removed_runs(crons, [job.id])
    runs = runs_of(request.app["state"])
    if runs is not None:
        runs.refused.pop(job.id, None)
        runs.paused.pop(job.id, None)
    request.app["state"].push_refresh("crons")
    await _audit(request, op, f"grant={who.grant_id or '-'} schedule={ID_PREFIX}{job.id}")
    return web.json_response({"id": ID_PREFIX + job.id, "object": "schedule", "deleted": True})


# ── run ─────────────────────────────────────────────────────────────────────


async def _run(request: web.Request) -> web.StreamResponse:
    op = RUN_OPERATION
    who = await _caller(request, op)
    if isinstance(who, web.Response):
        return who
    # Only the caller is checked before a replay. The schedule lookup and the Bot check
    # run for a run about to start, so a keyed retry of an accepted run replays even
    # after the schedule is deleted.
    schedule = {"schedule": request.match_info["schedule_id"]}
    return await idempotency.run_once(
        request,
        schedule,
        lambda: _run_now(request, who),
        replay=lambda again, response_id, _stream: _run_before(again, who, response_id),
    )


async def _run_before(request: web.Request, who: _Who, response_id: str) -> web.Response | None:
    """The answer to a retry whose first request kept none: the run it started, or ``None``
    when this gateway holds neither that run nor its Response. Starts nothing."""
    runs = runs_of(request.app["state"])
    if runs is None:
        raise idempotency.ResultUnreadable
    # Asked before the disk is: a run leaves ``accepted`` once its Response is kept.
    if response_id not in runs.accepted:
        try:
            kept = await stream_ask(
                request,
                runs.conversations.kept_turn,
                runs.store,
                response_id,
                Caller(who.grant_id),
            )
        except OSError as exc:  # StreamBusy is one
            raise idempotency.ResultUnreadable from exc
        if kept is None:
            return None
    # That read was a wait: an app must still be let in, its token's expiry aside.
    denied = await idempotency.refused_now(request, expired_ok=True)
    return _run_answer(request, response_id) if denied is None else denied


def _run_answer(request: web.Request, response_id: str) -> web.Response:
    # The path's id is the schedule's: ``_own`` found the job by it.
    schedule_id = request.match_info["schedule_id"]
    return web.json_response({"schedule": schedule_id, "response": response_id}, status=202)


async def _runnable(request: web.Request, who: _Who) -> tuple[Any, ScheduleRuns] | web.Response:
    """The job the path names and the gateway's runs, when *who* may run it now and no run
    of it is in flight; else the refusal. Nothing is awaited after the last in-memory check."""
    op = RUN_OPERATION
    try:
        job = await _own(request, who)
        # An unreadable store finds no job: answer that, not a 404.
        _crons(request).raise_if_store_unreadable()
    except Exception as exc:
        if not _store_error(exc):
            raise
        return await _unavailable(request, op)
    if job is None:
        return await _not_found(request, op)
    if who.credential is not None:
        # The schedule is the caller's and what it runs may not be allowed now; the
        # code (``model_not_found``) tells it from an unknown schedule.
        refusal = await _bot_refusal(request, op, who, job.agent_id)
        if refusal is not None:
            return refusal
    runs = runs_of(request.app["state"])
    crons = _crons(request)
    if runs is None or crons.claims_held():
        return await _unavailable(request, op)
    # A run whose task has ended is over, as ``trigger_run`` reads it.
    crons.discard_finished_run(job.id)
    # A promise not yet taken is a run that has not reached its turn: it is running.
    if job.id in runs.promised or crons.is_running(job.id):
        return await _running(request)
    return job, runs


def _running(request: web.Request) -> Any:
    return _refused(
        request, RUN_OPERATION, 409, "schedule_running", "this schedule is already running"
    )


async def _run_now(request: web.Request, who: _Who) -> web.Response:
    op = RUN_OPERATION
    # Admitted under the caller who asked for it, as their own turns are.
    initiator = await run_initiator(request)
    # Asked first too, so a run refused at once writes no key.
    found = await _runnable(request, who)
    if isinstance(found, web.Response):
        return found
    response_id = new_response_id()
    if idempotency.HEADER in request.headers:
        try:
            # On disk before the run is claimed: a key never starts the schedule twice.
            await idempotency.keep_first(request, response_id)
        except Exception as exc:  # noqa: BLE001 - the 503 frees the key: nothing started
            logger.warning("Crew API schedule run: the key was not kept: %s", type(exc).__name__)
            return await _refused(
                request, op, 503, "instance_unavailable", "the schedule run did not start"
            )
        # Access, the schedule or its run may have changed during that write. A refusal
        # from here on removes the key's record.
        refused = await idempotency.refused_now(request)
        if refused is not None:
            return refused
        found = await _runnable(request, who)
        if isinstance(found, web.Response):
            return found
    job, runs = found
    job_id = job.id
    # Nothing is awaited from the checks in _runnable to the claim below.
    if runs.expect(job_id, response_id) is None:
        return await _running(request)
    crons = _crons(request)
    caller = Caller(who.grant_id)
    started = crons.trigger_run(
        job_id,
        expected_owner=who.tag,
        on_done=lambda: runs.settle(
            job_id, response_id, caller, job.agent_id, job.message, readable_run(job)
        ),
        initiator=initiator,
    )
    if not started:
        runs.forget(job_id, response_id)
        return await _running(request)
    await _audit(
        request,
        op,
        f"grant={who.grant_id or '-'} schedule={ID_PREFIX}{job_id} response={response_id}",
    )
    return _run_answer(request, response_id)


async def remove_grant_schedules(state: Any, grant_id: str) -> int:
    """Delete the schedules of *grant_id*, which the owner revoked; how many."""
    crons = getattr(state, "crons", None)
    if crons is None:
        return 0
    runs = runs_of(state)
    # After a create that judged the grant before the revoke has written its schedule.
    async with runs.create_lock if runs is not None else contextlib.nullcontext():
        removed = await crons.remove_jobs_by_owner(owner_tag(grant_id))
    # The store's removal leaves the runs in flight alone; end them as Cancel run does.
    await end_removed_runs(crons, removed)
    runs = runs_of(state)
    if runs is not None:
        for job_id in removed:
            runs.refused.pop(job_id, None)
            runs.paused.pop(job_id, None)
    if removed:
        state.push_refresh("crons")
    return len(removed)


api_schedule_list = owner_route(_list, LIST_OPERATION, app_route=("GET", PATH))
api_schedule_create = owner_route(_create, CREATE_OPERATION, app_route=("POST", PATH))
api_schedule_update = owner_route(_update, UPDATE_OPERATION, app_route=("PATCH", ITEM_PATH))
api_schedule_delete = owner_route(_delete, DELETE_OPERATION, app_route=("DELETE", ITEM_PATH))
api_schedule_run = owner_route(_run, RUN_OPERATION, app_route=("POST", RUN_PATH))
