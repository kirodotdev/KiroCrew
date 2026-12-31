"""``/api/spawn/{agent_id}/resume``, ``.../release-deferred`` and ``/api/spawn/lanes`` (RFC §6, §14.3).

The blocking ``spawn_sub_agents`` tool holds its result until the PARENT run
holds an execution slot again: its children finishing wakes the parent in the
store, but the slot comes back through admission's pump, by capacity. Between
the wake and the grant the parent must not be handed its tool result -- it
would run on without a slot, which is exactly the accounting the wait exists
to keep honest. The tool long-polls this endpoint; the answer is event-driven
(``admission.wait_resume_granted``), so a grant is seen at once and a quiet
wait costs one held request, not a poll interval.

``/api/spawn/lanes`` exposes the fairness dispatcher's per-lane view for the
Tasks/Health panel and ``kirocrew doctor``. ``/api/spawn/adaptive`` exposes the
adaptive controller's snapshot for a reader outside the gateway process, and
beside it the ``throttle`` reading the chat header renders while a cut is in
force (:func:`throttle_view`) and the agent budget's one memory reading with its
age (``budget``, with the runtime fabric on), which the ``resource_status`` tool prints.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Mapping
from typing import Any

from aiohttp import web

from kiro_crew import resource_status
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.subagent_manager.admission.types import TASK_STORE_UNAVAILABLE_CODE
from kiro_crew.validation_parts.core_agent_schemas import SPAWN_BATCH_MEMBERS_MAX

logger = logging.getLogger(__name__)

#: Longest server-side hold per request. The MCP client's GET timeout is 10 s;
#: staying well under it keeps a held request from ever reading as a hang.
MAX_HOLD_SECS = 8.0


#: ``wait_secs`` that does not parse as a finite, non-negative number.
INVALID_WAIT_CODE = "invalid_wait_secs"


def _wait_secs(request: web.Request) -> float | None:
    """The clamped hold for this request, or ``None`` for a value that is not
    a finite, non-negative number (``nan``, ``inf``, ``1e400``, ``-1``,
    ``abc``) -- request input never reaches a comparison as NaN or infinity."""
    raw = request.query.get("wait_secs", "0")
    try:
        secs = float(str(raw))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(secs) or secs < 0:
        return None
    return min(MAX_HOLD_SECS, secs)


async def api_spawn_resume(request: web.Request) -> web.Response:
    """GET /api/spawn/{agent_id}/resume?wait_secs=N -- is the run's slot granted?

    ``known`` is False for an id this gateway has no live run for (a chat-turn
    parent, a finished run, another incarnation): there is nothing to hold
    for, and ``granted`` is True so a holder proceeds. ``wait_secs`` (0..8)
    holds the response until the grant or the bound, whichever is first.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "spawn.resume")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    manager = state.subagents
    if not manager:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"}, status=503
        )
    agent_id = request.match_info["agent_id"]
    info = manager._agents.get(agent_id)
    if info is None or info.done:
        return web.json_response(
            {"id": agent_id, "known": False, "granted": True, "slot_released": False}
        )
    wait = _wait_secs(request)
    if wait is None:
        return web.json_response(
            {
                "error": f"wait_secs must be a finite number in 0..{MAX_HOLD_SECS:g}",
                "code": INVALID_WAIT_CODE,
            },
            status=400,
        )
    admission = manager._admission
    granted = admission.resume_granted(agent_id)
    if not granted and wait > 0:
        granted = await admission.wait_resume_granted(agent_id, timeout=wait)
    live = manager._agents.get(agent_id)
    return web.json_response(
        {
            "id": agent_id,
            "known": True,
            "granted": bool(granted),
            "slot_released": bool(live is not None and live._slot_released),
            "resume_pending": bool(live is not None and live._resume_pending),
            "done": bool(live is None or live.done),
        }
    )


#: A release body that is not ``{"ids": [<non-empty string>, ...]}``.
INVALID_RELEASE_CODE = "invalid_release_ids"


def _release_ids(body: object) -> list[str] | None:
    """The ids of a release body, or ``None`` when the body is malformed."""
    if not isinstance(body, dict):
        return None
    ids = body.get("ids")
    if not isinstance(ids, list) or len(ids) > SPAWN_BATCH_MEMBERS_MAX:
        return None
    if not all(isinstance(i, str) and i.strip() for i in ids):
        return None
    return [i.strip() for i in ids]


def _release_caller_owns(request: web.Request, agent_id: str) -> bool:
    """Whether this request comes from run *agent_id* itself, attested.

    A run may release only its OWN wait. The caller must be internal, declare
    ``X-Session-Key: subagent:<agent_id>`` exactly, and have the transport
    attest that key (``session_key_is_attested``). The dashboard owner's
    cookie surface does not qualify: the tool is the only caller.
    """
    if request.get("internal_auth") is not True:
        return False
    caller = request.headers.get("X-Session-Key", "")
    if not isinstance(caller, str) or caller != f"subagent:{agent_id}":
        return False
    from kiro_crew.member_memory_auth import session_key_is_attested

    try:
        return session_key_is_attested(request, caller)
    except Exception:  # noqa: BLE001 - an attestation that cannot be read refuses
        logger.debug("release-deferred attestation failed for %s", agent_id, exc_info=True)
        return False


async def api_spawn_release_deferred(request: web.Request) -> web.Response:
    """POST /api/spawn/{agent_id}/release-deferred -- stop awaiting deferral-held children.

    Body ``{"ids": [...]}``: the members the run's blocked ``spawn_sub_agents``
    settled because a gate deferral holds them. The gateway stops awaiting those
    ids and resumes the run once nothing else it awaits is left. Only the run
    itself may call this. Any other caller, and a run this gateway does not hold, answers
    404 with the shape the resume route uses for an unknown run.
    """
    state: DashboardState = request.app["state"]
    manager = state.subagents
    agent_id = request.match_info["agent_id"]
    not_found = web.json_response(
        {
            "id": agent_id,
            "known": False,
            "granted": True,
            "slot_released": False,
            "error": "no such run",
            "code": "task_scope_denied",
        },
        status=404,
    )
    if not await asyncio.to_thread(_release_caller_owns, request, agent_id):
        return not_found
    if not manager:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"}, status=503
        )
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - any unparsable body is the caller's 400
        body = None
    ids = _release_ids(body)
    if ids is None:
        return web.json_response(
            {
                "error": (
                    "ids must be a list of at most " f"{SPAWN_BATCH_MEMBERS_MAX} non-empty strings"
                ),
                "code": INVALID_RELEASE_CODE,
            },
            status=400,
        )
    info = manager._agents.get(agent_id)
    if info is None or info.done:
        return not_found
    result = await manager._admission.taskq_release_deferred_async(agent_id, ids)
    if result.get("retry") is True:
        return web.json_response(
            {
                "error": "task store unavailable; retry later",
                "code": TASK_STORE_UNAVAILABLE_CODE,
                "retry": True,
            },
            status=503,
        )
    return web.json_response({"id": agent_id, **result})


async def api_spawn_adaptive(request: web.Request) -> web.Response:
    """GET /api/spawn/adaptive -- the adaptive controller's snapshot, or ``{}``.

    Exists for an OUT-OF-PROCESS reader. The controller lives in the gateway as
    a module-level registry, so ``resource_status.adaptive_state()`` is empty in
    an MCP tool server and the only number ``resource_status`` could otherwise
    print is the configured ceiling -- while the cap in force may be 1.

    Its own route under the ``/api/spawn`` prefix, which is on
    ``_MIXED_INTERNAL_API_PATHS``, so a loopback ``X-Internal-Secret`` caller
    reaches it with no allowlist change. ``/api/tasks/summary`` carries the same
    object and is NOT reachable that way (it is in neither internal bucket, and
    it also lists per-task session keys and lease owners, so admitting it would
    mean widening an auth surface to read a number).

    ``{}`` rather than 404/503 when no controller runs: "no controller here" is
    an answer, and the caller already renders a missing state as "the cap could
    not be read".

    ``throttle`` is :func:`throttle_view` over the same snapshot: the chat
    header's chip polls this route for it, so a session whose work waits behind
    a reduced cap does not read as a dead one.

    ``request_limit`` is the Kiro request limit gate's snapshot
    (``acp.request_limit_gate``), present only when a gate is installed: counts
    and timers only, no session names.

    ``pressure_recycle`` is the idle session pressure recycle's count, present
    while that layer is on or has recycled a session: a count, no session names.
    """
    from kiro_crew.agent_sdk import request_limit as request_limit_gate

    state = resource_status.adaptive_state() or {}
    exec_start, gate_start = _start_caps()
    body: dict[str, Any] = {
        "adaptive": state,
        "throttle": throttle_view(state, exec_start=exec_start, gate_start=gate_start),
    }
    limit = request_limit_gate.snapshot()
    if limit is not None:
        body["request_limit"] = limit
    recycle = _pressure_recycle_view(request)
    if recycle is not None:
        body["pressure_recycle"] = recycle
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():  # off: main's body, with no budget to report
        body["budget"] = _budget_report()
    return web.json_response(body)


def _pressure_recycle_view(request: web.Request) -> dict | None:
    """The idle session pressure recycle's count (``session_pressure_recycle.snapshot``)."""
    from kiro_crew import session_pressure_recycle

    try:
        return session_pressure_recycle.snapshot(request.app["state"].sessions)
    except Exception:
        return None


def _budget_report() -> dict[str, Any] | None:
    """The agent budget's one central report (``AgentBudget.report``): counts and ages only.

    The last reading's figures. One past its age has the next taken on a thread
    (``limit``, one at a time however many ask), which a later poll shows. ``None`` if it cannot be built, and with the
    runtime fabric off, which has no budget.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return None
    from kiro_crew.agent_budget import AGENT_BUDGET  # noqa: PLC0415 -- on only

    try:
        if AGENT_BUDGET.enabled:
            AGENT_BUDGET.limit()
        return AGENT_BUDGET.report()
    except Exception:
        logger.debug("agent budget report unavailable", exc_info=True)
        return None


def _count(value: object) -> int | None:
    """A non-negative integer count, or ``None`` for anything else (a bool too)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value)


def _start_caps() -> tuple[int | None, int | None]:
    """The live controller's fresh-start caps ``(exec, gate)``; ``None`` each without one.

    A fresh process starts the execution cap at ``exec_start`` (the user's
    ceiling in production) and the spawn gate at ``gate_start``
    (``spawn_concurrency_initial``); both are read from the policy's live
    parameters, so a hot-reloaded ceiling moves them with it.
    """
    try:
        from kiro_crew.adaptive import controller as adaptive_controller

        ctl = adaptive_controller.current()
        if ctl is None:
            return None, None
        params = ctl.policy.params
        return _count(params.exec_start), _count(params.gate_start)
    except Exception:  # noqa: BLE001 - a read for a chip must never fail the route
        logger.debug("adaptive start caps unavailable", exc_info=True)
        return None, None


#: How long after the controller's last pressure cut the chip still says the
#: host is under load. Past it a cap still below its start is a limit that has
#: not grown back: the policy regrows it only on demand at the cap or on idle,
#: so steady work below the cap keeps it low with no pressure left.
RECENT_CUT_SECS = 600.0


def _cut_recent(state: Mapping[str, Any]) -> bool:
    """Whether the last pressure cut, or exec pressure since, is within :data:`RECENT_CUT_SECS`.

    Pressure that finds the cap at its floor or inside the cooldown cuts
    nothing, so ``exec_pressure_age_secs`` keeps the load named while it lasts.
    A cut whose age the snapshot does not carry counts as recent, so a reading
    that cannot tell keeps naming the load.
    """

    def _age(value: object) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if math.isfinite(value) else None

    cut = state.get("last_cut")
    age = _age(cut.get("age_secs")) if isinstance(cut, Mapping) else None
    if age is None:
        return True
    pressure = _age(state.get("exec_pressure_age_secs"))
    return min(age, age if pressure is None else pressure) <= RECENT_CUT_SECS


def throttle_view(
    state: Mapping[str, Any] | None,
    *,
    exec_start: int | None = None,
    gate_start: int | None = None,
) -> dict[str, Any]:
    """Whether the adaptive controller holds a concurrency cut right now.

    A cut is a cap below the value a fresh process starts it at: the execution
    cap below ``exec_start`` (``exec_ceiling`` when no start is given), or the
    spawn gate paused or below ``gate_start``. A gate below its CEILING is not a
    cut -- it starts at its initial capacity and grows from there -- so without
    ``gate_start`` only a pause reads as a gate cut.

    ``queued`` is the work the controller's last sample saw waiting for an
    execution slot and ``running`` the work it saw holding one, so a cap is
    never read as occupancy. ``recent_cut`` says whether the load is current:
    the spawn gate is cut now, or the last pressure cut is recent
    (:func:`_cut_recent`). A cap still lowered past that is a limit that has
    not regrown, not a sign of load. A missing, disabled or ``fixed``-mode
    controller (which pins both caps) answers ``{"cut": False}`` and nothing else.
    """
    if not state or not state.get("enabled") or state.get("mode") == "fixed":
        return {"cut": False}
    exec_cap = _count(state.get("effective_exec_cap"))
    exec_configured = exec_start if exec_start is not None else _count(state.get("exec_ceiling"))
    gate_cap = _count(state.get("spawn_gate_capacity"))
    paused = bool(state.get("paused"))
    exec_cut = exec_cap is not None and exec_configured is not None and exec_cap < exec_configured
    gate_cut = paused or (gate_cap is not None and gate_start is not None and gate_cap < gate_start)
    last = state.get("last_sample")
    queued = _count(last.get("queued")) if isinstance(last, Mapping) else None
    running = _count(last.get("running")) if isinstance(last, Mapping) else None
    return {
        "cut": exec_cut or gate_cut,
        "exec": {"cap": exec_cap, "configured": exec_configured, "cut": exec_cut},
        "gate": {"cap": gate_cap, "configured": gate_start, "cut": gate_cut, "paused": paused},
        "queued": queued or 0,
        "running": running or 0,
        "recent_cut": gate_cut or _cut_recent(state),
    }


async def api_spawn_lanes(request: web.Request) -> web.Response:
    """GET /api/spawn/lanes -- per-lane depth, running/waiting counts and the cap view."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "spawn.lanes")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    manager = state.subagents
    if not manager:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"}, status=503
        )
    return web.json_response(await manager._admission.lane_snapshot_async())


def setup_spawn_resume_routes(app: web.Application) -> None:
    """Register the resume-hold, deferred-release, lanes and adaptive routes (under ``/api/spawn``)."""
    # ``lanes`` and ``adaptive`` are literal segments; the caller registers these
    # BEFORE the ``/api/spawn/{agent_id}`` route so neither is read as a run id.
    app.router.add_get("/api/spawn/lanes", api_spawn_lanes)
    app.router.add_get("/api/spawn/adaptive", api_spawn_adaptive)
    app.router.add_get("/api/spawn/{agent_id}/resume", api_spawn_resume)
    app.router.add_post("/api/spawn/{agent_id}/release-deferred", api_spawn_release_deferred)
