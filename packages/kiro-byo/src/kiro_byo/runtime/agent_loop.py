"""The single foreground Agent Loop, independent of ACP and provider codecs.

The host owns permissions and session admission; this driver orchestrates the
existing callbacks. No new scheduler, session log, provider budget or retry
policy is introduced. The historical TurnRunnerMixin inherits this driver.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from ..providers import ProviderError
from .turn_loop_types import _LoopDirective
from .turn_state import TurnPhase

if TYPE_CHECKING:
    from ..cardinal.mode_router import ReviewTarget
    from .agent_runtime import ExecutionPlan


@dataclass(frozen=True)
class AgentLoopPorts:
    """Explicit callback boundary; no ACP server or session store ownership."""
    advance_turn_phase: Callable[..., Any]
    build_provider_loop_state: Callable[..., Any]
    finish_provider_loop_cancelled_before_invoke: Callable[..., Any]
    finish_provider_loop_internal_error: Callable[..., Any]
    finish_provider_loop_provider_error: Callable[..., Any]
    handle_no_tool_round: Callable[..., Any]
    handle_tool_round: Callable[..., Any]
    invoke_provider_loop_round: Callable[..., Any]
    prepare_provider_round: Callable[..., Any]
    run_planned_subagents_for_round: Callable[..., Any]
    run_provider_post_stage: Callable[..., Any]
    try_dynamic_lead_handoff: Callable[..., Any]

    @classmethod
    def bind(cls, host: Any) -> AgentLoopPorts:
        return cls(
            advance_turn_phase=host._advance_turn_phase,
            build_provider_loop_state=host._build_provider_loop_state,
            finish_provider_loop_cancelled_before_invoke=host._finish_provider_loop_cancelled_before_invoke,
            finish_provider_loop_internal_error=host._finish_provider_loop_internal_error,
            finish_provider_loop_provider_error=host._finish_provider_loop_provider_error,
            handle_no_tool_round=host._handle_no_tool_round,
            handle_tool_round=host._handle_tool_round,
            invoke_provider_loop_round=host._invoke_provider_loop_round,
            prepare_provider_round=host._prepare_provider_round,
            run_planned_subagents_for_round=host._run_planned_subagents_for_round,
            run_provider_post_stage=host._run_provider_post_stage,
            try_dynamic_lead_handoff=host._try_dynamic_lead_handoff,
        )


def run_agent_loop(
    ports: AgentLoopPorts,
    req_id: Any,
    session_id: str,
    session: Any,
    provider: Any,
    model: Any,
    history_start: int,
    t_prompt: float,
    t_ready: float,
    mode_fallbacks: list[tuple[Any, Any]] | None = None,
    post_stage: ReviewTarget | None = None,
    primary_effort: str = "",
    primary_thinking: str = "",
    relay: Any = None,
    reasoning_profile: Any = None,
    routing_signals: Any = None,
    runtime_mode_context: str = "",
    routing_config: Any = None,
    routing_decision: Any = None,
    execution_plan: ExecutionPlan | None = None,
    decision_usage: dict[str, int] | None = None,
) -> None:
    """Run one provider/tool turn while keeping the state-machine edges explicit.

    The ten historical ``continue`` branches stay visible here. Four rewind
    ``state.step`` before continuing and six intentionally advance to a new
    logical step. Helpers own responsibilities, not loop-control semantics.
    """
    state = ports.build_provider_loop_state(
        session,
        provider,
        model,
        mode_fallbacks=mode_fallbacks,
        primary_effort=primary_effort,
        primary_thinking=primary_thinking,
        relay=relay,
        reasoning_profile=reasoning_profile,
        routing_signals=routing_signals,
    )
    state.decision_usage = dict(decision_usage or {})
    # A post-stage reviewer can replace the final body after the primary
    # round. Visible chunks cannot be retracted, so keep such turns final-only.
    state.visible_streaming_blocked = post_stage is not None

    try:
        while True:
            # The only step increment in the turn engine. Same-step retries
            # rewind immediately before their corresponding ``continue``.
            state.step += 1
            state.round_text_parts.clear()
            state.round_reasoning_emitted = False

            if ports.run_planned_subagents_for_round(
                session,
                state,
                execution_plan=execution_plan,
                routing_config=routing_config,
                routing_decision=routing_decision,
                reasoning_profile=reasoning_profile,
                routing_signals=routing_signals,
                runtime_mode_context=runtime_mode_context,
            ):
                # C1 / historical line 3080: child workers hand back to lead
                # without consuming a logical step.
                state.step -= 1
                continue

            ports.try_dynamic_lead_handoff(session, state, config=routing_config,
                decision=routing_decision, plan=execution_plan)
            round_ctx = ports.prepare_provider_round(
                session,
                state,
                reasoning_profile=reasoning_profile,
                routing_signals=routing_signals,
                routing_config=routing_config,
                routing_decision=routing_decision,
            )

            if session.cancel_event.is_set():
                ports.finish_provider_loop_cancelled_before_invoke(
                    req_id, session, state, history_start=history_start,
                    t_prompt=t_prompt, routing_decision=routing_decision,
                )
                return

            directive, round_outcome = ports.invoke_provider_loop_round(
                req_id,
                session_id,
                session,
                state,
                round_ctx,
                history_start=history_start,
                t_prompt=t_prompt,
                routing_decision=routing_decision,
                runtime_mode_context=runtime_mode_context,
            )
            if directive is _LoopDirective.RETURN:
                return
            if directive is _LoopDirective.STEER_AFTER_INTERRUPT:
                # C2 / historical line 3201: steering after interruption is
                # a new logical step, so there is deliberately no rewind.
                continue
            if directive is _LoopDirective.WORKER_FAILED_HAND_BACK:
                # C3 / historical line 3246: failed worker gives the same
                # logical step back to the lead.
                state.step -= 1
                continue
            if directive is _LoopDirective.RETRY_SAME_MODEL:
                # C4 / historical line 3286: pristine transport retry keeps
                # the same logical step identity for logs/cache/guard.
                state.step -= 1
                continue
            if directive is _LoopDirective.PRISTINE_FALLBACK:
                # C5 / historical line 3322: pristine model fallback also
                # preserves the logical step identity.
                state.step -= 1
                continue
            if directive is not _LoopDirective.NONE:
                raise RuntimeError(f"unexpected provider directive: {directive}")
            if round_outcome is None:
                raise RuntimeError("provider loop produced no round outcome")

            turn = round_outcome.turn
            control = round_outcome.control
            if state.round_text_parts or state.round_reasoning_emitted:
                ports.advance_turn_phase(
                    session, state.turn_state, TurnPhase.STREAM,
                    reason="provider_stream_observed",
                )

            if not control.requires_tool_batch:
                directive = ports.handle_no_tool_round(
                    session, state, round_ctx, turn
                )
                if directive is _LoopDirective.WORKER_FINDINGS_HAND_BACK:
                    # C6 / historical line 3364: a completed worker round
                    # consumed a logical step; lead synthesis advances.
                    continue
                if directive is _LoopDirective.QUEUED_STEER_AFTER_FINAL:
                    # C7 / historical line 3376: a steer after a final
                    # candidate starts the next logical step.
                    continue
                if directive is _LoopDirective.FINAL:
                    break
                raise RuntimeError(f"unexpected no-tool directive: {directive}")

            directive = ports.handle_tool_round(
                req_id,
                session,
                state,
                round_ctx,
                turn,
                history_start=history_start,
                t_prompt=t_prompt,
                routing_decision=routing_decision,
            )
            if directive is _LoopDirective.RETURN:
                return
            if directive is _LoopDirective.WORKER_GUARD_HAND_BACK:
                # C8 / historical line 3518: guard hand-back advances; the
                # worker really executed a tool batch in this step.
                continue
            if directive is _LoopDirective.EXECUTION_GUARD_REPLAN:
                # C9 / historical line 3551: explicit re-plan is a new step.
                continue
            if directive is _LoopDirective.STEER_AFTER_TOOLS:
                # C10 / historical line 3556: steering after tools advances.
                continue
            if directive is _LoopDirective.STOP:
                break
            if directive is not _LoopDirective.NONE:
                raise RuntimeError(f"unexpected tool directive: {directive}")
            # Normal tool results fall through to the loop head. This is the
            # historical implicit continuation after line 3565 and advances
            # the logical step exactly once at the next iteration.

    except ProviderError as exc:
        ports.finish_provider_loop_provider_error(
            req_id, session_id, session, state, exc,
            history_start=history_start, t_prompt=t_prompt,
            t_ready=t_ready, routing_decision=routing_decision,
        )
        return
    except Exception as exc:
        ports.finish_provider_loop_internal_error(
            req_id, session_id, session, state, exc,
            history_start=history_start, t_prompt=t_prompt,
            routing_decision=routing_decision,
        )
        return

    ports.run_provider_post_stage(
        req_id,
        session_id,
        session,
        state,
        history_start=history_start,
        t_prompt=t_prompt,
        t_ready=t_ready,
        post_stage=post_stage,
        reasoning_profile=reasoning_profile,
        routing_signals=routing_signals,
        runtime_mode_context=runtime_mode_context,
        routing_decision=routing_decision,
    )



class AgentLoopMixin:
    def _run_provider_tool_loop(
        self,
        req_id: Any,
        session_id: str,
        session: Any,
        provider: Any,
        model: Any,
        history_start: int,
        t_prompt: float,
        t_ready: float,
        mode_fallbacks: list[tuple[Any, Any]] | None = None,
        post_stage: ReviewTarget | None = None,
        primary_effort: str = "",
        primary_thinking: str = "",
        relay: Any = None,
        reasoning_profile: Any = None,
        routing_signals: Any = None,
        runtime_mode_context: str = "",
        routing_config: Any = None,
        routing_decision: Any = None,
        execution_plan: ExecutionPlan | None = None,
        decision_usage: dict[str, int] | None = None,
    ) -> None:
        """Compatibility adapter for the explicitly wired loop driver."""
        manager = getattr(self, "cardinal_modules", None)
        driver = manager.service("runtime.agent_loop") if manager is not None else run_agent_loop
        return driver(AgentLoopPorts.bind(self),
            req_id=req_id,
            session_id=session_id,
            session=session,
            provider=provider,
            model=model,
            history_start=history_start,
            t_prompt=t_prompt,
            t_ready=t_ready,
            mode_fallbacks=mode_fallbacks,
            post_stage=post_stage,
            primary_effort=primary_effort,
            primary_thinking=primary_thinking,
            relay=relay,
            reasoning_profile=reasoning_profile,
            routing_signals=routing_signals,
            runtime_mode_context=runtime_mode_context,
            routing_config=routing_config,
            routing_decision=routing_decision,
            execution_plan=execution_plan,
            decision_usage=decision_usage,
        )
