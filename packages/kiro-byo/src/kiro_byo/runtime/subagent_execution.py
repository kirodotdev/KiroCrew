"""Isolated child-Agent execution and continuation for the ACP turn runtime.

The owning TurnRunner delegates to this mixin through the original method names.
Children share only the parent session's approved host resources, not its transcript.
"""
from __future__ import annotations

import math
import threading
import time
import uuid
from pathlib import Path
from dataclasses import dataclass, replace
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, Callable

from .agent_runtime import AgentResult, AgentRuntime, AgentTask, AgentTaskBusyError, ExecutionPlan
from ..cardinal.system import CardinalSystem
from .task_admission_contract import WorkerBatchAdmission, fresh_optional_task
from ..host.crew_orchestration_boundary import crew_owns_task_graph
from ..host.crew_session_options import options_for
from ..models.connection_health import connection_health_for
from ..paths import app_home, use_app_home
from ..acp.acp_worker import AcpAgentCatalog, run_acp_agent_task
from ..providers import ProviderError, ProviderInterrupted
from ..providers.usage_receipt import usage_facts
from ..sandbox import SandboxError
from ..session.session_events import append_lifecycle, append_message
from ..session.paid_intents import child_paid_turn
from .tool_dispatch_ports import tool_dispatch_ports
from .task_resume import ResumeTaskPorts, resume_agent_task, resume_agent_task_in_session, resume_agent_task_once
from .subagent_tool_policy import filter_isolated_subagent_tools, subagent_system_instruction
from .tool_effect_policy import tool_call_effect, ToolEffectPolicyMixin, SAFE_TOOL_EFFECTS


@dataclass(frozen=True)
class ParallelTaskPorts:
    route_workers: Callable[..., Any]
    runtime_for_session: Callable[..., Any]
    runtime_event: Callable[..., Any]
    run_isolated: Callable[..., Any]
    project_state: Callable[..., Any]
    checkpoint: Callable[..., Any]

    @classmethod
    def bind(cls, host: Any) -> ParallelTaskPorts:
        return cls(
            route_workers=lambda *a, **kw: host._cardinal().route_workers(*a, **kw),
            runtime_for_session=lambda *a, **kw: host._agent_runtime_for_session(*a, **kw),
            runtime_event=lambda *a, **kw: host._runtime_event(*a, **kw),
            run_isolated=lambda *a, **kw: host._run_isolated_subagent(*a, **kw),
            project_state=lambda *a, **kw: host._project_agent_state(*a, **kw),
            checkpoint=lambda *a, **kw: host._checkpoint_durable_run(*a, **kw),
        )


def run_parallel_subagents(
    ports: ParallelTaskPorts, parent: Any, execution_plan: ExecutionPlan, *, routing_config: Any, routing_decision: Any,
    leader_provider: Any, leader_model: Any, reasoning_profile: Any, reasoning_signals: Any,
    runtime_mode_context: str,
    admit_round: Callable[[], bool] | None = None,
    batch_admission_factory: Callable[[tuple], WorkerBatchAdmission] | None = None,
) -> tuple[tuple[AgentTask, AgentResult], ...]:
    if crew_owns_task_graph(parent):
        return ()
    registry = getattr(parent, "agent_registry", None)
    plan_id = str(getattr(parent, "active_agent_plan_id", "") or "")
    runtime = ports.runtime_for_session(parent)
    if registry is None or runtime is None or not plan_id:
        return ()
    tasks = tuple(
        task for task in registry.tasks_for_role(plan_id, "worker")
        if task.status in {"planned", "paused"}
    )
    if not tasks:
        return ()
    with parent.state_lock:
        parent_snapshot = [dict(row) for row in getattr(parent, "messages", ()) if isinstance(row, dict)]
    # Availability-aware placement is only for an unbound fresh local
    # optional plan. Resume, mixed/required plans and other backends keep
    # their old routing semantics; no after-dispatch model handoff.
    prefer_available = (admit_round is not None
                        and all(not worker.required and worker.tool_policy == "read_only"
                                and worker.backend == "model" for worker in execution_plan.workers)
                        and all(task.status == "planned" and not task.provider_id and not task.model_id
                                and fresh_optional_task(task) for task in tasks))
    candidates = ports.route_workers(
        parent, routing_config, routing_decision, reasoning_signals,
        leader_provider=leader_provider, leader_model=leader_model, count=len(tasks),
        prefer_available=prefer_available,
    )
    assignments: dict[str, tuple[Any, Any]] = {}
    skipped = []
    for index, task in enumerate(tasks):
        if index >= len(candidates):
            result = AgentResult(status="skipped", unresolved=("no additional eligible worker deployment",))
            updated = registry.transition(task.task_id, "skipped", result=result)
            if updated is not None:
                skipped.append((updated, result))
            continue
        registry.attach_context(task.task_id, parent_snapshot)
        row = candidates[index]
        registry.pin_model(task.task_id, row.provider.id, row.model.model_id)
        assignments[task.task_id] = (row.provider, row.model)

    runnable = tuple(task for task in tasks if task.task_id in assignments)
    if runnable:
        parallel_limit = min(int(execution_plan.max_parallel), len(runnable))
        append_lifecycle(
            parent, "agent/subagents_started",
            {
                "plan_id": plan_id, "count": len(runnable),
                "max_parallel": parallel_limit,
                "task_ids": [task.task_id for task in runnable],
            },
        )
        ports.runtime_event(
            "agent.subagents.started", parent,
            data={
                "plan_id": plan_id, "count": len(runnable),
                "max_parallel": parallel_limit,
                "tasks": [task.public_dict() for task in runnable],
            },
        )

    # Capture the parent App home before crossing the executor boundary.
    # Unknown/private sessions and non-local execution never opt in.
    connection_health_home = None
    if (runnable and admit_round is not None
            and getattr(routing_decision, "use_runtime_evidence", False) is True
            and all(not worker.required and worker.tool_policy == "read_only"
                    and worker.backend == "model" for worker in execution_plan.workers)
            and not getattr(parent, "host_options_pending", False)
            and options_for(parent).allows_runtime_evidence):
        connection_health_home = app_home()

    batch_admission = None
    if (batch_admission_factory is not None and admit_round is not None
            and 1 < len(runnable) <= 64
            and all(not worker.required and worker.tool_policy == 'read_only'
                    and worker.backend == 'model' for worker in execution_plan.workers)
            and all(task.status == 'planned' and fresh_optional_task(task)
                    for task in runnable)):
        batch_admission = batch_admission_factory(runnable)

    def runner(task: AgentTask) -> AgentResult:
        provider, model = assignments[task.task_id]
        try:
            return ports.run_isolated(
                parent, task, provider, model, reasoning_profile=reasoning_profile,
                reasoning_signals=reasoning_signals, runtime_mode_context=runtime_mode_context,
                admit_round=admit_round,
                connection_health_home=connection_health_home,
                batch_admission=batch_admission,
            )
        finally:
            if batch_admission is not None:
                batch_admission.finish(task)

    completed = runtime.run_group(runnable, runner, max_parallel=parallel_limit) if runnable else ()
    for task, result in (*skipped, *completed):
        data = {
            "plan_id": plan_id, "task_id": task.task_id, "name": task.spec.agent_name,
            "status": result.status, "provider_id": result.provider_id, "model": result.model_id,
            "duration_ms": round(float(result.duration_ms), 3),
        }
        if result.status == "skipped" and result.unresolved:
            data["reason"] = result.unresolved[0]
        append_lifecycle(parent, f"agent/{result.status}", data)
        ports.runtime_event(f"agent.subagent.{result.status}", parent, data=data)
        ports.project_state(task, event=result.status, session=parent)
        team_registry = getattr(parent, "team_registry", None)
        if team_registry is not None:
            team = team_registry.for_plan(plan_id)
            if team is not None:
                team_registry.mark_member_status(team.team_id, task.task_id, result.status)
        if result.status == "completed" and result.summary:
            with parent.state_lock:
                # Hand-back is not permission to publish a late result.
                # Keep usage and task diagnostics even if synthesis is vetoed.
                if (parent.cancel_event.is_set() or task.cancel_event.is_set()
                        or crew_owns_task_graph(parent)):
                    continue
                append_message(
                    parent,
                    {
                        "role": "system",
                        "content": (
                            f"[Subagent findings: {task.spec.agent_name}; task_id={task.task_id}]\n"
                            f"{result.summary}"
                        ),
                    },
                )
    ports.checkpoint(parent, "subagents_completed", data={
        "count": len(completed), "task_ids": [task.task_id for task, _ in completed],
    })
    return completed


@dataclass(frozen=True)
class IsolatedTaskPorts:
    """Explicit callbacks for the isolated child execution driver."""
    connection_refusal: Callable[..., Any]
    runtime_event: Callable[..., Any]
    child_session: Callable[..., Any]
    negotiate_reasoning: Callable[..., Any]
    active_tools: Callable[..., Any]
    gathering_tool: Callable[..., Any]
    system_message: Callable[..., Any]
    provider_completion: Callable[..., Any]
    reasoning_wire_value: Callable[..., Any]
    shared_tool_lock: Callable[..., Any]
    resolve_reasoning: Callable[..., Any]
    observe: Callable[..., Any]
    native_tool: Callable[..., Any]
    recover_provider: Callable[..., Any]
    wait_to_retry: Callable[..., Any]

    @classmethod
    def bind(cls, host: Any) -> IsolatedTaskPorts:
        # The full harness supplies its privacy-aware optional observer. A
        # standalone Task driver may have no diagnostics sink.
        observe = getattr(host, "_subagent_observer", None)
        return cls(
            connection_refusal=lambda *a, **kw: host._optional_worker_connection_refusal(*a, **kw),
            runtime_event=lambda *a, **kw: host._runtime_event(*a, **kw),
            child_session=lambda *a, **kw: host._subagent_child_session(*a, **kw),
            negotiate_reasoning=lambda *a, **kw: host._negotiate_round_reasoning(*a, **kw),
            active_tools=lambda *a, **kw: host._active_tools_for_turn(*a, **kw),
            gathering_tool=lambda *a, **kw: host._relay_gathering_tool(*a, **kw),
            system_message=lambda *a, **kw: host._runtime_system_message(*a, **kw),
            provider_completion=lambda *a, **kw: host._subagent_chat_completion_turn(*a, **kw),
            reasoning_wire_value=lambda *a, **kw: host._reasoning_wire_value(*a, **kw),
            shared_tool_lock=lambda *a, **kw: host._shared_subagent_tool_lock(*a, **kw),
            resolve_reasoning=lambda *a, **kw: host._cardinal().resolve_reasoning(*a, **kw),
            observe=observe if callable(observe) else lambda *a, **kw: None,
            native_tool=lambda *a, **kw: tool_dispatch_ports(host).native(*a, **kw),
            recover_provider=lambda *a, **kw: CardinalSystem.live_provider_failure(*a, **kw),
            wait_to_retry=lambda *a, **kw: CardinalSystem.wait_to_retry(*a, **kw),
        )


def run_isolated_subagent(
    ports: IsolatedTaskPorts,
    parent: Any,
    task: AgentTask,
    provider: Any,
    model: Any,
    *,
    reasoning_profile: Any,
    reasoning_signals: Any,
    runtime_mode_context: str,
    admit_round: Callable[[], bool] | None = None,
    connection_health_home: Path | None = None,
    batch_admission: WorkerBatchAdmission | None = None,
) -> AgentResult:
    """Run one read-only child with an isolated transcript and sticky model."""
    if crew_owns_task_graph(parent):
        return AgentResult(status="failed", unresolved=("Crew owns child execution; use native Worker",))
    registry = getattr(parent, "agent_registry", None)
    started = time.perf_counter()
    if registry is None:
        return AgentResult(status="failed", summary="agent registry unavailable")
    registry.pin_model(task.task_id, provider.id, model.model_id)
    branch = f"agent:{task.task_id}"
    messages = [dict(row) for row in registry.context_snapshot(task.task_id)]
    # Copy visible parent history, never its opaque continuation state.
    # Keep our own branch on explicit resume; do not mutate parent rows.
    for row in messages:
        context = row.get("_kiro_provider_context")
        if not isinstance(context, dict) or context.get("branch") != branch:
            row.pop("_kiro_provider_context", None)
    for continuation in registry.consume_messages(task.task_id):
        messages.append({"role": "user", "content": f"[Continuation from parent]\n{continuation}"})
    usage = dict.fromkeys(("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens",
                           "reasoning_tokens", "provider_rounds", "tool_calls", "transport_retries",
                           "cache_observed_input_tokens", "cache_observed_read_tokens"), 0)
    # Before constructing a provider request, reject only a fresh
    # optional batch member whose shared budget cannot admit even
    # one attempt. No debit, lease, or change to tool continuations.
    early = batch_admission.initial_budget_refusal(task) if batch_admission is not None else None
    if early is not None:
        cooling = (ports.connection_refusal(
            parent, task, provider, phase="initial", health_home=connection_health_home,
        ) if connection_health_home is not None else None)
        cancelled = task.cancel_event.is_set() or parent.cancel_event.is_set()
        owned = crew_owns_task_graph(parent)
        if cancelled or owned:
            reason = "cancelled" if cancelled else "Crew owns child execution; use native Worker"
        elif cooling is not None:
            reason = "optional worker connection cooling; returned to lead"
            ports.runtime_event("cardinal.scheduler.connection", parent, data=cooling)
        else:
            reason = "shared provider request budget exhausted"
            ports.runtime_event("cardinal.scheduler.admission", parent, data=early.evidence())
        registry.update_context(task.task_id, messages)
        return AgentResult(
            status="cancelled" if cancelled else "skipped" if cooling is not None and not owned else "failed",
            unresolved=(reason,), provider_id=provider.id, model_id=model.model_id,
            duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
        )

    writer_mode = task.spec.tool_policy == "isolated_write"
    writer_native = None
    if writer_mode:
        if not task.workspace_path:
            return AgentResult(
                status="failed", unresolved=("isolated writer has no workspace",),
                provider_id=provider.id, model_id=model.model_id,
            )
        try:
            from ..native_tools import NativeToolRuntime

            writer_native = NativeToolRuntime(task.workspace_path)
        except (OSError, SandboxError) as exc:
            return AgentResult(
                status="failed", unresolved=(f"writer workspace unavailable: {exc}",),
                provider_id=provider.id, model_id=model.model_id,
            )
    writer_native_closed = False

    def _close_writer() -> None:
        nonlocal writer_native_closed
        if writer_native is not None and not writer_native_closed:
            writer_native_closed = True
            try:
                writer_native.close()
            except Exception:
                # Cleanup must not mask the child result. The worktree itself
                # remains managed independently by WorkspaceManager.
                pass

    def finish(result: AgentResult) -> AgentResult:
        _close_writer()
        return result

    try:
        child = ports.child_session(
            parent, task, messages, native=writer_native, cwd=task.workspace_path if writer_mode else "",
        )
        max_turns = max(1, min(12, int(task.spec.max_turns or 6)))
        summary = ""
        error = ""
        # Invocation-local progress only; never persist a second policy state.
        complete_tool_bundle = False
        adaptive_effort = (getattr(reasoning_profile, "effort", "") == "adaptive_per_call"
                           and fresh_optional_task(task)
                           and not child.effort_user_set)
        opaque_context_seen = adaptive_effort and any("_kiro_provider_context" in row for row in messages)

        # Keep a stable active boundary for the child. Inherited history can
        # be projected; the current task and all its tool bundles cannot.
        active_user_count = max(0, sum(row.get("role") == "user" for row in messages) - 1)
        seen_call_ids = {str(call.get("id")) for row in messages if row.get("role") == "assistant"
                         for call in (row.get("tool_calls") or []) if isinstance(call, dict) and call.get("id")}
        for child_step in range(1, max_turns + 1):
            if child_step > 1:
                # A parent may steer a long-lived child by task_id. Messages are
                # consumed only at model boundaries, never injected mid-response.
                for continuation in registry.consume_messages(task.task_id):
                    messages.append({
                        "role": "user",
                        "content": f"[Continuation from parent]\n{continuation}",
                    })
            if task.cancel_event.is_set() or getattr(parent, "cancel_event", threading.Event()).is_set():
                registry.update_context(task.task_id, messages)
                return finish(AgentResult(
                    status="cancelled", summary=summary, provider_id=provider.id, model_id=model.model_id,
                    duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
                ))
            stage = "modification" if writer_mode else "gathering"
            thinking, effort = ports.resolve_reasoning(
                model, child, reasoning_profile, reasoning_signals, role="worker", stage=stage
            ) if reasoning_profile is not None else ("", "")
            reasoning_adjusted = False
            # The existing adaptive-per-call effort strategy can distinguish
            # analysis from gathering. Only do so on a fresh, optional,
            # stateless Chat Completions branch with a complete native
            # response bundle. Keep the Thinking state and concrete binding
            # stable; native replay, locks and uncertain control keep the old
            # path. A tool response is progress, not a quality verdict.
            if (adaptive_effort and complete_tool_bundle and not opaque_context_seen
                    and fresh_optional_task(task)
                    and not parent.steer_event.is_set()
                    and not getattr(parent, "host_options_pending", False)
                    and not child.effort_user_set and not getattr(parent, "effort_user_set", False)
                    and thinking == "on" and effort):
                from ..providers.transport_binding import _effective_provider
                try:
                    stateless_chat = _effective_provider(provider, model).type in {
                        "openai-compatible", "openai-chat-completions",
                    }
                except ProviderError:
                    stateless_chat = False
                if stateless_chat:
                    proposed_thinking, proposed_effort = ports.resolve_reasoning(
                        model, child, reasoning_profile, reasoning_signals,
                        role="worker", stage="analysis",
                    )
                    if (proposed_thinking == thinking and proposed_effort
                            and proposed_effort != effort):
                        stage, effort, reasoning_adjusted = "analysis", proposed_effort, True
            thinking, effort = ports.negotiate_reasoning(
                parent, provider, model, thinking, effort, role="worker", stage=stage,
            )
            # An adjustment observation describes the negotiated invocation,
            # not a policy proposal that the wire capability gate discarded.
            reasoning_adjusted = (reasoning_adjusted and thinking == "on"
                                  and effort == proposed_effort)
            tools = filter_isolated_subagent_tools(
                ports.active_tools(child), writer_mode=writer_mode,
                native=child.native,
                is_gathering_tool=lambda name: ports.gathering_tool(child, name),
            )
            if getattr(model, "tool_use", None) is False:
                tools = []
            offered_names = {
                str(((tool or {}).get("function") or {}).get("name") or "")
                for tool in tools
            }
            system_messages = [
                *([{"role": "system", "content": child.agent.prompt}] if getattr(child.agent, "prompt", "") else []),
                ports.system_message(
                    provider, model, effort, thinking_mode=thinking,
                    deferred_tool_search=False, mcp_server_names=(),
                    native_tool_names=tuple(
                        str(((tool or {}).get("function") or {}).get("name") or "") for tool in tools
                    ),
                    mode_context=runtime_mode_context,
                    reasoning_language_context=str(getattr(child, "language_instruction", "") or ""),
                ),
                {"role": "system", "content": subagent_system_instruction(task.spec.objective, writer_mode=writer_mode)},
            ]
            projected = CardinalSystem.project_messages(messages, options_for(parent))
            provider_messages = [
                *system_messages,
                *CardinalSystem.messages_for_provider(projected, provider, model, branch=branch),
            ]
            window = CardinalSystem.effective_context_window(getattr(model, "context_window", None),
                                                              CardinalSystem.configured_context_limit())
            if window:
                user_positions = [i for i, row in enumerate(provider_messages) if row.get("role") == "user"]
                active_from = user_positions[min(active_user_count, len(user_positions) - 1)] if user_positions else len(system_messages)
                try:
                    provider_messages = CardinalSystem.fit_context(
                        provider_messages, tools, context_window=window,
                        max_output_tokens=getattr(model, "max_output_tokens", None), active_from=active_from,
                        retain_crew_session_context=True,
                    ).messages
                except ProviderError as exc:
                    registry.update_context(task.task_id, messages)
                    return finish(AgentResult(status="failed", unresolved=(str(exc),),
                                              provider_id=provider.id, model_id=model.model_id, usage=usage))
            round_retries = 0
            while True:
                reason = ""
                cancelled = task.cancel_event.is_set() or parent.cancel_event.is_set()
                refusal = None
                deferred = False
                # Only the first attempt or the existing RecoveryPolicy-
                # approved retry of that attempt is eligible. Later tool
                # continuations must keep their current binding.
                if connection_health_home is not None and child_step == 1 and not cancelled:
                    refusal = ports.connection_refusal(
                        parent, task, provider,
                        phase="safe_retry" if round_retries else "initial",
                        health_home=connection_health_home,
                    )
                cancelled = cancelled or task.cancel_event.is_set() or parent.cancel_event.is_set()
                if crew_owns_task_graph(parent):
                    reason = "Crew owns child execution; use native Worker"
                elif not cancelled and refusal is not None:
                    reason = "optional worker connection cooling; returned to lead"
                    deferred = True
                    ports.runtime_event("cardinal.scheduler.connection", parent, data=refusal)
                elif not cancelled and batch_admission is not None:
                    phase = ('continuation' if child_step != 1 else
                             'safe_retry' if round_retries else 'initial')
                    accepted, event, data = batch_admission.admit(task, phase)
                    if not accepted:
                        cancelled = task.cancel_event.is_set() or parent.cancel_event.is_set()
                        if data is not None:
                            ports.runtime_event(event, parent, data=data)
                        reason = ('optional worker retry yielded to fresh peer; returned to lead'
                                  if event == 'cardinal.scheduler.retry' else
                                  'optional worker retry yielded to tool continuation; returned to lead'
                                  if event == 'cardinal.scheduler.progress' else
                                  'Crew owns child execution; use native Worker' if crew_owns_task_graph(parent) else
                                  'shared provider request budget exhausted')
                elif not cancelled and admit_round is not None and not admit_round():
                    cancelled = task.cancel_event.is_set() or parent.cancel_event.is_set()
                    reason = "shared provider request budget exhausted"
                if cancelled or reason:
                    registry.update_context(task.task_id, messages)
                    return finish(AgentResult(
                        status=("cancelled" if cancelled else "skipped"
                                if deferred and not round_retries else "failed"),
                        summary=summary, unresolved=("cancelled" if cancelled else reason,),
                        provider_id=provider.id, model_id=model.model_id,
                        duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
                    ))
                usage["provider_rounds"] += 1
                ports.runtime_event(
                    "agent.subagent.provider_started", parent,
                    data={
                        "task_id": task.task_id, "name": task.spec.agent_name, "step": child_step,
                        "provider_id": provider.id, "model": model.model_id, "tool_count": len(tools),
                        "attempt": round_retries + 1,
                        "role": "worker", "stage": stage,
                        "thinking_mode": thinking or "default", "effort": effort or "default",
                        **({"reasoning_adjusted": True} if reasoning_adjusted else {}),
                    },
                )
                streamed = False

                def observe_chunk(chunk: str) -> None:
                    nonlocal streamed
                    streamed = streamed or bool(chunk)

                try:
                    turn = ports.provider_completion(
                        provider, model.model_id, provider_messages, observe_chunk,
                        on_reasoning=observe_chunk,
                        reasoning_effort=ports.reasoning_wire_value(model, thinking, effort) or None,
                        thinking_mode=thinking, model_spec=model,
                        cache_key=f"{parent.session_id}:agent:{task.task_id}", tools=tools,
                        observation=ports.observe(parent, provider, model, "subagent"),
                        should_interrupt=lambda: (task.cancel_event.is_set() or parent.cancel_event.is_set()
                                                  or crew_owns_task_graph(parent)),
                    )
                    break
                except ProviderInterrupted as exc:
                    summary = str(getattr(exc, "partial_text", "") or summary)
                    registry.update_context(task.task_id, messages)
                    return finish(AgentResult(
                        status="cancelled" if (task.cancel_event.is_set() or parent.cancel_event.is_set()) else "failed",
                        summary=summary, provider_id=provider.id, model_id=model.model_id,
                        duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
                    ))
                except ProviderError as exc:
                    recovery = ports.recover_provider(
                        exc, pristine=child_step == 1 and not streamed,
                        side_effect_risk=writer_mode and child_step > 1,
                        same_model_retries=round_retries, has_fallback=False, can_replan=False,
                    )
                    if recovery.action == "retry_same_model":
                        budget_exhausted = False

                        def interrupt_retry_wait() -> bool:
                            nonlocal budget_exhausted
                            if (task.cancel_event.is_set() or parent.cancel_event.is_set()
                                    or crew_owns_task_graph(parent)):
                                return True
                            budget_exhausted = (batch_admission is not None
                                                and batch_admission.retry_budget_exhausted(task))
                            return budget_exhausted

                        if not ports.wait_to_retry(
                            float(getattr(recovery, "delay_seconds", 0.0) or 0.0),
                            interrupt_retry_wait, task.cancel_event.wait,
                        ) and not budget_exhausted:
                            # Re-enter the existing control veto without a call.
                            continue
                        # A hard-budget stop skips only waiting. Re-enter the
                        # same safe-retry phase and authoritative V1/V2/V3
                        # checks, retaining existing retry/evidence semantics.
                        round_retries += 1
                        usage["transport_retries"] += 1
                        ports.runtime_event(
                            "agent.subagent.retry", parent,
                            data={
                                "task_id": task.task_id, "name": task.spec.agent_name,
                                "step": child_step, "attempt": round_retries,
                                "provider_id": provider.id, "model": model.model_id,
                                "error": type(exc).__name__, "reason": recovery.reason,
                            },
                        )
                        continue
                    error = f"{type(exc).__name__}: {exc}"
                    registry.update_context(task.task_id, messages)
                    return finish(AgentResult(
                        status="failed", summary=summary, unresolved=(error,),
                        provider_id=provider.id, model_id=model.model_id,
                        duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
                    ))

            from ..providers.base import cache_observation
            from ..providers.usage_receipt import merge_receipt, usage_receipt
            merge_receipt(usage.setdefault("provider_usage_receipt", {}), usage_receipt(turn.usage))
            eligible, cached = cache_observation(turn.usage)
            usage["cache_observed_input_tokens"] += eligible
            usage["cache_observed_read_tokens"] += cached
            usage["tool_calls"] += len(turn.tool_calls)
            for counter in ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens", "reasoning_tokens"):
                usage[counter] += int(getattr(turn.usage, counter))
            for key in ("cached_tokens_reported", "cache_write_tokens_reported", "reasoning_tokens_reported"):
                usage[key] = bool(usage.get(key)) or bool(getattr(turn.usage, key, False))
            ports.runtime_event(
                "agent.subagent.provider_completed", parent,
                data={
                    "task_id": task.task_id, "name": task.spec.agent_name, "step": child_step,
                    "provider_id": provider.id, "model": model.model_id,
                    "tool_calls": len(turn.tool_calls),
                    **usage_facts(turn.usage),
                    **({"stage": stage, "reasoning_adjusted": True, "attempt": round_retries + 1}
                       if reasoning_adjusted else {}),
                },
            )
            if task.cancel_event.is_set() or parent.cancel_event.is_set() or crew_owns_task_graph(parent):
                cancelled = task.cancel_event.is_set() or parent.cancel_event.is_set()
                registry.update_context(task.task_id, messages)
                return finish(AgentResult(
                    status="cancelled" if cancelled else "failed", summary=summary,
                    unresolved=("cancelled" if cancelled else "Crew owns child execution; use native Worker",),
                    provider_id=provider.id, model_id=model.model_id,
                    duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
                ))
            scoped_context = CardinalSystem.scope_provider_context(
                getattr(turn, "provider_context", None), provider, model, branch=branch
            )
            if not turn.tool_calls:
                summary = str(turn.text or "").strip()
                assistant = {"role": "assistant", "content": summary}
                if scoped_context is not None:
                    assistant["_kiro_provider_context"] = scoped_context
                messages.append(assistant)
                registry.update_context(task.task_id, messages)
                return finish(AgentResult(
                    status="completed", summary=summary, provider_id=provider.id, model_id=model.model_id,
                    duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
                ))

            call_ids = [call.call_id for call in turn.tool_calls]
            if (not all(call_ids) or len(set(call_ids)) != len(call_ids)
                    or seen_call_ids.intersection(call_ids)):
                return finish(AgentResult(status="failed", summary=summary,
                                          unresolved=("Duplicate or missing tool call identity; batch not dispatched.",),
                                          provider_id=provider.id, model_id=model.model_id, usage=usage))
            seen_call_ids.update(call_ids)
            assistant_tool_calls = [
                {
                    "id": call.call_id, "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments_text},
                } for call in turn.tool_calls
            ]
            assistant = {"role": "assistant", "content": turn.text or None, "tool_calls": assistant_tool_calls}
            if scoped_context is not None:
                assistant["_kiro_provider_context"] = scoped_context
            messages.append(assistant)
            opaque_context_seen = opaque_context_seen or getattr(turn, "provider_context", None) is not None
            complete_tool_bundle = False
            native_returns = 0
            interrupted_bundle = False
            for call in turn.tool_calls:
                if (task.cancel_event.is_set() or parent.cancel_event.is_set()
                        or crew_owns_task_graph(parent)):
                    break
                try:
                    arguments = call.validated_arguments()
                except (TypeError, ValueError):
                    messages.append({"role": "tool", "tool_call_id": call.call_id,
                                     "content": "Error: invalid tool arguments; no tool was executed."})
                    interrupted_bundle = True
                    continue
                outcome = ""
                if call.name not in offered_names:
                    result_text = "Skipped: this tool was not offered to the child model in this round."
                elif not writer_mode and tool_call_effect(child, call, ToolEffectPolicyMixin._tool_effect_class) not in SAFE_TOOL_EFFECTS:
                    result_text = "Skipped: this child has no authorization for a potentially paid or mutating operation."
                elif writer_mode and child.native is not None and child.native.has_tool(call.name):
                    result_text, _elapsed, outcome = ports.native_tool(child, call, arguments)
                    if outcome == "cancelled":
                        task.cancel_event.set()
                elif writer_mode:
                    result_text = "Skipped: isolated writers may only use native tools inside their private worktree."
                elif not ports.gathering_tool(child, call.name):
                    result_text = "Skipped: this subagent is read-only and the requested tool is not proven safe."
                elif child.native is not None and child.native.has_tool(call.name):
                    # Shared NativeToolRuntime may hold session-scoped sandbox
                    # grants. Serialize the actual tool call while model requests
                    # remain parallel so we never race scope mutation/audit state.
                    with ports.shared_tool_lock(parent):
                        # Ownership/cancellation can change while waiting for a shared tool.
                        if (task.cancel_event.is_set() or parent.cancel_event.is_set()
                                or crew_owns_task_graph(parent)):
                            break
                        result_text, _elapsed, outcome = ports.native_tool(
                            child, call, arguments
                        )
                    native_returns += int(outcome == "")
                    interrupted_bundle = interrupted_bundle or outcome != ""
                    if outcome == "cancelled":
                        task.cancel_event.set()
                else:
                    result_text = "Skipped: third-party/MCP tools are not admitted to read-only child agents yet."
                messages.append({"role": "tool", "tool_call_id": call.call_id, "content": result_text})
                if outcome == "uncertain":
                    registry.update_context(task.task_id, messages)
                    return finish(AgentResult(status="failed", summary=summary,
                                              unresolved=("External tool outcome unknown; verify before repeating.",),
                                              provider_id=provider.id, model_id=model.model_id, usage=usage))
            else:
                # A complete, non-interrupted response bundle with a native
                # tool return is observable progress, not proof of success.
                # No priority for entirely synthetic/unoffered responses or
                # a last tool round that has no continuation opportunity.
                if ((adaptive_effort or batch_admission is not None)
                        and child_step < max_turns and native_returns and not interrupted_bundle
                        and not crew_owns_task_graph(parent)):
                    complete_tool_bundle = native_returns == len(turn.tool_calls)
                    if batch_admission is not None:
                        batch_admission.note_tool_bundle(task)

        registry.update_context(task.task_id, messages)
        cancelled = task.cancel_event.is_set() or parent.cancel_event.is_set()
        reason = ("cancelled" if cancelled else
                  "Crew owns child execution; use native Worker" if crew_owns_task_graph(parent) else
                  error or f"subagent reached max_turns={max_turns}")
        return finish(AgentResult(
            status="cancelled" if cancelled else "failed", summary=summary,
            unresolved=(reason,),
            provider_id=provider.id, model_id=model.model_id,
            duration_ms=(time.perf_counter() - started) * 1000.0, usage=usage,
        ))
    finally:
        _close_writer()



def _child_run_binding(host: Any, parent: Any, task: AgentTask | None):
    """Capture the parent's existing lease and optional child generation."""
    run_id = str(getattr(parent, "active_run_id", "") or "")
    if not run_id:
        return None
    step_id = str(parent.active_run_step_id)
    attempt_id = str(parent.active_run_attempt_id)
    owner_token = str(parent.active_run_lease_token)
    turn_id = str(parent.active_turn_id)
    generation = task.generation if task is not None else None
    store = host._durable_run_store()

    def current() -> bool:
        with parent.state_lock, (task.lock if task is not None else nullcontext()):
            return (parent.active_run_id == run_id and parent.active_run_step_id == step_id
                    and parent.active_run_attempt_id == attempt_id
                    and parent.active_run_lease_token == owner_token
                    and parent.active_turn_id == turn_id and not parent.active_run_lease_lost
                    and not parent.cancel_event.is_set() and not parent.steer_event.is_set()
                    and not parent.retired and not parent.replacing
                    and (task is None or (task.generation == generation and task.status == "running"
                         and not task.cancel_event.is_set())) and not crew_owns_task_graph(parent))

    def record(name: str, data: dict) -> None:
        cp = store.checkpoint(run_id, step_id=step_id, attempt_id=attempt_id,
                              owner_token=owner_token, name=name,
                              session_event_seq=len(parent.events) - 1, data=data)
        if cp is None:
            raise ValueError("missing durable run")

    return current, record


def _durable_child_provider(host: Any, parent: Any, task: AgentTask | None,
                            dispatch: Callable[..., Any]) -> Callable[..., Any]:
    """Bind auxiliary inference to the existing Run/Step/Attempt."""
    binding = _child_run_binding(host, parent, task)
    if binding is None:
        return dispatch
    current, record = binding

    def checkpoint(name: str, receipt: str, result: str = "") -> None:
        data = {"round_id": receipt, "scope": "auxiliary"}
        if result:
            data["result"] = result
        try:
            record(name, data)
        except (OSError, ValueError, TimeoutError) as exc:
            error = ProviderError("child provider execution checkpoint unavailable", failover_allowed=False)
            if name == "provider_round_settled":
                from ..providers.http_sse import mark_unknown
                mark_unknown(error)
            raise error from exc

    def invoke(*args: Any, **kwargs: Any) -> Any:
        if not current():
            raise ProviderInterrupted("")
        receipt = uuid.uuid4().hex
        checkpoint("provider_round_admitted", receipt)
        # Recheck after the disk transaction. A superseded task may settle its
        # own admission, but it cannot obtain a new provider request.
        if not current():
            checkpoint("provider_round_settled", receipt, "rejected_or_unsent")
            raise ProviderInterrupted("")
        existing_interrupt = kwargs.get("should_interrupt")
        kwargs["should_interrupt"] = lambda: (not current() or bool(existing_interrupt and existing_interrupt()))
        try:
            result = dispatch(*args, **kwargs)
        except ProviderError as exc:
            checkpoint("provider_round_settled", receipt, "unconfirmed" if exc.outcome_unknown
                       or isinstance(exc, ProviderInterrupted) else "rejected_or_unsent")
            raise
        except Exception:
            checkpoint("provider_round_settled", receipt, "unconfirmed")
            raise
        checkpoint("provider_round_settled", receipt, "response")
        return result
    return invoke



def _durable_child_tool(host: Any, parent: Any, task: AgentTask,
                        dispatch: Callable[..., Any]) -> Callable[..., Any]:
    """Journal risky child native tools using the parent's existing batch ledger."""
    binding = _child_run_binding(host, parent, task)
    if binding is None:
        return dispatch
    current, record = binding

    def invoke(child: Any, call: Any, arguments: dict) -> Any:
        if not current():
            return "Tool not dispatched: stale child execution.", 0.0, "cancelled"
        if tool_call_effect(child, call, ToolEffectPolicyMixin._tool_effect_class) in SAFE_TOOL_EFFECTS:
            return dispatch(child, call, arguments)
        data = {"batch_id": uuid.uuid4().hex, "tool_count": 1, "side_effect_risk": True}
        try:
            record("tool_batch_admitted", data)
        except (OSError, ValueError, TimeoutError):
            return "Tool admission unavailable; verify the execution ledger.", 0.0, "uncertain"
        try:
            if not current():
                record("tool_batch_completed", data)
                return "Tool not dispatched: stale child execution.", 0.0, "cancelled"
            result = dispatch(child, call, arguments)
            if result[2]:
                return result[0], result[1], "uncertain"
            record("tool_batch_completed", data)
            return result
        except Exception:
            # A missing receipt cannot prove the tool did not execute.
            return "Tool result not confirmed; verify before repeating.", 0.0, "uncertain"

    return invoke


class SubagentExecutionMixin:
    _agent_runtime_init_lock = threading.RLock()

    @staticmethod
    def _agent_runtime_for_session(session: Any) -> AgentRuntime | None:
        registry = getattr(session, "agent_registry", None)
        if registry is None:
            return None
        with SubagentExecutionMixin._agent_runtime_init_lock:
            if getattr(session, "_kiro_agent_runtime_closed", False):
                return None
            runtime = getattr(session, "_kiro_agent_runtime", None)
            if runtime is None:
                runtime = AgentRuntime(registry, max_workers=8)
                setattr(session, "_kiro_agent_runtime", runtime)
            return runtime

    @staticmethod
    def _shutdown_agent_runtime(session: Any) -> None:
        with SubagentExecutionMixin._agent_runtime_init_lock:
            setattr(session, "_kiro_agent_runtime_closed", True)
            runtime = getattr(session, "_kiro_agent_runtime", None)
            if runtime is None:
                return
            try:
                runtime.shutdown(wait=False)
            finally:
                delattr(session, "_kiro_agent_runtime")

    @staticmethod
    def _shared_subagent_tool_lock(parent: Any) -> threading.RLock:
        # All children share the *same* native runtime and permission state.
        # Construct its guard once, even when workers first arrive together.
        with SubagentExecutionMixin._agent_runtime_init_lock:
            lock = getattr(parent, "_kiro_subagent_tool_lock", None)
            if lock is None:
                lock = threading.RLock()
                setattr(parent, "_kiro_subagent_tool_lock", lock)
            return lock

    @staticmethod
    def _subagent_child_session(
        parent: Any, task: AgentTask, messages: list[dict[str, Any]], *,
        native: Any = None, cwd: str = "",
    ) -> Any:
        """Create an isolated transcript view while sharing safe host resources.

        Native/MCP runtimes belong to the ACP session and are intentionally
        shared; the child owns its transcript, loaded-tool view and cancellation
        token. Child tool policy remains read-only and fail-closed.
        """
        return SimpleNamespace(
            session_id=str(getattr(parent, "session_id", "")),
            cwd=str(cwd or getattr(parent, "cwd", "")),
            model=str(getattr(parent, "model", "")),
            # Inherit the explicit per-turn choice, never a separate user lock.
            # The concrete child model still resolves its own supported levels.
            effort=str(getattr(parent, "effort", "") or ""),
            effort_user_set=bool(getattr(parent, "effort_user_set", False)),
            agent=getattr(parent, "agent", None),
            host_options=options_for(parent),
            host_tool_approval_required=True,
            private_connection_health=connection_health_for(parent),
            messages=messages,
            events=[],
            mcp=getattr(parent, "mcp", None),
            native=native if native is not None else getattr(parent, "native", None),
            state_lock=threading.RLock(),
            cancel_event=task.cancel_event,
            steer_event=threading.Event(),
            steer_queue=[],
            loaded_tool_names=list(getattr(parent, "loaded_tool_names", ()) or ()),
            additional_directories=tuple(getattr(parent, "additional_directories", ()) or ()),
            reasoning_language_instruction=str(getattr(parent, "reasoning_language_instruction", "") or ""),
            presentation_language=str(getattr(parent, "presentation_language", "") or ""),
            tool_display_language=str(getattr(parent, "tool_display_language", "") or ""),
            ui_language_preference=str(getattr(parent, "ui_language_preference", "auto") or "auto"),
            response_language=str(getattr(parent, "response_language", "") or ""),
            response_language_instruction=str(getattr(parent, "response_language_instruction", "") or ""),
            language_instruction=str(getattr(parent, "language_instruction", "") or ""),
            response_language_preference=str(getattr(parent, "response_language_preference", "auto") or "auto"),
            reasoning_language=str(getattr(parent, "reasoning_language", "") or ""),
            reasoning_language_preference=str(getattr(parent, "reasoning_language_preference", "auto") or "auto"),
            # Children use the same per-turn paid-operation fence. The Crew
            # session owns the budget; a child is never a separate wallet.
            paid_turn=child_paid_turn(parent, task),
            active_turn_id=str(getattr(parent, "active_turn_id", "") or ""),
            active_turn=True,
        )

    @staticmethod
    def _fresh_optional_worker(parent: Any, task: AgentTask) -> bool:
        # A continuation/explicit resume is never abandoned based on advisory
        # connection health. Do not hold task or session locks during store I/O.
        with task.lock:
            return (task.generation == 0 and task.continuation_count == 0
                    and task.spec.role == "worker" and not task.spec.required
                    and task.spec.tool_policy == "read_only" and task.spec.backend == "model"
                    and not task.cancel_event.is_set() and not parent.cancel_event.is_set()
                    and not getattr(parent, "host_options_pending", False)
                    and options_for(parent).allows_runtime_evidence)

    def _optional_worker_connection_refusal(
        self, parent: Any, task: AgentTask, provider: Any, *, phase: str, health_home: Path,
    ) -> dict | None:
        if not self._fresh_optional_worker(parent, task) or crew_owns_task_graph(parent):
            return None
        try:
            # ThreadPoolExecutor does not propagate the App home ContextVar.
            # Only scope this observation, not the whole child lifecycle.
            with use_app_home(health_home):
                remaining = connection_health_for(parent).remaining(provider, lock_timeout=0.0)
        except (OSError, ValueError, TypeError, TimeoutError):
            return None  # advisory store unavailable: preserve the old path
        if (type(remaining) not in (int, float) or not math.isfinite(remaining)
                or remaining <= 0):
            return None
        # Recheck live privacy/control and task generation after the read.
        if not self._fresh_optional_worker(parent, task) or crew_owns_task_graph(parent):
            return None
        return self._cardinal().worker_connection_refusal_for_phase(phase)

    def _run_isolated_subagent(
        self,
        parent: Any,
        task: AgentTask,
        provider: Any,
        model: Any,
        *,
        reasoning_profile: Any,
        reasoning_signals: Any,
        runtime_mode_context: str,
        admit_round: Callable[[], bool] | None = None,
        connection_health_home: Path | None = None,
        batch_admission: WorkerBatchAdmission | None = None,
    ) -> AgentResult:
        ports = IsolatedTaskPorts.bind(self)
        ports = replace(ports, provider_completion=_durable_child_provider(
            self, parent, task, ports.provider_completion,
        ), native_tool=_durable_child_tool(self, parent, task, ports.native_tool))
        return run_isolated_subagent(
            ports, parent, task, provider, model,
            reasoning_profile=reasoning_profile, reasoning_signals=reasoning_signals,
            runtime_mode_context=runtime_mode_context, admit_round=admit_round,
            connection_health_home=connection_health_home, batch_admission=batch_admission,
        )

    def _run_parallel_subagents(
        self, parent: Any, execution_plan: ExecutionPlan, *, routing_config: Any, routing_decision: Any,
        leader_provider: Any, leader_model: Any, reasoning_profile: Any, reasoning_signals: Any,
        runtime_mode_context: str,
        admit_round: Callable[[], bool] | None = None,
        batch_admission_factory: Callable[[tuple], WorkerBatchAdmission] | None = None,
    ) -> tuple[tuple[AgentTask, AgentResult], ...]:
        manager = getattr(self, "cardinal_modules", None)
        if manager is not None:
            # The runtime owns the admission gate, not the stateless driver.
            manager.service("runtime.agent_loop")
        return run_parallel_subagents(
            ParallelTaskPorts.bind(self), parent, execution_plan,
            routing_config=routing_config, routing_decision=routing_decision,
            leader_provider=leader_provider, leader_model=leader_model,
            reasoning_profile=reasoning_profile, reasoning_signals=reasoning_signals,
            runtime_mode_context=runtime_mode_context, admit_round=admit_round,
            batch_admission_factory=batch_admission_factory,
        )


    def _resume_task_ports(self) -> ResumeTaskPorts:
        return ResumeTaskPorts(
            resume_in_session=lambda *a, **kw: self._resume_agent_task_in_session(*a, **kw),
            resume_once=lambda *a, **kw: self._resume_agent_task_once(*a, **kw),
            runtime_for_session=lambda *a, **kw: self._agent_runtime_for_session(*a, **kw),
            catalog=lambda: getattr(self, "acp_agent_catalog", None) or AcpAgentCatalog(),
            run_acp=lambda *a, **kw: run_acp_agent_task(*a, **kw),
            config=lambda: self._config(),
            run_isolated=lambda *a, **kw: self._run_isolated_subagent(*a, **kw),
            workspace_manager=lambda: getattr(self, "workspace_manager", None),
            runtime_event=lambda *a, **kw: self._runtime_event(*a, **kw),
            project_state=lambda *a, **kw: self._project_agent_state(*a, **kw),
        )

    def _resume_agent_task(self, session: Any, task_id: str, *, message: str = "") -> AgentResult:
        return resume_agent_task(self._resume_task_ports(), session, task_id, message=message)

    def _resume_agent_task_in_session(self, session: Any, task_id: str, *, message: str = "") -> AgentResult:
        return resume_agent_task_in_session(self._resume_task_ports(), session, task_id, message=message)

    def _resume_agent_task_once(self, session: Any, task_id: str, *, message: str = "") -> AgentResult:
        return resume_agent_task_once(self._resume_task_ports(), session, task_id, message=message)
