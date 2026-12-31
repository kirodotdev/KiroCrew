"""What belongs to one task run: its session namespace, identity, trust and teardown.

Every session a run opens is keyed under ``_SESSION_PREFIX:<task_id>:``; this module binds
the run's execution identity onto those keys and picks its history key, owns the per-run
auto-approve grant (the persisted intent flag and the SafetyOverride scope together), and
tears the run's sessions and shared runtime down on every exit path. New per-run state that
must be bound at start or released at the end goes here.

Instance fields written: ``_run_session_keys``.

Instance fields read: ``_ctx``, ``_sessions``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.execution_context import ExecutionContext, bind_session_execution
from kiro_crew.safety_override import safety_override
from kiro_crew.task_models import SESSION_PREFIX, Project, TaskStatus
from kiro_crew.taskrunner_log import logger
from kiro_crew.workflow_memory import capture_execution

if TYPE_CHECKING:
    from kiro_crew.session import SessionManager
    from kiro_crew.taskrunner import TaskRunner


_SESSION_PREFIX = SESSION_PREFIX


def _register_run_origin(self: TaskRunner, task_id: str, origin: str) -> None:
    """Record the chat that started run *task_id*, before any turn runs under its keys.

    Every key a run opens is ``_SESSION_PREFIX:<task_id>:...``, so registering the id is
    registering all of them: the planning turn's ``:decompose`` key resolves to the chat
    from its first tool call. Each place that makes a run calls this before it binds the
    run's execution; it is the only writer of ``_run_session_keys``, which
    ``test_run_origin_is_registered_at_mint`` pins.
    """
    if origin:
        self._run_session_keys[task_id] = origin


def _auto_approve_scope(task_id: str) -> str:
    """SafetyOverride scope key holding a run's per-run auto-approve grant.

    The live, TTL-bounded, audited grant lives in the SafetyOverride singleton
    (see ``activate_scoped``); ``Project.auto_approve`` is only the UI intent
    flag. Enforcement reads ``safety_override().is_scope_active(scope)``.
    """
    return f"{_SESSION_PREFIX}:{task_id}:autoapprove"


def _capture_execution(self: TaskRunner, session_key: str = "") -> ExecutionContext:
    execution = capture_execution(session_key)
    modes = getattr(self._ctx, "_session_memory_modes", None)
    if isinstance(modes, dict):
        execution = execution.with_mode(modes.get(session_key, "persistent"))
    return execution


async def _bind_run_execution(self: TaskRunner, run: Project, session_key: str) -> None:
    if run.execution_context is None:
        run.execution_context = self._capture_execution()
    execution = run.execution_context
    await asyncio.to_thread(bind_session_execution, session_key, execution)
    modes = getattr(self._ctx, "_session_memory_modes", None)
    if isinstance(modes, dict):
        modes[session_key] = execution.memory_mode


def _reset_incomplete_tasks(run: Project) -> None:
    """Mark in_progress/pending/reviewing tasks as cancelled (or keep pending if pausing)."""
    pausing = run.status == "pausing"
    for task in run.tasks:
        if task.status == TaskStatus.IN_PROGRESS:
            task.status = TaskStatus.PENDING if pausing else TaskStatus.CANCELLED
        elif task.status in (TaskStatus.PENDING, TaskStatus.REVIEWING):
            if not pausing:
                task.status = TaskStatus.CANCELLED


_CLEANUPS_IN_FLIGHT: dict[tuple[int, str], asyncio.Task[object]] = {}


async def _cleanup_run_sessions(self: TaskRunner, run: Project) -> None:
    """Cancel in-flight ops then kill sessions for a specific run only."""
    cleanup = asyncio.current_task()
    in_flight = (id(self._sessions), run.task_id)
    if cleanup is not None:
        # A driver awaits this under ``shield``, so a cancel ends the driver while
        # the cleanup goes on; ``release_unexecuted_run_runtime`` waits for it here.
        _CLEANUPS_IN_FLIGHT[in_flight] = cleanup
    try:
        prefix = f"{_SESSION_PREFIX}:{run.task_id}:"
        keys = [k for k in list(self._sessions._sessions) if k.startswith(prefix)]
        if not keys:
            await self._release_run_runtime(run)
            return
        logger.info("Cleaning up %d sessions for run %s", len(keys), run.task_id)
        failed_keys: list[str] = []
        for key in keys:
            try:
                await self._sessions.cancel_current(key)
            except Exception:
                logger.debug("cancel_current failed for %s", key, exc_info=True)
        await asyncio.sleep(0.5)
        for key in keys:
            try:
                self._sessions.release(key)
            except Exception:
                # One key that fails to release must not stop the others.
                pass
            try:
                # Cancel cleanup: the run is over, so each step conversation ends and
                # takes its sub-agent runs with it.
                await self._sessions.reset(key, ends_conversation=True)
            except (asyncio.CancelledError, Exception) as exc:
                logger.warning("reset failed for session %s: %s", key, exc)
                failed_keys.append(key)
        if failed_keys:
            run.error = f"Cancel cleanup failed for {len(failed_keys)} session(s)"
            logger.warning(
                "cleanup_run_sessions: %d session(s) failed to reset for %s",
                len(failed_keys),
                run.task_id,
            )
        # Kill the run's shared AcpRuntime (the one process its steps run on,
        # when they share one) after its per-step sessions are torn down.
        await self._release_run_runtime(run)
    finally:
        if _CLEANUPS_IN_FLIGHT.get(in_flight) is cleanup:
            del _CLEANUPS_IN_FLIGHT[in_flight]


async def _grant_run_trust(self: TaskRunner, run: Project, enabled: bool) -> None:
    """Single owner of per-run trust — sets the persisted UI intent flag AND
    the authoritative SafetyOverride scoped grant together, so the two
    representations can never diverge at a call site. Enable activates an
    audited, TTL-bounded scoped grant; disable revokes it.

    Async, and both halves are offloaded: each writes a SEL event, and arming
    additionally consults the ``approval_modes`` policy. Both callers are async
    methods, so running either inline would put that filesystem work on the
    gateway's event loop.

    The flag is set FROM the activation result, never ahead of it. Arming can
    be refused -- an ``approval_modes`` deny of ``yolo`` disables scoped grants
    too -- and a flag assigned first would persist and report
    ``auto_approve: True`` for a refused arm, with no authoritative grant
    behind it. That is the exact divergence this function exists to prevent,
    so the refusal has to reach the flag.
    """
    scope = _auto_approve_scope(run.task_id)
    if enabled:
        result = await asyncio.to_thread(safety_override().activate_scoped, scope, "dashboard")
        run.auto_approve = bool(result.active)
    else:
        await asyncio.to_thread(safety_override().deactivate_scope, scope)
        run.auto_approve = False


async def _release_run_runtime(self: TaskRunner, run: Project) -> None:
    """Kill the run's shared AcpRuntime once (idempotent) at run teardown.

    The task runner routes every step (decompose/tasks/self_review/replan)
    onto one run-scoped runtime keyed ``{prefix}:{task_id}:runtime`` via
    ``SessionManager.open_task_session``; this frees that process exactly
    once on any termination path (success/fail/cancel). No-op if absent.
    """
    try:
        await self._sessions.release_subagent_runtime(f"{_SESSION_PREFIX}:{run.task_id}:runtime")
    except Exception:
        logger.debug("release run runtime failed for %s", run.task_id, exc_info=True)
    # Revoke the per-run auto-approve grant so trust never outlives the run.
    try:
        safety_override().deactivate_scope(_auto_approve_scope(run.task_id))
    except Exception:
        logger.debug("deactivate auto-approve scope failed for %s", run.task_id, exc_info=True)


async def release_unexecuted_run_runtime(sessions: SessionManager, task_id: str) -> None:
    """Free the shared runtime a decomposition started, for a run that will not execute.

    ``decompose`` opens its session on ``{prefix}:{task_id}:runtime``, which starts the
    run's one process; otherwise only an executed run's ``_cleanup_run_sessions`` frees
    it. Called when planning fails, when a planned run is cancelled, and when a run is
    deleted. A no-op with nothing registered; the auto-approve grant is not touched.
    A run cleanup still going on (its driver can end before it) is waited for first,
    so the process is not killed under its resets. Shielded, so a cancel still
    propagates while the release finishes.
    """

    caller = asyncio.current_task()

    async def _release() -> None:
        cleanup = _CLEANUPS_IN_FLIGHT.get((id(sessions), task_id))
        if cleanup is not None and cleanup is not caller:
            await asyncio.wait({cleanup})
        await sessions.release_subagent_runtime(f"{_SESSION_PREFIX}:{task_id}:runtime")

    try:
        await asyncio.shield(_release())
    except Exception:
        logger.debug("release of an unexecuted run's runtime failed for %s", task_id, exc_info=True)


_RELEASES_AFTER_DRIVER: set[asyncio.Task[None]] = set()


def release_run_runtime_after(
    sessions: SessionManager, task_id: str, driver: asyncio.Future[None]
) -> None:
    """Release *task_id*'s runtime once its cancelled *driver* and its cleanup have ended.

    A driver that started frees the runtime in its shielded cleanup after resetting its
    sessions, and a cancel can end the driver while that cleanup goes on, so releasing
    before the cleanup ends would kill the process under it; this release then finds
    nothing. A driver cancelled before its cleanup began (before it started, or while
    ``run`` was still decomposing) never frees it, so this release is the one that does.
    """

    def _release(_driver: asyncio.Future[None]) -> None:
        release = asyncio.ensure_future(release_unexecuted_run_runtime(sessions, task_id))
        _RELEASES_AFTER_DRIVER.add(release)
        release.add_done_callback(_RELEASES_AFTER_DRIVER.discard)

    driver.add_done_callback(_release)


async def _bound_history_key(self: TaskRunner, run: Project) -> str:
    """Bind *run*'s execution to its runtime and history keys; returns the history key.

    The key is the run's own. A key holds one execution, and each chat has its own, so a
    key shared by every spec of one file name refuses the second chat that uses the name.
    """
    await self._bind_run_execution(run, f"{_SESSION_PREFIX}:{run.task_id}:runtime")
    history_key = f"taskrunner:run:{run.task_id}"
    await self._bind_run_execution(run, history_key)
    return history_key


def is_saved_run(run: Project) -> bool:
    """Whether the registry holds *run*: never a cron run, nor one that keeps no memory."""
    context = run.execution_context
    return run.source != "cron" and not (context and context.memory_mode != "persistent")
