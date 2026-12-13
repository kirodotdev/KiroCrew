"""Extracted responsibility with stable compatibility entry points."""
from __future__ import annotations

import hashlib
from typing import Any, TYPE_CHECKING
from .turn_loop_types import _LoopDirective, _ProviderLoopState, _ProviderRoundContext
from .turn_state import TurnPhase
from .tool_effect_policy import SAFE_TOOL_EFFECTS as _SAFE_TOOL_EFFECTS, tool_call_effect
from ..session.session_events import append_message
from .turn_loop_types import DurableCheckpointError
if TYPE_CHECKING:
    from ..cardinal.mode_router import RouteDecision

def _handle_no_tool_round(
    self,
    session: Any,
    state: _ProviderLoopState,
    round_ctx: _ProviderRoundContext,
    turn: Any,
) -> _LoopDirective:
    if round_ctx.role == "worker":
        worker_summary = (turn.text or "".join(state.round_text_parts)).strip()
        self._agent_transition(
            session, "worker", "completed",
            provider_id=round_ctx.provider.id,
            model_id=round_ctx.model.model_id,
            summary=worker_summary,
        )
        with session.state_lock:
            append_message(
                session,
                {"role": "assistant", "content": "[Relay worker findings]\n" + worker_summary},
            )
        state.relay_next_role = "lead"
        self._runtime_event(
            "model.relay.handback", session,
            data={
                "step": state.step,
                "worker_model": round_ctx.model.model_id,
                "relay_rounds": state.relay_rounds,
            },
        )
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.CONTINUE,
            reason="worker_findings_handback",
        )
        return _LoopDirective.WORKER_FINDINGS_HAND_BACK

    with session.state_lock:
        assistant_message: dict[str, Any] = {"role": "assistant", "content": turn.text}
        if turn.provider_context:
            assistant_message["_kiro_provider_context"] = self._scoped_provider_context(
                turn.provider_context, round_ctx.provider, round_ctx.model
            )
        append_message(session, assistant_message)
    if self._consume_queued_steers_for_turn(session, close_if_empty=True):
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.CONTINUE,
            reason="queued_steer_after_final_candidate",
        )
        return _LoopDirective.QUEUED_STEER_AFTER_FINAL
    state.final_text = turn.text or "".join(state.round_text_parts)
    return _LoopDirective.FINAL


def _abort_tool_batch_checkpoint_failure(
    self, req_id: Any, session: Any, state: _ProviderLoopState,
    *, history_start: int, t_prompt: float, routing_decision: Any,
    reason: str, message: str, preserve_side_effects: bool,
    error_category: str = "durable_checkpoint",
) -> _LoopDirective:
    """Fail closed on either side of the durable tool-dispatch fence."""
    self.emit_runtime_error(session.session_id, message)
    recovered = self._recover_current_turn(
        session, history_start, reason=reason,
        preserve_side_effects=preserve_side_effects,
    )
    self._advance_turn_phase(
        session, state.turn_state, TurnPhase.COMPLETE, reason=reason,
    )
    if recovered is False:
        self._finish_failed_recovery_checkpoint(
            req_id, session, state, t_prompt=t_prompt,
            routing_decision=routing_decision,
        )
        return _LoopDirective.RETURN
    sealed = self._record_provider_turn_telemetry(
        session, state, outcome="error", t_prompt=t_prompt,
        routing_decision=routing_decision, error_category=error_category,
    )
    if not sealed:
        self._report_terminal_receipt_failure(req_id)
    else:
        self.error(req_id, -32603, message)
    return _LoopDirective.RETURN


def _handle_tool_round(
    self,
    req_id: Any,
    session: Any,
    state: _ProviderLoopState,
    round_ctx: _ProviderRoundContext,
    turn: Any,
    *,
    history_start: int,
    t_prompt: float,
    routing_decision: Any,
) -> _LoopDirective:
    """Admit/execute one tool batch and return the historical loop edge."""
    self._advance_turn_phase(
        session, state.turn_state, TurnPhase.TOOL,
        reason="model_requested_tools",
    )
    state.turn_state.note_tool_batch()
    state.tool_calls_total += len(turn.tool_calls)
    assistant_tool_calls: list[dict[str, Any]] = []
    for call in turn.tool_calls:
        assistant_tool_calls.append({
            "id": call.call_id,
            "type": "function",
            "function": {"name": call.name, "arguments": call.arguments_text},
        })
    with session.state_lock:
        assistant_message = {
            "role": "assistant",
            "content": turn.text or None,
            "tool_calls": assistant_tool_calls,
        }
        if turn.provider_context and round_ctx.role == "lead":
            assistant_message["_kiro_provider_context"] = self._scoped_provider_context(
                turn.provider_context, round_ctx.provider, round_ctx.model
            )
        append_message(session, assistant_message)

    # Opaque and deterministic within one durable turn. A repeated tool
    # dispatch at the same logical step must not get a fresh admission ID.
    # Never persist tool arguments, names, or provider-supplied call IDs in
    # the run ledger: only this internal digest and aggregate metadata.
    batch_id = hashlib.sha256(
        f"{getattr(session, 'active_run_id', '')}:"
        f"{getattr(session, 'active_run_step_id', '')}:"
        f"{state.step}".encode("utf-8")
    ).hexdigest()
    batch_effects = {
        tool_call_effect(session, call, self._tool_effect_class) for call in turn.tool_calls
    }
    state.side_effect_classes_seen.update(batch_effects)
    if any(effect not in _SAFE_TOOL_EFFECTS for effect in batch_effects):
        state.side_effect_risk_seen = True
    try:
        self._checkpoint_durable_run(
            session, "tool_batch_admitted",
            data={
                "step": state.step,
                "tool_calls_total": state.tool_calls_total,
                "tool_count": len(turn.tool_calls),
                "batch_id": batch_id,
                "effects": sorted(batch_effects),
                "side_effect_risk": state.side_effect_risk_seen,
            },
            critical=True,
        )
    except DurableCheckpointError:
        # No tool may execute without a durable admission receipt.
        return self._abort_tool_batch_checkpoint_failure(
            req_id, session, state,
            history_start=history_start, t_prompt=t_prompt,
            routing_decision=routing_decision,
            reason="checkpoint_failed_pre_tools",
            message=("durable checkpoint failed before tool execution; "
                     "stopping to avoid an unrecoverable side effect"),
            preserve_side_effects=state.side_effect_risk_seen,
        )

    batch_outcome = self._cardinal().execute_tools(
        session,
        tool_calls=turn.tool_calls,
        round_role=round_ctx.role,
        round_provider=round_ctx.provider,
        round_model=round_ctx.model,
        step=state.step,
        execution_guard=state.execution_guard,
        provider_rounds_total=state.provider_rounds_total,
    )
    state.tool_ms += batch_outcome.tool_ms
    state.mcp_wait_ms += batch_outcome.mcp_wait_ms
    state.native_tool_calls_total += batch_outcome.native_calls
    state.tool_search_calls_total += batch_outcome.tool_search_calls
    state.tool_search_loaded_total += batch_outcome.tool_search_loaded
    if batch_outcome.pending_replan_notice:
        state.pending_replan_notice = batch_outcome.pending_replan_notice
    if batch_outcome.guard_reason:
        state.execution_guard_reason = batch_outcome.guard_reason
    if batch_outcome.uncertain:
        # Do not settle the admitted batch as completed. Preserve the tool
        # transcript and require external verification before another replay.
        return self._abort_tool_batch_checkpoint_failure(
            req_id, session, state, history_start=history_start, t_prompt=t_prompt,
            routing_decision=routing_decision, reason="unknown_tool_effect",
            message="External tool outcome is unknown; verify the external state before repeating the operation.",
            preserve_side_effects=True, error_category="unknown_tool_effect",
        )
    if batch_outcome.cancelled:
        # A cancellation may interrupt a multi-tool batch after one tool
        # has already changed the workspace. Do not seal the durable
        # receipt as completed: the admitted batch must remain unresolved
        # so restart reconciliation cannot mistake partial work for a
        # fully executed batch.
        recovered = self._recover_current_turn(
            session, history_start,
            reason="cancelled_during_tools",
            preserve_side_effects=state.side_effect_risk_seen,
        )
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.COMPLETE,
            reason="cancelled_during_tools",
        )
        if recovered is False:
            self._finish_failed_recovery_checkpoint(
                req_id, session, state, t_prompt=t_prompt,
                routing_decision=routing_decision,
            )
            return _LoopDirective.RETURN
        sealed = self._record_provider_turn_telemetry(
            session, state, outcome="cancelled", t_prompt=t_prompt,
            routing_decision=routing_decision, error_category="control",
        )
        if sealed:
            self.result(req_id, self._provider_prompt_result(state, "cancelled"))
        else:
            self._report_terminal_receipt_failure(req_id)
        return _LoopDirective.RETURN
    # A completion receipt is only meaningful if the associated tool
    # results survive restart. Keep the admission unresolved on a failed
    # transcript commit; never invoke another model round on that state.
    if getattr(session, "active_run_id", "") and self._persist_session(session) is False:
        return self._abort_tool_batch_checkpoint_failure(
            req_id, session, state,
            history_start=history_start, t_prompt=t_prompt,
            routing_decision=routing_decision,
            reason="checkpoint_failed_tool_results",
            message=("tool result checkpoint could not be saved; "
                     "verify any external effects before retrying"),
            preserve_side_effects=state.side_effect_risk_seen,
        )
    try:
        self._checkpoint_durable_run(
            session, "tool_batch_completed",
            data={
                "step": state.step,
                "tool_calls_total": state.tool_calls_total,
                "batch_id": batch_id,
                "effects": sorted(batch_effects),
                "side_effect_risk": state.side_effect_risk_seen,
            },
            critical=True,
        )
    except DurableCheckpointError:
        # Tools may have run: retain admission for manual effect review.
        return self._abort_tool_batch_checkpoint_failure(
            req_id, session, state,
            history_start=history_start, t_prompt=t_prompt,
            routing_decision=routing_decision,
            reason="checkpoint_failed_post_tools",
            message=("durable tool completion receipt failed; external effect "
                     "may already have happened; verify before retrying"),
            preserve_side_effects=True,
        )
    if batch_outcome.stop_requested:
        return self._handle_tool_guard_stop(session, state, round_ctx)

    state.dynamic_feedback = ""
    if round_ctx.role == "lead" and not batch_outcome.steered:
        if batch_outcome.replan_requested:
            state.dynamic_feedback = "guard"
            state.dynamic_read_batches = 0
        elif (batch_outcome.novel_actions and batch_effects
              and batch_effects <= _SAFE_TOOL_EFFECTS and not state.side_effect_risk_seen):
            state.dynamic_read_batches += 1
            state.dynamic_feedback = "read_progress"
        else:
            state.dynamic_read_batches = 0

    if batch_outcome.replan_requested:
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.CONTINUE,
            reason="execution_guard_replan",
        )
        return _LoopDirective.EXECUTION_GUARD_REPLAN

    if self._consume_queued_steers_for_turn(session):
        state.relay_next_role = "lead"
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.CONTINUE,
            reason="steer_after_tools",
        )
        return _LoopDirective.STEER_AFTER_TOOLS
    if state.relay is not None:
        gathering_only = all(
            self._relay_gathering_tool(session, call.name) for call in turn.tool_calls
        )
        state.relay_next_role = "worker" if gathering_only else "lead"
    self._advance_turn_phase(
        session, state.turn_state, TurnPhase.CONTINUE,
        reason="tool_results_ready",
    )
    return _LoopDirective.NONE


def _handle_tool_guard_stop(
    self, session: Any, state: _ProviderLoopState,
    round_ctx: _ProviderRoundContext,
) -> _LoopDirective:
    """Finish a stopped tool batch without scheduling any further tools."""
    if (
        round_ctx.role == "worker"
        and state.execution_guard_reason != "emergency_tool_call_limit"
    ):
        self._runtime_event(
            "model.relay.guard_handback",
            session,
            data={
                "reason": state.execution_guard_reason,
                "worker_model": round_ctx.model.model_id,
                "step": state.step,
            },
        )
        state.relay = None
        state.relay_next_role = "lead"
        state.pending_replan_notice = (
            "The read-only worker was stopped because its tool work became repetitive. "
            "Re-plan from the lead role using the results already gathered; do not repeat "
            "the same tool/action cycle."
        )
        state.execution_guard.reset_stagnation_window()
        state.execution_guard_reason = ""
        self._advance_turn_phase(
            session, state.turn_state, TurnPhase.CONTINUE,
            reason="worker_guard_handback",
        )
        return _LoopDirective.WORKER_GUARD_HAND_BACK

    state.execution_guard_halted = True
    if state.execution_guard_reason == "emergency_tool_call_limit":
        state.final_text = (
            "本轮已触发异常执行保护：工具调用量达到灾难级安全上限。"
            "已停止继续调用工具，并保留当前已经完成的工作记录。"
        )
    else:
        state.final_text = (
            "检测到工具调用在重新规划后仍持续重复、没有产生新进展，"
            "本轮已停止继续调用工具。当前已完成的工作记录已保留。"
        )
    with session.state_lock:
        append_message(session, {"role": "assistant", "content": state.final_text})
    self._runtime_event(
        "execution.guard.stopped",
        session,
        data={
            "reason": state.execution_guard_reason,
            "tool_calls_seen": state.execution_guard.tool_calls_seen,
            "step": state.step,
            "role": round_ctx.role,
        },
    )
    self._advance_turn_phase(
        session, state.turn_state, TurnPhase.CONTINUE,
        reason="execution_guard_stopped",
    )
    return _LoopDirective.STOP
