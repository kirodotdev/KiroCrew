"""One-turn orchestration facade for the Kiro BYO ACP harness.

The transport/session server owns JSON-RPC framing and lifecycle.  This mixin owns
provider inference, streaming, tool-search/tool-call iteration and per-turn
telemetry.  Keeping this loop out of ``acp_server.py`` prevents session protocol
changes from sharing a 700-line method with model/tool execution.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ..host.host_work_link import validate_work_link
from ..diagnostics.routing_events import selected_route_event_data
from ..host.crew_turn_context import (
    extend_crew_context, prime_crew_subagent_intents,
)
from .agent_runtime import AgentTask, ExecutionPlan
from .agent_loop import AgentLoopMixin
from .tool_effect_policy import ToolEffectPolicyMixin, SAFE_TOOL_EFFECTS as _SAFE_TOOL_EFFECTS
from ..session.prompt_admission import PromptAdmissionMixin
from ..session.run_lease import RunLeaseMixin, RUN_LEASE_HEARTBEAT_SECONDS
from ..session.turn_recovery import TurnRecoveryMixin
from ..host.crew_capability_projection import CrewCapabilityProjectionMixin
from .tool_projection import ToolProjectionMixin
from ..session.durable_run_lifecycle import DurableRunLifecycleMixin
from .agent_plan_lifecycle import AgentPlanLifecycleMixin
from ..cardinal.system import CardinalSystem
from ..resource_contracts import ConfigError
from ..cardinal.context_budget import project_context, ContextBudgetExceeded
from ..host.crew_context_probe import _routing_user_text, crew_section_flags, without_crew_memory
from ..host.crew_orchestration_boundary import crew_owns_task_graph
from ..host.crew_session_options import options_for
from .mcp_tool_dispatch import McpToolDispatchMixin
from .native_tool_dispatch import NativeToolDispatchMixin
from .provider_loop_terminal import ProviderLoopTerminalMixin
from .provider_round_invocation import ProviderInvocationMixin, steer_owns_interruption
from .provider_round_projection import ProviderRoundProjectionMixin
from ..cardinal.prompt_routing import PromptRoutingMixin
from ..session.session_affinity import SESSION_LEAD_KEY
from ..protocol import MODEL_ECHO, MODEL_UPPER
from ..providers import ProviderError, ProviderInterrupted, ProviderTransportError, chat_completion_turn
from ..providers.transport_binding import _effective_provider
from ..providers.wire_contracts import negotiate_soft_thinking
from ..cardinal.background_reasoning import background_round_controls
from ..models.deployment_binding import execution_binding
from ..cardinal.reasoning_control import ReasoningInvocation, review_effort_level, review_thinking_mode, concrete_thinking_preference
from ..cardinal.cardinal_reasoning import invocation_context, resolve_invocation
from ..presentation_language import background_workload, resolve_presentation_language
from ..cardinal.recovery_policy import RecoveryPolicy
from ..models.connection_health import connection_health_for
from ..diagnostics.runtime_trace import provider_error_detail
from ..diagnostics.runtime_observations import failure_observation_fields, auxiliary_observer, record_auxiliary_usage
from ..session.session_events import (
    begin_turn_transcript,
    append_lifecycle,
    append_message,
    clear_messages,
    clear_route_pin,
    derive_messages,
    revise_last_assistant,
    truncate_messages,
)
from ..session.turn_recovery import cancellation_side_effect_receipt, no_side_effect_receipt
from .fallback_control import refresh_fallback_candidates, commit_fallback
from .turn_review_messages import build_review_messages, format_review_transcript
from .subagent_execution import SubagentExecutionMixin, _durable_child_provider
from .tool_batch_execution import ToolBatchExecutionMixin
from .turn_state import RoundDisposition, RoundOutcome, TurnPhase, TurnState
from .turn_loop_types import (
    MAX_TOOL_CALLS, TurnRequestLimitExceeded,
    _PostStageOutcome, _ProviderRoundOutcome, _LoopDirective,
    _ProviderLoopState, _ProviderRoundContext, DurableCheckpointError, _ToolBatchOutcome,
)

# Native capabilities that only read or look things up.
if TYPE_CHECKING:
    from ..cardinal.mode_router import ReviewTarget


from . import turn_relay

from . import turn_tool_control


def _unknown_round_event_fields(
    exc: BaseException,
    session: Any,
    state: _ProviderLoopState,
    round_ctx: _ProviderRoundContext,
    observation: dict[str, Any],
    elapsed_ms: float,
) -> dict[str, Any]:
    """Shared diagnostics for a round whose upstream outcome is unknown.

    Logging only: this payload never decides retry, settlement or fail-closed.
    """
    error_type = type(exc).__name__
    return {
        "step": state.step,
        "role": round_ctx.role,
        "provider_id": round_ctx.provider.id,
        "model": round_ctx.model.model_id,
        "error": error_type,
        "error_type": error_type,
        "error_category": getattr(exc, "category", "provider"),
        "transport_phase": getattr(exc, "transport_phase", ""),
        "http_status": getattr(exc, "http_status", None),
        "reason_code": getattr(exc, "reason_code", ""),
        "stream_lines_received": getattr(exc, "stream_lines_received", None),
        "stream_bytes_received": getattr(exc, "stream_bytes_received", None),
        "round_text_emitted": bool(state.round_text_parts),
        "round_reasoning_emitted": state.round_reasoning_emitted,
        "tool_calls_total": state.tool_calls_total,
        "steer_event": session.steer_event.is_set(),
        "steer_restart_pending": bool(getattr(session, "steer_restart_pending", False)),
        "cancel_event": session.cancel_event.is_set(),
        **observation,
        "round_elapsed_ms": round(elapsed_ms, 2),
    }


class TurnRunnerMixin(PromptAdmissionMixin, ToolEffectPolicyMixin, AgentLoopMixin, RunLeaseMixin, TurnRecoveryMixin, CrewCapabilityProjectionMixin, ToolProjectionMixin, ProviderInvocationMixin, DurableRunLifecycleMixin, AgentPlanLifecycleMixin, SubagentExecutionMixin, PromptRoutingMixin, NativeToolDispatchMixin, McpToolDispatchMixin, ProviderLoopTerminalMixin, ProviderRoundProjectionMixin, ToolBatchExecutionMixin):
    # Historical public seam: tests/adapters patch the method on TurnRunnerMixin.
    # Implementation lives in the provider-only module; keep the same owner key.
    _invoke_provider_round_impl = ProviderInvocationMixin._invoke_provider_round_impl

    def _provider_completion(self, *args: Any, **kwargs: Any) -> Any:
        """Use the process-owned provider port, with a legacy mixin fallback."""
        manager = getattr(self, "cardinal_modules", None)
        dispatch = manager.service("provider.transport") if manager is not None else chat_completion_turn
        return dispatch(*args, **kwargs)

    def _subagent_chat_completion_turn(self, *args: Any, **kwargs: Any) -> Any:
        """Keep child inference on the same provider boundary as parent turns."""
        return self._provider_completion(*args, **kwargs)

    def _subagent_observer(self, *args: Any, **kwargs: Any) -> Any:
        """Supply the existing privacy-aware observation port to Task."""
        return auxiliary_observer(self, *args, **kwargs)

    def _decision_route(self, *args: Any, **kwargs: Any) -> Any:
        return self.cardinal_modules.service("decision.route")(*args, **kwargs)

    def _cardinal(self) -> CardinalSystem:
        # Preserve _cardinal() and _kiro_cardinal for older integrations.
        cardinal_system = getattr(self, "_kiro_cardinal", None)
        if cardinal_system is None:
            cardinal_system = self._kiro_cardinal = CardinalSystem(
                invoke_provider=self._invoke_provider_round_impl,
                execute_tools=self._execute_tool_batch_impl,
                run_post_stage=self._execute_post_stage_impl,
                resolve_reasoning=self._resolve_invocation_reasoning_impl,
                route_selector=(self._decision_route
                                if getattr(self, "cardinal_modules", None) is not None else None),
            )
        return cardinal_system


    def _apply_reasoning_language_policy(
        self, session: Any, preference: str, current_text: str
    ) -> None:
        """Resolve and attach the per-turn visible-reasoning language policy.

        The decision is ephemeral session state so every provider round, relay
        worker and detached reviewer sees the same language contract. It is
        recomputed on the next user turn (and on mid-turn steering) rather than
        persisted as conversation truth.
        """
        with session.state_lock:
            history = list(getattr(session, "messages", ()) or ())
        workload = background_workload(getattr(session, "agent", None), current_text)
        session.active_workload = workload
        decision = resolve_presentation_language(
            current_text, history,
            ui_preference=str(getattr(session, "ui_language_preference", "auto") or "auto"),
            response_preference=str(getattr(session, "response_language_preference", "auto") or "auto"),
            reasoning_preference=preference, workload=workload,
        )
        session.presentation_language = decision.language
        session.presentation_language_source = decision.source
        session.tool_display_language = decision.tool_display_language
        session.reasoning_language_preference = preference
        session.reasoning_language = decision.reasoning_language
        session.reasoning_language_source = decision.reasoning_source
        session.reasoning_language_instruction = decision.reasoning_instruction
        session.response_language = decision.response_language
        session.response_language_source = decision.source
        session.response_language_instruction = decision.response_instruction
        session.language_instruction = f"{decision.reasoning_instruction}\n{decision.response_instruction}"
        self._runtime_event(
            "reasoning.language.resolved",
            session,
            data={
                "preference": preference,
                "workload": workload,
                "language": decision.reasoning_language,
                "source": decision.reasoning_source,
                "response_language": session.response_language,
                "tool_display_language": decision.tool_display_language,
                "presentation_language": decision.language,
                "presentation_source": decision.source,
                "reasoning_source": decision.reasoning_source,
                "ui_preference": session.ui_language_preference,
            },
        )


    @staticmethod
    def _append_tool_result(session: Any, call_id: str, result_text: str) -> None:
        with session.state_lock:
            append_message(
                session,
                {"role": "tool", "tool_call_id": call_id, "content": result_text},
            )



    def _relay_teammate(self, decision: Any, provider: Any, model: Any, **kwargs: Any) -> Any:
        # Keep decision loading lazy on the existing compatibility path.
        def in_tier(*args: Any) -> bool:
            from ..cardinal.mode_router import model_in_tier
            return model_in_tier(*args)

        return turn_relay._relay_teammate(
            decision, provider, model,
            route_collaboration=lambda *a, **kw: self._cardinal().route_collaboration(*a, **kw),
            model_in_tier=in_tier, **kwargs,
        )

    # Keep legacy mixin entry points; Cardinal owns the continuation boundary.
    _scoped_provider_context = staticmethod(CardinalSystem.scope_provider_context)

    _model_handoff_notice = staticmethod(turn_relay._model_handoff_notice)

    _insert_handoff_notice = classmethod(turn_relay._insert_handoff_notice)

    _messages_for_provider = staticmethod(CardinalSystem.messages_for_provider)

    @staticmethod
    def _review_transcript(session: Any, history_start: int, *, max_chars: int = 48000) -> str:
        """Render the current turn into a provider-neutral review transcript.

        Detached review never replays provider-private continuation blobs or raw
        tool schemas. It sees only the user/assistant/tool text already accepted
        into the session transcript. Keeping this bounded avoids turning the
        quality pass into an accidental context-window denial of service.
        """
        with session.state_lock:
            messages = list(session.messages[history_start:])
        messages = CardinalSystem.project_messages(messages, options_for(session))
        return format_review_transcript(messages, max_chars=max_chars)

    @staticmethod
    def _invocation_reasoning_context(
        signals: Any = None, *, role: str = "lead", stage: str = "turn"
    ) -> ReasoningInvocation:
        return invocation_context(signals, role=role, stage=stage)

    _relay_subtask_snapshot = staticmethod(turn_relay._relay_subtask_snapshot)

    @classmethod
    def _relay_subtask_signals(cls, session: Any, base_signals: Any = None) -> Any:
        def signals(*args: Any, **kwargs: Any) -> Any:
            from ..cardinal.mode_router import build_signals
            return build_signals(*args, **kwargs)

        return turn_relay._relay_subtask_signals(
            session, base_signals, snapshot=cls._relay_subtask_snapshot, build_signals=signals,
        )

    @classmethod
    def _resolve_invocation_reasoning_impl(
        cls, model: Any, session: Any, reasoning_profile: Any, signals: Any = None,
        *, role: str = "lead", stage: str = "turn",
    ) -> tuple[str, str]:
        """Resolve thinking and effort for one provider invocation.

        Explicit user controls are hard locks. AUTO delegates to the generic
        policy-pack strategy; concrete model capabilities remain authoritative.
        """
        context = cls._invocation_reasoning_context(signals, role=role, stage=stage)
        return resolve_invocation(model, session, reasoning_profile, context)

    def _resolve_invocation_reasoning(
        self, model: Any, session: Any, reasoning_profile: Any, signals: Any = None,
        *, role: str = "lead", stage: str = "turn",
    ) -> tuple[str, str]:
        """Compatibility facade routed through the replaceable reasoning seam."""
        return self._cardinal().resolve_reasoning(
            model, session, reasoning_profile, signals, role=role, stage=stage
        )

    @staticmethod
    def _policy_thinking_mode(model: Any, session: Any, reasoning_intent: str) -> str:
        """Compatibility façade for the model-scoped review thinking policy."""
        del session
        return review_thinking_mode(model, reasoning_intent)

    def _negotiate_round_reasoning(
        self, session: Any, provider: Any, model: Any, thinking: str, effort: str,
        *, role: str, stage: str,
    ) -> tuple[str, str]:
        """Share the lead's soft wire negotiation with every Hybrid role.

        Hard per-model thinking choices remain authoritative; the adapter
        owns final serialization. This does not add a request or retry.
        """
        try:
            transport = _effective_provider(provider, model).type
        except ProviderError:
            transport = ""
        thinking, effort, policy = background_round_controls(
            session, model, transport, thinking, effort, role=role, provider=provider,
        )
        if policy:
            self._runtime_event("provider.reasoning.background_policy", session, data={
                "provider_id": provider.id, "model": model.model_id,
                "policy": policy, "thinking": thinking or "default",
                "effort": effort or "default", "role": role, "stage": stage,
            })
        # A concrete session's explicit choice is authoritative, including
        # explicit Auto replacing a previously locked model preference.
        session_override = (role == "lead" and getattr(session, "selection_kind", "") != "type"
                            and getattr(session, "thinking_user_set", False))
        preference = concrete_thinking_preference(model, session) if session_override else None
        thinking, outcome = negotiate_soft_thinking(
            transport, model, thinking, effort=effort, preference=preference,
            hard_lock=session_override and preference in {"on", "off"}, provider=provider,
        )
        if outcome:
            effort = ""
            self._runtime_event("provider.reasoning.negotiated", session, data={
                "provider_id": provider.id,
                "model": model.model_id,
                "deployment_binding": execution_binding(provider, model),
                "outcome": outcome,
                "transport": transport or "unavailable",
                "role": role,
                "stage": stage,
            })
        return thinking, effort

    def _execute_post_stage_impl(
        self,
        session: Any,
        *,
        history_start: int,
        primary_provider: Any,
        primary_model: Any,
        post_stage: ReviewTarget | None,
        final_text: str,
        tool_calls_total: int,
        output_tokens: int,
        execution_guard_halted: bool,
        reasoning_profile: Any,
        routing_signals: Any,
        runtime_mode_context: str,
        on_reasoning: Any,
        admit_round: Any = None,
    ) -> _PostStageOutcome | None:
        """Run the optional bounded, tool-free verification/review phase.

        Keeping this phase outside the main provider/tool loop is intentional:
        Sky/Multi/Power share one normal agent loop and only the declared policy
        may append this detached, side-effect-free stage. Policies that require
        mandatory final review use the same generic seam.
        """
        if post_stage is None:
            return None
        if (crew_owns_task_graph(session) or not final_text
                or session.cancel_event.is_set() or execution_guard_halted):
            self._agent_transition(
                session, post_stage.role,
                "cancelled" if session.cancel_event.is_set() else "skipped",
                provider_id=post_stage.provider.id, model_id=post_stage.model.model_id,
            )
            return None
        substantive_work = (
            tool_calls_total > 0
            or output_tokens >= 300
            or len(final_text.strip()) >= 1000
        )
        if post_stage.requires_substantive_work and not substantive_work:
            self._runtime_event(
                f"model.execution.{post_stage.pack}.{post_stage.policy}.{post_stage.role}.skipped",
                session,
                data={
                    "reason": "primary turn was not substantive enough for verification",
                    "tool_calls": tool_calls_total,
                    "output_tokens": output_tokens,
                    "answer_chars": len(final_text.strip()),
                },
            )
            append_lifecycle(
                session, "review/skipped",
                {"role": post_stage.role, "reason": "not_substantive"},
            )
            self._agent_transition(
                session, post_stage.role, "skipped",
                provider_id=post_stage.provider.id, model_id=post_stage.model.model_id,
            )
            return None

        review_provider = post_stage.provider
        review_model = post_stage.model
        transcript = self._review_transcript(session, history_start)
        if reasoning_profile is not None:
            review_thinking, review_effort = self._cardinal().resolve_reasoning(
                review_model, session, reasoning_profile, routing_signals,
                role=post_stage.role, stage="review",
            )
        else:
            review_thinking = review_thinking_mode(review_model, post_stage.reasoning_intent)
            review_effort = review_effort_level(
                review_model, session.effort, session.effort_user_set, post_stage.reasoning_intent
            )

        review_thinking, review_effort = self._negotiate_round_reasoning(
            session, review_provider, review_model, review_thinking, review_effort,
            role=post_stage.role, stage="review",
        )

        review_messages = build_review_messages(
            agent_prompt=session.agent.prompt,
            runtime_mode_context=runtime_mode_context,
            language_instruction=str(getattr(session, "language_instruction", "") or ""),
            role=post_stage.role,
            transcript=transcript,
            draft=final_text,
        )
        window = getattr(review_model, "context_window", None)
        if window:
            try:
                CardinalSystem.fit_context(review_messages, [], context_window=CardinalSystem.effective_context_window(
                    window, CardinalSystem.configured_context_limit()), max_output_tokens=getattr(review_model, "max_output_tokens", None), active_from=0)
            except ContextBudgetExceeded:
                self._agent_transition(session, post_stage.role, "skipped",
                                       provider_id=review_provider.id, model_id=review_model.model_id)
                append_lifecycle(session, "review/skipped", {"role": post_stage.role, "reason": "context_budget"})
                return None
        if crew_owns_task_graph(session) or (admit_round is not None and not admit_round()):
            self._agent_transition(session, post_stage.role, "skipped",
                                   provider_id=review_provider.id, model_id=review_model.model_id)
            append_lifecycle(session, "review/skipped", {"role": post_stage.role,
                             "reason": "provider_budget_or_crew_ownership"})
            return None
        self._runtime_event(
            f"model.execution.{post_stage.pack}.{post_stage.policy}.{post_stage.role}.started",
            session,
            data={
                "primary_provider": primary_provider.id,
                "primary_model": primary_model.model_id,
                "review_provider": review_provider.id,
                "review_model": review_model.model_id,
                "review_effort": review_effort or "default",
                "review_thinking": review_thinking or "default",
                "reason": post_stage.reason,
            },
            content={"draft": final_text, "review_transcript": transcript},
        )
        append_lifecycle(
            session, "review/start",
            {
                "role": post_stage.role,
                "provider_id": review_provider.id,
                "model": review_model.model_id,
            },
        )
        self._agent_transition(
            session, post_stage.role, "running",
            provider_id=review_provider.id, model_id=review_model.model_id,
        )
        chunks: list[str] = []
        started = time.perf_counter()
        try:
            turn = _durable_child_provider(self, session, None, self._provider_completion)(
                review_provider,
                review_model.model_id,
                review_messages,
                chunks.append,
                on_reasoning=on_reasoning,
                reasoning_effort=self._reasoning_wire_value(
                    review_model, review_thinking, review_effort
                ) or None,
                thinking_mode=review_thinking,
                model_spec=review_model,
                cache_key=f"{session.session_id}:{post_stage.pack}-{post_stage.policy}-{post_stage.role}",
                observation=auxiliary_observer(self, session, review_provider, review_model, "review"),
                tools=[],
                should_interrupt=lambda: self._interrupt_requested(session),
            )
            elapsed = (time.perf_counter() - started) * 1000.0
            record_auxiliary_usage(self, session, review_provider, turn.usage, "review")
            reviewed = (turn.text or "".join(chunks)).strip()
            # A provider can return a final result despite the interrupt
            # callback. Recheck control ownership at the transcript commit.
            with session.state_lock:
                cancelled = session.cancel_event.is_set()
                host_owned = crew_owns_task_graph(session)
                applied = bool(reviewed and not turn.tool_calls and not cancelled and not host_owned)
                if applied:
                    revise_last_assistant(
                        session, {"role": "assistant", "content": reviewed},
                        reason="post_stage_review",
                    )
            if cancelled or host_owned:
                status = "cancelled" if cancelled else "skipped"
                reason = "cancelled" if cancelled else "crew_ownership"
                append_lifecycle(session, "review/end", {"role": post_stage.role, "status": status, "reason": reason})
                self._agent_transition(session, post_stage.role, status,
                                       provider_id=review_provider.id, model_id=review_model.model_id)
                return _PostStageOutcome(
                    final_text, primary_provider.id, primary_model.model_id, turn.usage,
                    review_thinking, review_effort, elapsed, False,
                )
            if applied:
                self._runtime_event(
                    f"model.execution.{post_stage.pack}.{post_stage.policy}.{post_stage.role}.completed",
                    session,
                    data={
                        "review_provider": review_provider.id,
                        "review_model": review_model.model_id,
                        "elapsed_ms": elapsed,
                        "changed": reviewed != final_text.strip(),
                    },
                    content={"final": reviewed},
                )
                append_lifecycle(
                    session, "review/end",
                    {"role": post_stage.role, "status": "applied", "changed": reviewed != final_text.strip()},
                )
                self._agent_transition(
                    session, post_stage.role, "completed",
                    provider_id=review_provider.id, model_id=turn.served_model or review_model.model_id,
                    summary=reviewed,
                )
                return _PostStageOutcome(
                    reviewed, review_provider.id, turn.served_model or review_model.model_id,
                    turn.usage, review_thinking, review_effort, elapsed, True,
                )
            self._runtime_event(
                f"model.execution.{post_stage.pack}.{post_stage.policy}.{post_stage.role}.skipped",
                session, data={"reason": "empty review or unexpected tool call"},
            )
            append_lifecycle(
                session, "review/end",
                {"role": post_stage.role, "status": "ignored"},
            )
            self._agent_transition(
                session, post_stage.role, "skipped",
                provider_id=review_provider.id, model_id=review_model.model_id,
            )
            return _PostStageOutcome(
                final_text, primary_provider.id, primary_model.model_id, turn.usage,
                review_thinking, review_effort, elapsed, False,
            )
        except (ProviderError, ProviderInterrupted) as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            if session.cancel_event.is_set():
                append_lifecycle(session, "review/end", {"role": post_stage.role, "status": "cancelled"})
                self._agent_transition(session, post_stage.role, "cancelled",
                                       provider_id=review_provider.id, model_id=review_model.model_id)
                return _PostStageOutcome(final_text, primary_provider.id, primary_model.model_id,
                                         None, review_thinking, review_effort, elapsed, False)
            self._runtime_event(
                f"model.execution.{post_stage.pack}.{post_stage.policy}.{post_stage.role}.failed",
                session,
                data={
                    "review_provider": review_provider.id,
                    "review_model": review_model.model_id,
                    "error": type(exc).__name__, "error_category": str(getattr(exc, "category", "provider") or "provider"),
                },
            )
            append_lifecycle(
                session, "review/end",
                {"role": post_stage.role, "status": "failed", "error": type(exc).__name__},
            )
            self._agent_transition(
                session, post_stage.role, "failed",
                provider_id=review_provider.id, model_id=review_model.model_id,
                error=f"{type(exc).__name__}: {exc}",
            )
            return _PostStageOutcome(
                final_text, primary_provider.id, primary_model.model_id, None,
                review_thinking, review_effort, elapsed, False,
            )


    def _handle_provider_interruption(
        self,
        session: Any,
        *,
        history_start: int,
        interruption: ProviderInterrupted,
        preserve_side_effects: bool = False,
    ) -> str:
        """Resolve provider interruption ownership at the turn boundary.

        Returns ``cancelled``, ``continue``, ``interrupted``, or
        ``checkpoint_failed`` when Session persistence is unconfirmed.
        """
        # Cancellation wins before Steering consumption. Retain that first
        # observation: if the cancel event is cleared concurrently, this turn
        # must still recover instead of silently appending partial output.
        cancelled = session.cancel_event.is_set()
        unknown = getattr(interruption, "outcome_unknown", False)
        # ``outcome_unknown`` is marked for any error raised after the request
        # was opened. When a queued steer caused the interrupt, that "unknown"
        # means only that we abandoned the round locally: the steer already
        # says not to trust or reuse its result. Treating it as fail-closed
        # would drop the steer itself, so let it share the steer path while
        # cancellation still wins below.
        steer_owned = unknown and steer_owns_interruption(session)
        steer_resume_allowed = not unknown or steer_owned
        if not cancelled and steer_resume_allowed and self._consume_queued_steers_for_turn(session, interruption.partial_text):
            return "continue"
        # Also re-read after Steering inspection: cancellation may arrive while
        # the queue is being checked. Both edges share one recovery/rollback.
        if cancelled or session.cancel_event.is_set():
            recovered = self._recover_current_turn(
                session, history_start, reason="provider_cancelled",
                preserve_side_effects=preserve_side_effects,
                partial_text=interruption.partial_text,
            )
            if recovered is False:
                return "checkpoint_failed"
            self._rollback_turn_injected_steers(session)
            return "cancelled"
        with session.state_lock:
            if steer_resume_allowed and getattr(session, "steer_restart_pending", False) and not session.cancel_event.is_set():
                session.steer_restart_pending = False
                # Only restart the interrupted model round, never a tool batch.
                # Preserve partial streamed text as with normal steering.
                if interruption.partial_text:
                    append_message(session, {"role": "assistant", "content": interruption.partial_text})
                if self._persist_session(session) is False:
                    return "checkpoint_failed"
                return "continue"
        if interruption.partial_text:
            with session.state_lock:
                append_message(
                    session,
                    {"role": "assistant", "content": interruption.partial_text},
                )
        if self._persist_session(session) is False:
            return "checkpoint_failed"
        return "interrupted"


    def _run_planned_subagents_for_round(
        self,
        session: Any,
        state: _ProviderLoopState,
        *,
        execution_plan: ExecutionPlan | None,
        routing_config: Any,
        routing_decision: Any,
        reasoning_profile: Any,
        routing_signals: Any,
        runtime_mode_context: str,
    ) -> bool:
        """Run isolated planned children and hand the same logical step to lead."""
        use_worker = state.relay is not None and state.relay_next_role == "worker"
        if not (
            use_worker and execution_plan is not None and execution_plan.workers
            and routing_config is not None and routing_decision is not None
        ):
            return False
        round_reasoning_signals = self._relay_subtask_signals(session, routing_signals)
        # Only the existing optional, read-only batch is eligible. Required or
        # unfamiliar workers keep their previous admission semantics. Crew's
        # ownership/cancellation and actual Provider gates remain downstream.
        scheduled = all(not worker.required and worker.tool_policy == "read_only"
                        for worker in execution_plan.workers)
        reviewer = execution_plan.reviewer
        required_review = bool(execution_plan.post_stage is not None and reviewer is not None
                               and reviewer.required)

        def admit_worker_round() -> bool:
            if not scheduled:
                return self._cardinal().reserve_provider_round(session, state, keep_for_lead=True)
            receipt = self._cardinal().admit_optional_worker_round(
                session, state, required_review=required_review,
            )
            if not receipt.accepted:
                # The existing privacy/retention gate owns persistence. A
                # refused admission is not a Provider failure or quality grade.
                self._runtime_event("cardinal.scheduler.admission", session, data=receipt.evidence())
            return receipt.accepted

        completed_children = self._run_parallel_subagents(
            session, execution_plan,
            routing_config=routing_config,
            routing_decision=routing_decision,
            leader_provider=state.provider,
            leader_model=state.model,
            reasoning_profile=reasoning_profile,
            reasoning_signals=round_reasoning_signals,
            runtime_mode_context=runtime_mode_context,
            admit_round=admit_worker_round,
            batch_admission_factory=(lambda tasks: self._cardinal().optional_worker_batch_admission(
                session, state, tasks, required_review=required_review,
            )) if scheduled else None,
        )
        for _task, child_result in completed_children:
            child_usage = dict(child_result.usage or {})
            state.add_usage(child_usage, aggregate=True)
            state.observe_provider_usage(child_result.provider_id, child_usage.get("provider_usage_receipt", {}))
            state.tool_calls_total += int(child_usage.get("tool_calls", 0) or 0)
        state.relay_rounds += len(completed_children)
        state.relay = None
        state.relay_next_role = "lead"
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.CONTINUE,
            reason="subagents_handback",
        )
        return True

    def _try_dynamic_lead_handoff(self, session: Any, state: _ProviderLoopState, *,
                                  config: Any, decision: Any, plan: Any) -> None:
        """At a completed read-only guard boundary, upgrade at most once.

        Stay within the current form and durable lead-only plan. Same billing
        connection, same stateless chat protocol, exact admitted capability
        snapshot. No changes to Crew's graph or any existing worker/reviewer.
        """
        from ..cardinal.dynamic_decision import eligible, stronger_lead
        if (state.dynamic_feedback != "guard" or state.dynamic_switches
                or state.side_effect_risk_seen or state.relay is not None
                or state.relay_rounds or state.fallbacks_total
                or plan is None or len(plan.agents) != 1 or plan.post_stage is not None
                or not eligible(config, session, decision)
                or getattr(decision.signals, "has_image", False)
                or getattr(decision.execution_intent, "sticky", False)
                or "continuity_preserved" in getattr(decision, "reason", ())
                or getattr(session, "pending_mcp_images", None)
                or getattr(session, "steer_queue", None)
                or self._interrupt_requested(session)):
            return
        # A native Crew-owned graph must not be silently rebound locally.
        if crew_owns_task_graph(session):
            return
        try:
            with session.state_lock:
                messages = list(session.messages)
            tools = self._active_tools_for_turn(session)
            if not tools:
                return  # tool-free adapters may omit tool history
            candidate = stronger_lead(decision, state.provider, state.model, messages, tools,
                context_limit=getattr(config, "context_limit", None))
            if candidate is None or connection_health_for(session).remaining(candidate.provider, lock_timeout=0.0):
                return
        except (ProviderError, OSError, ValueError, TypeError, TimeoutError):
            return
        if self._interrupt_requested(session) or not eligible(config, session, decision):
            return
        previous = state.model.model_id
        state.provider, state.model = candidate.provider, candidate.model
        state.dynamic_switches += 1
        state.dynamic_effort = ""
        state.dynamic_effort_deployment = ("", "")
        state.mode_fallbacks = []  # no pristine fallback after tools
        state.pending_replan_notice += (" A different eligible lead model is continuing this task. "
            "Use the visible transcript and completed tool results; do not repeat completed work.")
        payload = {"step": state.step, "pack": decision.pack, "policy": decision.policy,
            "provider_id": candidate.provider.id, "from_model": previous,
            "resolved_model": candidate.model.model_id, "reason": "guard_quality_upgrade",
            "extra_model_calls": 0}
        append_lifecycle(session, "model/dynamic_handoff", payload)
        self._runtime_event("model.route.dynamic_handoff", session, data=payload)
        state.dynamic_transitions.append(payload)

    def _prepare_provider_round(
        self,
        session: Any,
        state: _ProviderLoopState,
        *,
        reasoning_profile: Any,
        routing_signals: Any,
        routing_config: Any,
        routing_decision: Any,
    ) -> _ProviderRoundContext:
        """Resolve one lead/worker invocation and its visible tool catalogue."""
        use_worker = state.relay is not None and state.relay_next_role == "worker"
        if use_worker and crew_owns_task_graph(session):
            state.relay = None
            state.relay_next_role = "lead"
            use_worker = False
        legacy_round_effort = state.relay[2] if state.relay is not None else ""
        round_reasoning_signals = routing_signals
        if use_worker:
            round_reasoning_signals = self._relay_subtask_signals(session, routing_signals)
            if routing_config is not None and routing_decision is not None:
                teammate = self._relay_teammate(
                    routing_decision, state.provider, state.model,
                    config=routing_config, signals=round_reasoning_signals,
                )
                if teammate is not None:
                    round_provider, round_model = teammate
                    state.relay = (round_provider, round_model, legacy_round_effort)
                else:
                    use_worker = False
            else:
                round_provider, round_model, legacy_round_effort = state.relay

        if use_worker:
            round_role = "worker"
            state.relay_rounds += 1
            round_stage = "gathering"
            if reasoning_profile is not None:
                round_thinking, round_effort = self._cardinal().resolve_reasoning(
                    round_model, session, reasoning_profile, round_reasoning_signals,
                    role="worker", stage=round_stage,
                )
            else:
                round_effort = legacy_round_effort
                round_thinking = self._policy_thinking_mode(round_model, session, "economy")
        else:
            round_role = "lead"
            round_provider, round_model = state.provider, state.model
            round_stage = (
                "planning" if state.step == 1
                else "synthesis" if state.relay_rounds > 0
                else "analysis"
            )
            if reasoning_profile is not None:
                round_thinking, round_effort = self._cardinal().resolve_reasoning(
                    round_model, session, reasoning_profile, routing_signals,
                    role="lead", stage=round_stage,
                )
            else:
                round_effort = state.turn_effort
                round_thinking = state.turn_thinking

        chosen_controls = getattr(routing_decision, "decision_controls", None)
        if (chosen_controls is not None and round_role == "lead" and state.step == 1
                and not getattr(session, "thinking_user_set", False)
                and not getattr(session, "effort_user_set", False)
                and (round_provider.id, round_model.model_id) == (routing_decision.provider.id, routing_decision.model.model_id)):
            round_thinking, round_effort = chosen_controls

        # Feedback belongs to the next admitted lead invocation only. Never
        # use a worker's private controls or an old deployment's effort levels.
        from ..cardinal.dynamic_decision import eligible, feedback_effort
        if (state.step > 1 and round_role == "lead"
                and eligible(routing_config, session, routing_decision)
                and not self._interrupt_requested(session)):
            key = (round_provider.id, round_model.model_id)
            event = state.dynamic_feedback or ("guard" if state.pending_replan_notice else "")
            previous = state.dynamic_effort if state.dynamic_effort_deployment == key else ""
            last = state.reasoning_calls[-1] if state.reasoning_calls else {}
            if not previous and (last.get("provider_id"), last.get("model_id")) == key and last.get("role") == "lead" and last.get("thinking") == (round_thinking or "default"):
                previous = last.get("effort", "")
            before = round_effort
            if event == "guard" or (state.dynamic_effort and state.dynamic_effort_deployment == key):
                round_effort = feedback_effort(round_model, session, reasoning_profile,
                    round_reasoning_signals, round_thinking, before, previous,
                    event=event, progress_batches=state.dynamic_read_batches)
                if event == "guard" or state.dynamic_effort:
                    state.dynamic_effort = round_effort if round_effort != before else ""
                    state.dynamic_effort_deployment = key
                if event == "read_progress" and state.dynamic_read_batches >= 2:
                    state.dynamic_read_batches = 0
                if round_effort != (previous or before) and event:
                    payload = {"step": state.step, "reason": event, "previous_effort": previous or before,
                        "policy_effort": before, "effort": round_effort, "provider_id": round_provider.id,
                        "resolved_model": round_model.model_id, "extra_model_calls": 0}
                    self._runtime_event("model.route.local_replan", session, data=payload)
                    if len(state.dynamic_transitions) < 16:
                        state.dynamic_transitions.append(payload)
            state.dynamic_feedback = ""

        round_thinking, round_effort = self._negotiate_round_reasoning(
            session, round_provider, round_model, round_thinking, round_effort,
            role=round_role, stage=round_stage,
        )
        state.observed_thinking_modes.add(round_thinking or "default")
        state.observed_efforts.add(round_effort or "default")
        self._agent_transition(
            session, round_role, "running",
            provider_id=round_provider.id, model_id=round_model.model_id,
        )
        tools = [] if getattr(round_model, "tool_use", None) is False else self._active_tools_for_turn(session)
        if round_role == "worker":
            tools = [
                tool for tool in tools
                if self._relay_gathering_tool(
                    session, str(((tool or {}).get("function") or {}).get("name") or "")
                )
            ]
        state.active_tools_count = len(tools)
        state.tool_schema_bytes = (
            len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            if tools else 0
        )
        replan_notice = state.pending_replan_notice
        state.pending_replan_notice = ""
        # ``pending_turn_notice`` is a one-shot, turn-local channel (currently
        # the soft token-budget hint). It is never persisted. Read it without
        # clearing: a retry or pristine fallback rebuilds the round context,
        # and the hint must survive until a provider round has actually been
        # served. ``_invoke_provider_loop_round`` clears it on success.
        turn_notice = state.pending_turn_notice
        replan_notice = "\n\n".join(
            part for part in (replan_notice, turn_notice) if part
        )
        # Ephemeral turn-local bridge for terminal receipts/diagnostics; the
        # loop state is never persisted, so no contract widens.
        state.turn_session = session
        state.round_stage = round_stage
        return _ProviderRoundContext(
            provider=round_provider,
            model=round_model,
            role=round_role,
            stage=round_stage,
            effort=round_effort,
            thinking=round_thinking,
            reasoning_signals=round_reasoning_signals,
            tools=tools,
            replan_notice=replan_notice,
        )

    def _invoke_provider_loop_round(
        self,
        req_id: Any,
        session_id: str,
        session: Any,
        state: _ProviderLoopState,
        round_ctx: _ProviderRoundContext,
        *,
        history_start: int,
        t_prompt: float,
        routing_decision: Any,
        runtime_mode_context: str,
    ) -> tuple[_LoopDirective, _ProviderRoundOutcome | None]:
        """Invoke one provider round, including retry/fallback control edges."""
        t_upstream = time.perf_counter()
        try:
            if not self._cardinal().reserve_provider_round(
                session, state, keep_for_lead=round_ctx.role == "worker"
            ):
                if session.cancel_event.is_set():
                    raise ProviderInterrupted("")
                if round_ctx.role == "worker":
                    # The relay must leave the same final request opportunity
                    # that planned children reserve for lead synthesis.
                    self._agent_transition(session, "worker", "skipped",
                                           provider_id=round_ctx.provider.id, model_id=round_ctx.model.model_id)
                    self._runtime_event("model.relay.budget_handback", session,
                                        data={"step": state.step, "reason": "lead_slot_reserved"})
                    state.relay = None
                    state.relay_next_role = "lead"
                    return _LoopDirective.WORKER_FAILED_HAND_BACK, None
                raise TurnRequestLimitExceeded("This turn reached its provider request budget.")
            self._advance_turn_phase(session, state.turn_state, TurnPhase.INVOKE,
                                     reason=f"round_{state.step}:{round_ctx.role}")
            self._prepare_visible_streaming_round(session, state, round_ctx)
            with session.state_lock:
                session.steer_restart_pending = False
            outcome = self._cardinal().invoke_provider(
                session,
                step=state.step,
                round_role=round_ctx.role,
                round_stage=round_ctx.stage,
                round_provider=round_ctx.provider,
                round_model=round_ctx.model,
                round_effort=round_ctx.effort,
                round_thinking=round_ctx.thinking,
                round_reasoning_signals=round_ctx.reasoning_signals,
                tools=round_ctx.tools,
                runtime_mode_context=runtime_mode_context,
                pending_replan_notice=round_ctx.replan_notice,
                history_start=history_start,
                on_text=lambda chunk: self._emit_provider_text(session, state, chunk),
                on_reasoning=lambda chunk: self._emit_provider_reasoning(
                    session_id, session, state, chunk
                ),
            )
        except ProviderInterrupted as exc:
            observation = failure_observation_fields(exc, session, round_ctx.provider, round_ctx.model)
            if getattr(exc, "outcome_unknown", False):
                # Keep the turn transcript on every unknown outcome. The user
                # may already have seen streamed text, and the recovery
                # boundary stays fail-closed for a request that may have run
                # even when this round admitted no tool batch. Narrowing this
                # to executed tools made a cancel silently erase that text.
                state.side_effect_risk_seen = True
                fields = _unknown_round_event_fields(
                    exc, session, state, round_ctx, observation,
                    (time.perf_counter() - t_upstream) * 1000.0,
                )
                # A queued steer owns an interrupt it requested: the turn is
                # abandoning this round locally to consume the guidance. The
                # request may still have been billed upstream, so record that
                # plainly instead of asserting it was unsent.
                if steer_owns_interruption(session):
                    self._runtime_event("provider.round.steer_abandoned", session, data={
                        **fields,
                        "abandoned_by": "steer",
                        "locally_abandoned": True,
                        "request_may_be_billable": True,
                    })
                else:
                    self._runtime_event("provider.round.outcome_unknown", session, data=fields)
                    if not session.cancel_event.is_set():
                        from ..providers.http_sse import mark_unknown
                        raise mark_unknown(ProviderError("Upstream execution outcome unknown; verify before resubmission", failover_allowed=False)) from exc
            state.upstream_ms += observation.get("upstream_elapsed_ms") or 0.0
            self._runtime_event("provider.round.interrupted", session, data={
                "step": state.step, "role": round_ctx.role, "provider_id": round_ctx.provider.id,
                "model": round_ctx.model.model_id, **observation,
                "round_elapsed_ms": round((time.perf_counter() - t_upstream) * 1000.0, 2),
                "cancel_source": str(getattr(session, "cancel_source", "") or ""),
            })
            return self._finish_interrupted_provider_round(
                req_id, session, state, exc, history_start=history_start,
                t_prompt=t_prompt, routing_decision=routing_decision,
            ), None
        except TurnRequestLimitExceeded:
            raise
        except ProviderError as exc:
            if getattr(exc, "outcome_unknown", False):
                # Same conservative rule as the interrupted branch: an unknown
                # outcome preserves the turn transcript even without tools.
                state.side_effect_risk_seen = True
                observation = failure_observation_fields(exc, session, round_ctx.provider, round_ctx.model)
                self._runtime_event("provider.round.outcome_unknown", session, data=_unknown_round_event_fields(
                    exc, session, state, round_ctx, observation,
                    (time.perf_counter() - t_upstream) * 1000.0,
                ))
                if not session.cancel_event.is_set():
                    state.upstream_ms += observation.get("upstream_elapsed_ms") or 0.0
                    raise
            failure_elapsed_ms = (time.perf_counter() - t_upstream) * 1000.0
            observation = failure_observation_fields(exc, session, round_ctx.provider, round_ctx.model)
            state.upstream_ms += observation.get("upstream_elapsed_ms") or 0.0
            # A cancellation can close the socket while an adapter is reading
            # its body. If that close races with its transport normalization,
            # the exception can be ProviderTransportError, not Interrupted.
            # Control requests always take precedence over retry/fallback.
            if self._interrupt_requested(session):
                self._runtime_event("provider.round.interrupted", session, data={
                    "step": state.step, "role": round_ctx.role, "provider_id": round_ctx.provider.id,
                    "model": round_ctx.model.model_id, **observation,
                    "round_elapsed_ms": round(failure_elapsed_ms, 2),
                    "cancel_source": str(getattr(session, "cancel_source", "") or ""),
                })
                interruption = ProviderInterrupted("")
                interruption.outcome_unknown = getattr(exc, "outcome_unknown", False)
                return self._finish_interrupted_provider_round(
                    req_id, session, state, interruption,
                    history_start=history_start, t_prompt=t_prompt,
                    routing_decision=routing_decision,
                ), None
            connection_key = (round_ctx.provider.id, round_ctx.provider.base_url)
            health = connection_health_for(session)
            if connection_key not in state.health_failed_connections:
                state.health_failed_connections.add(connection_key)
                cooling_seconds = health.failure(round_ctx.provider, exc)
            else:
                cooling_seconds = health.remaining(round_ctx.provider)
            if cooling_seconds:
                # Already prepared candidates may have become unavailable in
                # another request while this turn was running.
                state.mode_fallbacks = [(p, m) for p, m in state.mode_fallbacks
                                        if not health.remaining(p)]
            error_category = str(getattr(exc, "category", "provider") or "provider")
            pristine = (
                state.step == 1
                and not state.round_text_parts
                and not state.round_reasoning_emitted
                and state.tool_calls_total == 0
            )
            self._runtime_event(
                "provider.round.failed", session,
                data={
                    "step": state.step,
                    "role": round_ctx.role,
                    "provider_id": round_ctx.provider.id,
                    "model": round_ctx.model.model_id,
                    "deployment_binding": execution_binding(round_ctx.provider, round_ctx.model),
                    "error": type(exc).__name__,
                    "message": provider_error_detail(exc, round_ctx.provider),
                    "error_category": error_category,
                    "retryable": bool(getattr(exc, "retryable", False)),
                    "http_status": getattr(exc, "http_status", None),
                    "transport_phase": getattr(exc, "transport_phase", ""),
                    "stream_lines_received": getattr(exc, "stream_lines_received", None),
                    "stream_bytes_received": getattr(exc, "stream_bytes_received", None),
                    "round_text_emitted": bool(state.round_text_parts),
                    "round_reasoning_emitted": state.round_reasoning_emitted,
                    "tool_side_effect_risk": state.side_effect_risk_seen,
                    **observation,
                    "round_elapsed_ms": round(failure_elapsed_ms, 2),
                    "connection_cooldown_seconds": round(cooling_seconds, 2),
                    "pristine": pristine,
                },
            )
            if round_ctx.role == "worker":
                self._agent_transition(
                    session, "worker", "failed",
                    provider_id=round_ctx.provider.id,
                    model_id=round_ctx.model.model_id,
                    error=f"{type(exc).__name__}: {provider_error_detail(exc, round_ctx.provider)}",
                )
                self._runtime_event(
                    "model.relay.worker_failed", session,
                    data={
                        "provider_id": round_ctx.provider.id,
                        "model": round_ctx.model.model_id,
                        "error": type(exc).__name__,
                        "error_category": error_category,
                    },
                )
                state.relay = None
                state.relay_next_role = "lead"
                self._advance_turn_phase(
                    session, state.turn_state, TurnPhase.CONTINUE,
                    reason="worker_failed_handback",
                )
                return _LoopDirective.WORKER_FAILED_HAND_BACK, None

            # Upstream credential refusal belongs to the failed connection,
            # not to unrelated Type candidates. Never retry its other models.
            if pristine and error_category == "auth" and getattr(exc, "credential_failover_allowed", False):
                state.mode_fallbacks = [(p, m) for p, m in state.mode_fallbacks
                                        if p.id != round_ctx.provider.id]
            elif pristine and error_category == "rate_limit":
                state.mode_fallbacks.sort(key=lambda pair: pair[0].id == round_ctx.provider.id)
            # A subscription refusal must not silently switch the billing product.
            if getattr(round_ctx.provider, "entitlement", "") == "subscription":
                state.mode_fallbacks = [(p, m) for p, m in state.mode_fallbacks
                    if getattr(p, "entitlement", "") == "subscription"
                    and getattr(p, "platform_id", "") == round_ctx.provider.platform_id
                    and getattr(p, "product_id", "") == round_ctx.provider.product_id]
            recovery = RecoveryPolicy.live_provider_failure(
                exc,
                pristine=pristine,
                side_effect_risk=state.side_effect_risk_seen,
                same_model_retries=state.transport_retries_total,
                has_fallback=bool(state.mode_fallbacks),
                can_replan=False,
            )
            self._runtime_event(
                "recovery.decision", session,
                data={
                    "action": recovery.action,
                    "reason": recovery.reason,
                    "safe": recovery.safe,
                    "delay_seconds": recovery.delay_seconds,
                    "step": state.step,
                    "provider_id": round_ctx.provider.id,
                    "model": round_ctx.model.model_id,
                },
            )
            if recovery.action == "retry_same_model":
                if not RecoveryPolicy.wait_to_retry(recovery.delay_seconds, lambda: self._interrupt_requested(session),
                                                     session.cancel_event.wait):
                    return self._finish_interrupted_provider_round(
                        req_id, session, state, ProviderInterrupted(""), history_start=history_start,
                        t_prompt=t_prompt, routing_decision=routing_decision,
                    ), None
                state.transport_retries_total += 1
                append_lifecycle(
                    session, "model/retry",
                    {
                        "provider_id": round_ctx.provider.id,
                        "model": round_ctx.model.model_id,
                        "error": type(exc).__name__,
                        "attempt": state.transport_retries_total,
                        "policy_reason": recovery.reason,
                    },
                )
                self._runtime_event(
                    "provider.retry", session,
                    data={
                        "provider_id": round_ctx.provider.id,
                        "model": round_ctx.model.model_id,
                        "error": type(exc).__name__,
                        "attempt": state.transport_retries_total,
                        "policy_reason": recovery.reason,
                    },
                )
                self._advance_turn_phase(
                    session, state.turn_state, TurnPhase.ROUTE,
                    reason="policy_same_model_retry",
                )
                return _LoopDirective.RETRY_SAME_MODEL, None
            if recovery.action == "fallback" and state.mode_fallbacks and pristine:
                candidates = refresh_fallback_candidates(
                    session, state.mode_fallbacks, routing_decision=routing_decision,
                    cooling_seconds=cooling_seconds, options=options_for,
                    health_for=connection_health_for,
                )
                if self._interrupt_requested(session):
                    return self._finish_interrupted_provider_round(
                        req_id, session, state, ProviderInterrupted(""), history_start=history_start,
                        t_prompt=t_prompt, routing_decision=routing_decision,
                    ), None
                state.mode_fallbacks = candidates
                if not state.mode_fallbacks:
                    self._runtime_event("model.route.fallback_unavailable", session,
                                        data={"reason": "all_alternatives_cooling", "step": state.step})
                    raise  # Do not turn an exhausted handoff into another paid retry.
                fallback_data = commit_fallback(state, error=exc, error_category=error_category)
                append_lifecycle(session, "model/fallback", fallback_data)
                self._runtime_event("model.route.fallback", session, data=fallback_data)
                self._advance_turn_phase(
                    session, state.turn_state, TurnPhase.ROUTE,
                    reason="pristine_fallback",
                )
                return _LoopDirective.PRISTINE_FALLBACK, None
            raise
        # The upstream call has completed and may already be billable. Record
        # its usage exactly once, even if a subsequent local guard rejects the
        # tool batch. A guard still has full authority to refuse execution.
        if state.dynamic_switches and round_ctx.role == "lead":
            state.served_model_id = round_ctx.model.model_id
            state.served_provider_id = round_ctx.provider.id
        self._apply_provider_round_usage(
            state, outcome.turn, lead=(round_ctx.role == "lead"),
            round_model=round_ctx.model,
        )
        # Any queued turn hint was part of this request and has now been
        # delivered. Clear it before observing the new receipt so a fresh soft
        # breach queued below is never dropped.
        state.pending_turn_notice = ""
        # Observe the cumulative provider receipt outside the provider
        # retry/fallback handler: a hard budget stop is a turn-level terminal
        # condition, not a retryable provider failure.
        self._observe_turn_token_budget(session, state, round_ctx)
        from ..providers.usage_receipt import usage_receipt
        state.observe_provider_usage(round_ctx.provider.id, usage_receipt(outcome.turn.usage))
        state.observe_reasoning_call(provider=round_ctx.provider, model=round_ctx.model,
                                     role=round_ctx.role, stage=round_ctx.stage,
                                     thinking=round_ctx.thinking, effort=round_ctx.effort,
                                     thinking_preference=(concrete_thinking_preference(round_ctx.model, session)
                                                          if round_ctx.role == "lead" else None))
        connection_health_for(session).success(round_ctx.provider)
        state.upstream_ms += outcome.elapsed_ms
        if state.tool_calls_total + len(outcome.turn.tool_calls) > MAX_TOOL_CALLS:
            raise TurnRequestLimitExceeded("This turn reached its tool call budget.")
        return _LoopDirective.NONE, outcome

    @staticmethod
    def _apply_provider_round_usage(
        state: _ProviderLoopState, turn: Any, *, lead: bool,
        round_model: Any = None,
    ) -> None:
        if lead:
            state.served_model_id = turn.served_model or state.served_model_id
            # Context occupancy is a separate, point-in-time measurement. Only
            # the active lead's exact provider receipt may move it; child calls
            # keep their own per-round usage and must not overwrite this meter.
            usage = turn.usage
            input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
            used = input_tokens + int(getattr(usage, "output_tokens", 0) or 0)
            if input_tokens > 0 and used > 0:
                state.context_used_tokens = used
                window = getattr(round_model, "context_window", None)
                if isinstance(window, int) and not isinstance(window, bool) and window > 0:
                    size = CardinalSystem.effective_context_window(
                        window, CardinalSystem.configured_context_limit())
                    if isinstance(size, int) and not isinstance(size, bool) and size > 0:
                        state.context_window_tokens = size
        state.add_usage(turn.usage)

    def _observe_turn_token_budget(
        self,
        session: Any,
        state: _ProviderLoopState,
        round_ctx: _ProviderRoundContext,
    ) -> None:
        """Record cumulative provider-receipt tokens for this turn.

        Provider receipts are the only source: a missing counter is not
        estimated. A soft breach queues a one-shot convergence notice for the
        next round; a hard breach terminates the turn. Must run outside the
        provider retry/fallback handler so the stop is not retried.
        """
        budget = state.token_budget
        if budget is None:
            return
        budget.update(state.input_tokens, state.output_tokens)
        status = budget.status
        utilization = (
            round(budget.total_tokens / budget.hard_limit, 4)
            if budget.hard_limit is not None and budget.hard_limit > 0
            else None
        )
        data = {
            "step": state.step,
            "role": round_ctx.role,
            "input_tokens": int(state.input_tokens),
            "output_tokens": int(state.output_tokens),
            "cached_tokens": int(state.cached_tokens),
            "reasoning_tokens": int(state.reasoning_tokens),
            "turn_tokens": budget.total_tokens,
            "soft_limit": budget.soft_limit,
            "hard_limit": budget.hard_limit,
            "utilization": utilization,
            "status": status,
            # These counters aggregate every provider receipt in the turn,
            # including child/worker rounds, not just the last round.
            "scope": "turn",
            "source": "provider_receipts_aggregate",
        }
        self._runtime_event("turn.token_budget.observed", session, data=data)
        if status == "hard":
            self._runtime_event("turn.token_budget.exceeded", session, data=data)
            raise TurnRequestLimitExceeded(
                f"This turn consumed {budget.total_tokens} provider tokens, "
                f"exceeding the hard limit of {budget.hard_limit}."
            )
        if status == "soft" and not budget.soft_notified:
            budget.soft_notified = True
            notice = budget.notice_text()
            state.pending_turn_notice = (
                f"{state.pending_turn_notice}\n\n{notice}"
                if state.pending_turn_notice else notice
            )
            self._runtime_event("turn.token_budget.soft_limit", session, data=data)

    _handle_no_tool_round = turn_tool_control._handle_no_tool_round

    _abort_tool_batch_checkpoint_failure = turn_tool_control._abort_tool_batch_checkpoint_failure

    _handle_tool_round = turn_tool_control._handle_tool_round

    _handle_tool_guard_stop = turn_tool_control._handle_tool_guard_stop


    def _run_provider_post_stage(
        self,
        req_id: Any,
        session_id: str,
        session: Any,
        state: _ProviderLoopState,
        *,
        history_start: int,
        t_prompt: float,
        t_ready: float,
        post_stage: ReviewTarget | None,
        reasoning_profile: Any,
        routing_signals: Any,
        runtime_mode_context: str,
        routing_decision: Any,
    ) -> None:
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.POST_STAGE,
            reason="primary_complete",
        )
        if post_stage is not None and routing_decision is not None and state.fallbacks_total:
            from ..cardinal.mode_router import rebind_review_after_fallback
            planned = post_stage
            post_stage = rebind_review_after_fallback(
                routing_decision, planned, primary_provider=state.provider, primary_model=state.model,
                failed_deployments=state.failed_review_deployments,
                failed_connections=state.health_failed_connections,
            )
            if post_stage is None:
                self._agent_transition(session, planned.role, "skipped",
                                       provider_id=planned.provider.id, model_id=planned.model.model_id)
                append_lifecycle(session, "review/skipped", {"role": planned.role, "reason": "fallback_review_unavailable"})
            elif (post_stage.provider.id, post_stage.model.model_id) != (planned.provider.id, planned.model.model_id):
                append_lifecycle(session, "review/rerouted", {
                    "role": planned.role, "from_provider": planned.provider.id, "from_model": planned.model.model_id,
                    "to_provider": post_stage.provider.id, "to_model": post_stage.model.model_id,
                })
        post_outcome = self._cardinal().run_post_stage(
            session,
            history_start=history_start,
            primary_provider=state.provider,
            primary_model=state.model,
            post_stage=post_stage,
            final_text=state.final_text,
            tool_calls_total=state.tool_calls_total,
            output_tokens=state.output_tokens,
            execution_guard_halted=state.execution_guard_halted,
            reasoning_profile=reasoning_profile,
            routing_signals=routing_signals,
            runtime_mode_context=runtime_mode_context,
            admit_round=lambda: self._cardinal().reserve_provider_round(session, state),
            on_reasoning=lambda chunk: self._emit_provider_reasoning(
                session_id, session, state, chunk
            ),
        )
        if post_outcome is not None:
            state.upstream_ms += post_outcome.elapsed_ms
            state.observed_thinking_modes.add(post_outcome.thinking or "default")
            state.observed_efforts.add(post_outcome.effort or "default")
            if post_outcome.usage is not None:
                state.add_usage(post_outcome.usage)
                from ..providers.usage_receipt import usage_receipt
                state.observe_provider_usage(post_outcome.provider_id, usage_receipt(post_outcome.usage))
                if post_stage is not None:
                    state.observe_reasoning_call(provider=post_stage.provider, model=post_stage.model,
                                                 role=post_stage.role, stage="review",
                                                 thinking=post_outcome.thinking, effort=post_outcome.effort)
            if post_outcome.applied:
                state.final_text = post_outcome.text
                state.served_provider_id = post_outcome.provider_id
                state.served_model_id = post_outcome.model_id

        if session.cancel_event.is_set():
            # Preserve paid usage before taking the same durable cancellation
            # path used by the primary loop. No successful ACP end_turn.
            self._finish_provider_loop_cancelled_before_invoke(
                req_id, session, state, history_start=history_start,
                t_prompt=t_prompt, routing_decision=routing_decision,
            )
            return

        # A round that already delivered visible chunks owns the full body;
        # replaying ``final_text`` here would duplicate that output. The flag is
        # only set after a chunk actually crossed the ACP boundary.
        if state.final_text.strip() and not self._visible_streaming_emitted(state):
            self.emit_text(session_id, state.final_text, is_thinking=False)
            self._mark_provider_visible(state)

        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.COMPLETE,
            reason="success",
        )
        # Preserve the final assistant transcript before sealing a successful
        # canonical Run. If the Session snapshot cannot be saved, do not emit
        # ACP end_turn: some tool effects might already have occurred and the
        # Run must remain reviewable as an error, not as accepted completion.
        if self._persist_session(session) is False:
            self._record_provider_turn_telemetry(
                session, state, outcome="error", t_prompt=t_prompt,
                routing_decision=routing_decision, error_category="session_checkpoint",
            )
            self.error(
                req_id, -32603,
                "Final session checkpoint could not be saved. Execution may already "
                "have occurred; inspect the Run ledger before retrying.",
            )
            return
        # The canonical Run seal must succeed before ACP end_turn. No Session
        # state or turn projection may claim terminal success on a failed seal.
        sealed = self._record_provider_turn_telemetry(
            session, state, outcome="success", t_prompt=t_prompt,
            routing_decision=routing_decision,
        )
        if not sealed:
            self._report_terminal_receipt_failure(req_id)
            return
        self.result(req_id, self._provider_prompt_result(state, "end_turn"))
        t_end = time.perf_counter()
        first_ms = (
            (state.first_visible_at - t_prompt) * 1000.0
            if state.first_visible_at is not None else -1.0
        )
        stream_window_ms = (
            (state.last_visible_at - state.first_visible_at) * 1000.0
            if state.first_visible_at is not None and state.last_visible_at is not None
            else 0.0
        )
        cache_hits = len(session.mcp.catalog_cache_hits) if session.mcp is not None else 0
        mcp_server_ms = ""
        mcp_failures = ""
        if session.mcp is not None:
            mcp_server_ms = ",".join(
                f"{name}:{duration:.0f}"
                for name, duration in sorted(session.mcp.startup_durations_ms.items())
            )
            mcp_failures = ",".join(sorted(session.mcp.startup_failures))
        self.trace(
            f"session/prompt total={(t_end-t_prompt)*1000:.0f}ms "
            f"first_visible={first_ms:.0f}ms "
            f"pre_upstream={(t_ready-t_prompt)*1000:.0f}ms "
            f"mcp_wait={state.mcp_wait_ms:.0f}ms upstream={state.upstream_ms:.0f}ms tool={state.tool_ms:.0f}ms "
            f"tool_calls={state.tool_calls_total} native_calls={state.native_tool_calls_total} "
            f"tool_search_calls={state.tool_search_calls_total} "
            f"tool_search_loaded={state.tool_search_loaded_total} active_tools={state.active_tools_count} "
            f"loaded_real_tools={len(session.loaded_tool_names)} tool_schema_bytes={state.tool_schema_bytes} "
            f"catalog_tools={len(session.mcp.bindings) if session.mcp is not None else 0} "
            f"catalog_cache_hits={cache_hits} chunks={state.stream_chunks} chars={state.stream_chars} "
            f"max_chunk_chars={state.max_chunk_chars} stream_window={stream_window_ms:.0f}ms "
            f"max_gap={state.max_gap_ms:.0f}ms mcp_server_ms=[{mcp_server_ms}] "
            f"mcp_failures=[{mcp_failures}] model={state.model.model_id} "
            f"served_model={state.served_model_id} effort={session.effort or 'default'} "
            f"input_tokens={state.input_tokens} output_tokens={state.output_tokens} "
            f"cached_tokens={state.cached_tokens} cache_write_tokens={state.cache_write_tokens} "
            f"reasoning_tokens={state.reasoning_tokens}"
        )


    def _rewind_durable_prompt(
        self, req_id: Any, session_id: str, session: Any, config: Any,
        resume_run_id: str, recovery_strategy: str,
    ) -> bool:
        from ..session.durable_rewind import RewindPorts, rewind_durable_prompt

        outcome = rewind_durable_prompt(RewindPorts(
            read_run=lambda run_id: self._durable_run_store().get(run_id),
            persist=lambda value: self._persist_session(value),
            selected_type=lambda *a: self._type_for_selection(*a),
            runtime_event=lambda *a, **kw: self._runtime_event(*a, **kw),
        ), session_id, session, config, resume_run_id, recovery_strategy)
        if not outcome.ok:
            if outcome.checkpoint_failed:
                self.emit_runtime_error(session_id, "Durable recovery checkpoint could not be saved; no model or tools were invoked")
            self.error(req_id, -32603 if outcome.checkpoint_failed else -32010, outcome.reason)
        return outcome.ok

    def _execute_prompt_request_locked(
        self, req_id: Any, params: dict[str, Any], session: Any, session_id: str,
        t_prompt: float, resume_run_id: str, recovery_strategy: str,
    ) -> None:
        """Execute one admitted turn while the caller owns both turn locks."""
        history_start = len(session.messages)
        text = self.prompt_text(params)
        user_message, has_image = self.prompt_message(params)
        policy = options_for(session)
        received_sections = crew_section_flags([user_message]) if policy.allows_learning else None
        if not policy.allows_memory:
            user_message = without_crew_memory(user_message)
            text = self.prompt_text({"prompt": self._prompt_blocks_from_user_message(user_message)})
        task_text, wrapped_by_host = _routing_user_text(text)

        # Echo fallback remains useful for installation diagnostics.
        if session.model in {MODEL_ECHO, MODEL_UPPER}:
            if text.strip().startswith("/compact"):
                with session.state_lock:
                    clear_messages(session, reason="legacy_compact_reset")
                self._persist_session(session)
                self.result(req_id, {"stopReason": "end_turn"})
                return
            reply = f"Echo: {text}"
            if session.model == MODEL_UPPER:
                reply = reply.upper()
            self.emit_text(session_id, reply)
            self.result(req_id, {"stopReason": "end_turn"})
            return

        try:
            config = self._config()
        except ConfigError as exc:
            self.emit_runtime_error(session_id, f"configuration error: {exc}")
            self.error(req_id, -32010, "BYO provider configuration is invalid")
            return

        # Durable recovery runs only after turn-lock ownership, never from
        # the public handler, preventing races with ordinary prompts.
        if resume_run_id and not self._rewind_durable_prompt(
            req_id, session_id, session, config, resume_run_id, recovery_strategy,
        ):
            return
        # Make host-owned spawn tools visible to Type eligibility *before*
        # model selection; the per-turn context refresh enforces it again.
        prime_crew_subagent_intents(session, task_text)
        from ..native_tools import NativeToolRuntime
        if isinstance(session.native, NativeToolRuntime):
            session.native.refresh_catalogue(config)
        self._prepare_native_tool_intents(session, task_text)
        route = self._prepare_prompt_routing(
            req_id, session_id, session, config, text, has_image,
        )
        if route is None:
            return
        provider, model = route.provider, route.model
        if wrapped_by_host:
            self._runtime_event("context.crew_routing_scope", session, data={
                "host_wrapper_observed": True, "full_prompt_chars": len(text),
                "task_prompt_chars": len(task_text), "route_only": True,
            })
        selection_truth = route.selection_truth
        mode_fallbacks = route.mode_fallbacks
        primary_effort, primary_thinking = route.primary_effort, route.primary_thinking
        reasoning_profile, routing_signals = route.reasoning_profile, route.routing_signals
        runtime_mode_context, relay = extend_crew_context(route.runtime_mode_context, session, config, route.decision, task_text, self._mcp_visible_to_agent), route.relay
        execution_plan, decision = route.execution_plan, route.decision
        t_ready = time.perf_counter()

        if text.strip().startswith("/compact"):
            # Compatibility route for Crew 0.9.0-insider.1, which still sends
            # manual compaction as a prompt. Current Kiro V3 clients should
            # use the advertised ``_kiro/session/compact`` extension instead.
            # The compaction body + lifecycle emission is shared with the
            # typed extension via _run_compaction; this path only adds its
            # own JSON-RPC response.
            summary, detail = self._run_compaction(
                session, provider, model, self._compact_context_suffix(text)
            )
            if summary is None:
                if detail == "cancelled":
                    # Compaction is a provider-only summarization call: this
                    # turn admitted no tools, so the cancel receipt is ``none``.
                    self.result(req_id, {
                        "stopReason": "cancelled",
                        "_meta": no_side_effect_receipt(),
                    })
                else:
                    self.error(req_id, -32603, f"compaction failed: {detail}")
                return
            self.result(req_id, {"stopReason": "end_turn"})
            return

        # Empty modalities mean "provider did not declare this capability",
        # not an explicit text-only claim. In that unknown case let the
        # upstream decide; only block images when the provider supplied a
        # non-empty modality list that excludes image input.
        if has_image and model.input_modalities and not {"image", "unknown"}.intersection(model.input_modalities):
            self.emit_runtime_error(
                session_id,
                f"{model.name} explicitly does not advertise image input. Choose an image-capable model.",
            )
            self.error(req_id, -32602, "Selected model explicitly excludes image input")
            return

        history_start, user_event_seq = begin_turn_transcript(
            session, user_message, recovery_run_id=resume_run_id,
            recovery_strategy=recovery_strategy,
        )
        # Persist the user-message anchor before any provider/tool side effect.
        # Durable recovery references this immutable event even if the active
        # transcript is later transactionally truncated. If the anchor
        # cannot be durably recorded, no model or tool may run on this turn.
        if self._persist_session(session) is False:
            self.emit_runtime_error(
                session_id, "session checkpoint could not be saved; no model or tools were invoked",
            )
            self.error(req_id, -32603, "Session checkpoint could not be saved")
            return

        # The optional tool-free decision is separately metered. It runs only
        # after the durable user-message checkpoint, before constructing the
        # execution graph. Recovery never repeats this preflight request.
        from ..cardinal.form_decision import decision_admission, decide
        decision_usage: dict[str, int] = {}
        admission, admission_reason = decision_admission(config, session, route, text, resume=bool(resume_run_id), has_image=has_image)
        decision_audit = {"status": admission, "reason": admission_reason}
        if admission != "local":
            decision_audit["configured_model"] = config.form_decision_model
        if admission == "pending":
            try:
                with session.state_lock:
                    append_lifecycle(session, "decision/start", {"kind": "form_selection"})
                if self._persist_session(session) is not False:
                    # The judge consumes the already admitted route and the current
                    # user slice, not transcript history. Only a bounded data-only
                    # summary of the Crew-filtered tool projection reaches the judge.
                    chosen = decide(self, config, session, decision, text, [],
                                    has_image, self._active_tools_for_turn(session), receipt=decision_usage, audit=decision_audit)
                    if chosen is not decision and not self._interrupt_requested(session):
                        updated = self._select_type_prompt_route(
                            req_id, session_id, session, config, text, has_image,
                            selection_truth, chosen.policy, decision=chosen,
                        )
                        if updated is not None:
                            route = updated
                            provider, model = route.provider, route.model
                            mode_fallbacks = route.mode_fallbacks
                            primary_effort, primary_thinking = route.primary_effort, route.primary_thinking
                            reasoning_profile, routing_signals = route.reasoning_profile, route.routing_signals
                            runtime_mode_context, relay = extend_crew_context(route.runtime_mode_context, session, config, route.decision, task_text, self._mcp_visible_to_agent), route.relay
                            execution_plan, decision = route.execution_plan, route.decision
                    append_lifecycle(session, "decision/finish", {"pack": decision.pack, "policy": decision.policy,
                        "source": decision.selection_source})
                else:
                    # No decision dispatch after a failed checkpoint.
                    self.error(req_id, -32603, "Decision checkpoint could not be saved")
                    return
            except (ProviderError, OSError, ValueError, TypeError, RuntimeError) as exc:
                decision_audit.update(status="fallback", reason=type(exc).__name__)
                self._runtime_event("model.route.ai_fallback", session, data={"error_kind": type(exc).__name__})
            # Do not enter a provider round after an explicit cancellation.
            if session.cancel_event.is_set():
                self._rollback_current_turn(session, history_start, reason="decision_cancelled")
                self._persist_session(session)
                meta = cancellation_side_effect_receipt(session, history_start=history_start)
                self.result(req_id, {
                    "stopReason": "cancelled",
                    **{wire: decision_usage.get(key, 0) for wire, key in (
                        ("inputTokens", "input_tokens"), ("outputTokens", "output_tokens"),
                        ("cachedReadTokens", "cached_tokens"), ("cachedWriteTokens", "cache_write_tokens"),
                        ("reasoningTokens", "reasoning_tokens"))},
                    "_meta": meta,
                })
                return
            t_ready = time.perf_counter()

        if decision is not None:
            if decision_audit["status"] == "ai" and decision.selection_source != "ai_form_decision":
                decision_audit.update(status="fallback", reason="route_not_admitted")
            decision_audit["route_selected_at"] = time.time()
            decision = replace(decision, form_decision_audit=dict(decision_audit))

        if received_sections is not None:
            self._runtime_event("context.crew_received", session, data={
                "observed": received_sections,
                "after_privacy_policy": crew_section_flags([user_message]),
                "contains_host_style_wrapper": wrapped_by_host,
                "memory_mode": policy.memory_mode,
                "include_memory": policy.include_memory,
                "non_authoritative_marker_probe": True,
                "raw_text_recorded": False,
            })

        # Materialize the logical agent graph only after all prompt-level
        # early exits have passed. This keeps AgentTask lifecycle aligned
        # with a real turn transaction instead of leaving orphan plans for
        # /compact or unsupported-input requests.
        if execution_plan is not None:
            execution_plan = self._begin_agent_plan(session, execution_plan)
            if execution_plan.worker is None:
                relay = None
        post_stage = execution_plan.post_stage if execution_plan is not None else None
        started_run_id = self._begin_durable_run(
            session, execution_plan, selection=str(selection_truth.get("id") or session.model),
            provider_id=provider.id, model_id=model.model_id, history_start=history_start,
            user_event_seq=user_event_seq, resume_run_id=resume_run_id,
            recovery_strategy=recovery_strategy,
        )
        if not started_run_id:
            # A failed resume admission or partial ledger write must not
            # silently turn into an untracked, possibly mutating ACP turn.
            self._finalize_agent_plan(
                session, "error", provider_id=provider.id, model_id=model.model_id,
            )
            self.emit_runtime_error(
                session_id, "durable execution could not be started; no model or tools were invoked",
            )
            self.error(req_id, -32603, "Durable execution could not be started")
            return

        # A shared, Mode-neutral projection of the real decision. Emit only
        # after durable admission so run_id/turn_id are authoritative.
        if decision is not None:
            self._runtime_event(
                "model.route.selected", session,
                data=selected_route_event_data(
                    requested_model=session.model,
                    selection=selection_truth,
                    decision=decision,
                    execution_plan=execution_plan,
                    review_target=post_stage,
                    provider=provider,
                    model=model,
                ),
                content={"prompt": text},
            )

        self._run_provider_tool_loop(
            req_id, session_id, session, provider, model, history_start, t_prompt, t_ready, mode_fallbacks, post_stage,
            primary_effort=primary_effort,
            primary_thinking=primary_thinking,
            relay=relay,
            reasoning_profile=reasoning_profile,
            routing_signals=routing_signals,
            runtime_mode_context=runtime_mode_context,
            routing_config=config,
            routing_decision=decision,
            execution_plan=execution_plan,
            decision_usage=decision_usage,
        )
        return
