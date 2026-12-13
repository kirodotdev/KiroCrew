"""Task-owned continuation admission and execution; no ACP server object required."""
from __future__ import annotations
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable

from .agent_runtime import AgentResult, AgentRuntimeClosedError, AgentTaskBusyError
from ..host.crew_orchestration_boundary import crew_owns_task_graph
from ..host.crew_session_options import options_for


@dataclass(frozen=True)
class ResumeTaskPorts:
    resume_in_session: Callable[..., Any]
    resume_once: Callable[..., Any]
    runtime_for_session: Callable[..., Any]
    catalog: Callable[..., Any]
    run_acp: Callable[..., Any]
    config: Callable[..., Any]
    run_isolated: Callable[..., Any]
    workspace_manager: Callable[..., Any]
    runtime_event: Callable[..., Any]
    project_state: Callable[..., Any]


def resume_agent_task(ports: ResumeTaskPorts, session: Any, task_id: str, *, message: str = "") -> AgentResult:
    # Independent children own the same live session boundary as a prompt.
    # Restore, close and config writes must wait for shared tools to quiesce.
    if getattr(session, "host_options_pending", False):
        return AgentResult(status="failed", unresolved=("Crew session options are pending",))
    lock = getattr(session, "turn_lock", None)
    if lock is None:
        return ports.resume_in_session(session, task_id, message=message)
    if not lock.acquire(blocking=False):
        return AgentResult(status="failed", unresolved=("ACP session is busy",))
    try:
        if session.retired or session.replacing:
            return AgentResult(status="failed", unresolved=("ACP session is retiring",))
        return ports.resume_in_session(session, task_id, message=message)
    finally:
        lock.release()

def resume_agent_task_in_session(ports: ResumeTaskPorts, session: Any, task_id: str, *, message: str = "") -> AgentResult:
    """Continue a child once, or queue a steer for its existing execution.

    A resume RPC must never fork another runner for an in-flight task. The
    parent/Crew owns its task queue; BYO only holds messages for this child
    until its next model boundary or a subsequent explicit resume.
    """
    if crew_owns_task_graph(session):
        return AgentResult(status="failed", unresolved=("Crew owns child execution; use native Worker",))
    registry = getattr(session, "agent_registry", None)
    task = registry.get(task_id) if registry is not None else None
    if task is None:
        return AgentResult(status="failed", unresolved=("unknown agent task",))
    # resume_lock is separate from task.lock, since the worker's transition
    # and output reporting require task.lock in another thread.
    if not task.resume_lock.acquire(blocking=False):
        if message.strip() and not task.cancel_event.is_set():
            registry.send_message(task_id, message.strip())
        return AgentResult(
            status="cancelled" if task.cancel_event.is_set() else "running",
            unresolved=("cancellation is in progress" if task.cancel_event.is_set()
                        else "task is already executing; use its existing mailbox",),
            provider_id=task.provider_id, model_id=task.model_id,
        )
    try:
        runtime = ports.runtime_for_session(session)
        if task.status == "running" or (runtime is not None and runtime.is_active(task_id)):
            if message.strip() and not task.cancel_event.is_set():
                registry.send_message(task_id, message.strip())
            return AgentResult(
                status="cancelled" if task.cancel_event.is_set() else "running",
                unresolved=("cancellation is in progress" if task.cancel_event.is_set()
                            else "task is already executing; message retained for the next boundary",),
                provider_id=task.provider_id, model_id=task.model_id,
            )
        return ports.resume_once(session, task_id, message=message)
    except AgentTaskBusyError:
        # Defense-in-depth if a different execution entry point claimed
        # the task between the active check and actual submission.
        if message.strip() and not task.cancel_event.is_set():
            registry.send_message(task_id, message.strip())
        return AgentResult(
            status="cancelled" if task.cancel_event.is_set() else "running",
            unresolved=("task is already executing",),
            provider_id=task.provider_id, model_id=task.model_id,
        )
    finally:
        task.resume_lock.release()

def resume_agent_task_once(ports: ResumeTaskPorts, session: Any, task_id: str, *, message: str = "") -> AgentResult:
    """Run a new generation after admission has been serialised."""
    registry = getattr(session, "agent_registry", None)
    if registry is None:
        return AgentResult(status="failed", unresolved=("agent registry unavailable",))
    task = registry.get(task_id)
    if task is None:
        return AgentResult(status="failed", unresolved=("unknown agent task",))
    if task.spec.role not in {"worker", "writer", "specialist"}:
        return AgentResult(
            status="failed", unresolved=("this agent role does not support continuation",),
            provider_id=task.provider_id, model_id=task.model_id,
        )
    if task.spec.tool_policy not in {"read_only", "isolated_write"} and task.spec.backend != "acp":
        return AgentResult(
            status="failed", unresolved=("agent tool policy is not safely continuable",),
            provider_id=task.provider_id, model_id=task.model_id,
        )
    if task.spec.backend == "acp" and not options_for(session).allows_runtime_evidence:
        return AgentResult(status="failed", unresolved=("External ACP has no negotiated privacy policy",))
    runtime = ports.runtime_for_session(session)
    if runtime is None or runtime.is_closed:
        return AgentResult(status="failed", unresolved=("agent runtime unavailable",))

    # Validate pinned dependencies before consuming a generation. A rejected
    # continuation is not a replacement for the last completed result.
    if task.spec.backend == "acp":
        catalog = ports.catalog()
        definition = catalog.get(task.spec.backend_id or task.model_id)
        if definition is None:
            return AgentResult(
                status="failed", provider_id="acp", model_id=task.spec.backend_id or task.model_id,
                unresolved=("external ACP agent is no longer configured",),
            )

        def runner(row):
            registry.pin_model(row.task_id, "acp", definition.agent_id)
            return ports.run_acp(
                row, definition, cwd=row.workspace_path or str(getattr(session, "cwd", "") or "")
            )
    else:
        config = ports.config()
        provider = next((row for row in config.providers if row.id == task.provider_id), None)
        model = None
        if provider is not None:
            model = next((row for row in provider.models if row.model_id == task.model_id), None)
        if provider is None or model is None:
            return AgentResult(
                status="failed", provider_id=task.provider_id, model_id=task.model_id,
                unresolved=("pinned child model is no longer configured",),
            )

        def runner(row):
            return ports.run_isolated(
                session, row, provider, model, reasoning_profile=None,
                reasoning_signals=SimpleNamespace(
                    complexity=0.65 if row.spec.tool_policy == "isolated_write" else 0.5,
                    code_task=row.spec.tool_policy == "isolated_write", tools_required=True, has_image=False
                ),
                runtime_mode_context="",
            )
    try:
        completed = runtime.run_group(
            (task,), runner, max_parallel=1, continuation_message=message,
        )
    except AgentRuntimeClosedError:
        return AgentResult(status="failed", unresolved=("agent runtime unavailable",))
    result = completed[0][1] if completed else AgentResult(status="failed")
    if task.spec.tool_policy == "isolated_write" and task.workspace_id:
        manager = ports.workspace_manager()
        if manager is not None:
            try:
                diff = manager.diff(task.workspace_id)
                result = AgentResult(
                    status=result.status,
                    summary=(result.summary + f"\n\n[Isolated workspace: {task.workspace_id}; diff_chars={len(diff)}]").strip(),
                    findings=result.findings,
                    evidence=tuple(result.evidence) + (f"workspace:{task.workspace_id}",),
                    unresolved=result.unresolved, provider_id=result.provider_id, model_id=result.model_id,
                    duration_ms=result.duration_ms, usage={**result.usage, "workspace_diff_chars": len(diff)},
                )
                registry.transition(task.task_id, result.status, result=result)
            except Exception as exc:
                ports.runtime_event(
                    "agent.workspace.diff_failed", session,
                    data={"task_id": task.task_id, "workspace_id": task.workspace_id, "error": type(exc).__name__},
                )
    ports.runtime_event(
        "agent.subagent.continued", session,
        data={
            "task_id": task_id, "generation": task.generation, "status": result.status,
            "provider_id": result.provider_id, "model": result.model_id,
            "backend": task.spec.backend, "workspace": task.workspace_path,
        },
    )
    current = registry.get(task_id)
    if current is not None:
        ports.project_state(current, event="continued", session=session)
    return result
