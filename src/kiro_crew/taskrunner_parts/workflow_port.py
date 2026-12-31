"""The ``TaskRunner`` side of the shared workflow-history port.

``WorkflowRunPublisher`` is the narrow port into the workflow service and
``WorkflowInitializing`` the refusal raised while the gateway has not attached it yet. The
functions here hold new work until attachment and mirror a run's lifecycle onto its shared
workflow run (begin, plan source, rebind, finalize, delete), best-effort once attached. A
new lifecycle event the workflow history should record goes here.

Instance fields written: ``_workflow_initialization_error``, ``_workflow_initializing``,
``_workflow_service``.

Instance fields read: ``_run_session_keys``.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Protocol

from kiro_crew.execution_context import ExecutionContext
from kiro_crew.task_models import Project
from kiro_crew.task_planner import plan_to_yaml
from kiro_crew.taskrunner_log import logger
from kiro_crew.taskrunner_parts.run_scope import is_saved_run
from kiro_crew.workflow_memory import TaskSnapshotError, read_task_registry
from kiro_crew.workflows.registry import RunRegistry, _await_owned

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner


class WorkflowInitializing(RuntimeError):
    """Task mutations are unavailable until workflow attachment."""

    def __init__(self, message: str, *, code: str = "workflow_initializing") -> None:
        super().__init__(message)
        self.code = code


class WorkflowRunPublisher(Protocol):
    """Narrow publication port from TaskRunner into shared workflow history."""

    async def begin_host_run(
        self,
        *,
        name: str,
        source: str = "",
        source_format: str,
        task_id: str = "",
        driver: str,
        author: str = "",
        session_key: str = "",
        capabilities: tuple[str, ...] = (),
        workflow_id: str = "",
        workflow_slug: str = "",
        workflow_revision: int = 0,
        derived_from_workflow_id: str = "",
        derived_from_revision: int = 0,
        execution_context: ExecutionContext | None = None,
        before_start: Callable[[str], Awaitable[None]] | None = None,
    ) -> str: ...

    async def phase(self, run_id: str, title: str) -> None: ...

    async def set_source(
        self,
        run_id: str,
        source: str,
        *,
        source_format: str = "",
        clear_definition: bool = False,
    ) -> bool: ...

    @property
    def registry(self) -> RunRegistry: ...

    async def step(
        self,
        run_id: str,
        index: int,
        title: str,
        *,
        status: str,
        result: str = "",
        error: str = "",
    ) -> None: ...

    async def pause(self, run_id: str, *, reopen_task_id: str | None = None) -> bool: ...

    async def rebind(self, run_id: str, task: asyncio.Task[Any], *, task_id: str = "") -> bool: ...

    async def finish(self, run_id: str, result: Any, *, duration_s: float = 0.0) -> None: ...

    async def fail(self, run_id: str, error: str, *, where: str = "host") -> None: ...

    async def cancel_host_run(self, run_id: str, reason: str = "cancelled") -> None: ...

    async def delete_run(self, run_id: str) -> bool: ...

    def status(self, run_id: str) -> dict[str, Any] | None: ...


# Named by the path callers import them from, which is what tracebacks and error
# chains render as ``module.qualname``.
WorkflowInitializing.__module__ = "kiro_crew.taskrunner"
WorkflowRunPublisher.__module__ = "kiro_crew.taskrunner"


def defer_workflow_attachment(self: TaskRunner, *, failed: bool = False) -> None:
    """Hold new work until attachment; a failed host requires a restart."""
    self._workflow_initializing = True
    self._workflow_initialization_error = (
        "Workflow initialization failed; restart the gateway." if failed else ""
    )
    _wake_workflow_attach_waiters(self)


def _require_workflow_ready(self: TaskRunner) -> None:
    if self._workflow_initializing:
        error = getattr(self, "_workflow_initialization_error", "")
        if error:
            raise WorkflowInitializing(error, code="workflow_initialization_failed")
        raise WorkflowInitializing("Task runner is initializing workflows; retry shortly.")


def attach_workflow_service(self: TaskRunner, service: WorkflowRunPublisher | None) -> None:
    """Release admission with a ready port, or explicit standalone fallback."""
    self._workflow_service = service
    self._workflow_initializing = False
    _wake_workflow_attach_waiters(self)


def _wake_workflow_attach_waiters(runner: TaskRunner) -> None:
    waiters = getattr(runner, "_workflow_attach_waiters", [])
    runner._workflow_attach_waiters = []
    for waiter in waiters:
        if not waiter.done():
            waiter.set_result(None)


async def await_workflow_attachment(runner: TaskRunner) -> None:
    """Hold a caller that cannot retry until attachment settles.

    The restart's adoption sweep runs once: a resume refused with the retryable
    ``WorkflowInitializing`` would leave its run paused for the gateway's life.
    Every attach or deferral wakes the waiters, and they park again only while
    attachment is still pending, so a failed initialization or a deferral made
    while the gateway stops releases them. A plain function rather than a
    ``TaskRunner`` member: the runner's member set is frozen.
    """
    while (
        runner._workflow_initializing
        and not getattr(runner, "_workflow_initialization_error", "")
        and not runner._stopping()
    ):
        waiter = asyncio.get_running_loop().create_future()
        runner._workflow_attach_waiters = [*getattr(runner, "_workflow_attach_waiters", []), waiter]
        await waiter


async def _workflow_begin(
    self: TaskRunner,
    run: Project,
    *,
    source: str = "",
    persist_link: bool = False,
    before_start: Callable[[str], Awaitable[None]] | None = None,
) -> None:
    """Register *run* in the shared workflow history. Best effort, unless *before_start*
    must be told the id first (``WorkflowService.begin_host_run``): then a run that gets
    no id raises, so it cannot go on without one."""
    service = self._workflow_service
    named: dict[str, Any] = {} if before_start is None else {"before_start": before_start}
    if service is None and named:
        raise RuntimeError("no workflow service to name the run")
    if service is None or run.workflow_run_id:
        return
    try:
        run.workflow_run_id = await service.begin_host_run(
            name=run.name or run.task_id,
            source=source,
            source_format="task-plan",
            task_id=run.task_id,
            driver="taskrunner",
            session_key=self._run_session_keys.get(run.task_id, ""),
            capabilities=("pause", "cancel", "retry", "save", "delete"),
            workflow_id=run.workflow_id,
            workflow_slug=run.workflow_slug,
            workflow_revision=run.workflow_revision,
            derived_from_workflow_id=run.derived_from_workflow_id,
            derived_from_revision=run.derived_from_revision,
            execution_context=run.execution_context,
            **named,
        )
        if persist_link:
            persist_task = asyncio.create_task(self._apersist_runs())
            try:
                await asyncio.shield(persist_task)
            except BaseException:
                # Once begin_host_run returns, cancellation must not strand
                # its durable record without the owning project link.
                await asyncio.shield(persist_task)
                raise
        await service.phase(run.workflow_run_id, "Planning")
    except TaskSnapshotError:
        raise
    except Exception:
        if named:
            raise
        logger.warning("TaskRunner workflow publication failed to start", exc_info=True)


async def _workflow_set_plan(
    self: TaskRunner,
    run: Project,
    *,
    pause: bool = False,
    source: str | None = None,
    modified: bool = False,
) -> None:
    if not run.tasks:
        return
    rendered_source = plan_to_yaml(run.tasks) if source is None else source
    if modified:
        self._mark_workflow_adapted(run)
    service = self._workflow_service
    if service is None or not run.workflow_run_id:
        return
    try:
        if modified:
            await service.set_source(
                run.workflow_run_id,
                rendered_source,
                source_format="task-plan",
                clear_definition=True,
            )
        else:
            await service.set_source(
                run.workflow_run_id,
                rendered_source,
                source_format="task-plan",
            )
        # A Run started during ``set_source`` has bound its driver: a pause would detach it.
        if pause and run.status == "planned":
            await service.pause(run.workflow_run_id)
    except Exception:
        logger.warning("TaskRunner workflow plan publication failed", exc_info=True)


async def _workflow_reopen_ended(self: TaskRunner, run: Project) -> None:
    """After ``update_plan``'s save, reopen a failed/cancelled record paused; unsaved: retryable."""
    service = self._workflow_service
    if service is None or not run.workflow_run_id or run.status != "planned":
        return
    try:
        if (service.status(run.workflow_run_id) or {}).get("status") in ("failed", "cancelled"):
            await service.pause(run.workflow_run_id, reopen_task_id=run.task_id)
    except OSError as exc:
        message = (
            "Plan saved, but not its workflow record; check storage, then save the plan again."
        )
        raise WorkflowInitializing(message, code="workflow_checkpoint_failed") from exc
    except Exception:
        logger.warning("TaskRunner workflow plan reopen failed", exc_info=True)


def _mark_workflow_adapted(run: Project) -> None:
    """Replace exact saved-revision provenance with durable ancestry."""
    if run.workflow_id and run.workflow_revision and not run.derived_from_workflow_id:
        run.derived_from_workflow_id = run.workflow_id
        run.derived_from_revision = run.workflow_revision
    run.workflow_id = ""
    run.workflow_slug = ""
    run.workflow_revision = 0


async def _workflow_persist_replacement(self: TaskRunner, run: Project, *, source: str) -> bool:
    """Create and durably link a replacement shared workflow run."""
    run.workflow_run_id = ""
    await self._workflow_begin(run, source=source, persist_link=True)
    return bool(run.workflow_run_id)


async def _workflow_rebind(self: TaskRunner, run: Project) -> None:
    service = self._workflow_service
    task = asyncio.current_task()
    if service is None or task is None:
        return
    try:
        snapshot = service.status(run.workflow_run_id) if run.workflow_run_id else None
        if not snapshot:
            if not await self._workflow_persist_replacement(
                run, source=plan_to_yaml(run.tasks) if run.tasks else ""
            ):
                return
        if not run.workflow_run_id:
            return
        if not await service.rebind(run.workflow_run_id, task, task_id=run.task_id):
            if not await self._workflow_persist_replacement(
                run, source=plan_to_yaml(run.tasks) if run.tasks else ""
            ):
                return
            await service.rebind(run.workflow_run_id, task, task_id=run.task_id)
        else:
            await _workflow_publish_name(self, run, service)
        await service.phase(run.workflow_run_id, "Execution")
    except Exception:
        logger.warning("TaskRunner workflow publication failed to bind", exc_info=True)


def _committed_name(runner: TaskRunner, run: Project) -> tuple[str, int]:
    """The run's name in the newest written runs file and that snapshot's sequence, read
    under the write lock; a run the file never holds (cron, non-persistent) has its own."""
    with runner._persist_lock:
        version = runner._persist_written
        try:
            rows = json.loads(read_task_registry(runner._runs_path()))
        except (OSError, ValueError):
            rows = []
    for row in rows:  # the rows this runner wrote, a list of objects
        if row.get("task_id") == run.task_id:
            return str(row.get("name") or ""), version
    return ("" if is_saved_run(run) else run.name), version


async def _workflow_publish_name(
    runner: TaskRunner, run: Project, service: WorkflowRunPublisher
) -> None:
    """Give the record the name the runs file holds; a checkpoint runs only on a mismatch."""
    saved = True
    try:
        held = (service.status(run.workflow_run_id) or {}).get("name")
        on_file = (await asyncio.to_thread(_committed_name, runner, run))[0]
        if held == run.name and on_file in ("", held):
            return  # the record, the project and the runs file agree: nothing to write
        for _round in range(3):
            try:
                await runner._apersist_runs()
            except TaskSnapshotError:
                saved = False  # the file keeps the name it had, and that one is published
            name, version = await asyncio.to_thread(_committed_name, runner, run)
            record = service.status(run.workflow_run_id)
            if not name or not record or record.get("name", name) == name:
                break
            published = await service.registry.persist_async(run.workflow_run_id, name=name)
            saved = published and saved
            if not published or runner._persist_written == version:
                break
        else:
            # shortcut: 3 raced rounds keep a name the file held; loop if renames get faster
            saved = False
    except Exception:
        saved = False
    if not saved:
        logger.warning("TaskRunner workflow publication failed to save the run name")


async def _workflow_finalize(self: TaskRunner, run: Project, *, duration_s: float = 0.0) -> None:
    service = self._workflow_service
    if service is None or not run.workflow_run_id:
        return
    cancelled = False
    try:
        try:
            await _await_owned(asyncio.create_task(_workflow_publish_name(self, run, service)))
        except asyncio.CancelledError:
            cancelled = True  # the name and terminal publications still run, then the cancel
        result = {"task_id": run.task_id, "status": run.status}
        if run.status == "completed":
            await service.finish(run.workflow_run_id, result, duration_s=duration_s)
        elif run.status == "paused":
            await service.pause(run.workflow_run_id)
        elif run.status == "cancelled":
            await service.cancel_host_run(run.workflow_run_id, run.error or "cancelled")
        elif run.status == "failed":
            await service.fail(
                run.workflow_run_id, run.error or "TaskRunner failed", where="taskrunner"
            )
    except Exception:
        logger.warning("TaskRunner workflow publication failed to finalize", exc_info=True)
    if cancelled:
        raise asyncio.CancelledError


async def _workflow_delete_link(self: TaskRunner, run: Project) -> None:
    service = self._workflow_service
    if service is None or not run.workflow_run_id:
        return
    try:
        await service.delete_run(run.workflow_run_id)
    except Exception:
        logger.debug(
            "delete linked workflow run failed for %s",
            run.workflow_run_id,
            exc_info=True,
        )
