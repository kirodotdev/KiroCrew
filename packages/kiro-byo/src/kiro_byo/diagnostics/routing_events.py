"""Content-free projection of the selected route into Runtime Trace.
This read-only projection neither chooses a model nor activates a Run.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, Sequence

from ..models.deployment_binding import execution_binding

if TYPE_CHECKING:
    from ..resource_contracts import ModelSpec, ProviderSpec
    from ..cardinal.mode_router import RouteDecision, ReviewTarget


class RoutePlanProjection(Protocol):
    @property
    def mode(self) -> str: ...

    @property
    def rationale(self) -> Sequence[str]: ...


def selected_reasoning_plan(decision: RouteDecision, provider: ProviderSpec, model: ModelSpec) -> dict[str, str]:
    """Only the exact selected deployment's route-time preview, not actual wire use."""
    controls = getattr(decision, "decision_controls", None)
    if controls is not None and (provider.id, model.model_id) == (decision.provider.id, decision.model.model_id):
        return {"planned_thinking": controls[0] or "default", "planned_effort": controls[1] or "default"}
    row = next((r for r in decision.candidates
                if r.provider.id == provider.id and r.model.model_id == model.model_id), None)
    if row is None:
        return {}
    return {"planned_thinking": row.planned_thinking or "default",
            "planned_effort": row.planned_effort or "default"}


def selected_route_event_data(
    *,
    requested_model: str,
    selection: dict[str, Any],
    decision: RouteDecision,
    execution_plan: RoutePlanProjection,
    review_target: ReviewTarget | None,
    provider: ProviderSpec,
    model: ModelSpec,
) -> dict[str, Any]:
    """Preserve the historical model.route.selected payload without side effects."""
    return {
        "requested_model": requested_model,
        "selection": selection,
        "pack": decision.pack,
        "pack_label": decision.pack_label,
        "policy": decision.policy,
        "policy_label": decision.policy_label,
        "execution_mode": execution_plan.mode,
        "execution_rationale": list(execution_plan.rationale),
        "selection_source": decision.selection_source,
        **({"form_decision": decision.form_decision_audit} if decision.form_decision_audit else {}),
        "overlay_sha256": decision.overlay_sha256,
        "eligible_models": len(decision.candidates),
        "in_tier_models": len(decision.execution_fallbacks),
        "excluded_models_count": len(decision.exclusions),
        "excluded_rows_omitted": max(0, len(decision.exclusions) - 24),
        "excluded_models": [
            {"provider_id": p, "model": m, "reason": r}
            for p, m, r in decision.exclusions[:24]
        ],
        "secondary_stage": (
            {
                "role": review_target.role,
                "provider_id": review_target.provider.id,
                "model": review_target.model.model_id,
                "reason": review_target.reason,
            } if review_target else None
        ),
        "provider_id": provider.id,
        "resolved_model": model.model_id,
        "deployment_binding": execution_binding(provider, model),
        "resolved_model_name": model.name,
        **selected_reasoning_plan(decision, provider, model),
        "signals": {
            "prompt_chars": decision.signals.prompt_chars,
            "history_chars": decision.signals.history_chars,
            "history_messages": decision.signals.history_messages,
            "has_image": decision.signals.has_image,
            "tools_available": decision.signals.tools_available,
            "tools_required": decision.signals.tools_required,
            # Compatibility field for older Runtime Inspector readers.
            "tools_expected": decision.signals.tools_required,
            "reasoning_effort": decision.signals.reasoning_effort,
            "code_task": decision.signals.code_task,
            "complexity": round(decision.signals.complexity, 4),
            "breadth": round(decision.signals.breadth, 4),
            "parallelizability": round(decision.signals.parallelizability, 4),
            "risk": round(decision.signals.risk, 4),
            "tool_intensity": round(decision.signals.tool_intensity, 4),
            "write_intensity": round(decision.signals.write_intensity, 4),
            "context_demand": round(decision.signals.context_demand, 4),
            "verification_value": round(decision.signals.verification_value, 4),
            "latency_sensitivity": round(decision.signals.latency_sensitivity, 4),
            "task_profile": decision.signals.task_profile,
            # Bounded enum-only task labels, never the private prompt or media.
            # These explain why a Type favored an Agent that supports tools;
            # recognition alone does not grant any paid specialist permission.
            "task_intents": list(decision.signals.task_intents[:16]),
            "estimated_input_tokens": decision.signals.estimated_input_tokens,
        },
        "reasons": list(decision.reason),
        "candidates": [
            {
                "provider_id": row.provider.id,
                "model": row.model.model_id,
                "name": row.model.name,
                "score": round(row.score, 5),
                "quality": round(row.quality, 4),
                "speed": round(row.speed, 4),
                "economy": round(row.economy, 4),
                "reliability": round(row.reliability, 4),
                "runtime_samples": row.runtime_samples,
                "runtime_confidence": row.runtime_confidence,
                "static_speed": round(row.static_speed, 4),
                "planned_thinking": row.planned_thinking or "default",
                "planned_effort": row.planned_effort or "default",
                "runtime_speed": (round(row.runtime_speed, 4) if row.runtime_speed is not None else None),
                "reasons": list(row.reasons),
            }
            for row in decision.candidates[:24]
        ],
    }
