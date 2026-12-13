"""Provider-round state and stream projection for the ACP turn engine.

No transport, routing or permission ownership lives here. It only builds the
provider-loop state and records state/visible stream metrics and events.
"""
from __future__ import annotations

import os
import time
from typing import Any

from .turn_state import TurnPhase, TurnState
from .turn_loop_types import _ProviderLoopState, _ProviderRoundContext
from ..acp.acp_compat import session_supports_visible_streaming
from ..cardinal.cardinal_reasoning import concrete_round_effort
from ..cardinal.reasoning_options import ReasoningOptionsMixin

VISIBLE_STREAMING_ENV = "KIRO_BYO_VISIBLE_STREAMING"
VISIBLE_STREAMING_OFF = "off"
VISIBLE_STREAMING_ZERO_TOOLS = "zero-tools"
VISIBLE_STREAMING_ON = "on"
_VISIBLE_STREAMING_MODES = frozenset({
    VISIBLE_STREAMING_OFF, VISIBLE_STREAMING_ZERO_TOOLS, VISIBLE_STREAMING_ON,
})

# Per-round decisions live on the loop state; the dataclass intentionally has
# no slots so ephemeral turn-local flags do not widen its persisted contract.
_ROUND_STREAMS_ATTR = "_visible_streaming_round"
_EMITTED_ATTR = "_visible_streaming_emitted"


def visible_streaming_mode() -> str:
    """Read the operator switch. A missing or unknown value stays final-only."""
    raw = str(os.environ.get(VISIBLE_STREAMING_ENV, "") or "").strip().lower()
    return raw if raw in _VISIBLE_STREAMING_MODES else VISIBLE_STREAMING_OFF


def _declares_no_tool_surface(session: Any, mode: str) -> bool:
    """Whether the host projected a session that cannot invoke tools.

    ``zero-tools`` accepts only the explicit empty projection. ``on`` also
    accepts ``no-native-tools``; a still-mounted MCP surface is rejected later
    by the per-round tool list check.
    """
    agent = getattr(session, "agent", None)
    if agent is None:
        return False
    if bool(getattr(agent, "explicit_zero_tools", False)):
        return True
    return mode == VISIBLE_STREAMING_ON and bool(getattr(agent, "denies_native_tools", False))



class ProviderRoundProjectionMixin:
    def _advance_turn_phase(
        self,
        session: Any,
        state: TurnState,
        target: TurnPhase,
        *,
        reason: str,
    ) -> None:
        """Advance the live provider-neutral Turn Engine lifecycle."""
        if state.phase is target:
            return
        state.transition(target, reason=reason)
        transition = state.transitions[-1]
        self._runtime_event(
            "turn.phase",
            session,
            data={
                "from": transition.source.value,
                "to": transition.target.value,
                "reason": transition.reason,
                "round_index": state.round_index,
                "provider_rounds": state.provider_rounds,
                "tool_batches": state.tool_batches,
            },
        )

    def _build_provider_loop_state(
        self,
        session: Any,
        provider: Any,
        model: Any,
        *,
        mode_fallbacks: list[tuple[Any, Any]] | None,
        primary_effort: str,
        primary_thinking: str,
        relay: Any,
        reasoning_profile: Any,
        routing_signals: Any,
    ) -> _ProviderLoopState:
        """Create the single mutable state object for one provider/tool loop."""
        # Local import keeps this optional safety module out of the import-time
        # dependency graph, avoiding a cycle through the config layer.
        from .turn_token_budget import TurnTokenBudget

        if reasoning_profile is not None:
            turn_thinking, turn_effort = self._cardinal().resolve_reasoning(
                model, session, reasoning_profile, routing_signals,
                role="lead", stage="planning",
            )
        else:
            # Compatibility for direct/internal callers that pre-resolved the
            # legacy coarse intent.
            turn_thinking = primary_thinking
            turn_effort = concrete_round_effort(model, session, turn_thinking, primary_effort)
        state = _ProviderLoopState(
            provider=provider,
            model=model,
            mode_fallbacks=list(mode_fallbacks or []),
            relay=relay,
            turn_effort=turn_effort,
            turn_thinking=turn_thinking,
            turn_run_id=str(getattr(session, "active_run_id", "") or ""),
            turn_trace_id=str(getattr(session, "active_turn_id", "") or ""),
            token_budget=TurnTokenBudget.from_preferences(),
            served_model_id=model.model_id,
            served_provider_id=provider.id,
            requested_effort_mode=("manual" if getattr(session, "effort_user_set", False)
                                   else "auto" if reasoning_profile is not None
                                   else "background" if getattr(session, "selection_source", "") == "background_type"
                                   else "default"),
            requested_effort_level=(str(getattr(session, "effort", "") or "")
                                    if getattr(session, "effort_user_set", False)
                                    else "" if reasoning_profile is not None
                                    else ReasoningOptionsMixin._background_type_effort_default(model)
                                    if getattr(session, "selection_source", "") == "background_type"
                                    else ReasoningOptionsMixin._effort_default(model)),
        )
        self._advance_turn_phase(session, state.turn_state, TurnPhase.ROUTE, reason="turn_ready")
        return state

    @staticmethod
    def _reasoning_summary(values: set[str]) -> str:
        if not values:
            return "default"
        if len(values) == 1:
            return next(iter(values))
        return "mixed"

    @staticmethod
    def _provider_prompt_result(state: _ProviderLoopState, stop_reason: str) -> dict[str, Any]:
        # Crew 0.9 reads these exact PromptResponse fields as per-turn
        # billing/token usage. Cache read/write are separate dimensions.
        receipt = getattr(state, "decision_usage", {})
        return {
            "stopReason": stop_reason,
            "inputTokens": int(state.input_tokens) + receipt.get("input_tokens", 0),
            "outputTokens": int(state.output_tokens) + receipt.get("output_tokens", 0),
            "cachedReadTokens": int(state.cached_tokens) + receipt.get("cached_tokens", 0),
            "cachedWriteTokens": int(state.cache_write_tokens) + receipt.get("cache_write_tokens", 0),
            "reasoningTokens": int(state.reasoning_tokens) + receipt.get("reasoning_tokens", 0),
        }

    @staticmethod
    def _mark_provider_visible(state: _ProviderLoopState) -> None:
        """Mark ACP acceptance of a *reply* chunk, never provider reasoning.

        Crew UI paint is outside this process; the actual rendered timestamp
        requires a timestamp/ack from the host, which ACP does not supply.
        """
        now = time.perf_counter()
        if state.first_visible_at is None:
            state.first_visible_at = now
        if state.previous_visible_at is not None:
            state.max_gap_ms = max(
                state.max_gap_ms, (now - state.previous_visible_at) * 1000.0
            )
        state.previous_visible_at = now
        state.last_visible_at = now

    def _visible_streaming_round_allowed(
        self,
        session: Any,
        state: _ProviderLoopState,
        round_ctx: _ProviderRoundContext,
    ) -> bool:
        """Whether this round may deliver text chunks as visible output.

        Every condition fails closed: the operator switch must be explicitly
        enabled, the host must have negotiated the capability for this session,
        only lead rounds qualify, the round must send no tool definitions (so
        no tool call can follow the narration), and no post-stage reviewer may
        rewrite the body after it has been published.
        """
        mode = visible_streaming_mode()
        if mode == VISIBLE_STREAMING_OFF:
            return False
        if state.visible_streaming_blocked:
            return False
        if not session_supports_visible_streaming(session):
            return False
        if str(getattr(round_ctx, "role", "")) != "lead":
            return False
        if getattr(round_ctx, "tools", None):
            return False
        return _declares_no_tool_surface(session, mode)

    def _prepare_visible_streaming_round(
        self,
        session: Any,
        state: _ProviderLoopState,
        round_ctx: _ProviderRoundContext,
    ) -> None:
        """Record the streaming decision once per provider invocation."""
        allowed = self._visible_streaming_round_allowed(session, state, round_ctx)
        setattr(state, _ROUND_STREAMS_ATTR, allowed)

    @staticmethod
    def _visible_streaming_emitted(state: _ProviderLoopState) -> bool:
        """Whether any text chunk of this turn was delivered incrementally."""
        return bool(getattr(state, _EMITTED_ATTR, False))

    @staticmethod
    def _should_emit_visible_text(session: Any, state: _ProviderLoopState) -> bool:
        if not bool(getattr(state, _ROUND_STREAMS_ATTR, False)):
            return False
        # A host cancel may arrive while the provider socket is still winding
        # down; no new body text may be published after cancellation.
        return not session.cancel_event.is_set()

    def _emit_provider_text(
        self, session: Any, state: _ProviderLoopState, chunk: str
    ) -> None:
        if not chunk:
            return
        # Provider content is not automatically "thinking". A tool-calling
        # round may later prove to be an internal draft, while a no-tool round is
        # the final answer, so buffer it until the round outcome is known.
        if state.turn_state.phase is TurnPhase.INVOKE:
            self._advance_turn_phase(
                session, state.turn_state, TurnPhase.STREAM,
                reason="provider_text_stream",
            )
        state.stream_chunks += 1
        state.stream_chars += len(chunk)
        state.max_chunk_chars = max(state.max_chunk_chars, len(chunk))
        state.round_text_parts.append(chunk)
        # Publish before the trace write so a slow trace sink never delays the
        # user-visible chunk; reasoning emission uses the same ordering.
        if self._should_emit_visible_text(session, state):
            self.emit_text(session.session_id, chunk, is_thinking=False)
            self._mark_provider_visible(state)
            setattr(state, _EMITTED_ATTR, True)
        self._runtime_event(
            "provider.stream.delta",
            session,
            data={"step": state.step, "chars": len(chunk)},
            content={"text": chunk},
        )

    def _emit_provider_reasoning(
        self,
        session_id: str,
        session: Any,
        state: _ProviderLoopState,
        chunk: str,
    ) -> None:
        if not chunk:
            return
        if state.turn_state.phase is TurnPhase.INVOKE:
            self._advance_turn_phase(
                session, state.turn_state, TurnPhase.STREAM,
                reason="provider_reasoning_stream",
            )
        state.round_reasoning_emitted = True
        self.emit_text(session_id, chunk, is_thinking=True)
        self._runtime_event(
            "provider.stream.reasoning_delta",
            session,
            data={"step": state.step, "chars": len(chunk)},
            content={"text": chunk},
        )
