"""``/v1/crew/workflows/runs``: list, start, read and cancel saved-workflow runs.

What these routes serve:

* The machine owner, and an app credential of local authorization whose grant holds
  the entitlement ``workflows.run`` and the scope ``workflows:run`` (``crew_api_scopes``
  judges it before the handler runs). Which grant it is comes from the verified
  credential alone (:data:`crew_api_scopes.CREDENTIAL_KEY`).
* ``POST`` starts a saved workflow by its slug or id through the gateway's one
  workflow service (``WorkflowService.start_definition``), under the same Shared Crew
  fair admission as the dashboard's run (``handlers.workflows._start_admitted``). The
  owner may start any saved workflow. An app may start only a Python saved workflow
  whose current revision the owner allowed for apps
  (``PUT /api/workflows/definitions/{ref}/apps``, ``library.apps_may_run``), judged on
  the same read that supplies the source; any other ref is ``404 not_found``, the
  answer a name no workflow has. The body is ``workflow`` and, optionally, ``args``
  and ``input``. ``budget_total`` is not served yet: any request that sends it,
  including null, is ``400 invalid_request`` naming it. Any other field is also refused.
  ``Idempotency-Key`` is honoured: the key and the run's id are on disk before the run
  starts (``crew_api_idempotency.keep_first``), so one key starts one run, a restart
  included. A retry whose first request got no answer names that run while this gateway
  holds it, and is ``404 idempotency_result_gone`` otherwise. A key that cannot be
  written starts nothing (``503``).
  An app is judged a last time after that write (``_started``): one that lost access
  starts nothing, and the key keeps nothing.
* An app's run carries its grant as the app of its execution context
  (``ExecutionContext.app``, ``local-grant:<grant>``, read through
  ``apps.app_workflows.run_app``). Every app run is ``temporary``, reading and
  writing no memory regardless of the grant's memory setting. It is not kept on disk, so a
  gateway restart ends the run and its id then answers 404.
* ``GET`` lists and reads, and ``POST .../cancel`` cancels, only the runs of the
  caller's own grant; the owner, every run. Any other run is ``404 not_found``. A cancel
  always takes effect; an app that may not read the run as the answer leaves gets
  its id and status, without its result and error text.
* A run is the contract's ``WorkflowRun``: the id is ``wfr_`` and the run's number
  (``wf_<n>`` in the workflow service), the status is the service's, with a paused
  run reading ``running``; ``result`` is sent once it finished, ``error`` once it
  failed or was cancelled. ``usage`` is null: the service keeps no token counts.
  Start answers and list rows carry no ``result``; reading the run carries it.
  This keeps a finished run's large result out of the start's idempotency record.
* Every answer is redacted and serialized on a worker thread
  (``handlers.workflows._json_response_off_loop``), as the dashboard's run views
  are: a result can be large, and the redactors would stall the event loop.
* When a grant ends (revoke, pause, App off) its running runs are cancelled with its
  turns (``crew_api_response_cancel``, through :func:`cancel_runs_of_grant`).

shortcut: no ``X-Crew-Quota-*`` headers and no grant quota (no Crew API route serves
them yet), no run events on ``/v1/crew/events`` and no webhooks. Add them with the
grant quota.

Each answer is audited without the args, the input or the result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from datetime import datetime
from typing import Any, Final

from aiohttp import web

from kiro_crew.apps.app_workflows import run_app
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.crew_api_auth import (
    OWNER_ONLY_PUBLIC_ROUTES,
    refused_again,
    route_refusal_now,
)
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/workflows/runs"
ITEM_PATH: Final = "/v1/crew/workflows/runs/{run_id}"
CANCEL_PATH: Final = "/v1/crew/workflows/runs/{run_id}/cancel"
LIST_KEY: Final = ("GET", PATH)
START_KEY: Final = ("POST", PATH)
READ_KEY: Final = ("GET", ITEM_PATH)
CANCEL_KEY: Final = ("POST", CANCEL_PATH)

START_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
READ_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[ITEM_PATH]
CANCEL_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[CANCEL_PATH]
#: ``OWNER_ONLY_PUBLIC_ROUTES`` names a path once, so the list has its own name.
LIST_OPERATION: Final = "crew_api.workflows.runs.list"

#: The fields a start request may carry.
START_FIELDS: Final = frozenset({"workflow", "args", "input"})
#: The largest start body read, in bytes. The dashboard's own start reads any size;
#: this bound keeps one request from holding the gateway's memory.
BODY_MAX: Final = 1024 * 1024
#: The admission session of a Crew API run, followed by its grant (or ``owner``): the
#: request's headers say nothing trusted about a session.
ADMISSION_SESSION: Final = "crew-api-workflow"
#: Bot conversation memory consent does not authorize workflow memory access.
APP_MEMORY_MODE: Final = "temporary"

PUBLIC_PREFIX: Final = "wfr_"
_SERVICE_PREFIX: Final = "wf_"
_PUBLIC_ID = re.compile(r"wfr_([0-9]{1,18})")

#: The service's statuses as the contract names them.
_STATUSES: Final = {
    "running": "running",
    "paused": "running",
    "finished": "finished",
    "failed": "failed",
    "cancelled": "cancelled",
}


class _NoSuchRun(Exception):
    """No run of that id that this caller may see."""


class _AccessWent(Exception):
    """The app lost what a start needs before its run started."""


class _BadField(_Invalid):
    """A start body the contract does not allow; ``param`` names the field."""

    def __init__(self, message: str, param: str) -> None:
        super().__init__(message)
        self.param = param


def public_id(run_id: str) -> str:
    """The contract's id of service run *run_id*."""
    return PUBLIC_PREFIX + run_id[len(_SERVICE_PREFIX) :]


def service_id(run: str) -> str | None:
    """The service's run id for contract id *run*, or ``None`` for any other shape."""
    match = _PUBLIC_ID.fullmatch(run)
    return None if match is None else _SERVICE_PREFIX + match.group(1)


def _service(request: web.Request) -> Any:
    return getattr(request.app["state"], "workflow_service", None)


def _unix(stamp: Any) -> int | None:
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        return int(stamp)
    if isinstance(stamp, str) and stamp:
        try:
            return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    return None


def served(handle: Any, *, with_result: bool = True) -> dict[str, Any]:
    """The contract's ``WorkflowRun`` for registry handle *handle*, not yet redacted.

    *with_result* ``False`` leaves ``result`` out (a start answer or list row). The caller answers it
    through :func:`_answer`, which redacts it off the event loop.
    """
    status = _STATUSES.get(str(handle.status), "failed")
    with_result = with_result and status == "finished"
    snap = handle.snapshot(include_events=False, include_result=with_result)
    row: dict[str, Any] = {
        "id": public_id(handle.run_id),
        "object": "workflow.run",
        "workflow": handle.workflow_slug or None,
        "status": status,
        "created_at": _unix(handle.admitted_at) or 0,
        "finished_at": None if status == "running" else _unix(snap.get("ended_at")),
        "error": snap.get("error") if status in ("failed", "cancelled") else None,
        "usage": None,
    }
    if with_result:
        row["result"] = snap.get("result")
    return row


async def _answer(payload: Any, *, status: int = 200) -> web.Response:
    """*payload* redacted and serialized on a worker thread, as the dashboard answers."""
    from kiro_crew.dashboard.handlers.workflows import _json_response_off_loop

    return await _json_response_off_loop(payload, status=status)


def _run_grant(handle: Any) -> str:
    """The local grant whose app started *handle*'s run, or ``""`` for any other run."""
    app = run_app(handle) or ""
    return app[len(LOCAL_GRANT_APP_PREFIX) :] if app.startswith(LOCAL_GRANT_APP_PREFIX) else ""


def _visible(handle: Any, grant_id: str | None) -> bool:
    """Whether the caller of *grant_id* (``None``: the machine owner) may see *handle*."""
    return grant_id is None or (bool(grant_id) and _run_grant(handle) == grant_id)


def _handle(svc: Any, grant_id: str | None, run: str) -> Any:
    """The run *run* names when this caller may see it, else :class:`_NoSuchRun`."""
    run_id = service_id(run)
    registry = getattr(svc, "registry", None)
    handle = None if run_id is None or registry is None else registry.get(run_id)
    if handle is None or not _visible(handle, grant_id):
        raise _NoSuchRun
    return handle


async def _audit(request: web.Request, operation: str, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never args or results."""
    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", operation)


async def _refused(
    request: web.Request,
    operation: str,
    status: int,
    code: str,
    message: str,
    *,
    param: str = "",
) -> web.Response:
    await _audit(request, operation, f"status={status}", code)
    response = contract_error(status, code, message, request_id_for(request))
    if param and isinstance(response.body, (bytes, bytearray)):
        body = json.loads(response.body)
        body["error"]["param"] = param
        response.body = json.dumps(body).encode()
    return response


async def _unavailable(request: web.Request, operation: str) -> web.Response:
    return await _refused(
        request, operation, 503, "instance_unavailable", "workflows are unavailable"
    )


async def _caller(request: web.Request, operation: str) -> str | None | web.Response:
    """The verified app credential's grant, ``None`` for the machine owner, or the refusal."""
    credential = request.get(CREDENTIAL_KEY)
    if credential is not None:
        return str(credential.grant_id)
    # Not a verified app credential: the caller must be the machine owner.
    return await _host_owner_refusal(request, operation)


def _grant_works(grant_id: str) -> bool:
    """Whether local grant *grant_id* is active and unexpired now. One record read."""
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard.crew_api_response_cancel import _withdrawn

    grant = local_authorization.gateway_local_authorization()._working_grant(grant_id)
    # Paused grants keep working tokens, but must not start a run after their stop sweep.
    return (
        grant is not None
        and grant.get("status") == local_authorization.ACTIVE
        and (
            grant.get("kind") != local_authorization.KIND_INSTALLED
            or (not local_authorization._app_off(grant) and not _withdrawn(grant))
        )
    )


async def _start_refusal(request: web.Request, grant_id: str) -> web.Response | None:
    """The refusal a start by *grant_id* gets now, or ``None``: its grant works and the
    start route's own row, scope and entitlement, still lets it in. A token that only ran
    out since the request was let in refuses nothing. A grant that cannot be read is
    refused 503, unless the credential's own check refuses it first."""
    try:
        works = await asyncio.to_thread(_grant_works, grant_id)
    except Exception as exc:
        logger.warning("Crew API workflow grant could not be read: %s", type(exc).__name__)
        return await refused_again(request, 503, "instance_unavailable", "the grant is unavailable")
    if not works:
        return await refused_again(
            request, 401, "token_revoked", "the grant stopped working; no run started"
        )
    return await route_refusal_now(request, START_KEY, expired_ok=True)


def _fields(raw: bytes) -> dict[str, Any]:
    """The start arguments the body *raw* asks for. Raises :class:`_BadField`."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _BadField("the body must be JSON", "") from exc
    if not isinstance(body, dict):
        raise _BadField("the body must be a JSON object", "")
    if "budget_total" in body:
        raise _BadField("budget_total is not served yet", "budget_total")
    extra = sorted(set(body) - START_FIELDS)
    if extra:
        raise _BadField("the body takes workflow, args and input only", extra[0])
    workflow = body.get("workflow")
    if not isinstance(workflow, str) or not workflow.strip():
        raise _BadField("workflow must be a non-empty string", "workflow")
    args = body.get("args", {})
    if not isinstance(args, dict):
        raise _BadField("args must be an object", "args")
    input_text = body.get("input", "")
    if not isinstance(input_text, str):
        raise _BadField("input must be a string", "input")
    return {"workflow": workflow, "args": args, "input": input_text}


async def _start(request: web.Request) -> web.StreamResponse:
    op = START_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    length = request.content_length
    if length is None:
        return await _refused(request, op, 400, "invalid_request", "the body must carry its length")
    if length > BODY_MAX:
        return await _refused(request, op, 413, "payload_too_large", "the body is too large")
    raw = await request.read()
    if len(raw) > BODY_MAX:
        return await _refused(request, op, 413, "payload_too_large", "the body is too large")
    try:
        fields = await asyncio.to_thread(_fields, raw)
    except _BadField as bad:
        return await _refused(request, op, 400, "invalid_request", str(bad), param=bad.param)
    # After the checks above, so they answer a retry as they answer any request.
    return await idempotency.run_once(
        request,
        fields,
        lambda: _started(request, fields, grant_id),
        replay=lambda again, run_id, _stream: _started_before(again, grant_id, run_id),
    )


async def _started_before(
    request: web.Request, grant_id: str | None, run_id: str
) -> web.Response | None:
    """The answer to a retry whose first request kept none: the run it started, as it reads
    now, or ``None`` when this gateway does not hold it. Starts nothing."""
    svc = _service(request)
    if svc is None:
        raise idempotency.ResultUnreadable  # its runs are not loaded yet
    handle = svc.registry.get(run_id)
    if handle is None or not _visible(handle, grant_id):
        return None
    if handle.status == "paused" and handle.driver == "taskrunner":
        runner = getattr(request.app["state"], "task_runner", None)
        if runner is None or handle.task_id not in runner._runs:
            # The gateway stopped between the plan's two records: nothing can resume it.
            return None
    answer = await _answer(served(handle, with_result=False), status=202)
    # It reads the run now, so an app must still be let in now, as for any read.
    denied = None if grant_id is None else await _start_refusal(request, grant_id)
    if denied is not None:
        return denied
    await _audit(request, START_OPERATION, f"workflow_run={run_id}")
    return answer


async def _started(
    request: web.Request, fields: dict[str, Any], grant_id: str | None
) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers.workflows import _start_admitted
    from kiro_crew.workflow_memory import capture_execution

    op = START_OPERATION
    svc = _service(request)
    if svc is None:
        return await _unavailable(request, op)
    execution = None
    if grant_id is not None:
        # The grant may have ended while the body was read: a run started now would
        # escape the sweep that stopped its other work.
        denied = await _start_refusal(request, grant_id)
        if denied is not None:
            return denied
        # Step tool policy and internal calls derive app confinement from this carrier.
        execution = replace(
            await asyncio.to_thread(capture_execution), app=LOCAL_GRANT_APP_PREFIX + grant_id
        ).with_mode(APP_MEMORY_MODE)
    begun: dict[str, Any] = {}
    named = ""
    refused: web.Response | None = None

    async def before_start(run_id: str) -> None:
        nonlocal named, refused
        await idempotency.keep_first(request, run_id)
        named = run_id
        if grant_id is not None:
            # Everything since the check above was awaited, the key's write included: judged
            # again last. Raising starts no run and gives the admitted slot back.
            refused = await _start_refusal(request, grant_id)
            if refused is not None:
                raise _AccessWent

    async def start() -> dict[str, Any]:
        nonlocal begun
        begun = await svc.start_definition(
            fields["workflow"],
            input_text=fields["input"],
            args=fields["args"],
            budget_total=None,
            execution_context=execution,
            apps_only=grant_id is not None,
            before_start=before_start,
        )
        return begun

    stop = False
    try:
        out = await _start_admitted(
            request,
            svc,
            ("crew_api_workflow_run", fields),
            start,
            # One admission session per caller, so one app's key never replays another's run.
            session_key=f"{ADMISSION_SESSION}:{grant_id or 'owner'}",
            # ``run_once`` already de-duplicates retries per grant; an admission keyed
            # on the client's key would replay a failed start as a dashboard 2xx.
            request_key=False,
        )
    except Exception as exc:
        if refused is not None:
            return refused  # No run started: the refusal frees the key as well.
        if "run_id" not in begun:
            logger.warning("Crew API workflow run did not start: %s", type(exc).__name__)
            if named and svc.registry.get(named) is not None:
                # A saved task plan that could not be taken back: the key still names it.
                idempotency.leave_unfinished(request)
            return await _refused(
                request, op, 503, "instance_unavailable", "the workflow run did not start"
            )
        # The run is registered but its admission is not recorded: it is cancelled below.
        logger.warning("Crew API workflow run was not recorded: %s", type(exc).__name__)
        out, stop = begun, True
    if isinstance(out, web.StreamResponse):
        if out.status >= 400:
            # A Shared Crew refusal; ``owner_route`` gives it the contract's error body.
            await _audit(request, op, f"status={out.status}", "admission_refused")
            return out
        # A dashboard answer that is no WorkflowRun (an admission replay): never served.
        return await _unavailable(request, op)
    if "run_id" not in out:
        if out.get("not_found"):
            return await _refused(request, op, 404, "not_found", "no such workflow")
        if out.get("app_disabled"):
            return await _refused(request, op, 409, "app_disabled", out["error"])
        # A draining gateway or a refused run identity or memory binding is the
        # instance's state, not the request's: retrying later can start the run.
        if out.get("unavailable") or out.get("admission_closed") or out.get("admission_rejected"):
            return await _unavailable(request, op)
        return await _refused(
            request, op, 400, "invalid_request", "the workflow could not start", param="workflow"
        )
    handle = svc.registry.get(str(out["run_id"]))
    if handle is None:
        # It started and its record is gone: the key must not start another.
        idempotency.leave_unfinished(request)
        return await _unavailable(request, op)
    if not stop and grant_id is not None:
        stop = await _start_refusal(request, grant_id) is not None
    if stop:
        # Not recorded, or taken away while the run started, maybe after the grant's
        # sweep: the run is registered now, so cancelling it here leaves none running. The
        # start is still answered as made: a refusal would keep nothing under its
        # Idempotency-Key, and the same key could then start a second run.
        await _cancel_and_settle(svc, handle)
    await _audit(request, op, f"workflow_run={handle.run_id}")
    run = served(handle, with_result=False)
    if stop:
        run["error"] = None  # The run's own text, which the app may not read now.
    return await _answer(run, status=202)


def _runs_page(
    svc: Any, grant_id: str | None, after: str | None, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    registry = svc.registry
    # Newest first, as the dashboard lists them.
    handles = [h for h in reversed(registry.handles()) if _visible(h, grant_id)]
    by_id = {public_id(h.run_id): h for h in handles}
    page, has_more = _page(list(by_id), after, limit)
    return [served(by_id[run], with_result=False) for run in page], has_more


async def _list(request: web.Request) -> web.Response:
    op = LIST_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    svc = _service(request)
    if svc is None:
        return await _unavailable(request, op)
    try:
        rows, has_more = _runs_page(svc, grant_id, request.query.get("after"), _limit(request))
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    await _audit(request, op, f"workflow_runs={len(rows)}")
    return await _answer(
        {
            "object": "list",
            "data": rows,
            "first_id": rows[0]["id"] if rows else None,
            "last_id": rows[-1]["id"] if rows else None,
            "has_more": has_more,
        }
    )


async def _read(request: web.Request) -> web.Response:
    op = READ_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    svc = _service(request)
    if svc is None:
        return await _unavailable(request, op)
    try:
        handle = _handle(svc, grant_id, request.match_info.get("run_id", ""))
    except _NoSuchRun:
        return await _refused(request, op, 404, "not_found", "no such workflow run")
    await _audit(request, op, f"workflow_run={handle.run_id}")
    return await _answer(served(handle))


async def _cancel(request: web.Request) -> web.Response:
    op = CANCEL_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    svc = _service(request)
    if svc is None:
        return await _unavailable(request, op)
    try:
        handle = _handle(svc, grant_id, request.match_info.get("run_id", ""))
    except _NoSuchRun:
        return await _refused(request, op, 404, "not_found", "no such workflow run")
    # A run that ended already answers as it is, so a second call answers as the first.
    await _cancel_and_settle(svc, handle)
    await _audit(request, op, f"workflow_run={handle.run_id}")
    answer = await _answer(served(handle))
    if grant_id is None or await route_refusal_now(request, READ_KEY, expired_ok=True) is None:
        return answer
    # The cancel is made, so it is answered; the run's own text the app may not read now.
    run = served(handle, with_result=False)
    run["error"] = None
    return await _answer(run)


#: How long a cancel waits for the run to reach its end before it answers.
CANCEL_SETTLE_SECS: Final = 5.0


async def _cancel_runs(svc: Any, *handles: Any) -> set[asyncio.Future[Any]]:
    """Cancel each run of *handles*; return the drivers still ending, for one wait."""
    waiting: set[asyncio.Future[Any]] = set()
    for handle in handles:
        try:
            cancelled = await svc.cancel(handle.run_id)
        except Exception:  # noqa: BLE001 - the answer reads the run as it is
            logger.warning("could not cancel workflow run %s", handle.run_id, exc_info=True)
            continue
        task = getattr(handle, "task", None)
        if cancelled and isinstance(task, asyncio.Future) and not task.done():
            waiting.add(task)
    return waiting


async def settle(waiting: set[asyncio.Future[Any]]) -> None:
    """Wait up to :data:`CANCEL_SETTLE_SECS` for the cancelled drivers to end."""
    if waiting:
        await asyncio.wait(waiting, timeout=CANCEL_SETTLE_SECS)


async def _cancel_and_settle(svc: Any, *handles: Any) -> None:
    await settle(await _cancel_runs(svc, *handles))


def _active(handle: Any) -> bool:
    return _STATUSES.get(str(handle.status)) == "running"


def running_grants(state: Any) -> set[str]:
    """The grants that have a running workflow run in this gateway."""
    svc = getattr(state, "workflow_service", None)
    registry = getattr(svc, "registry", None)
    if registry is None:
        return set()
    return {grant for h in registry.handles() if (grant := _run_grant(h)) and _active(h)}


async def cancel_runs_of_grant(state: Any, grant_id: str) -> tuple[int, set[asyncio.Future[Any]]]:
    """Cancel every running workflow run of *grant_id*, waiting for none of them.

    The grant ended (revoke, pause, App off), so its runs stop with its turns. Returns
    how many were running and the drivers still ending: the caller stops the grant's
    turns first and then passes them to :func:`settle`, so no wait delays a stop. A
    cancel that raises is logged and the next run is cancelled all the same.
    """
    svc = getattr(state, "workflow_service", None)
    registry = getattr(svc, "registry", None)
    if not grant_id or registry is None:
        return 0, set()
    running = [h for h in registry.handles() if _run_grant(h) == grant_id and _active(h)]
    return len(running), await _cancel_runs(svc, *running)


#: Each route is registered with its own key as ``app_route``, as the artifact routes are.
api_workflow_runs_list = owner_route(_list, LIST_OPERATION, app_route=LIST_KEY)
api_workflow_runs_start = owner_route(_start, START_OPERATION, app_route=START_KEY)
api_workflow_run_read = owner_route(_read, READ_OPERATION, app_route=READ_KEY)
api_workflow_run_cancel = owner_route(_cancel, CANCEL_OPERATION, app_route=CANCEL_KEY)
