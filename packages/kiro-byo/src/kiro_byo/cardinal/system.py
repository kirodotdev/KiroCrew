"""Cardinal System: BYO's internal coordination and resource balance.

Crew owns identity, tool permission and cross-session orchestration. Cardinal
coordinates the existing local selectors, execution handlers and per-turn budgets.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Sequence

from ..host.crew_context_probe import without_crew_memory
from ..host.crew_orchestration_boundary import crew_owns_task_graph, host_owned_turn_plan
from ..host.crew_session_options import CrewSessionOptions, options_for
from ..models.model_route_evidence import declared_image_input, transcript_has_image
from ..session.session_affinity import restore_type_affinity
from ..session.session_events import SessionProjection, derive_session_projection
from .cardinal_budget import OptionalWorkerBatchAdmission, admit_optional_worker_round, reserve_provider_round, reserve_specialist_intent
from .cardinal_context import scope_provider_context, messages_for_provider, effective_context_window, configured_context_limit, recover_checkpoint
from .context_budget import project_context, _without_continuation
from ..diagnostics.resource_attribution import attribute_session
from .cardinal_scheduler import WorkerConnectionRequestV2, worker_connection_refusal
from .recovery_policy import RecoveryPolicy

if TYPE_CHECKING:
    from .plan_contracts import ExecutionPlan
    from ..resource_contracts import ModelSpec, ProviderSpec
    from ..config import KiroByoConfig
    from .mode_router import CandidateScore, RouteDecision, RoutingSignals
    from ..policy_packs import PolicyDefinition


@dataclass(frozen=True)
class CardinalSystem:
    """Coordinate existing execution handlers, policy data and turn budgets."""

    invoke_provider: Callable[..., Any]
    execute_tools: Callable[..., Any]
    run_post_stage: Callable[..., Any]
    resolve_reasoning: Callable[..., tuple[str, str]]
    route_selector: Callable[..., Any] | None = None

    # The same budget function remains importable by legacy callers.
    # No second counter or lock is introduced here.
    reserve_provider_round = staticmethod(reserve_provider_round)
    admit_optional_worker_round = staticmethod(admit_optional_worker_round)
    worker_connection_refusal = staticmethod(worker_connection_refusal)
    optional_worker_batch_admission = staticmethod(OptionalWorkerBatchAdmission)

    @staticmethod
    def live_provider_failure(*args: Any, **kwargs: Any):
        return RecoveryPolicy.live_provider_failure(*args, **kwargs)

    @staticmethod
    def wait_to_retry(*args: Any, **kwargs: Any):
        return RecoveryPolicy.wait_to_retry(*args, **kwargs)

    def worker_connection_refusal_for_phase(self, phase: str):
        return self.worker_connection_refusal(WorkerConnectionRequestV2(2, phase, True))

    reserve_specialist_intent = staticmethod(reserve_specialist_intent)
    scope_provider_context = staticmethod(scope_provider_context)
    messages_for_provider = staticmethod(messages_for_provider)
    fit_context = staticmethod(project_context)
    effective_context_window = staticmethod(effective_context_window)
    configured_context_limit = staticmethod(configured_context_limit)
    recover_checkpoint = staticmethod(recover_checkpoint)
    attribute_session = staticmethod(attribute_session)

    @staticmethod
    def snapshot(session: Any) -> SessionProjection:
        return derive_session_projection(getattr(session, "events", ()))

    @staticmethod
    def project_messages(
        messages: list[dict[str, Any]], policy: CrewSessionOptions,
    ) -> list[dict[str, Any]]:
        """Apply Crew's read policy to an outbound view of the transcript."""
        if policy.allows_memory:
            return messages
        # Remote history could reintroduce context excluded by the host.
        return [_without_continuation(without_crew_memory(row)) for row in messages]

    def select_type(
        self, session: Any, config: KiroByoConfig, *, policy_id: str,
        prompt: str, has_image: bool, tools: Sequence[dict], route_key: str,
    ) -> RouteDecision | None:
        """Project, select and bind a Type lead using local evidence."""
        from .mode_router import infer_tools_required

        with session.state_lock:
            snapshot = self.snapshot(session)
            policy = options_for(session)
        history = self.project_messages(snapshot.messages, policy)
        if not policy.allows_memory:
            prompt = without_crew_memory({"role": "user", "content": prompt})["content"]
        has_image = has_image or transcript_has_image(history)
        decision = (self.route_selector or self.route)(
            config, pack=config.mode_pack, policy=policy_id, prompt=prompt,
            history=history, has_image=has_image,
            tools_required=infer_tools_required(prompt, tools=tools, history=history),
            tools_available=bool(tools), reasoning_effort="", route_key=route_key,
            tool_schemas=tools,
            use_runtime_evidence=policy.allows_runtime_evidence,
        )
        if decision is None:
            return None
        if has_image and not declared_image_input(decision.model):
            candidate = next(
                (row for row in decision.execution_fallbacks if declared_image_input(row.model)),
                None,
            )
            if candidate is None:
                return decision  # The ACP caller reports the image capability error.
            decision = replace(decision, provider=candidate.provider, model=candidate.model,
                               selection_source="image_capability_fallback")
        decision, _, _ = restore_type_affinity(
            session, decision, decision.provider, decision.model, snapshot.route_pins,
        )
        return decision

    @staticmethod
    def route(config: Any, **kwargs: Any) -> RouteDecision | None:
        from .mode_router import route_model

        return route_model(config, **kwargs)

    @staticmethod
    def route_collaboration(*args: Any, **kwargs: Any) -> CandidateScore | None:
        from .mode_router import route_collaboration_model

        return route_collaboration_model(*args, **kwargs)

    @staticmethod
    def route_workers(
        session: Any, config: KiroByoConfig, decision: RouteDecision,
        signals: RoutingSignals | None, *,
        leader_provider: ProviderSpec, leader_model: ModelSpec, count: int,
        prefer_available: bool = False,
    ) -> tuple[CandidateScore, ...]:
        """Choose eligible workers before binding; availability is advisory."""
        from .mode_router import route_collaboration_group

        use_evidence = decision.use_runtime_evidence and options_for(session).allows_runtime_evidence
        cooling = frozenset()
        if (prefer_available and use_evidence and len(config.providers) > 1
                and not getattr(session, "host_options_pending", False)
                and not session.cancel_event.is_set() and not crew_owns_task_graph(session)):
            from math import isfinite
            from ..models.connection_health import connection_health

            try:
                # One non-waiting shared-store observation, in the parent's
                # App home. No new health state and no network request.
                remaining = connection_health.remaining_many(config.providers, lock_timeout=0.0)
                if (len(remaining) == len(config.providers)
                        and all(type(value) in (int, float) and isfinite(value) and value >= 0
                                for value in remaining)):
                    cooling = frozenset(p.id for p, value in zip(config.providers, remaining, strict=True)
                                        if value > 0)
            except (OSError, ValueError, TypeError, TimeoutError, OverflowError):
                pass  # Unknown availability preserves the old choice.
            use_evidence = (use_evidence and options_for(session).allows_runtime_evidence
                            and not getattr(session, "host_options_pending", False))
            if not use_evidence or session.cancel_event.is_set() or crew_owns_task_graph(session):
                cooling = frozenset()

        return route_collaboration_group(
            config, decision.execution_intent, signals or decision.signals,
            leader_provider=leader_provider, leader_model=leader_model, count=count,
            excluded_models={(leader_provider.id, leader_model.model_id)},
            use_runtime_evidence=use_evidence, cooling_provider_ids=cooling,
            prefer_complementary=((prefer_available or (decision.pack == "gaia" and decision.policy in {"v2", "sv", "ssv"}))
                                  and not getattr(session, "host_options_pending", False)
                                  and not session.cancel_event.is_set()
                                  and not crew_owns_task_graph(session)),
        )

    @staticmethod
    def admit_plan(session: Any, plan: ExecutionPlan) -> tuple[ExecutionPlan, bool]:
        """Use one ownership observation for both the plan and Board admission."""
        host_owned = crew_owns_task_graph(session)
        return host_owned_turn_plan(session, plan, host_owned=host_owned), host_owned

    @classmethod
    def plan(cls, session: Any, decision: RouteDecision) -> ExecutionPlan:
        from .mode_router import build_execution_plan

        plan, _ = cls.admit_plan(session, build_execution_plan(decision))
        return plan


# Keep the historical symbol and module path for imports and older adapters.
Cardinal = CardinalSystem

