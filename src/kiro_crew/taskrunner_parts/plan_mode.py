"""Plan mode: turning input into a planned project and editing it before it runs.

Decomposing a spec, YAML or free text into steps, starting a saved workflow definition,
editing a planned project's steps, and the plan views the dashboard and chat read. A new
way to build or edit a plan goes here.

Instance fields written: ``_edit_locks``, ``_planning_runs``, ``_run_session_keys``, ``_runs``,
``_start_ids_in_flight``.

Instance fields read: ``_ctx``, ``_plan_task``, ``_sessions``, ``_start_lock``, ``_stop_settles``,
``_tasks``, ``_work_dir``, ``_workspace_dir``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.context_assembly import inclusion
from kiro_crew.execution_context import ExecutionContext, read_session_execution
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
from kiro_crew.start_priority import StartPriority
from kiro_crew.task_models import Project, Task, TaskStatus
from kiro_crew.task_planner import (
    PlanSandboxRefused,
    approval_flag,
    auto_name,
    decompose,
    dep_indices,
    group_parallel_tasks,
    masked_step_text,
    normalize_cross_group_deps,
    parse_tasks,
)
from kiro_crew.task_planner import plan_to_chat_context as _planner_plan_to_chat_context
from kiro_crew.task_planner import (
    plan_to_yaml,
    unmasked_step_text,
    update_plan_tasks,
)
from kiro_crew.taskrunner_log import logger
from kiro_crew.taskrunner_parts.run_inputs import (
    _decompose_yaml_with_audit,
    _read_spec_text,
    _resolve_workspace_dir,
    start_folder,
)
from kiro_crew.taskrunner_parts.run_scope import _SESSION_PREFIX, release_unexecuted_run_runtime
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.workflow_memory import capture_admission_execution, inherited_step_agent

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner

#: What a plan the spec could not be decomposed into fails with.
_NO_PLAN = "Could not generate a plan. Try rephrasing."


def _auto_name(spec_content: str, spec_path: str = "") -> str:
    return auto_name(spec_content, spec_path)


def _resolve_task(self: TaskRunner, ref: str) -> Project | None:
    if ref in self._runs:
        return self._runs[ref]
    matches = [r for r in self._runs.values() if r.name == ref]
    return matches[-1] if matches else None


def _normalize_cross_group_deps(tasks: list[Task]) -> list[Task]:
    return normalize_cross_group_deps(tasks)


def _group_parallel_tasks(
    tasks: list[Task],
    completed_indices: set[int] | None = None,
) -> list[list[Task]]:
    return group_parallel_tasks(tasks, completed_indices)


def _parse_tasks(self: TaskRunner, text: str) -> list[Task]:
    return parse_tasks(text)


async def plan(
    self: TaskRunner,
    input_text: str = "",
    source: str = "text",
    spec_path: str = "",
    agent: str = "",
    workspace_dir: str = "",
    workflow_name: str = "",
    workflow_id: str = "",
    workflow_slug: str = "",
    workflow_revision: int = 0,
    workflow_source: str = "",
    session_key: str = "",
    execution_context: ExecutionContext | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    include_memory: bool = True,
    before_start: Callable[[str], Awaitable[None]] | None = None,
) -> Project:
    execution = await capture_admission_execution(
        self._ctx,
        session_key,
        execution_context=execution_context,
        capture_fn=self._capture_execution,
    )
    self._require_workflow_ready()
    # The planning turn gets the run's memory scope, like its steps. Named only when it
    # is not the default, as in ``decompose_recording_refusal``.
    groups, _shadow = inclusion.run_scope(include_memory, False)
    scope: dict[str, Any] = {} if groups is None else {"context_groups": groups}
    if source == "file":
        p = Path(spec_path)
        if not await asyncio.to_thread(p.exists):
            raise FileNotFoundError(f"Spec not found: {spec_path}")
        content = await asyncio.to_thread(_read_spec_text, str(p), None)
        if content is None:
            raise PermissionError(f"Spec file refused by the file gate: {spec_path}")
        if not content:
            raise ValueError("Spec file is empty")
        decompose_input = spec_content = original_input = content
    elif source in ("spec", "yaml"):
        if not input_text.strip():
            raise ValueError("Input text is empty")
        decompose_input = spec_content = original_input = input_text
    else:
        if not input_text.strip():
            raise ValueError("Input text is empty")
        decompose_input = original_input = input_text
        spec_content = ""

    sized = await self._live_config_with_cap()
    if sized is not None:
        self._refresh_from_config(*sized)
    _override = _resolve_workspace_dir(workspace_dir)
    origin_project = await start_folder(session_key, _override)
    async with self._start_lock:
        self._require_workflow_ready()
        if self._admission_closed():
            raise ValueError("gateway admission is closed")
        id_suffix = time.time_ns()
        task_id = f"plan_{id_suffix}"
        while (
            task_id in self._runs or task_id in self._tasks or task_id in self._start_ids_in_flight
        ):
            id_suffix += 1
            task_id = f"plan_{id_suffix}"
        self._start_ids_in_flight.add(task_id)
    _effective_ws = _override or self._workspace_dir
    owns_task_dir = not _effective_ws
    task_dir = Path(_effective_ws) if _effective_ws else self._work_dir / f"plan_{task_id}"
    created_task_dir = False
    try:
        if owns_task_dir:
            task_dir.mkdir(parents=True, exist_ok=False)
            created_task_dir = True
        else:
            task_dir.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        pass
    except BaseException:
        self._start_ids_in_flight.discard(task_id)
        raise
    try:
        run = Project(
            spec_path=spec_path or "",
            spec_content=spec_content,
            original_input=original_input,
            source=source,
            status="planned",
            task_id=task_id,
            work_dir=str(task_dir),
            name=workflow_name
            or await asyncio.to_thread(auto_name, spec_content or original_input, spec_path),
            workflow_id=workflow_id,
            workflow_slug=workflow_slug,
            workflow_revision=workflow_revision,
            agent=agent,
            include_memory=include_memory,
            execution_context=execution,
            origin_project=origin_project,
        )
        # Planning fires hooks before the plan is in the run table: the hook scope
        # finds this run here until it is committed or dropped.
        self._planning_runs[task_id] = run
        self._register_run_origin(task_id, session_key)
        await self._bind_run_execution(run, f"{_SESSION_PREFIX}:{task_id}:runtime")
        if source == "yaml":
            run.tasks = _decompose_yaml_with_audit(
                decompose_input,
                task_id,
                source=source,
                spec_name=Path(spec_path).name if spec_path else "",
            )
            run.name = workflow_name or await asyncio.to_thread(
                auto_name, spec_content, spec_path, run.tasks[0].title
            )
        else:
            try:
                run.tasks = await asyncio.wait_for(
                    self._decompose(
                        decompose_input,
                        run.work_dir,
                        task_id,
                        start_priority=start_priority,
                        agent=run.agent,
                        **scope,
                    ),
                    timeout=180,
                )
            except asyncio.TimeoutError:
                raise ValueError("Planning timed out. Try simplifying.")
            except asyncio.CancelledError:
                raise ValueError("Planning was cancelled.")
            except (SandboxCeilingUnsealable, SandboxUnavailableError) as exc:
                # The host cannot sandbox the planning session: the same failed plan as
                # any other, carrying the refusal's own text for the machine owner.
                raise PlanSandboxRefused(_NO_PLAN, safe_terminal_line(str(exc))) from exc
        if not run.tasks:
            raise ValueError(_NO_PLAN)
    except BaseException:
        # Only the default plan directory belongs to this attempt. A caller's
        # workspace is an input and must survive a rejected plan unchanged.
        if created_task_dir:
            try:
                task_dir.rmdir()
            except OSError:
                logger.warning("Failed to remove rejected plan directory %s", task_dir)
        self._start_ids_in_flight.discard(task_id)
        self._planning_runs.pop(task_id, None)
        if session_key:
            # Only the origin this call registered: a background start's placeholder
            # keeps the one its own start recorded.
            self._run_session_keys.pop(task_id, None)
        await release_unexecuted_run_runtime(self._sessions, task_id)
        raise
    committed = False
    try:
        # *before_start* comes before the run or the project is kept anywhere: when it
        # raises, the cleanup below has nothing on disk to take back.
        await self._workflow_begin(run, source=workflow_source, before_start=before_start)
        await self._workflow_set_plan(
            run,
            pause=True,
            source=workflow_source or None,
        )
        self._runs[task_id] = run
        persist_task = asyncio.create_task(self._apersist_runs())
        try:
            await asyncio.shield(persist_task)
        except BaseException:
            # The off-thread atomic write cannot be cancelled once it has
            # started. Drain it before rollback so its stale snapshot cannot
            # land after the project and linked workflow have been removed.
            await asyncio.shield(persist_task)
            raise
        committed = True
        return run
    except BaseException:
        if not committed:
            try:
                if self._runs.get(task_id) is run:
                    self._runs.pop(task_id, None)
                self._run_session_keys.pop(task_id, None)
                cleanup_persist = asyncio.create_task(self._apersist_runs())
                try:
                    await asyncio.shield(cleanup_persist)
                except asyncio.CancelledError:
                    await asyncio.shield(cleanup_persist)
                except Exception:
                    logger.warning(
                        "Failed to persist cancelled plan removal for %s",
                        task_id,
                        exc_info=True,
                    )
                await asyncio.shield(self._workflow_delete_link(run))
                if created_task_dir:
                    try:
                        task_dir.rmdir()
                    except OSError:
                        logger.warning("Failed to remove cancelled plan directory %s", task_dir)
            finally:
                # Also when a second cancel cut the steps above short.
                await release_unexecuted_run_runtime(self._sessions, task_id)
        raise
    finally:
        self._start_ids_in_flight.discard(task_id)
        self._planning_runs.pop(task_id, None)


async def start_workflow_definition(
    self: TaskRunner,
    definition: dict,
    *,
    input_text: str = "",
    author: str = "",
    session_key: str = "",
    execution_context: ExecutionContext | None = None,
    before_start: Callable[[str], Awaitable[None]] | None = None,
) -> dict[str, str | bool]:
    """Execute one saved task-plan revision through the existing TaskRunner.

    *before_start* is ``WorkflowService.start``'s."""
    del author  # reserved for a future TaskRunner attribution surface
    run = await self.plan(
        str(definition.get("source", "")),
        source="yaml",
        workflow_name=str(definition.get("name", "")),
        workflow_id=str(definition.get("id", "")),
        workflow_slug=str(definition.get("slug", "")),
        workflow_revision=int(definition.get("revision") or 0),
        workflow_source=str(definition.get("source", "")),
        session_key=session_key,
        execution_context=execution_context,
        before_start=before_start,
    )
    run.original_input = input_text
    try:
        await self._apersist_runs()
        await self.execute_plan(run.task_id)
    except ValueError as exc:
        # Planning owns a durable TaskRunner project and shared workflow run
        # before execution admission is checked. A rejected saved invocation
        # must relinquish both identities so its chat caller can report the
        # rejection without leaving an inert run behind.
        await self.delete_run(run.task_id)
        if self._admission_closed():
            return {"error": str(exc), "admission_closed": True}
        return {"error": str(exc)}
    except Exception:
        # Not started either, as on a full disk.
        await self.delete_run(run.task_id)
        raise
    return {"task_id": run.task_id, "run_id": run.workflow_run_id}


def cancel_plan(self: TaskRunner) -> None:
    if self._plan_task and not self._plan_task.done():
        self._plan_task.cancel()


async def update_plan(self: TaskRunner, task_id: str, tasks: list[dict]) -> Project:
    """Replace a run's steps; one edit at a time, so a reopen publishes the plan it saved."""
    # The run's edit lock first, so a step edit sent after this one waits behind it.
    async with self._edit_locks.setdefault(task_id, asyncio.Lock()), self._start_lock:
        self._require_workflow_ready()
        run = self._runs.get(task_id)
        if not run:
            raise ValueError(f"Run {task_id} not found")
        busy = (self._tasks.get(task_id), self._stop_settles.get(task_id))
        if task_id in self._start_ids_in_flight or any(t and not t.done() for t in busy):
            raise ValueError("Cannot update plan while the run is starting, running or stopping")
        if run.status in ("running", "cancelling"):
            raise ValueError(f"Cannot update plan while {run.status}")
        previous_source, before = plan_to_yaml(run.tasks) if run.tasks else "", dict(vars(run))
        result = update_plan_tasks(run, tasks)
        modified = plan_to_yaml(run.tasks) != previous_source or bool(run.derived_from_workflow_id)
        if modified:
            self._mark_workflow_adapted(run)
        try:
            await self._apersist_runs()  # plan and lineage (once adapted, always) saved, then published
        except Exception:  # not a cancel: _apersist_runs raises it once its write has settled
            vars(run).update(before)  # an edit that is not saved leaves the run as it was
            raise
        await self._workflow_set_plan(run, pause=run.status == "planned", modified=modified)
        await self._workflow_reopen_ended(run)
        if self._runs.get(task_id) is not run:  # deleted while the edit was being published
            raise ValueError(f"Run {task_id} not found")
        return result


async def update_task(self: TaskRunner, task_id: str, index: int, updates: dict) -> dict:
    """Update a single PENDING task in-place without resetting the run."""
    self._require_workflow_ready()
    run = self._resolve_task(task_id)
    if not run:
        raise ValueError(f"Run {task_id} not found")
    task = next((t for t in run.tasks if t.index == index), None)
    if not task:
        raise ValueError(f"Task {index} not found")
    if task.status != TaskStatus.PENDING:
        raise ValueError(f"Can only edit pending tasks (status={task.status.value})")
    # Validate all fields before applying any mutations
    changes: dict = {}
    if "title" in updates:
        t = updates["title"]
        if not isinstance(t, str) or not t.strip():
            raise ValueError("title must be a non-empty string")
        t = t.strip()
        # Text sent back as read, masked, is not an edit: it is kept, with no limit.
        kept = unmasked_step_text(t, task.title, strip=True)
        if kept == t and len(t) > 500:
            raise ValueError("title too long")
        changes["title"] = kept
    if "description" in updates:
        d = updates["description"]
        if not isinstance(d, str):
            raise ValueError("description must be a string")
        kept = unmasked_step_text(d, task.description)
        if kept == d and len(d) > 5000:
            raise ValueError("description too long")
        changes["description"] = kept
    if "depends_on" in updates:
        deps = updates["depends_on"]
        if not isinstance(deps, list):
            raise ValueError("depends_on must be a list")
        changes["depends_on"] = dep_indices(deps, index)
    if "requires_approval" in updates:
        changes["requires_approval"] = approval_flag(updates["requires_approval"])
    if "force_approval" in updates:
        # force_approval is intentionally mutable — the user who sets it is the same user
        # who can remove it. There's no cross-principal security boundary; it's a personal
        # workflow gate, not an access control mechanism. The gate re-triggers on resume
        # regardless, so removing it is an explicit user decision.
        changes["force_approval"] = approval_flag(updates["force_approval"])
    # Not between a plan edit's save and its reopen; another run's edit does not wait here.
    async with self._edit_locks.setdefault(run.task_id, asyncio.Lock()):
        stale = all(t is not task for t in run.tasks)  # a plan edit replaced the steps meanwhile
        if self._runs.get(run.task_id) is not run or stale or task.status != TaskStatus.PENDING:
            raise ValueError(f"Task {index} changed while the edit waited")
        previous_source = plan_to_yaml(run.tasks)
        # Apply atomically
        for key, value in changes.items():
            setattr(task, key, value)
        await self._workflow_set_plan(
            run,
            pause=run.status == "planned",
            modified=plan_to_yaml(run.tasks) != previous_source,
        )
        await self._apersist_runs()
    return {
        "index": task.index,
        # Masked as the status route masks them: the page shows this answer.
        "title": masked_step_text(task.title),
        "description": masked_step_text(task.description),
        "depends_on": task.depends_on,
        "requires_approval": task.requires_approval,
        "force_approval": task.force_approval,
    }


def plan_to_chat_context(self: TaskRunner, task_id: str) -> str:
    run = self._runs.get(task_id)
    if not run:
        raise ValueError(f"Run {task_id} not found")
    return _planner_plan_to_chat_context(run)


async def _decompose(
    self: TaskRunner,
    spec: str,
    work_dir: str = "",
    task_id: str = "",
    *,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    agent: str = "",
    context_groups: frozenset[str] | None = None,
    memory_shadow: bool = False,
) -> list[Task]:
    """Decompose *spec* on a session of *agent*, the run's own (``""`` = the default).

    A run with no agent of its own decomposes as the agent its caller's carrier
    names (``inherited_step_agent``), like its steps and reviews. *context_groups*
    and *memory_shadow* are the run's memory scope (``inclusion.run_scope``).
    """
    if not agent and task_id:
        # The decompose session opens on the run's runtime key, and every caller
        # binds the run's carrier there first (``plan`` before it registers the
        # run), so the agent the run inherits is read from that run's own carrier.
        execution = await asyncio.to_thread(
            read_session_execution, f"{_SESSION_PREFIX}:{task_id}:runtime"
        )
        agent = await asyncio.to_thread(inherited_step_agent, execution)
    return await decompose(
        spec,
        self._sessions,
        self._ctx,
        work_dir=work_dir or str(self._work_dir),
        task_id=task_id,
        agent=agent,
        start_priority=start_priority,
        context_groups=context_groups,
        memory_shadow=memory_shadow,
    )
