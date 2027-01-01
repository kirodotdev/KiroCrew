"""``POST /api/spawn`` and ``POST /api/spawn/{id}/continue``: admitting a run.

The request's memory mode, the parent slot's stage-boundary owner, and the
hand-off to the subagent manager that keeps the task store off the event loop.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.messaging import (
        _SPAWN_REJECTED_CODE,
        DEFERRED_QUEUED_REASONS,
        NATIVE_CHILD_NOT_RESUMABLE,
        PINNED_RUNTIME_NOTE,
        SPAWN_RUN_SCHEMA,
        DashboardState,
        KiroCrewConfig,
        ValidationError,
        _app_token_batch_refusal,
        _app_token_caller,
        _app_token_parent_refusal,
        _record_isolation_denial,
        _redact,
        _session_turn_holding,
        _spawn_scope_refusal,
        body_int,
        body_not_object_error,
        canonical_key,
        dashboard_slot_key,
        effective_session_key,
        effort_applied_note,
        effort_drop_reason,
        effort_pending_note,
        internal_memory_scope,
        ledger_of,
        parent_project_dirs,
        parent_template_spawn_policy,
        parent_work_supported,
        spawn_parent_claim,
        stopped_before_start,
        validate_tool_args,
        warm_project_agents_for_spawn,
    )


#: ``code`` for a start that was stopped while it waited, so it never ran (see
#: :func:`kiro_crew.subagent_wait_reasons.stopped_before_start`). A route that
#: tested only ``done and error`` would read that record as a started run.
STOPPED_BEFORE_START_CODE = "stopped_before_start"


def _stopped_before_start(info: Any, *, counted: bool = False) -> web.Response | None:
    """409 ``stopped_before_start`` when *info* is a start stopped while it waited.

    None for every other answer, so the caller goes on to its success body. A
    start that ended in an error is the caller's typed rejection, not this.
    ``counted`` adds ``counted: true`` for ``POST /api/spawn``, whose wave
    reconcile reads it.
    """
    if not stopped_before_start(info):
        return None
    error = "the run was stopped before it started; nothing ran"
    if counted:
        return web.json_response(
            {"error": error, "code": STOPPED_BEFORE_START_CODE, "counted": True}, status=409
        )
    return web.json_response({"error": error, "code": STOPPED_BEFORE_START_CODE}, status=409)


async def _spawn_request_memory_mode(
    state: DashboardState, request: web.Request, parent: str
) -> str:
    from kiro_crew.dashboard.external_turns import spawned_memory_mode
    from kiro_crew.dashboard.handlers._shared import resolve_session_memory_mode
    from kiro_crew.messaging.privacy_mode import strictest

    # A webhook's turn starts work that saves nothing, in a chat that saves.
    parent_mode = spawned_memory_mode(
        state, parent, await resolve_session_memory_mode(state, parent)
    )
    caller = request.headers.get("X-Session-Key", "")
    caller_mode = (
        parent_mode if caller == parent else await resolve_session_memory_mode(state, caller)
    )
    return strictest((parent_mode, caller_mode)) or "persistent"


async def _parent_run_is_silent(state: DashboardState, parent: str) -> bool:
    """Whether *parent* is a run whose completions are already silent.

    ``cron:{job_id}[:{run_id}]`` reads the cron job's own ``silent`` flag — the
    source of truth the channel leg already honors
    (``gateway_runtime/delivery._cron_job_is_silent``), through the same
    cache-backed ``get_job`` that leg uses, because this runs once per spawned
    member and a wave is 60-100 members. ``subagent:{id}`` reads the LIVE
    parent run's resolved flag, which this same rule set when IT was admitted,
    so one hop carries a silent cron down its whole spawn chain; a run no
    longer in memory — a kept conversation's first run after eviction or a
    gateway restart — answers from the ``silent`` its durable row recorded,
    read off-loop. Any other key (a tab, a channel session) is a surface the
    user watches, so its spawns stay audible.
    """
    key = str(parent or "")
    if key.startswith("cron:"):
        crons = getattr(state, "crons", None)
        if crons is None:
            return False
        try:
            job = crons.get_job(key.split(":", 2)[1])
        except Exception:
            return False
        return bool(job is not None and getattr(job, "silent", False))
    if key.startswith("subagent:"):
        run_id = key.removeprefix("subagent:")
        agents = getattr(getattr(state, "subagents", None), "_agents", None)
        rows = agents if isinstance(agents, dict) else {}
        # A kept conversation keeps its FIRST run's id in the key while a
        # continuation runs under its own id, and a completed record is
        # retained beside the active one — so the ACTIVE run under this key
        # answers first (its flag is the conversation's current resolution),
        # and only with no run still executing does a retained completed
        # record (the direct id first) answer for the conversation.
        candidates = [
            live
            for lid, live in rows.items()
            if lid == run_id or getattr(live, "conversation_key", "") == key
        ]
        info = next((live for live in candidates if not getattr(live, "done", False)), None)
        if info is None:
            info = rows.get(run_id) or next(iter(candidates), None)
        if info is not None:
            return bool(getattr(info, "silent", False))
        from kiro_crew.subagent_persistence import read_state

        try:
            row = await asyncio.to_thread(read_state, run_id)
        except Exception:
            return False
        return row is not None and row.get("silent") is True
    return False


def _slot_for_parent(state: DashboardState, parent: str) -> Any | None:
    """Return the slot a parent session key names, or one bound to it."""
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return None
    slot_name = dashboard_slot_key(parent)
    if not slot_name and parent.startswith("dashboard:"):
        slot_name = parent.removeprefix("dashboard:")
    canonical = slots.get(slot_name) if slot_name else None
    same_parent = tuple(
        candidate
        for candidate in slots.values()
        if candidate is canonical or effective_session_key(candidate) == parent
    )
    return canonical or (same_parent[0] if same_parent else None)


def _backend_name(backend: str) -> str:
    """*backend*'s id in the spelling a request uses (``"kiro"`` for Kiro's ``""``)."""
    from kiro_crew.acp_backends import POLICY_ID_BY_BACKEND

    return POLICY_ID_BY_BACKEND.get(backend, backend)


async def _failover_backend(
    raw: str, verdict: str, available: list[str]
) -> tuple[str | None, tuple[str, ...]]:
    """Walk ``agent.acp_failover``'s chain from *raw* to a member that can start
    (:func:`kiro_crew.acp_failover_chain.failover_successor`, shared with the
    run-time hop)."""
    from kiro_crew.acp_failover_chain import failover_successor

    return await failover_successor(raw, verdict, available)


def _chain_note(tried: tuple[str, ...]) -> str:
    """The refusal's suffix naming the failover members tried, or ``""`` when none was."""
    return f"; agent.acp_failover also tried {list(tried)}, and none can start" if tried else ""


def _inherited_backend_name(parent_session: object, *, member: bool) -> str:
    """The harness a spawn with no ``backend`` of its own inherits from its parent, or ``""``.

    A dashboard session created on a harness (``session_create(backend=...)``)
    hands it to its children: resolved HERE, at admission, and from then on it is
    the run's own ``backend``, so a queued run replayed after a restart and a
    ``spawn_continue`` keep it without the parent's session existing. A child
    selected as another crewmate (``crew`` / ``target_member``) runs on that Bot's
    own harness and inherits nothing, nor does any other parent.
    """
    from kiro_crew.members import session_backend_pick

    if member or not isinstance(parent_session, str):
        return ""
    picked = session_backend_pick(parent_session)
    return _backend_name(picked) if picked is not None else ""


def _kiro_cli_pick(backend: str | None, available: list[str]) -> str | None:
    """*backend*, moved onto KAS where a Bot's Kiro CLI pin runs there (one rule for every
    requested backend: :func:`~kiro_crew.agent_sdk.backends.requested_kiro_pick`)."""
    from kiro_crew.agent_sdk.backends import requested_kiro_pick

    return requested_kiro_pick(backend, available)


async def _requested_backend(
    raw: object,
) -> tuple[str | None, str | None, web.Response | None]:
    """The backend a spawn starts on, the name it replaced, or the refusal.

    ``(None, None, None)`` when the request names none: the run starts on the
    gateway default exactly as before. The middle value is the requested name
    when ``agent.acp_failover`` moved the run to another backend, else ``None``.
    The request spells backends the way a governance rule does (``"kiro"``, not
    the empty id), so an agent can name every backend and a falsy value is never
    mistaken for one.

    A backend is available when governance allows it AND this machine has it
    installed (``probe_backend``; a probe that could not decide does not block).
    Refused rather than degraded: the factory's gate would fall back to Kiro, and
    a sub-agent the orchestrator sent to another harness silently running on Kiro
    -- or failing at cold start on a harness that is not there -- is the failure
    this parameter exists to rule out. The refusal lists only what can start, so
    an agent's retry picks a backend that works.
    """
    from kiro_crew.acp_backends import POLICY_ID_BY_BACKEND, selectable_backend_values
    from kiro_crew.acp_failover_chain import can_start
    from kiro_crew.agent_sdk.backend_install import probe_backend

    if raw is None or raw == "":
        return None, None, None
    by_name = {name: backend for backend, name in POLICY_ID_BY_BACKEND.items()}
    selectable = selectable_backend_values()
    # Off the loop: a probe shells out and walks the filesystem (cached briefly).
    states = await asyncio.to_thread(lambda: {b: probe_backend(b) for b in selectable})
    # Installed after the gateway started (``restart_required``): the gateway
    # still holds the cached absence, so a start now would fail like a missing one.
    available = [b for b in selectable if can_start(states[b])]
    names = sorted(POLICY_ID_BY_BACKEND.get(b, b) for b in available)
    backend = by_name.get(raw) if isinstance(raw, str) else None
    backend = _kiro_cli_pick(backend, available)
    if backend is not None and backend in available:
        return backend, None, None

    if backend is None or backend not in states or not isinstance(raw, str):
        # Unknown, or not selectable here: never fails over.
        return (
            None,
            None,
            web.json_response(
                {
                    "error": f"backend {raw!r} is not available; choose one of {names}",
                    "code": "unknown_backend",
                    "backends": names,
                },
                status=400,
            ),
        )
    state = states[backend]
    code = "backend_restart_required" if state.restart_required else "backend_not_installed"
    # Selectable but unable to start: the operator's failover chain, when it is on
    # and names this refusal as a trigger, may start a later member instead. The
    # caller is told (see ``api_spawn``), because the prompt then goes to another
    # vendor.
    hop, tried = await _failover_backend(raw, code, available)
    if hop is not None:
        return hop, raw, None
    chain_note = _chain_note(tried)
    if state.restart_required:
        return (
            None,
            None,
            web.json_response(
                {
                    "error": (
                        f"backend {raw!r} was installed after the gateway started;"
                        f" restart the gateway to use it. Choose one of {names}{chain_note}"
                    ),
                    "code": "backend_restart_required",
                    "backends": names,
                    # The agent.acp_failover members tried; [] when none was.
                    "failover_chain": list(tried),
                },
                status=400,
            ),
        )
    # Allowed here but not installed on this machine: say how to install it.
    missing = ", ".join(state.missing_components) or "unknown"
    return (
        None,
        None,
        web.json_response(
            {
                "error": (
                    f"backend {raw!r} is not installed on this machine (missing: {missing});"
                    f" choose one of {names}{chain_note}"
                ),
                "code": "backend_not_installed",
                "backends": names,
                # "" when the probe names no installer for this backend.
                "install_command": state.install_command,
                "install_instructions": state.install_instructions,
                "failover_chain": list(tried),
            },
            status=400,
        ),
    )


def _qualified_model_refusal(
    request: web.Request,
    model: str,
    backend: str | None,
    raw_backend: object,
    *,
    strands_foreign: bool = False,
) -> web.Response | None:
    """Refuse a ``provider/model`` id that the backend this request names cannot take.

    Bare and bracketed names, and a request that names no backend, keep the shape
    check alone. A backend takes such ids when the models picker lists its models:
    one that resolves its model from an advertised list, or one that takes its model
    at launch (Strands, whose every model but ``auto`` is ``<provider>/<model>``), for
    an id :func:`strands_model_is_foreign` reads as its own (*strands_foreign*, computed off
    the loop by the caller): the launch drops any other.
    Once a backend has advertised a list, the id must be on it, read as the models
    picker reads it. An empty list is trusted.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard.handlers.agents import _advertised_backend_models

    if backend is None or "/" not in model:
        return None
    # The two checks ``GET /api/models`` lists a backend's models by, the launch one
    # narrowed to the ids the Strands launch keeps.
    if not (
        capabilities_for(backend).resolves_model_from_advertised_list
        or (backend in ACP_BACKENDS_MODEL_AT_LAUNCH and not strands_foreign)
    ):
        return web.json_response(
            {
                "error": f"backend {raw_backend!r} does not take provider-qualified model ids",
                "code": "model_unavailable",
            },
            status=400,
        )
    advertised = {row["model_name"] for row in _advertised_backend_models(request, backend)}
    if advertised - {"auto"} and model not in advertised:
        return web.json_response(
            {
                "error": f"model {model!r} is not among the models backend {raw_backend!r} advertises",
                "code": "model_unavailable",
            },
            status=400,
        )
    return None


async def _light_tier_pins(
    cleaned: dict[str, Any],
    model: str,
    effort: str,
    *,
    named_elsewhere: bool,
    execution: Any,
    backend: str | None,
    start_backend: str | None = None,
) -> tuple[str, str, str, str, bool]:
    """Fill a ``light`` spawn's unset model and effort: ``(model, effort, note, warning, lean)``.

    Applies only to a run the call marked ``light`` while ``agent.subagent_light_tier``
    is on, and fills only what both the call and the role pin of the kind of work it
    names (``subagent_<kind>``) left unset from the ``subagent_light`` role pins. A
    model or effort the call names wins, then the kind's role pin, then the light
    one. With the setting
    off the flag is ignored silently, like the setting itself. Anything else that
    cannot apply keeps the request exactly as it came, and *warning* says what was
    dropped; this never refuses a spawn. *named_elsewhere* is a run that names an
    agent, a crew or a backend of its own, which chose its model already. A model
    id belongs to one backend's list, so the model pin is used only where the run
    starts on the gateway default backend, the one the pin was written for. Where
    it starts is *start_backend*, resolved from the admitted *execution* and the
    run's own *backend* (``None`` for none) by ``subagent_start_backend`` when the
    caller has not already resolved it. A start backend that cannot be resolved
    keeps no model pin. *lean* is True for a run the same gates admit while
    ``agent.subagent_light_lean_context`` is on: the caller then starts it without
    the lessons and memory blocks it did not name.
    """
    from kiro_crew.mate_worker import subagent_start_backend
    from kiro_crew.subagent import _kind_role_pins
    from kiro_crew.validation_parts.input_bounds import _MODEL_NAME_RE

    if cleaned.get("light") is not True:
        return model, effort, "", "", False
    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    except Exception:
        return model, effort, "", "light ignored: the configuration could not be read", False
    agent_cfg = cfg.agent
    if not agent_cfg.subagent_light_tier:
        return model, effort, "", "", False
    if named_elsewhere:
        ignored = "light ignored: the run names its own agent, crew or backend"
        return model, effort, "", ignored, False
    lean = agent_cfg.subagent_light_lean_context
    light_model = agent_cfg.role_models.get("subagent_light", "")
    light_effort = agent_cfg.role_efforts.get("subagent_light", "")
    starts_on = start_backend
    if starts_on is None:
        try:
            starts_on = await asyncio.to_thread(subagent_start_backend, cfg, execution, backend)
        except Exception:
            starts_on = None
    kind_model, kind_effort = _kind_role_pins(cfg, str(cleaned.get("task_kind") or ""), starts_on)
    if starts_on is None:
        kind_model = ""
    pin_model = "" if model or kind_model else light_model
    pin_effort = "" if effort or kind_effort else light_effort
    on_default_backend = starts_on == agent_cfg.acp_backend
    warning = ""
    if pin_model and not (on_default_backend and _MODEL_NAME_RE.match(pin_model)):
        pin_model = ""
        warning = "light model dropped: agent.role_models.subagent_light is not usable here"
    # Name only the pins this call needed and found empty.
    unset = [
        key
        for key, needed, pin in (
            (
                "agent.role_models.subagent_light",
                not model and not kind_model,
                light_model,
            ),
            (
                "agent.role_efforts.subagent_light",
                not effort and not kind_effort,
                light_effort,
            ),
        )
        if needed and not pin
    ]
    if not (pin_model or pin_effort) and unset and not warning and not lean:
        warning = f"light ignored: {' and '.join(unset)} {'is' if len(unset) == 1 else 'are'} unset"
    note = ""
    if pin_model or pin_effort:
        note = "light tier: " + ", ".join(
            part
            for part in (
                f"model {pin_model}" if pin_model else "",
                f"reasoning_effort {pin_effort}" if pin_effort else "",
            )
            if part
        )
    return pin_model or model, pin_effort or effort, note, warning, lean


def _app_bot_spawn_refusal(
    request: web.Request, own: Any, admitted: Any, *, crew: str, config: Any = None
) -> web.Response | None:
    """The answer for an app caller whose run would be a Bot's, or ``None``.

    An app does not reach a Bot's own memory or chat by naming the Bot, the rule
    the App Kit SDK's spawn holds (``apps.spawn_sdk``). The claim is the request's
    own: an app token, or an agent that runs in an app's session, scheduled run
    or background run. *admitted* is the execution the run would take, from the
    ``crew`` / ``target_member`` it names or from the parent session it names;
    *own* is the caller's attested execution, which an app token does not have.
    A caller that already runs as that Bot keeps handing work to itself
    (``execution_context.is_same_bot``), and a row on the shared store with
    nothing of a Bot's own is not judged
    (``execution_context.is_bot_own_execution``).

    A named Bot answers as a member that does not exist, and a Bot's parent
    session as an identity this caller cannot vouch for: the two bodies the route
    already gives. Nothing has been handed to the subagent manager yet, so
    neither carries ``counted``.
    """
    app = request.get("app")
    if not isinstance(app, str) or not app:
        return None
    from kiro_crew.execution_context import is_bot_own_execution, is_same_bot

    if not is_bot_own_execution(admitted, config) or is_same_bot(own, admitted):
        return None
    _record_isolation_denial(
        app,
        "spawn.create",
        f"crew={crew}" if crew else "parent_session",
        "an app's run cannot be a Bot's",
    )
    if crew:
        return web.json_response(
            {"error": "The target member does not exist.", "code": "unknown_member"}, status=404
        )
    return web.json_response(
        {
            "error": "The execution identity is unavailable; Global memory was not used.",
            "code": "member_identity_unavailable",
        },
        status=409,
    )


def _app_token_spawn_refusal(
    request: web.Request, agent: str, parent_session: str
) -> web.Response | None:
    """The answer for an app token whose spawn the App Kit SDK would refuse.

    An app token is not the owner. Its run is held to what ``apps.spawn_sdk``
    holds an app's run to: it names one of the app's own agents, and it reports
    into no session but the app's own (:func:`_app_token_parent_refusal`). An
    empty name is refused here because it would run the host's default agent and
    skip the agent checks; a name that is not the app's own is refused by the
    gate, which the route hands the app (``app=``) so the same gate also judges
    the spawn under the app's profile and records the run under the app.
    ``approval_mode: "auto"`` is then what the SDK passes for the same run: an
    unattended run of the app's own agent, bounded by that agent's tools.
    Nothing has reached the subagent manager, so neither body carries
    ``counted``.
    """
    app = _app_token_caller(request)
    if not app:
        return None
    if not agent.strip():
        reason = (
            f"spawn for app {app!r} requires a named agent: an app starts only its own "
            f"agents ({app}--*)"
        )
        _record_isolation_denial(app, "spawn.create", "agent=", reason)
        return web.json_response({"error": reason, "code": _SPAWN_REJECTED_CODE}, status=400)
    return _app_token_parent_refusal(request, parent_session, "spawn.create")


def _granted_approval_mode(
    request: web.Request,
    state: Any,
    parent_session: str,
    asked: str,
    withheld: bool = False,
    follows: bool = False,
) -> str:
    """The approval mode the run is admitted with: *asked*, or ``""`` when it would
    approve more than the caller's own session already does.

    ``"auto"`` approves every tool call of the run, so it is kept only where it was
    already chosen: the owner's own dashboard request, an app token (its run is held
    to the app's own agents, as for the App Kit SDK), a parent session that is
    trusted, a scheduled job set to auto (the mode its ``spawn_run`` forwards), or a
    sub-agent that itself runs auto. A caller *withheld* the owner's grants (a
    non-owner's channel turn, ``messaging.owner_grants``) keeps none of the last three.
    Work of a scheduled job's own (*follows*) keeps none of them once the job left Trust.
    The internal secret shows only that the caller runs on this machine, so an
    internal caller with no session keeps nothing; the manager still applies the
    global ``agent.approval_mode`` to a run with no parent. The parent named here was
    matched to the caller's own session by ``internal_memory_scope`` before this runs.
    ``""`` never approves more than the session, so it is the safe answer when a check
    cannot be read.
    """
    if asked != "auto":
        return asked
    if request.get("internal_auth") is not True and (
        request.get("app") == "" or _app_token_caller(request)
    ):
        return asked
    from kiro_crew.cron import cron_job_id_from_session_key
    from kiro_crew.cron_service.fields import effective_job_approval_mode
    from kiro_crew.dashboard import deny_override
    from kiro_crew.subagent_manager.turn_session import approval_policy_of, job_withdrew

    manager = state.subagents
    try:
        run = None
        if parent_session.startswith("subagent:"):
            run = manager.get(parent_session.removeprefix("subagent:"))
        # A continuation runs on its first run's key, and can hang off another session.
        live = deny_override.live_run_on(state, parent_session) or run
        root = getattr(live, "root_session_key", "") or parent_session
        if not withheld and not job_withdrew(manager, parent_session, root, follows):
            if parent_session and approval_policy_of(manager, parent_session) == "auto":
                return asked
            job_id = cron_job_id_from_session_key(parent_session)
            get_job = getattr(getattr(state, "crons", None), "get_job", None)
            job = get_job(job_id) if job_id and callable(get_job) else None
            if job is not None and effective_job_approval_mode(job.approval_mode) == "auto":
                return asked
            if run is not None and not run.done and run.approval_mode == "auto":
                return asked
    except Exception:  # noqa: BLE001 - an unreadable grant keeps the session's own mode
        pass
    _record_isolation_denial(
        "internal",
        "spawn.approval_mode",
        f"parent_session={parent_session}" if parent_session else "parent_session=",
        "approval_mode 'auto' is not granted to this caller; the run keeps its session's mode",
    )
    return ""


async def api_spawn(request: web.Request) -> web.Response:
    """POST /api/spawn — spawn a subagent.

    Invariant: every error returned after ``state.subagents.spawn`` is called
    must include ``counted: true``. The manager counts submissions on entry;
    omitting the flag would make ``spawn_run`` reconcile the member again and
    could close a batch wave early.
    """
    # Owner identity is a property of a dashboard-user request: ``app == ""`` is
    # the class ``is_owner_dashboard_request`` can rule on at all. The other two
    # caller classes keep the control that already governs them -- an
    # ``X-Internal-Secret`` loopback process is admitted by the constant-time
    # secret match and reaches here with ``app`` ABSENT, and an app token is
    # confined to its manifest's declared paths by ``_enforce_app_scope``.
    if request.get("internal_auth") is not True and request.get("app") == "":
        # Body-scope import, like the sibling gates in this package
        # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
        # reaches back into sibling handler modules, so importing the helper at
        # module scope from here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "spawn.create")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    if not state.subagents:
        return web.json_response({"error": "subagents not available"}, status=503)
    from kiro_crew.dashboard import approve_for_me, deny_override
    from kiro_crew.dashboard.handlers._shared import _run_of_key
    from kiro_crew.messaging import owner_grants

    # The attempt holding the caller's own session when this request arrived, read
    # before the handler awaits anything (the body, the attestation read, the
    # memory-mode read): a tool call reaches the gateway under the turn that issued
    # it, and a turn cut while the handler awaits must not lend its successor's
    # attempt to the spawn. Used below only when the body names that same session.
    caller_session = request.headers.get("X-Session-Key", "")
    arrived_under = _session_turn_holding(request, state, caller_session or None)
    # Whether the issuing turn follows its chat's mode, read here for the same reason.
    arrived_follows = deny_override.asking_turn_follows(request, state)
    arrived_approve_for_me = approve_for_me.asking_turn_holds(request, state)
    arrived_askers = approve_for_me.asking_agents(request, state)
    arrived_senders = deny_override.asking_senders(request, state)
    # Whether the issuing turn's sender is denied the owner's grants, read here for
    # the same reason. The header only ever takes grants away.
    arrived_withheld = owner_grants.dispatch_withheld(state, caller_session, run_of_key=_run_of_key)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    # The parent's project scope, read as soon as the request names its parent
    # and before any later await (the backend probe, the memory-scope and
    # record reads), so a parent session that ends meanwhile cannot shrink the
    # scope the gate checks now and the queued row records. Dict reads only;
    # a non-string parent is refused below and reads no scope here.
    asked_parent = body.get("parent_session", "")
    parent_dirs = list(parent_project_dirs(asked_parent)) if isinstance(asked_parent, str) else []
    try:
        cleaned = validate_tool_args(
            {
                "task": body.get("task", ""),
                "agent": body.get("agent", ""),
                "max_turns": body.get("max_turns", 0),
                "cwd": body.get("cwd", ""),
                "isolate": body.get("isolate", ""),
                "model": body.get("model", ""),
                "reasoning_effort": body.get("reasoning_effort", ""),
                "include_memory": body.get("include_memory", True),
                "include_lessons": body.get("include_lessons", True),
                "include_project": body.get("include_project", True),
                # The dict is CLOSED -- validate_tool_args only sees what is
                # listed here -- so omitting a schema field silently disables it
                # rather than failing. That is what made the crew delegation
                # below unreachable: the block, its unknown_crew refusal and its
                # store resolution all ran off a value that was always None.
                "crew": body.get("crew", ""),
                "target_member": body.get("target_member", ""),
                "backend": body.get("backend", ""),
                "label": body.get("label", ""),
                "task_kind": body.get("task_kind", ""),
                **({"light": body["light"]} if isinstance(body.get("light"), bool) else {}),
            },
            SPAWN_RUN_SCHEMA,
        )
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "validation_error"}, status=400)
    task = (cleaned.get("task") or "").strip()
    if not task:
        return web.json_response({"error": "task is required"}, status=400)
    requested_backend = cleaned.get("backend") or _inherited_backend_name(
        asked_parent, member=bool(cleaned.get("crew") or cleaned.get("target_member"))
    )
    backend, failover_from, backend_refusal = await _requested_backend(requested_backend)
    if backend_refusal is not None:
        return backend_refusal
    # The name of the backend the run starts on, as the request spells it.
    ran_on = _backend_name(backend) if backend is not None else None
    requested_model = cleaned.get("model") or ""
    from kiro_crew.agent_sdk.drivers.acp import strands_model_is_foreign

    # Off the loop: a Strands id is checked against the saved provider list.
    strands_foreign = "/" in requested_model and await asyncio.to_thread(
        strands_model_is_foreign, requested_model
    )
    model_refusal = _qualified_model_refusal(
        request, requested_model, backend, ran_on, strands_foreign=strands_foreign
    )
    if model_refusal is not None:
        return model_refusal
    parent_session = body.get("parent_session", "")
    if not isinstance(parent_session, str):
        return web.json_response(
            {"error": "parent_session must be a string", "code": "invalid_parent_session"},
            status=400,
        )
    _, refusal = await internal_memory_scope(
        request, "spawn.create", claimed_session=spawn_parent_claim(request, parent_session)
    )
    if refusal is None:
        refusal = _app_token_spawn_refusal(request, cleaned.get("agent") or "", parent_session)
    if refusal is not None:
        return refusal
    try:
        admitted_mode = await _spawn_request_memory_mode(state, request, parent_session)
    except (OSError, ValueError):
        return web.json_response(
            {
                "error": "The originating session's memory mode is unavailable.",
                "code": "memory_unavailable",
            },
            status=409,
        )
    # approval_mode is an HTTP API parameter passed by the SDK, NOT an MCP
    # tool argument from the LLM.  Validated inline here rather than in
    # SPAWN_RUN_SCHEMA because it is a transport-layer param, not a
    # tool-schema param.  `silent` arrives from both the SDK and the tools:
    # spawn_run and spawn_sub_agents carry it as a call-level field
    # (docs/decisions/, "a silent parent's sub-agent completions never ring
    # the bell").
    #
    # The internal secret admits any local process, so ``auto`` is kept only where
    # the caller's own session already has it (``_granted_approval_mode``).
    approval_mode = body.get("approval_mode", "")
    if approval_mode not in ("", "auto"):
        return web.json_response({"error": "approval_mode must be '' or 'auto'"}, status=400)
    from kiro_crew.dashboard import answering_mode

    await answering_mode.refresh_job(parent_session, state)
    _follows = arrived_follows and bool(parent_session) and parent_session == caller_session
    approval_mode = _granted_approval_mode(
        request, state, parent_session, approval_mode, arrived_withheld, _follows
    )
    silent = body.get("silent", False)
    if not isinstance(silent, bool):
        silent = str(silent).lower() in ("true", "1", "yes")
    # A silent parent makes every spawn under it silent (the same decision):
    # OR, not a default the caller can override, because a silent cron's
    # sub-agents — and any THEY spawn — never ring the bell. One hop carries
    # the whole chain: the parent's own flag was resolved by this same rule
    # when IT was admitted.
    if not silent:
        silent = await _parent_run_is_silent(state, parent_session)
    # keep=True marks the run's session as a continuable conversation
    # (spawn_continue can dispatch follow-up turns into it). Transport-layer
    # param like silent/approval_mode.
    keep = body.get("keep", False)
    if not isinstance(keep, bool):
        keep = str(keep).lower() in ("true", "1", "yes")
    agent = cleaned.get("agent") or ""
    from kiro_crew.dashboard.handlers._shared import member_request_scope
    from kiro_crew.execution_context import (
        ExecutionContext,
        MemoryStoreRef,
        derive_execution,
        read_session_execution,
        recordless_parent_execution,
    )

    crew = cleaned.get("target_member") or cleaned.get("crew") or ""
    if (
        cleaned.get("target_member")
        and cleaned.get("crew")
        and cleaned["target_member"] != cleaned["crew"]
    ):
        return web.json_response(
            {"error": "Conflicting target members", "code": "invalid_target_member"}, status=400
        )
    try:
        caller = await member_request_scope(request)
        parent_execution = caller.execution
        if parent_execution is None and parent_session:
            parent_execution = await asyncio.to_thread(read_session_execution, parent_session)
        # The parent agent spec's ``availableAgents`` declaration, read off-loop
        # from the template the record named, so the gate needs neither a second
        # record read nor a directory scan on the loop. A parentless request has
        # no declaration to honour: the synthesized context below carries the
        # CHILD's template, which must not be mistaken for a parent.
        parent_spawn_policy = (
            await asyncio.to_thread(
                parent_template_spawn_policy,
                parent_session,
                parent_execution.template_id,
                parent_dirs,
            )
            if parent_execution is not None
            else ("", (), ())
        )
        if parent_session.startswith("cron:"):
            from dataclasses import replace

            from kiro_crew.subagent import with_cron_dispatched_policy

            parent_spawn_policy = await asyncio.to_thread(
                with_cron_dispatched_policy,
                parent_session,
                parent_execution,
                parent_spawn_policy,
                parent_dirs,
            )
            dispatched = parent_spawn_policy[0]
            if parent_execution is not None and dispatched != parent_execution.template_id:
                from kiro_crew.mate_worker import MATE_WORKER_AGENT

                # The child inherits the agent this fire runs, as the record path does;
                # member, store and mode stay the scheduler's. A Bot's worker is the
                # template selection its fire wrote, as a worker its thread opens is.
                parent_execution = (
                    parent_execution.with_template(dispatched, dispatched)
                    if dispatched == MATE_WORKER_AGENT
                    else replace(parent_execution, template_id=dispatched)
                )
        if parent_execution is None and parent_session and not agent:
            # A parent with no execution record yet (a channel conversation whose
            # first turn is not saved) hands its child its live selection, as
            # ``resolve_spawn_execution`` does, instead of the default template below.
            inherited = state.sessions.get_agent_selection(parent_session)
            if inherited != ("template", ""):
                parent_execution = await asyncio.to_thread(
                    recordless_parent_execution,
                    inherited,
                    agent="",
                    memory_store="",
                    memory_mode=admitted_mode,
                    app="",
                )
        if parent_execution is None:
            parent_execution = ExecutionContext(
                None, MemoryStoreRef("default"), "template", agent or "kirocrew"
            )
        config = await asyncio.to_thread(KiroCrewConfig.load) if crew else None
        if crew and config is not None and crew not in config.agents:
            return web.json_response(
                {"error": "The target member does not exist.", "code": "unknown_member"},
                status=404,
            )
        admitted_execution = derive_execution(
            parent_execution,
            target_member=crew or None,
            config=config,
            requested_mode=admitted_mode,
        )
        refused = _app_bot_spawn_refusal(
            request, caller.execution, admitted_execution, crew=crew, config=config
        )
        if refused is not None:
            return refused
        child_memory_store = admitted_execution.store.legacy_name
    except (OSError, ValueError) as exc:
        return web.json_response(
            {"error": str(exc), "code": "member_identity_unavailable"}, status=409
        )
    # The admitted execution can select a crewmate worker backend even when the
    # request names none. Resolve it off-loop once and use the same answer for
    # light-tier precedence, receipt reporting and the sharing-plan note.
    start_backend: str | None = None
    try:
        if config is None:
            config = await asyncio.to_thread(KiroCrewConfig.load)
        from kiro_crew.mate_worker import subagent_start_backend

        start_backend = await asyncio.to_thread(
            subagent_start_backend, config, admitted_execution, backend
        )
    except Exception:
        pass
    # The effort receipt keeps ``None`` for a run that starts on the gateway
    # default, which its verdicts describe as the Kiro family. A run that names a
    # kind is judged on the backend the admitted execution moves it to, where its
    # kind's model is scoped; a run that names none keeps its receipt as it was.
    receipt_backend = backend
    if (
        cleaned.get("task_kind")
        and backend is None
        and start_backend is not None
        and config is not None
        and start_backend != config.agent.acp_backend
    ):
        receipt_backend = start_backend
    max_turns = cleaned.get("max_turns") or 0
    cwd = cleaned.get("cwd") or ""
    # With the runtime fabric on, the MCP servers the run carries: its kind's kept set
    # plus what the call names. Body-scope, like the sibling imports here: this module
    # is composed into the handler facade's namespace.
    from kiro_crew.edition_locks import runtime_fabric_on

    fabric = runtime_fabric_on()
    mcp_receipt: dict[str, Any] = {}
    if fabric:
        from kiro_crew.agent_sdk.kas_subagent_runs import own_agents_keep_their_servers as own
        from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
        from kiro_crew.dashboard.spawn_mcp_scope import spawn_mcp_scope, turn_is_a_persons_own

        # A person's own typed turn in their own unnarrowed chat: every server, as on main.
        held = arrived_under is not None and parent_session == caller_session
        held = held and state.sessions.turn_token(caller_session) == arrived_under
        slot = state.get_slot(dashboard_slot_key(caller_session)) if held else None
        wide = slot is not None and turn_is_a_persons_own(slot)
        wide = wide and body.get("mcp_servers") is None and admitted_execution.mcp_selection is None
        wide = wide and await asyncio.to_thread(own, admitted_execution.template_id, caller_session)
        if not wide:
            admitted_execution, mcp_receipt, mcp_refusal = await spawn_mcp_scope(
                body.get("mcp_servers"), admitted_execution, agent=agent, backend=backend, cwd=cwd
            )
            if mcp_refusal is not None:
                return mcp_refusal
    model = cleaned.get("model") or ""
    reasoning_effort = cleaned.get("reasoning_effort") or ""
    # A worker naming its own agent is the omitted spawn (``resolve_spawn_agent``
    # drops the name at admission), so the light tier treats it as one too.
    from kiro_crew.mate_worker import names_own_worker

    named_own_worker = (
        not crew
        and not _app_token_caller(request)
        and not admitted_execution.app
        and names_own_worker(agent, admitted_execution)
    )
    model, reasoning_effort, light_note, light_warning, light_lean = await _light_tier_pins(
        cleaned,
        model,
        reasoning_effort,
        named_elsewhere=bool((agent and not named_own_worker) or crew or cleaned.get("backend")),
        execution=admitted_execution,
        backend=backend,
        start_backend=start_backend,
    )
    if "light" in body and not isinstance(body["light"], bool):
        light_warning = "light ignored: it must be true or false"
    if light_lean:
        # A block the call named true stays; every other one is withheld, and the
        # child is told by name what it lacks (``include_*`` below).
        withheld = [g for g in ("memory", "lessons") if body.get(f"include_{g}") is not True]
        for group in withheld:
            cleaned[f"include_{group}"] = False
        if withheld:
            lean_note = f"lean context: withheld {', '.join(withheld)}"
            light_note = "; ".join(part for part in (light_note, lean_note) if part)
    # ``memory_default`` is sent only by the model's spawn tools, for a call that
    # left include_memory unset; ``agent.subagent_memory`` then decides. A person's
    # spawn and a crew delegation never carry it, so they keep memory as before.
    memory_shadow = False
    if (
        body.get("memory_default") is True
        and not crew
        and cleaned.get("include_memory", True) is not False
    ):
        from kiro_crew.context_assembly.inclusion import (
            CHILD_MEMORY_SHADOW,
            CHILD_MEMORY_WITHHOLD,
            child_memory_mode,
        )

        memory_mode = child_memory_mode()
        if memory_mode == CHILD_MEMORY_WITHHOLD:
            cleaned["include_memory"] = False
        memory_shadow = memory_mode == CHILD_MEMORY_SHADOW
    can_work = parent_work_supported(state, parent_session)
    # Batch/wave identity (transport-layer params from spawn_run MCP, like
    # approval_mode/silent above): validated inline, bounded, never LLM-schema.
    batch_id = str(body.get("batch_id", "") or "")[:32]
    if batch_id and not batch_id.isalnum():
        return web.json_response({"error": "batch_id must be alphanumeric"}, status=400)
    if batch_id:
        refusal = _app_token_batch_refusal(
            request,
            parent_session,
            batch_id=batch_id,
            allow_new_batch=True,
            operation="spawn.create",
        )
        if refusal is not None:
            return refusal
    # The ``spawn_sub_agents`` call this member belongs to (transport-layer, set
    # by kirocrew-core): validated like batch_id, bounded, never LLM-schema.
    call_id = body.get("call_id", "") or ""
    if (
        not isinstance(call_id, str)
        or len(call_id) > 32
        or (call_id and not (call_id.isascii() and call_id.isalnum()))
    ):
        return web.json_response(
            {
                "error": "call_id must be ASCII letters and digits, at most 32 characters",
                "code": "invalid_call_id",
            },
            status=400,
        )
    try:
        batch_total = max(0, min(body_int(body.get("batch_total", 0) or 0), 1000))
    except (TypeError, ValueError):
        batch_total = 0
    # Fair admission (Shared Crew): a child of whatever runs in the parent
    # session, charged to that work's initiator. Refused before the manager
    # counts the submission, so the refusal carries no ``counted``.
    from kiro_crew.shared_crew.admission_entry import admit_subagent

    not_noted = await deny_override.note_or_refusal(
        state, request, "", parent_session, arrived=arrived_senders
    )
    if not_noted is not None:
        return not_noted
    child_admission = await admit_subagent(request, state, parent_session)
    if child_admission.rejected:
        return child_admission.refusal_response()
    from kiro_crew.shared_crew.admission_gate import Admission
    from kiro_crew.shared_crew.admission_link import link_spawn

    run_id = await link_spawn(child_admission, state.subagents)
    if run_id is None:
        await child_admission.abandon()
        return Admission(None, "rejected", store_unavailable=True).refusal_response()
    # The async moment preceding the synchronous spawn(): warm here so the
    # on-loop, cache-only agent validation inside spawn() is a hit.
    if agent:
        await warm_project_agents_for_spawn(state, cwd)
    # The attempt of the parent's turn that issued this spawn, read when the
    # request arrived (``arrived_under``); ``None`` unless the parent's own session
    # asks while a turn holds its permit with its prompt in flight. A member of a
    # ``spawn_sub_agents`` call records it only when it is the attempt the call's
    # first member named (``ParentTurnLedger.call_attempt``), so a call cut between
    # two of its POSTs records nothing for its later members. A body with no
    # ``call_id`` (an older client, the CLI, ``spawn_run``) is judged alone.
    spawned_under = arrived_under if parent_session and parent_session == caller_session else None
    ledger = ledger_of(getattr(state, "sessions", None)) if call_id and parent_session else None
    if ledger is not None:
        spawned_under = ledger.call_attempt(canonical_key(parent_session), call_id, spawned_under)
    from kiro_crew.dashboard.card_send import card_turn_seen
    from kiro_crew.shared_crew.admission_entry import admitted_scope

    _card_seen = bool(parent_session) and card_turn_seen(request, parent_session)
    # Again: the admission above can wait, and the job can leave Trust meanwhile.
    await answering_mode.refresh_job(parent_session, state)
    with (
        admitted_scope(child_admission),
        deny_override.spawn_mode(
            state,
            _follows,
            arrived_senders,
            approve_for_me=arrived_approve_for_me,
            askers=arrived_askers,
        ),
        owner_grants.dispatching(arrived_withheld),
    ):
        info = await _spawn_on_loop(
            state,
            task,
            parent_session_key=parent_session,
            agent=agent,
            max_turns=max_turns,
            cwd=cwd,
            model=model or None,
            reasoning_effort=reasoning_effort,
            backend=backend,
            # Only on a hop, so a spawn that did not fail over passes exactly
            # what it did before.
            **({"failover_from": failover_from} if failover_from else {}),
            label=str(cleaned.get("label") or ""),
            # Only when asked, so a spawn without it passes exactly what it did before.
            **({"isolate": str(cleaned["isolate"])} if cleaned.get("isolate") else {}),
            **({"task_kind": str(cleaned["task_kind"])} if cleaned.get("task_kind") else {}),
            approval_mode=approval_mode or None,
            silent=silent,
            batch_id=batch_id,
            batch_total=batch_total,
            keep=keep,
            include_memory=cleaned.get("include_memory", True) is not False,
            include_lessons=cleaned.get("include_lessons", True) is not False,
            include_project=cleaned.get("include_project", True) is not False,
            # Only when set, so every other spawn passes exactly what it did before.
            **({"memory_shadow": True} if memory_shadow else {}),
            memory_store=child_memory_store,
            crew=crew,
            # An app token's run is the app's: the gate then holds a named agent to
            # the app's own, judges the spawn under the app's profile and records
            # the run under the app, as it does for the App Kit SDK.
            **({"app": app_token} if (app_token := _app_token_caller(request)) else {}),
            _memory_mode=admitted_mode,
            _execution_context=admitted_execution.to_record(),
            # The parent's execution, not a child record an earlier pass wrote.
            _execution_is_parent=True,
            _parent_spawn_policy=parent_spawn_policy,
            _parent_project_dirs=parent_dirs,
            **({"_preassigned_id": run_id} if run_id else {}),
            # A Dashboard card's turn, seen when this request arrived (or now): the
            # gate refuses it even if the turn was stopped during the awaits above.
            **({"_card_turn": True} if _card_seen else {}),
        )
    if not info or (info.done and info.error):
        await child_admission.abandon()
    else:
        await child_admission.attach_child(info.id, session_key=f"subagent:{info.id}")
    if not info:
        # Reached mgr.spawn (submission COUNTED at the top of spawn()) but
        # refused for capacity — tell the client so it does NOT reconcile
        # this member as a lost submission (double-count would close the
        # wave early).
        return web.json_response(
            {"error": f"capacity reached ({state.subagents.max_concurrent})", "counted": True},
            status=429,
        )
    if info.done and info.error:
        # Rejected INSIDE mgr.spawn: already counted as submitted and (for
        # batch members) announced through the completion consumer
        # (_announce_rejection). "counted" tells spawn_run's client-side
        # reconcile to skip this member.
        #
        # ``code`` is what the client switches on; ``error`` is advisory prose
        # (RFC 9457 3.1.3). Only the unknown-agent refusal mints its own
        # identifier today, because it is the only rejection a client treats
        # differently — spawn_run stops re-posting a name already refused. Every
        # other rejection reports the generic code, matching the sibling
        # /continue handler below.
        return web.json_response(
            {
                "error": info.error,
                "code": info.error_code or _SPAWN_REJECTED_CODE,
                "counted": True,
            },
            status=400,
        )
    # Accepted (and counted) by mgr.spawn, then stopped before its claim: no run
    # and no card will follow, so "spawned" would leave the caller waiting.
    stopped = _stopped_before_start(info, counted=True)
    if stopped is not None:
        return stopped
    # Recorded only when the same attempt still holds the permit after the
    # spawn. A defence that changes no outcome: an attempt that ended while the
    # spawn awaited never holds the permit again (the ledger never reuses an
    # epoch), so recording it would hold nothing, and this way the child names
    # no attempt rather than a dead one. A done read of this run is stamped only
    # under the attempt it records (``api_spawn_status``), so a mark made under
    # any other holds nothing.
    if spawned_under is not None and (
        _session_turn_holding(request, state, parent_session) == spawned_under
    ):
        info._spawned_under = spawned_under
        # A member the admission gate queued came back as a stand-in record; the
        # pump builds the real one, with the same id, when it starts it, so the
        # attempt is carried to that record (``SubagentManager.carry_spawn_attempt``).
        carry = getattr(state.subagents, "carry_spawn_attempt", None)
        if getattr(info, "queued", False) is True and not info.done and callable(carry):
            carry(info.id, spawned_under)
    resp: dict[str, object] = {
        "id": info.id,
        "task": task,
        "status": "spawned",
        "parent_work_supported": can_work,
    }
    if ran_on is not None:
        resp["backend"] = ran_on
    if failover_from is not None:
        # Moved by agent.acp_failover: the caller asked for one backend and the
        # prompt went to another vendor, so the receipt says so.
        resp["failover_from"] = failover_from
    # A row the gate DEFERRED or HELD (memory floor, critical posture, adaptive
    # cap at 0, macOS kernel memory pressure) is accepted and keyed like any
    # other -- same ``id``, counted in its wave -- but it is not running and may
    # not run for a long time: the pump re-checks it until the condition clears
    # (the pressure hold within its own bound). Saying ``spawned`` for it left
    # the caller waiting on a completion event that was not coming. ``queued``
    # names the wait; ``reason`` is the
    # kind, ``reason_detail`` the gate's own sentence. A row waiting only for a
    # slot or the stagger tick (``concurrency_limit``) keeps ``spawned``: that
    # wait is the ordinary wave shape and clears within seconds.
    queued_reason = str(getattr(info, "queued_reason", "") or "")
    if queued_reason in DEFERRED_QUEUED_REASONS:
        resp["status"] = "queued"
        resp["reason"] = queued_reason
        resp["reason_detail"] = _redact(str(getattr(info, "queued_reason_detail", "") or ""))
    # Server-side effort verdict: only this side knows the model the factory's
    # effort gate will see (explicit per-call value, else the subagent role
    # pin, else the session chain for the effective agent — a crew's pin, else
    # a non-sentinel global). Additive, optional key — reporting only, never
    # changes whether the spawn happened.
    if cleaned.get("reasoning_effort"):
        # Read the allocation-owned namespace on the loop. A reporting failure
        # cannot undo the submission or turn an unknown selection into "auto".
        selection: tuple[str, str] | None
        try:
            if agent:
                selection = ("template", agent)
            elif crew:
                selection = ("member", crew)
            elif parent_session:
                selection = state.sessions.get_agent_selection(parent_session)
            else:
                selection = ("template", "")
        except Exception:
            selection = None

        def _effort_verdict() -> tuple[str, str]:
            """The receipt field for this request's effort and its text, or ``("", "")``."""
            if (
                not isinstance(selection, tuple)
                or len(selection) != 2
                or selection[0] not in ("template", "member")
                or not isinstance(selection[1], str)
                or (selection[0] == "member" and not selection[1])
            ):
                return "", ""
            kind, verdict_agent = selection
            claim = verdict_agent if kind == "member" else ""
            # Judged on the backend the run starts on, not the gateway default.
            # At most one of the three is non-empty for a requested effort.
            for field, verdict in (
                ("effort_dropped", effort_drop_reason),
                ("effort_applied", effort_applied_note),
                ("effort_pending", effort_pending_note),
            ):
                text = verdict(
                    model,
                    reasoning_effort,
                    verdict_agent,
                    crew_agent=claim,
                    backend=receipt_backend,
                    task_kind=str(cleaned.get("task_kind") or ""),
                )
                if text:
                    return field, text
            return "", ""

        # The resolvers read config and glob ~/.kiro/agents — file I/O that
        # must not run on the gateway event loop (the same reason
        # get_or_create runs _session_model in an executor).
        field, text = await asyncio.to_thread(_effort_verdict)
        if field:
            resp[field] = text

    # Reporting only, like the effort verdict. Read from the run's own sharing
    # plan, the one decision the start and admission take, so the note can
    # never follow a copy of the pin rule. The plan reads config (file I/O),
    # so off the loop; a crew spawn already loaded it above. The run's AWS
    # binding is resolved as the run resolves it: without it a possible
    # profile split reads as dedicated and the pin is blamed for it.
    try:
        child_aws_profile = await state.subagents._run_events._resolve_child_aws_profile(info)
    except Exception:
        child_aws_profile = None

    def _runtime_note() -> str:
        manager = state.subagents
        if manager is None:
            return ""
        from kiro_crew.subagent import (
            _EFFORT_PIN_REASON,
            _dedicated_start_drops_effort,
            _selection_kind,
        )

        try:
            # Only a template run can ever take the shared arm. This reporting
            # callback runs in ``asyncio.to_thread``; load a non-crew request's
            # snapshot here rather than letting the placement helper touch disk.
            if _selection_kind(info) != "template":
                return ""
            plan_cfg = config if config is not None else KiroCrewConfig.load()
            plan = manager._sharing_plan(
                info,
                cfg=plan_cfg,
                child_aws_profile=child_aws_profile,
                start_backend=start_backend,
            )
            # As the run reads it: a level its own process would drop pins nothing.
            if getattr(plan, "reason", "") == _EFFORT_PIN_REASON and (
                _dedicated_start_drops_effort(info, plan, start_backend)
            ):
                plan = manager._sharing_plan(
                    info,
                    cfg=plan_cfg,
                    child_aws_profile=child_aws_profile,
                    start_backend=start_backend,
                    effort_dropped=True,
                )
            pins = (getattr(plan, "eff_model", ""), getattr(plan, "eff_effort", ""))
            if not any(isinstance(p, str) and p for p in pins):
                return ""
            if getattr(plan, "shared", None) is not False or getattr(info, "keep", False):
                return ""
            # Name the pin only when it is what took the share away: the same
            # run would take the shared arm without it. A backend or setting
            # that never shares, or an AWS profile binding that keeps the run
            # off the shared arm anyway, gets no note.
            if manager._should_use_session_sharing(info) is not True:
                return ""
            rules_out = manager._run_events._aws_profile_rules_out_sharing
            if rules_out(info, child_aws_profile) is True:
                return ""
        except Exception:
            return ""
        return PINNED_RUNTIME_NOTE

    runtime_note = await asyncio.to_thread(_runtime_note)
    if runtime_note:
        resp["runtime_note"] = runtime_note
    if light_note:
        resp["light"] = _redact(light_note)
    if light_warning:
        # The receipt's one key for a dropped argument: a writer appends to it.
        prior = str(resp.get("warning") or "")
        resp["warning"] = "; ".join(w for w in (prior, _redact(light_warning)) if w)
    if fabric:
        from kiro_crew.dashboard.spawn_mcp_scope import receipt_note

        resp.update(mcp_receipt)
        if mcp_note := receipt_note(mcp_receipt):
            resp["mcp_note"] = mcp_note
    if keep:
        # The conversation id is the FIRST run's id: spawn_continue targets it.
        resp["conversation"] = info.id
    if fabric:
        # A wave's first request asks (``forecast_n``); every other reply carries none.
        from kiro_crew import budget_report

        resp.update(budget_report.forecast_reply(body))
    return web.json_response(resp)


async def _spawn_on_loop(state: "DashboardState", task: str, **kwargs: Any) -> Any:
    """Spawn from an async handler WITHOUT blocking the loop on the task store.

    ``SubagentManager.spawn_async`` writes the durable row on the store's
    writer thread and only then starts the run (write-before-ack, off-loop).
    A manager without that entry -- a test double -- is spawned synchronously,
    which is the pre-queue behaviour those doubles model.
    """

    subagents = state.subagents
    assert subagents is not None  # every caller checked ``state.subagents`` first
    spawn_async = getattr(subagents, "spawn_async", None)
    if inspect.iscoroutinefunction(spawn_async):
        return await spawn_async(task, **kwargs)
    return subagents.spawn(task, **kwargs)


async def _continue_on_loop(state: "DashboardState", conv_id: str, task: str, **kwargs: Any) -> Any:
    """:func:`_spawn_on_loop` for continuations: ``continue_conversation_async``
    writes the durable row off-loop; a double without it continues synchronously."""

    subagents = state.subagents
    assert subagents is not None
    continue_async = getattr(subagents, "continue_conversation_async", None)
    if inspect.iscoroutinefunction(continue_async):
        return await continue_async(conv_id, task, **kwargs)
    return subagents.continue_conversation(conv_id, task, **kwargs)


async def api_spawn_continue(request: web.Request) -> web.Response:
    """POST /api/spawn/{agent_id}/continue — follow-up turn on a conversation.

    ``agent_id`` is the conversation id (the first keep=True run's id). Mints
    a NEW run on the same underlying session (resumed via session/load), so
    the follow-up executes with the conversation's accumulated context. It follows its
    chat's mode when the turn that asks does, whichever turn started the conversation.
    """
    from kiro_crew.dashboard import approve_for_me, deny_override
    from kiro_crew.dashboard.handlers._shared import (
        _run_of_key,
        require_owner_for_dashboard_caller,
    )
    from kiro_crew.messaging import owner_grants

    state: DashboardState = request.app["state"]
    caller_session = request.headers.get("X-Session-Key", "")
    # All read before the handler awaits anything, as the spawn route reads them.
    arrived_follows = deny_override.asking_turn_follows(request, state)
    arrived_approve_for_me = approve_for_me.asking_turn_holds(request, state)
    arrived_askers = approve_for_me.asking_agents(request, state)
    arrived_senders = deny_override.asking_senders(request, state)
    arrived_withheld = owner_grants.dispatch_withheld(state, caller_session, run_of_key=_run_of_key)
    owner_denied = await require_owner_for_dashboard_caller(request, "spawn.continue")
    if owner_denied is not None:
        return owner_denied
    if not state.subagents:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"},
            status=503,
        )
    conv_id = request.match_info["agent_id"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    task = str(body.get("task", "") or "").strip()
    if not task:
        return web.json_response({"error": "task is required", "code": "task_required"}, status=400)
    parent_session = str(body.get("parent_session", "") or "")
    refusal = await _spawn_scope_refusal(
        request, claimed_session=spawn_parent_claim(request, parent_session)
    )
    if refusal is None:
        refusal = _app_token_parent_refusal(request, parent_session, "spawn.continue")
    if refusal is not None:
        return refusal
    try:
        admitted_mode = await _spawn_request_memory_mode(state, request, parent_session)
    except (OSError, ValueError):
        return web.json_response(
            {
                "error": "The originating session's memory mode is unavailable.",
                "code": "memory_unavailable",
            },
            status=409,
        )
    agent = str(body.get("agent", "") or "")
    model = str(body.get("model", "") or "")
    try:
        max_turns = max(0, body_int(body.get("max_turns", 0) or 0))
    except (TypeError, ValueError):
        max_turns = 0
    # The run's own cwd, resolved OFF the event loop: a continuation has to run
    # where the run ran (a project-local agent does not resolve against the pool
    # project), but reading state.json and probing the path are blocking calls and
    # `continue_conversation` is synchronous. Doing it here keeps the gateway
    # responsive even when the recorded path lives on a stalled mount.
    resumed_cwd = await asyncio.to_thread(state.subagents.recorded_cwd, conv_id)
    # After a restart the conversation is known by its first run's record alone.
    senders_known = await deny_override.continuation_senders_known(state, conv_id)
    # Noted in the conversation's chats and the asking one before the task reaches it; a
    # conversation nobody here knows is refused below as it is, noting nobody.
    if await deny_override.run_known(state, conv_id):
        not_noted = await deny_override.note_or_refusal(
            state, request, conv_id, parent_session, arrived=arrived_senders
        )
        if not_noted is not None:
            return not_noted
    from kiro_crew.shared_crew.admission_entry import admit_subagent

    child_admission = await admit_subagent(request, state, parent_session)
    if child_admission.rejected:
        return child_admission.refusal_response()
    from kiro_crew.shared_crew.admission_entry import admitted_scope
    from kiro_crew.shared_crew.admission_gate import Admission
    from kiro_crew.shared_crew.admission_link import link_spawn

    run_id = await link_spawn(child_admission, state.subagents)
    if run_id is None:
        await child_admission.abandon()
        return Admission(None, "rejected", store_unavailable=True).refusal_response()
    # The parent-silence rule applies to a follow-up turn exactly as to a
    # first spawn: a silent parent's continuation never rings, whatever the
    # kept conversation's first run resolved (the prelude's own inheritance
    # still ORs in the run's recorded flag for every other caller).
    silent = await _parent_run_is_silent(state, parent_session)
    # A scheduled job's own turn stays named as the one that asks, which ends what the run
    # holds with the job's Trust: with senders nobody knows it lends the run no mode anyway
    # (``answering_mode.run_senders_admitted``).
    _follows = (
        arrived_follows
        and (senders_known or parent_session.startswith("cron:"))
        and bool(parent_session)
        and parent_session == caller_session
    )
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.shared_crew import turn_sender

    await answering_mode.refresh_job(parent_session, state)
    # Earlier runs whose senders no record names: whatever this starts rests on them.
    _senders = turn_sender.merge(arrived_senders, () if senders_known else turn_sender.UNNAMED)
    from kiro_crew.edition_locks import runtime_fabric_on

    fabric = runtime_fabric_on()
    if fabric:
        # ``mcp_servers``: servers the run reported missing, fenced by this parent's
        # own set, written and taken back inside the continuation's own claim.
        from kiro_crew.dashboard import continue_mcp_grant

        named = body.get("mcp_servers")
        grant = continue_mcp_grant.ContinueGrant(state, named, conv_id, parent_session)
        try:
            with (
                admitted_scope(child_admission),
                deny_override.spawn_mode(
                    state,
                    _follows,
                    _senders,
                    approve_for_me=arrived_approve_for_me,
                    askers=arrived_askers,
                ),
                owner_grants.dispatching(arrived_withheld),
            ):
                info = await _continue_on_loop(
                    state,
                    conv_id,
                    task,
                    silent=silent,
                    parent_session_key=parent_session,
                    agent=agent,
                    model=model or None,
                    max_turns=max_turns,
                    cwd=resumed_cwd,
                    _memory_mode=admitted_mode,
                    **({"_preassigned_id": run_id} if run_id else {}),
                    **({"_grant": grant} if named is not None else {}),
                )
        except Exception:
            # The run may have started: spawn_async awaits more after a start. The
            # admitted child is left as the new-run route leaves it on a raise:
            # abandoning it here would end a live child's admission.
            continue_mcp_grant.logger.warning(
                "continue of %s raised in its dispatch", conv_id, exc_info=True
            )
            if grant.refusal is not None:
                return grant.refusal
            return continue_mcp_grant.dispatch_raised(grant.done is not None)
    else:
        with (
            admitted_scope(child_admission),
            deny_override.spawn_mode(
                state,
                _follows,
                _senders,
                approve_for_me=arrived_approve_for_me,
                askers=arrived_askers,
            ),
            owner_grants.dispatching(arrived_withheld),
        ):
            info = await _continue_on_loop(
                state,
                conv_id,
                task,
                silent=silent,
                parent_session_key=parent_session,
                agent=agent,
                model=model or None,
                max_turns=max_turns,
                cwd=resumed_cwd,
                _memory_mode=admitted_mode,
                **({"_preassigned_id": run_id} if run_id else {}),
            )
    if not info or (info.done and info.error):
        if not fabric:
            await child_admission.abandon()
        else:
            await continue_mcp_grant.abandon(child_admission, conv_id)
            if grant.refusal is not None:
                return grant.refusal
    else:
        # A continuation runs on its conversation's session key
        # (``subagent:<original-id>``), so that is the key its nested spawns name.
        await child_admission.attach_child(
            info.id,
            session_key=getattr(info, "conversation_key", "") or f"subagent:{info.id}",
            also=(f"subagent:{info.id}",),
        )
    if not info:
        return web.json_response(
            {
                "error": f"capacity reached ({state.subagents.max_concurrent})",
                "code": "capacity_reached",
            },
            status=429,
        )
    if info.done and info.error:
        if info.error.startswith("conversation_busy"):
            return web.json_response({"error": info.error, "code": "conversation_busy"}, status=409)
        if info.error.startswith(NATIVE_CHILD_NOT_RESUMABLE):
            # A harness-native child of a live session: the lever that exists
            # is the parent, so the refusal is a conflict, not a lookup miss.
            return web.json_response(
                {"error": info.error, "code": NATIVE_CHILD_NOT_RESUMABLE}, status=409
            )
        if info.error.startswith("conversation_gone"):
            return web.json_response({"error": info.error, "code": "conversation_gone"}, status=404)
        return web.json_response({"error": info.error, "code": _SPAWN_REJECTED_CODE}, status=400)
    stopped = _stopped_before_start(info)
    if stopped is not None:
        if not fabric:
            return stopped
        return grant.refusal if grant.refusal is not None else stopped
    if fabric:
        return web.json_response(
            {"id": info.id, "conversation": conv_id, "status": "spawned", **grant.keys}
        )
    return web.json_response({"id": info.id, "conversation": conv_id, "status": "spawned"})
