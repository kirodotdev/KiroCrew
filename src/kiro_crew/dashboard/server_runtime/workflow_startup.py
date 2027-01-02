"""The workflow service's startup.

The readiness gate installed before the bind, the off-boot restore and the KAS
workflow hooks install after credential publication, and their cancellation at
shutdown.
"""

from __future__ import annotations

import asyncio
import functools
import time
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        DashboardState,
        KiroCrewConfig,
        _autonudge_get,
        authorize_and_add_nudge,
        logger,
    )


async def _install_kas_workflow_hooks(state: DashboardState) -> None:
    """Give the KAS workflow router this gateway's hooks, its modules loaded off the loop.

    Installed on every start, switch on or off, because ``agent.kas_workflows`` can be
    turned on while the gateway runs. Importing the handlers, the triggers and the
    router (14 modules, about 60 ms) between the bind and the ``KIROCREW_READY``
    publish would sit on the gateway's boot path (``no-new-work-on-gateway-boot-path``),
    so a worker thread imports them and only the install runs on the loop. The
    workflow routes open after this has ended (:func:`_initialize_workflow_service`),
    and a dashboard chat's session start waits for it
    (``kas_workflows.chat.note_dashboard_wiring``). Nothing is installed once the
    shutdown has begun. A failure is logged and stops nothing else.
    """

    saved: list[Any] = []
    wakes: list[Any] = []

    def _import_in_thread() -> None:
        # The jobs the last gateway stop interrupted, read here; the record, which
        # the loop owns, takes them below.
        from kiro_crew.dashboard import background_tasks, interrupted_job_turns

        saved.append(background_tasks.read_interrupted())
        # The idle chats that stop left to wake; their record stays on the disk until
        # the loop holds them below.
        wakes.extend(interrupted_job_turns.take_wake())
        from kiro_crew.dashboard.handlers.chat_workflow_launch import (  # noqa: F401
            own_pick_reader,
        )
        from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter  # noqa: F401
        from kiro_crew.dashboard.kas_workflow_triggers import (  # noqa: F401
            install_kas_workflow_triggers,
        )
        from kiro_crew.kas_workflows.launch_setting import install_own_picks  # noqa: F401
        from kiro_crew.kas_workflows.router import install_turn_starter  # noqa: F401

    # Until the saved interrupted jobs are read, a stop keeps that file as it is
    # (``exit_path``): a snapshot taken before would hold none of them.
    state._interrupted_restore_pending = True
    try:
        await asyncio.to_thread(_import_in_thread)
        if state.workflow_startup_stopping:
            return
        from kiro_crew.dashboard import background_tasks as _bg_tasks
        from kiro_crew.dashboard import interrupted_job_turns

        if saved and saved[0] is not None:
            _bg_tasks.load_interrupted(saved[0])
        state._interrupted_restore_pending = False
        # A list read before that load ended showed none of them: read again.
        _bg_tasks.interrupted_loaded(state)
        if wakes:
            interrupted_job_turns.wake_after_start(state, wakes[0], wakes[1])
        # Loaded by the thread above, so these imports only read sys.modules.
        from kiro_crew.dashboard.handlers.chat_workflow_launch import own_pick_reader
        from kiro_crew.dashboard.handlers.kas_workflows import (
            observe_turn_starter,
            start_kas_boot_recovery,
        )
        from kiro_crew.dashboard.kas_workflow_triggers import install_kas_workflow_triggers
        from kiro_crew.kas_workflows.launch_setting import install_own_picks
        from kiro_crew.kas_workflows.router import install_turn_starter

        # A chat's session start sets the session to the chat's "Use workflows" pick.
        install_own_picks(own_pick_reader(state))
        # A KAS workflow run's end is shown in its chat as an observe turn; the
        # router (created only on first use) sends it through the chat slots.
        install_turn_starter(observe_turn_starter(state))
        # Bell notes for held asks, the outcome/note rows and the run-change
        # frames on /api/ws reach the dashboard only through these hooks.
        install_kas_workflow_triggers(state)
        # Reattach this gateway's own interrupted runs once KAS's owner window
        # has passed; it gates itself on the backend and the KAS switch.
        start_kas_boot_recovery(state)
    except Exception:  # noqa: BLE001 -- the gateway runs on without them
        logger.warning("KAS workflow hooks not installed", exc_info=True)
    try:
        # Background jobs: the idle hold, the RSS relief, the run-time limit and the
        # engine-exit record (each one off while its Feature Preview is off).
        from kiro_crew.dashboard import background_tasks

        background_tasks.install(state)
    except Exception:  # noqa: BLE001 -- the gateway runs on without them
        logger.warning("background task hooks not installed", exc_info=True)


async def _initialize_workflow_service(state: DashboardState) -> None:
    """Restore fully off the boot path; publish only on the owning loop."""
    service = None
    attachment_started = False
    try:
        from kiro_crew.dashboard.handlers import workflows as wf_handlers
        from kiro_crew.dashboard.workflow_inject import DELIVERY_TASK, inject_bound_workflow_result
        from kiro_crew.dashboard.workflow_session_port import WorkflowSessionPort
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls
        from kiro_crew.workflows.service import WorkflowService

        def _wf_on_event(run_id: str, event_json: dict) -> None:
            try:
                sess = ""
                svc = getattr(state, "workflow_service", None)
                if svc is not None:
                    h = svc.registry.get(run_id)
                    if h is not None:
                        sess = h.session_key
                safe_event = wf_handlers._redact_obj(event_json)
                state.broadcast_ws(
                    "workflow_run_event",
                    {"run_id": run_id, "session_key": sess, **safe_event},
                )
            except Exception:
                logger.debug("workflow on_event broadcast failed", exc_info=True)

        def _wf_on_done(run_id: str, snapshot: dict) -> None:
            def _auto_turn(slot: Any, snap: dict) -> None:
                try:
                    from kiro_crew.dashboard.chat import _run_chat
                    from kiro_crew.dashboard.chat_utils_injected_rows import (
                        WORKFLOW_FOLLOWUP_KIND,
                    )
                    from kiro_crew.dashboard.external_turns import child_report_mark

                    raw_name = snap.get("name") or snap.get("run_id", run_id)
                    name, _ = redact_exfiltration_urls(str(raw_name))
                    name, _ = redact_credentials(name)
                    status, _ = redact_exfiltration_urls(str(snap.get("status", "")))
                    status, _ = redact_credentials(status)
                    prompt = (
                        f"[Workflow `{name}` finished: {status}] Its result was just "
                        "posted above. The user is waiting on the answer to the "
                        "request that prompted this workflow — find that request "
                        "earlier in this conversation and answer it directly. Your "
                        "final message is the only part of this turn the user is "
                        "guaranteed to see, so make it a standalone deliverable: lead "
                        "with the answer, and keep run mechanics (which agents ran, "
                        "what was verified, what is still uncertain) to a short "
                        "closing note or a collapsed fold. If the workflow failed or "
                        "came back incomplete, say that plainly and state what is "
                        "still unknown."
                    )
                    # The gateway's words, not the person's: an `inject` row on the
                    # run and queued paths alike, and a synthetic payload for its turn,
                    # sent as injected context, so a picture its text names stays a path.
                    # The turn reports this run: started now, it takes the run from
                    # the context; queued, from the entry's meta (queue_drain).
                    from kiro_crew.tracing import workflows as trace_workflows

                    with trace_workflows.delivering(run_id):
                        started = slot.enqueue_or_run_prompt(
                            prompt,
                            functools.partial(
                                _run_chat, _synthetic_payload=True, _text_injected=True
                            ),
                            state,
                            gateway_prompt_kind=WORKFLOW_FOLLOWUP_KIND,
                            extra_meta={
                                trace_workflows.META_RUN_ID: run_id,
                                **child_report_mark(snap),
                            },
                        )
                    state.push_slots_update()
                    logger.info(
                        "workflow %s result -> chat slot %s: agent turn %s",
                        run_id,
                        getattr(slot, "key", "?"),
                        "started" if started else "queued",
                    )
                except Exception:
                    logger.warning("workflow %s auto-turn failed", run_id, exc_info=True)

            try:
                delivery = asyncio.create_task(
                    inject_bound_workflow_result(state, run_id, snapshot, on_injected=_auto_turn),
                    name=f"{DELIVERY_TASK}{snapshot.get('session_key')}",
                )
                state._background_tasks.add(delivery)
                delivery.add_done_callback(state._background_tasks.discard)
            except Exception:
                logger.debug("workflow on_done injection failed", exc_info=True)

        # Workflow agent concurrency stays at this fixed cap ON PURPOSE. Sizing it
        # from resolve_max_subagents() looks tempting (it is the sizing authority
        # in mcp_core / slack gateway / context), but the warm pool keeps a
        # SEPARATE sub-pool per agent/model/CWD identity and its own documented
        # aggregate bound is ``(max_identities + 1) * max_workers`` — 9 * this
        # value (see workflows/agent_pool.py). Feeding an auto-sized cap in here
        # would raise the worst-case resident kiro-cli workers from 9*4=36 to
        # 9*subagent_auto_max=288 and OOM the gateway on a large host. Revisit
        # only once the pool enforces ONE aggregate worker limit.
        # With the runtime fabric on, no fixed cap: every step claims the gateway's
        # agent budget before its session starts, and the warm pool is sized from it.
        from kiro_crew.edition_locks import runtime_fabric_on

        _wf_concurrency = None if runtime_fabric_on() else 4
        # The run ceiling is unaffected by that and IS config-driven.
        _wf_timeout_secs: int | None = None
        try:
            cfg = await asyncio.to_thread(KiroCrewConfig.load)
            _wf_timeout_secs = int(cfg.agent.workflow_run_timeout_secs)
        except Exception:
            logger.debug("workflow run-ceiling config unavailable; using default", exc_info=True)

        async def _wf_nudge_authorizer(
            *,
            slot_key: str,
            message: str,
            idle_secs: int,
            max_cycles: int,
            follows: bool = False,
            lends: Any = None,
        ) -> str | None:
            """Keep workflow nudges on the shared authorization/audit chokepoint. *follows*
            is whether the turn that started the run followed the chat's mode; *lends* says
            whether it still does, asked again while the loop's grant is signed."""
            from kiro_crew.autonudge import arming

            with arming(follows=follows is True, lends=lends):
                _loop, error, _status = await authorize_and_add_nudge(
                    svc=_autonudge_get(),
                    state=state,
                    slot_key=slot_key,
                    message=message,
                    idle_secs=idle_secs,
                    max_cycles=max_cycles,
                    source="workflow",
                )
            if error is not None:
                logger.info("workflow ctx.nudge not armed for %s: %s", slot_key, error)
            return error

        service = await WorkflowService.create(
            sessions=state.sessions,
            context_builder=state.context_builder,
            on_done=_wf_on_done,
            on_event=_wf_on_event,
            now_fn=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            concurrency=_wf_concurrency,
            nudge_authorizer=_wf_nudge_authorizer,
            session_port=WorkflowSessionPort(state),
            timeout_secs=_wf_timeout_secs,
        )
        # The workflow routes open only once the KAS workflow router has this
        # gateway's hooks, or their install has failed (_install_kas_workflow_hooks).
        kas_hooks = state.kas_workflow_hooks_task
        if kas_hooks is not None and not kas_hooks.done():
            await asyncio.wait({kas_hooks})
        # Cancellation cannot stop a to_thread worker. Even if the factory
        # finishes while shutdown drains it, its result must remain unpublished.
        if (
            state.workflow_startup_stopping
            or getattr(state.sessions, "admission_closed", False) is True
        ):
            state.workflow_startup_status = "stopped"
            return
        if state.task_runner is not None:
            attachment_started = True
            service.attach_task_runner(state.task_runner)
            state.task_runner.attach_workflow_service(service)
        # No await between attachment, publication and opening admission.
        state.workflow_service = service
        state.workflow_startup_status = "ready"
        logger.info("WorkflowService ready (run ceiling=%ss)", service.timeout_secs)
        # The chats of runs the restart ended were promised a result on
        # completion; each gets the failure through the normal completion notice.
        service.registry.notify_runs_ended_by_restart()
    except asyncio.CancelledError:
        state.workflow_startup_status = "stopped" if state.workflow_startup_stopping else "failed"
        raise
    except Exception:
        state.workflow_startup_status = "failed"
        logger.warning("WorkflowService unavailable", exc_info=True)
    finally:
        if state.workflow_startup_status != "ready":
            state.workflow_service = None
            if state.task_runner is not None:
                try:
                    if attachment_started:
                        state.task_runner.attach_workflow_service(None)
                finally:
                    state.task_runner.defer_workflow_attachment(
                        failed=state.workflow_startup_status == "failed"
                    )
            if service is not None and attachment_started:
                service.attach_task_runner(None)


def workflow_not_ready(state: DashboardState, path: str) -> web.Response | None:
    """The 503 for a workflow route *path* while the workflow service is not ready.

    ``None`` for any other path, and once the service is ready. The middleware below
    asks it for every request, and a change card's Owner decision for each step it runs.
    """
    # TaskRunner owns its typed mutation gate; status and cancel stay usable.
    dependent = path == "/api/workflows" or path.startswith("/api/workflows/")
    if not dependent or state.workflow_startup_status == "ready":
        return None
    failed = state.workflow_startup_status == "failed"
    return web.json_response(
        {
            "error": (
                "Workflow initialization failed; restart the gateway."
                if failed
                else "Workflows are not ready; retry later"
            ),
            "code": "workflow_initialization_failed" if failed else "workflows_unavailable",
        },
        status=503,
    )


def _register_workflow_lifecycle(app: web.Application, state: DashboardState) -> None:
    """Install gates before bind, without starting imports or disk recovery."""
    state.workflow_startup_status = "pending"
    state.workflow_startup_stopping = False
    if state.task_runner is not None:
        state.task_runner.defer_workflow_attachment()

    @web.middleware
    async def _workflow_ready(request: web.Request, handler: Any) -> web.StreamResponse:
        refused = workflow_not_ready(state, request.path)
        if refused is not None:
            return refused
        return await handler(request)

    async def _workflow_stop_publication(_app: web.Application) -> None:
        state.workflow_startup_stopping = True
        state.workflow_startup_status = "stopped"
        if state.task_runner is not None:
            state.task_runner.defer_workflow_attachment()

    async def _cancel_and_drain(task: asyncio.Task[None] | None) -> None:
        if task is None:
            return
        if not task.done():
            task.cancel()
        drain = asyncio.gather(task, return_exceptions=True)
        while not drain.done():
            try:
                await asyncio.shield(drain)
            except asyncio.CancelledError:
                pass

    async def _workflow_shutdown(_app: web.Application) -> None:
        # A hooks install still running ends first, so nothing is installed after
        # the uninstall below.
        await _cancel_and_drain(state.kas_workflow_hooks_task)
        # The KAS workflow router owns a session-less query process for catalog
        # and history reads; it is stopped here with the workflow service.
        from kiro_crew.dashboard.handlers.kas_workflows import cancel_kas_boot_recovery
        from kiro_crew.dashboard.kas_workflow_triggers import uninstall_kas_workflow_triggers
        from kiro_crew.kas_workflows.launch_setting import install_own_picks
        from kiro_crew.kas_workflows.router import close_router, install_turn_starter

        cancel_kas_boot_recovery()
        install_turn_starter(None)
        install_own_picks(None)
        uninstall_kas_workflow_triggers()
        from kiro_crew.dashboard import background_tasks

        background_tasks.uninstall()
        try:
            await close_router()
        except Exception:  # noqa: BLE001 -- shutdown must reach the drain below
            logger.debug("KAS workflow router close failed", exc_info=True)
        await _cancel_and_drain(state.workflow_startup_task)

    app.middlewares.append(_workflow_ready)
    app.on_shutdown.append(_workflow_stop_publication)
    # Registered after tunnel cleanup, but fenced before any cleanup can yield.
    app.on_cleanup.append(_workflow_shutdown)


def _kick_workflow_initialization(state: DashboardState) -> None:
    """Called only after listener bind and successful credential publication.

    It runs before the ``KIROCREW_READY`` publish, so it only starts the KAS workflow
    hooks install and the workflow service's restore as tracked tasks.
    """
    if state.workflow_startup_task is not None or state.workflow_startup_stopping:
        return
    # Already loaded by the server import (chat_regenerate, chat_rewind, tool_approval).
    from kiro_crew.kas_workflows.chat import note_dashboard_wiring

    # From here on, not from the task's own first step: a stop can come between the two.
    state._interrupted_restore_pending = True
    hooks = asyncio.create_task(_install_kas_workflow_hooks(state), name="kas-workflow-hooks")
    state.kas_workflow_hooks_task = hooks
    state._background_tasks.add(hooks)
    hooks.add_done_callback(state._background_tasks.discard)
    note_dashboard_wiring(hooks)
    task = asyncio.create_task(_initialize_workflow_service(state), name="workflow-initialization")
    state.workflow_startup_task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
