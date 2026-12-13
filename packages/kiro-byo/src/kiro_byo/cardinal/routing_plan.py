"""Compile an admitted route to an execution plan, with an explicit reviewer selector.

No provider calls, host permissions, session state or learned-tier reads live here.
The route coordinator supplies the existing secondary-candidate selection policy.
"""
from __future__ import annotations
from typing import Callable

from .plan_contracts import AgentSpec, ExecutionPlan, TaskProfile
from ..policy_packs import ExecutionPolicy
from .execution_intent import ExecutionIntent
from .routing_signals import RoutingSignals
from .routing_types import CandidateScore, RouteDecision, ReviewTarget


def _secondary_triggered(
    policy: ExecutionPolicy | ExecutionIntent, signals: RoutingSignals, profile: TaskProfile | None = None
) -> bool:
    secondary = policy.secondary
    if secondary is None:
        return False
    trigger = secondary.trigger
    if trigger.always:
        return True
    profile = profile or TaskProfile.from_signals(signals)
    checks = []
    if trigger.complexity_gte is not None:
        checks.append(profile.complexity >= trigger.complexity_gte)
    if getattr(trigger, "breadth_gte", None) is not None:
        checks.append(profile.breadth >= trigger.breadth_gte)
    if getattr(trigger, "risk_gte", None) is not None:
        checks.append(profile.risk >= trigger.risk_gte)
    if getattr(trigger, "verification_value_gte", None) is not None:
        checks.append(profile.verification_value >= trigger.verification_value_gte)
    if getattr(trigger, "write_intensity_gte", None) is not None:
        checks.append(profile.write_intensity >= trigger.write_intensity_gte)
    if trigger.code:
        checks.append(signals.code_task)
    if trigger.tools:
        checks.append(signals.tools_required)
    if trigger.code_and_tools:
        checks.append(signals.code_task and signals.tools_required)
    if trigger.reasoning_any:
        checks.append(signals.reasoning_effort in set(trigger.reasoning_any))
    return any(checks) if checks else False


def _worker_enabled(policy: ExecutionIntent, profile: TaskProfile) -> bool:
    orchestration = policy.orchestration
    mode = str(orchestration.worker_mode or "none")
    if mode == "none" or orchestration.max_agents < 2:
        return False
    if mode == "always":
        return True
    # Adaptive delegation is intentionally conservative in this foundation
    # release. It only admits an isolated read-only helper when task shape says
    # there is broad gathering work and little mutation risk.
    return (
        profile.breadth >= orchestration.worker_breadth_gte
        and profile.parallelizability >= orchestration.worker_parallelizability_gte
        and profile.tool_intensity >= orchestration.worker_tool_intensity_gte
        and profile.write_intensity <= orchestration.worker_write_intensity_lte
    )


def _lightweight_single_pass(signals: RoutingSignals, profile: TaskProfile) -> bool:
    """A strictly bounded *local* cost guard for greeting-like turns.

    This is not a second model judgment and never suppresses collaboration on
    substantive, risky, tool-driven, multimodal or explicitly deep turns.
    Custom policy packs must explicitly opt in to use this guard.
    """
    return (
        profile.task_class == "casual"
        and profile.complexity <= 0.24
        and profile.breadth <= 0.20
        and profile.parallelizability <= 0.20
        and profile.risk <= 0.15
        and profile.verification_value <= 0.18
        and profile.tool_intensity <= 0.05
        and profile.write_intensity <= 0.05
        and profile.context_demand <= 0.08
        and not signals.code_task
        and not signals.has_image
        and not signals.tools_required
        and signals.reasoning_effort not in {"high", "xhigh", "max"}
        and signals.prompt_chars <= 96
        and signals.history_chars <= 1000
    )


def compile_plan(decision: RouteDecision, *, select_secondary: Callable[[RouteDecision], CandidateScore | None]) -> ExecutionPlan:
    """Compile routing evidence into a product-neutral Agent Runtime plan.

    The planner never branches on Tiga/Sky/Multi/Power/Glitter names. Policy
    data sets the objective and orchestration budget; task shape decides whether
    optional worker/reviewer roles create enough value to exist.
    """
    policy = decision.execution_intent
    profile = TaskProfile.from_signals(decision.signals)
    orchestration = policy.orchestration
    secondary = policy.secondary
    target: ReviewTarget | None = None
    rationale: list[str] = [f"{decision.pack_label} / {decision.policy_label} execution policy"]

    # Use the *same* task signals for worker/reviewer budgeting: if the Type
    # opted into the lightweight guard, neither role should spend a Provider
    # request on pure greetings. High-value collaboration is unchanged.
    lightweight = bool(orchestration.lightweight_single_pass) and _lightweight_single_pass(decision.signals, profile)
    worker = not lightweight and _worker_enabled(policy, profile)
    if lightweight:
        rationale.append("lightweight single pass: optional worker/review omitted")
    secondary_requested = not lightweight and secondary is not None and _secondary_triggered(policy, decision.signals, profile)
    from ..provider_products import commercial_execution_rejection
    if commercial_execution_rejection(decision.provider, "unspecified"):
        # Until the product explicitly admits detached work, keep the selected
        # form's lead and omit optional paid/unsupported auxiliary calls.
        worker = False
        secondary_requested = False
        rationale.append("optional collaboration omitted: lead commercial product scope")
    if secondary_requested and orchestration.max_agents < 2:
        rationale.append("secondary omitted: agent budget exhausted by lead")
    if secondary_requested and orchestration.max_agents >= 2:
        row = select_secondary(decision)
        if row is not None:
            same = row.provider.id == decision.provider.id and row.model.model_id == decision.model.model_id
            reason = secondary.self_reason if same else secondary.reason
            target = ReviewTarget(
                row.provider, row.model, reason, secondary.role, secondary.reasoning_intent,
                decision.pack, decision.pack_label, decision.policy, decision.policy_label,
                bool(getattr(secondary, "requires_substantive_work", False)),
            )
            rationale.append(secondary.rationale)

    worker_budget = max(0, int(orchestration.max_agents) - 1 - int(target is not None))
    if worker and not worker_budget:
        worker = False
        rationale.append("worker omitted: agent budget reserved for lead and secondary")
    if worker:
        rationale.append(
            f"read-only worker admitted: breadth={profile.breadth:.2f}, "
            f"parallelizability={profile.parallelizability:.2f}, tools={profile.tool_intensity:.2f}"
        )

    if secondary is None:
        mode = "single_pass"
    else:
        mode = secondary.multi_mode if target is not None else secondary.single_mode

    agents: list[AgentSpec] = [AgentSpec(
        role="lead",
        name="lead",
        objective=str(orchestration.objective or "value"),
        model_policy="primary",
        tier_pool=str(policy.routing.primary_tier_pool or policy.routing.tier_pool or "any"),
        tool_policy="full",
        authority="writer",
        reasoning_intent=policy.primary_reasoning,
        sticky_model=True,
        required=True,
        context_policy="shared_parent",
    )]
    worker_count = 0
    if worker:
        # Parallel children are only useful when the task is actually splittable.
        # A narrow task keeps one helper even when the policy's hard budget is
        # larger. Reviewer/lead slots count against max_agents so the plan can
        # never silently exceed its declared orchestration budget.
        wants_parallel = (
            profile.parallelizability >= 0.62
            and profile.breadth >= 0.58
            and profile.write_intensity <= 0.28
        )
        # Increase width only when both dimensions support additional distinct
        # objectives. The policy supplies the ceiling, not the target width.
        parallel_width = 1
        if wants_parallel:
            scope = min(profile.breadth, profile.parallelizability)
            parallel_width = 4 if scope >= 0.90 else 3 if scope >= 0.75 else 2
        worker_count = min(worker_budget, int(orchestration.max_parallel), parallel_width)
        if worker_count > 1:
            rationale.append(f"parallel read-only subagents admitted: {worker_count}")
        worker_objectives = (
            "gather primary evidence and unresolved implementation facts",
            "independently inspect alternate evidence, edge cases and contradictions",
            "inspect cross-cutting dependencies and missing evidence",
            "stress-test assumptions and look for integration or regression risks",
        )
        for index in range(worker_count):
            objective_suffix = worker_objectives[min(index, len(worker_objectives) - 1)]
            agents.append(AgentSpec(
                role="worker",
                name=f"worker-{index + 1}",
                objective=f"{str(orchestration.objective or 'value')}: {objective_suffix}",
                model_policy="collaboration",
                tier_pool=str(orchestration.worker_tier_pool or "fast"),
                tool_policy="read_only",
                authority="assist",
                reasoning_intent=str(orchestration.worker_reasoning_intent or "economy"),
                sticky_model=True,
                required=False,
                max_turns=6,
                context_policy="isolated_snapshot",
            ))
    if target is not None:
        agents.append(AgentSpec(
            role=target.role,
            name=target.role,
            objective=secondary.objective if secondary is not None else "quality",
            model_policy="secondary",
            tier_pool=str(policy.routing.tier_pool or "any"),
            tool_policy="none",
            authority="review",
            reasoning_intent=target.reasoning_intent,
            sticky_model=True,
            required=bool(target.role == "review"),
        ))

    topology = "single"
    if worker_count > 1 and target is not None:
        topology = "leader-parallel-workers-review"
    elif worker_count > 1:
        topology = "leader-parallel-workers"
    elif worker and target is not None:
        topology = "leader-worker-review"
    elif worker:
        topology = "leader-worker"
    elif target is not None:
        topology = "lead-review"
    return ExecutionPlan(
        decision=decision, mode=mode, post_stage=target, rationale=tuple(rationale),
        task_profile=profile, agents=tuple(agents), topology=topology,
        max_agents=max(1, int(orchestration.max_agents)),
        max_parallel=max(1, int(orchestration.max_parallel)),
        max_depth=max(1, int(orchestration.max_depth)),
    )
