"""A cron run's and a ``spawn_run`` sub-agent's KAS background jobs, and a person's Stop.

Four routes, each behind the ``kas_background_jobs`` Feature Preview:

* ``GET /api/crons/{job_id}/background-jobs`` and
  ``POST /api/crons/{job_id}/background-jobs/{task_id}/stop``: the jobs of the job's
  live runs (``CronService.job_session_keys``), for the Schedule page.
* ``GET /api/spawn/{agent_id}/background-jobs`` and
  ``POST /api/spawn/{agent_id}/background-jobs/{task_id}/stop``: the jobs of one
  sub-agent run, for its card in the Subagents panel.

A run reads its own jobs (``agent_sdk.background_settle``), so these list what that
run holds, and a Stop goes through ``background_settle.stop_running`` for the one job
named. Each route admits exactly who may stop the run itself: the cron pair the gates of
``POST /api/crons/{id}/cancel``, the sub-agent pair those of ``DELETE /api/spawn/{id}``
(``_spawn_scope_refusal``). Nobody who cannot stop the run can stop its jobs.

While the preview is off the lists say ``enabled: false`` with no job and each Stop
answers 409, so the dashboard shows nothing new.
"""

from __future__ import annotations

from typing import Any, Callable

from aiohttp import web

from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers._shared import (
    guard_owner_surface_routes,
    owner_surface_guard,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.cron import (
    _invalid_path_id_response,
    _refuse_foreign_app_job,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

#: How long a person's Stop waits for KAS's answer before it answers anyway.
_STOP_TIMEOUT_SECS = 30.0


def _error(message: str, status: int, code: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _redact(text: str | None) -> str:
    """``cron_board``'s two redaction passes (exfiltration URLs, then credentials)."""
    if not text:
        return ""
    return redact_credentials(redact_exfiltration_urls(text)[0])[0]


def _job_wire(task: bt.BackgroundTask) -> dict[str, Any]:
    """The chat panel's wire form of one job, less what these routes do not serve.

    No slot (a run is not a chat) and no output read. The description is text the
    model wrote (usually the command line) and the notice can quote the engine, so
    both take the two passes the Schedule board gives every free-text field.
    """
    wire = task.to_wire("")
    wire["description"] = _redact(task.description)
    wire["notice"] = _redact(task.notice) or None
    wire["can_read_output"] = False
    return wire


#: The session-key prefix of a dashboard slot, which a Crew API schedule's run is.
_DASHBOARD_KEY_PREFIX = "dashboard:"

#: ``(provider, jobs)`` of the run that holds a session key (``background_settle.run_jobs``).
_Resolve = Callable[[str], tuple[Any, list[bt.BackgroundTask]]]


def _cron_resolver(state: Any) -> _Resolve:
    """A cron key's run: the tracked run, else the live session the key names.

    A Crew API schedule's run is a dashboard turn on its own response session
    (``crew_api_schedule_runs``), registered under the job like any run but not
    tracked by ``background_settle``; its jobs are that session's, while it runs.
    """

    def resolve(key: str) -> tuple[Any, list[bt.BackgroundTask]]:
        provider, jobs = background_settle.run_jobs(key)
        # Only a Crew API schedule's response session (a dashboard slot's key) reads its
        # session directly: an ordinary cron key, between registering and tracking, or a
        # kept session's next run, stays on the tracked run's own list.
        if provider is not None or not key.startswith(_DASHBOARD_KEY_PREFIX):
            return provider, jobs
        if background_settle.admitted(key):
            return provider, jobs
        sessions = getattr(state, "sessions", None)
        try:
            provider = sessions.get_provider(key) if sessions is not None else None
        except Exception:  # noqa: BLE001 -- no live session
            provider = None
        if provider is None or not bt.provider_jobs_on(provider):
            return None, []
        session_id = bt.provider_session(provider)[0]
        return provider, (bt.STORE.tasks(session_id) if session_id else [])

    return resolve


def _list(keys: list[str], resolve: _Resolve = background_settle.run_jobs) -> web.Response:
    if not bt.preview_on():
        return web.json_response({"enabled": False, "jobs": []})
    jobs = [_job_wire(t) for key in keys for t in resolve(key)[1]]
    return web.json_response({"enabled": True, "jobs": jobs})


async def _stop(
    keys: list[str], task_id: str, resolve: _Resolve = background_settle.run_jobs
) -> web.Response:
    """Stop *task_id* on the run of *keys* that holds it."""
    if not bt.preview_on():
        return _error("Background jobs are off.", 409, "background_jobs_off")
    for key in keys:
        provider, jobs = resolve(key)
        task = next((t for t in jobs if t.id == task_id), None)
        if task is None:
            continue
        if task.status != bt.STATUS_RUNNING:
            return _error("That job is not running.", 409, "task_not_running")
        if not bt.BACKEND_ACTIONS.get(task.backend, bt.NO_ACTIONS).cancel:
            return _error("This run's engine cannot stop a job.", 409, "action_unsupported")
        results: dict[str, str] = {}
        await background_settle.stop_running(
            provider, "", reason=None, timeout=_STOP_TIMEOUT_SECS, only=task_id, results=results
        )
        ended = results.get(task_id)
        if ended == "refused":
            return _error("The engine refused to stop the job.", 502, "stop_refused")
        return web.json_response(
            {"task_id": task_id, "confirmed": ended == "confirmed"}, status=202
        )
    return _error("No such background job in this run.", 404, "task_not_found")


async def _cron_keys(request: web.Request, operation: str) -> tuple[list[str], web.Response | None]:
    """The job's live run keys, or the refusal ``POST /api/crons/{id}/cancel`` gives."""
    if request.get("app") == "":
        owner_denied = await require_owner_dashboard_request(request, operation)
        if owner_denied is not None:
            return [], owner_denied
    state = request.app["state"]
    job_id = request.match_info["job_id"]
    if (bad := _invalid_path_id_response(job_id, "job_id")) is not None:
        return [], bad
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], operation)
    if app_denied is not None:
        return [], app_denied
    crons = getattr(state, "crons", None)
    return (list(crons.job_session_keys(job_id)) if crons is not None else []), None


async def api_cron_background_jobs(request: web.Request) -> web.Response:
    """GET: the background jobs of a cron job's live runs."""
    keys, denied = await _cron_keys(request, "crons.background_jobs")
    if denied is not None:
        return denied
    return _list(keys, _cron_resolver(request.app["state"]))


async def api_cron_background_job_stop(request: web.Request) -> web.Response:
    """POST: stop one background job of a cron job's live run."""
    keys, denied = await _cron_keys(request, "crons.cancel")
    if denied is not None:
        return denied
    return await _stop(keys, request.match_info["task_id"], _cron_resolver(request.app["state"]))


def _spawn_key(request: web.Request) -> list[str]:
    """The sub-agent run's session key while it runs, as ``run_lifecycle`` admits it."""
    state = request.app["state"]
    agent_id = request.match_info["agent_id"]
    info = state.subagents.get(agent_id) if getattr(state, "subagents", None) else None
    # A finished run's id never reaches the jobs of a later run on its kept
    # conversation key (a ``spawn_continue``): that run has its own id and card.
    if info is None or getattr(info, "done", False):
        return []
    return [getattr(info, "conversation_key", "") or f"subagent:{info.id}"]


async def api_spawn_background_jobs(request: web.Request) -> web.Response:
    """GET: the background jobs of one sub-agent run."""
    return _list(_spawn_key(request))


async def api_spawn_background_job_stop(request: web.Request) -> web.Response:
    """POST: stop one background job of a sub-agent run."""
    return await _stop(_spawn_key(request), request.match_info["task_id"])


def _spawn_scope(request: web.Request) -> Any:
    # Imported per call: the run-control module reaches back into the handlers package.
    from kiro_crew.dashboard.handlers import messaging

    return messaging._spawn_scope_refusal(request)


# The cron pair: the owner check ``api_cron_cancel`` runs behind, then its own gates in
# the body. The sub-agent pair: ``api_spawn_delete``'s scope check (the run's own
# session, an app's own run, or the dashboard owner).
guard_owner_surface_routes(
    globals(),
    member_scoped=frozenset(),
    resource_scoped={
        "api_cron_background_jobs": owner_surface_guard("crons.background_jobs"),
        "api_cron_background_job_stop": owner_surface_guard("crons.cancel"),
        "api_spawn_background_jobs": _spawn_scope,
        "api_spawn_background_job_stop": _spawn_scope,
    },
)
