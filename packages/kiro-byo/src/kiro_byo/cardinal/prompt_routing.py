"""Mode-neutral prompt routing preparation for the ACP Turn Engine.

These helpers prepare the selected provider and execution plan; the owning
TurnRunnerMixin still controls session locking, durable admission, Trace
emission, and the provider/tool execution loop. Do not start tools here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .plan_contracts import ExecutionPlan
from ..host.crew_context_probe import _routing_user_text
from ..policy_packs import runtime_policy_context_for_request, capability_strategy_context
from .reasoning_control import resolve_thinking_mode, concrete_thinking_preference
from ..session.session_events import append_lifecycle
from ..models.model_route_evidence import declared_image_input


@dataclass(frozen=True)
class _PreparedPromptRoute:
    """Selection facts needed by durable admission and the provider tool loop."""

    provider: Any
    model: Any
    selection_truth: dict[str, Any]
    mode_fallbacks: list[tuple[Any, Any]] = field(default_factory=list)
    primary_effort: str = ""
    primary_thinking: str = ""
    reasoning_profile: Any = None
    routing_signals: Any = None
    runtime_mode_context: str = ""
    relay: Any = None
    execution_plan: ExecutionPlan | None = None
    decision: Any = None


class PromptRoutingMixin:
    def _admit_type_image(self, req_id: Any, session_id: str, session: Any,
                          config: Any, selected_type: str, model: Any) -> bool:
        """Fail closed before side effects for automated, unverified image routes."""
        if declared_image_input(model):
            return True
        self._runtime_event(
            "model.route.failed", session,
            data={"pack": config.mode_pack, "policy": selected_type,
                  "reason": "image capability not declared"},
        )
        self.emit_runtime_error(
            session_id,
            "No eligible model declares image input for this Mode. "
            "Configure an image-capable model in BYO, or explicitly choose a concrete model.",
        )
        self.error(req_id, -32010, "Mode image routing requires a declared image-capable model")
        return False

    def _select_type_prompt_route(
        self, req_id: Any, session_id: str, session: Any, config: Any,
        text: str, has_image: bool, selection_truth: dict[str, Any], selected_type: str,
        *, decision: Any = None,
    ) -> _PreparedPromptRoute | None:
        """Prepare the Type route from a single projection of the session."""
        cardinal_system = self._cardinal()
        if decision is None:
            decision = cardinal_system.select_type(
                session, config, policy_id=selected_type, prompt=text, has_image=has_image,
                tools=self._active_tools_for_turn(session), route_key=session_id,
            )
        if decision is None:
            self._runtime_event(
                "model.route.failed", session,
                data={"pack": config.mode_pack, "policy": selected_type, "reason": "no eligible model"},
            )
            self.emit_runtime_error(session_id, "Kiro BYO mode could not find an eligible configured model for this turn")
            self.error(req_id, -32010, "No configured model meets this turn's requirements")
            return None
        has_image = has_image or bool(getattr(decision.signals, "has_image", False))
        if has_image and not self._admit_type_image(
            req_id, session_id, session, config, selected_type, decision.model
        ):
            return None
        provider, model = decision.provider, decision.model
        execution_intent = decision.execution_intent
        task_text, _ = _routing_user_text(text)
        runtime_mode_context = "\n".join(filter(None, (runtime_policy_context_for_request(
            decision.pack, decision.policy, task_text, active=True
        ), capability_strategy_context(decision.pack, decision.policy))))
        routing_signals = decision.signals
        mode_fallbacks = [
            (row.provider, row.model) for row in decision.execution_fallbacks
            if (row.provider.id, row.model.model_id) != (provider.id, model.model_id)
            and (not has_image or declared_image_input(row.model))
        ]
        # AUTO thinking and AUTO effort are independent policy axes.
        # The concrete model's capabilities and explicit user locks are
        # resolved before anything reaches a provider adapter.
        reasoning_profile = execution_intent.reasoning
        primary_thinking, primary_effort = cardinal_system.resolve_reasoning(
            model, session, reasoning_profile, decision.signals,
            role="lead", stage="planning",
        )
        if getattr(decision, "decision_controls", None) is not None:
            primary_thinking, primary_effort = decision.decision_controls
        execution_plan = cardinal_system.plan(session, decision)
        relay = None
        if execution_plan.worker is not None:
            teammate = self._relay_teammate(
                decision, provider, model, config=config, signals=decision.signals
            )
            if teammate is not None:
                # The tuple remains a compatibility carrier for the
                # currently routed worker. The plan, not a Type-specific
                # branch, decides whether this role exists.
                relay = (teammate[0], teammate[1], "")
        append_lifecycle(
            session,
            "model/selected",
            {
                "pack": decision.pack,
                "policy": decision.policy,
                "provider_id": provider.id,
                "model": model.model_id,
                "execution_mode": execution_plan.mode,
                "selection_kind": selection_truth["kind"],
                "selection_source": selection_truth["source"],
                "routing_applied": True,
            },
        )
        return _PreparedPromptRoute(
            provider=provider, model=model, selection_truth=selection_truth,
            mode_fallbacks=mode_fallbacks,
            primary_effort=primary_effort, primary_thinking=primary_thinking,
            reasoning_profile=reasoning_profile, routing_signals=routing_signals,
            runtime_mode_context=runtime_mode_context, relay=relay,
            execution_plan=execution_plan, decision=decision,
        )

    def _select_concrete_prompt_route(
        self, req_id: Any, session_id: str, session: Any, config: Any,
        text: str, selection_truth: dict[str, Any],
    ) -> _PreparedPromptRoute | None:
        """Concrete selections bypass Type policy while honoring model preferences."""
        resolved = self._resolved_model(config, session)
        if resolved is None:
            self.emit_runtime_error(
                session_id,
                f"model {session.model!r} is no longer present in config/providers.json",
            )
            self.error(req_id, -32010, "Selected model is missing from BYO provider configuration")
            return None
        provider, model = resolved
        task_text, _ = _routing_user_text(text)
        from ..diagnostics.resource_attribution import session_form_allowed
        runtime_mode_context = runtime_policy_context_for_request(
            config.mode_pack, config.mode_type, task_text, active=False
        ) if session_form_allowed(session) else ""
        # A concrete session override wins over its persistent model preference.
        # With no Type suggestion, Auto preserves the model/provider default.
        primary_thinking = resolve_thinking_mode(
            model, concrete_thinking_preference(model, session), ""
        )
        append_lifecycle(
            session,
            "model/selected",
            {
                "pack": "",
                "policy": "concrete",
                "provider_id": provider.id,
                "model": model.model_id,
                "execution_mode": "single_pass",
                "selection_kind": selection_truth["kind"],
                "selection_source": selection_truth["source"],
                "routing_applied": False,
            },
        )
        self._runtime_event(
            "model.route.bypassed", session,
            data={
                "requested_model": session.model,
                "selection": selection_truth,
                "provider_id": provider.id,
                "resolved_model": model.model_id,
                "reason": "concrete model selected",
            },
            content={"prompt": text},
        )
        return _PreparedPromptRoute(
            provider=provider, model=model, selection_truth=selection_truth,
            runtime_mode_context=runtime_mode_context,
            primary_thinking=primary_thinking,
        )

    def _prepare_prompt_routing(
        self, req_id: Any, session_id: str, session: Any, config: Any,
        text: str, has_image: bool,
    ) -> _PreparedPromptRoute | None:
        """Choose a Type plan or concrete model, without starting a durable run."""
        # Tool visibility is projected by Crew at session creation. On a
        # cold interactive browser turn, briefly join the MCP warmup so the
        # first model round can see the actual Crew browser schema.
        task_text, _ = _routing_user_text(text)
        self._prepare_crew_browser_for_turn(session, task_text)
        prepare_memory = getattr(self, "_prepare_crew_memory_for_turn", None)
        if prepare_memory is not None:
            prepare_memory(session)
        self._sync_host_capabilities(session)
        selection_truth = self._ensure_selection_truth(session, config)
        from ..diagnostics.resource_attribution import session_form_allowed
        if not session_form_allowed(session) and not config.resolve_model(session.model):
            self.error(req_id, -32602, "Configured BYO model is missing or unavailable; select a concrete model for this Crew role")
            return None
        session.response_language_preference = getattr(config, "response_language", "auto")
        session.ui_language_preference = getattr(config, "ui_language", "auto")
        # Background source markers belong to the full host envelope; the
        # routing-only user slice may truncate them or strip document content.
        from ..host.crew_workload import background_workload
        language_text = text if background_workload(getattr(session, "agent", None), text) != "chat" else task_text
        self._apply_reasoning_language_policy(
            session, getattr(config, "reasoning_language", "auto"), language_text
        )
        selected_type = self._type_for_selection(config, session.model)
        if selected_type is not None:
            route = self._select_type_prompt_route(
                req_id, session_id, session, config, text, has_image,
                selection_truth, selected_type,
            )
        else:
            route = self._select_concrete_prompt_route(
                req_id, session_id, session, config, text, selection_truth,
            )
        if route is None:
            return None
        from ..provider_products import commercial_execution_rejection
        from ..host.crew_workload import commercial_turn_purpose
        purpose = commercial_turn_purpose(session)
        # Legacy compaction is not a foreground generation request.
        if text.strip().startswith("/compact"):
            purpose = "unspecified"
        rejection = commercial_execution_rejection(route.provider, purpose)
        if not rejection:
            return route
        # Reject explicitly; a successful empty turn hides the native failure.
        # Crew owns the fallback and may retain its prior title or heuristic.
        # No substitute provider or billing product is selected here.
        utility = getattr(session, "active_utility_purpose", "")
        from ..diagnostics.resource_attribution import attribute_session
        source, source_basis, _ = attribute_session(session)
        self._runtime_event("model.route.commercial_scope", session, data={
            "provider_id": route.provider.id, "model": route.model.model_id,
            "purpose": purpose, "utility": utility, "status": "rejected",
            "request_source": source, "request_source_basis": source_basis,
            "attempted": False, "reason": "commercial_purpose_not_authorized",
        })
        # A utility consumer expects only valid generated data in text chunks.
        # Do not let a local refusal become a title, tag or model answer.
        if not utility:
            self.emit_runtime_error(session_id, rejection)
        self.error(req_id, -32010, rejection)
        return None

