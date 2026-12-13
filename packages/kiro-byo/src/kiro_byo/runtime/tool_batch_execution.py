"""Tool batch execution and runaway-guard observation for one turn.

This leaf owns a *single* batch after the Turn Engine has durably admitted
it. It neither grants tool permission nor commits the Crew ticket state.
Admission and durable receipts remain the Turn Engine's responsibility;
individual dispatch stays behind the existing native/MCP permission gates.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from .tool_dispatch_ports import ToolDispatchPorts, tool_dispatch_ports

from .execution_guard import ExecutionGuard
from .tool_effect_policy import tool_call_effect
from ..host.crew_session_options import options_for
from .mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME
from ..session.session_events import append_lifecycle
from .turn_loop_types import _ToolBatchOutcome


@dataclass(frozen=True)
class ToolBatchPorts:
    dispatch: ToolDispatchPorts
    effect_class: Callable[..., Any]
    runtime_event: Callable[..., Any]
    append_result: Callable[..., Any]
    emit_status: Callable[..., Any]
    emit_call: Callable[..., Any]
    observe_guard: Callable[..., Any]

    @classmethod
    def bind(cls, host: Any) -> ToolBatchPorts:
        return cls(
            dispatch=tool_dispatch_ports(host),
            effect_class=lambda *a, **kw: host._tool_effect_class(*a, **kw),
            runtime_event=lambda *a, **kw: host._runtime_event(*a, **kw),
            append_result=lambda *a, **kw: host._append_tool_result(*a, **kw),
            emit_status=lambda *a, **kw: host._emit_tool_status(*a, **kw),
            emit_call=lambda *a, **kw: host._emit_tool_call(*a, **kw),
            observe_guard=lambda *a, **kw: host._observe_tool_execution_guard(*a, **kw),
        )


def execute_tool_batch(
    ports: ToolBatchPorts,
    session: Any,
    *,
    tool_calls: tuple[Any, ...] | list[Any],
    round_role: str,
    round_provider: Any,
    round_model: Any,
    step: int,
    execution_guard: ExecutionGuard,
    provider_rounds_total: int,
) -> _ToolBatchOutcome:
    """Execute one model-emitted tool batch without deciding turn control flow."""
    for call in tool_calls:
        effect_class = tool_call_effect(session, call, ports.effect_class)
        append_lifecycle(
            session,
            "tool/call",
            {
                "call_id": call.call_id,
                "name": call.name,
                "role": round_role,
                "provider_id": round_provider.id,
                "model": round_model.model_id,
                "arguments_chars": len(call.arguments_text or ""),
                "effect_class": effect_class,
            },
        )
        ports.runtime_event(
            "tool.effect.classified",
            session,
            data={
                "call_id": call.call_id,
                "tool": call.name,
                "role": round_role,
                "effect_class": effect_class,
            },
        )

    steered_during_tools = False
    guard_replan_requested = False
    guard_stop_requested = False
    guard_reason = ""
    pending_replan_notice = ""
    tool_ms = 0.0
    mcp_wait_ms = 0.0
    native_calls = 0
    tool_search_calls = 0
    tool_search_loaded = 0
    batch_call_ids: set[str] = set()
    novel_actions = 0

    def batch_outcome(*, cancelled: bool, uncertain: bool = False) -> _ToolBatchOutcome:
        # One counter projection for cancellation and successful completion.
        # Neither path may silently lose a partially dispatched batch.
        return _ToolBatchOutcome(
            cancelled=cancelled,
            uncertain=uncertain,
            steered=steered_during_tools,
            replan_requested=guard_replan_requested,
            stop_requested=guard_stop_requested,
            guard_reason=guard_reason,
            pending_replan_notice=pending_replan_notice,
            novel_actions=bool(tool_calls) and novel_actions == len(tool_calls),
            tool_ms=tool_ms,
            mcp_wait_ms=mcp_wait_ms,
            native_calls=native_calls,
            tool_search_calls=tool_search_calls,
            tool_search_loaded=tool_search_loaded,
        )

    for call in tool_calls:
        if session.cancel_event.is_set():
            return batch_outcome(cancelled=True)

        if guard_stop_requested:
            # Deliberately NOT observed by the execution guard: the guard
            # already halted this batch, and feeding a fixed skip-text back
            # would produce a constant signature (name+args+sha256(text))
            # that could be misread as fresh stagnation. Skips are not model
            # progress and must stay out of the stagnation window.
            ports.append_result(
                session,
                call.call_id,
                "Skipped because the execution guard stopped repeated/unbounded tool work.",
            )
            continue
        if guard_replan_requested:
            # Deliberately NOT observed (see guard_stop_requested above):
            # a re-plan was requested, the rest of the batch is skipped, and
            # a constant skip-text signature must not pollute the guard.
            ports.append_result(
                session,
                call.call_id,
                "Skipped because the execution guard requested a re-plan before more tool work.",
            )
            continue

        if steered_during_tools or session.steer_event.is_set():
            steered_during_tools = True
            # Deliberately NOT observed: this is a USER steering event, not
            # model stagnation. Counting it would charge user control
            # against the guard's repetition window and could falsely halt.
            ports.append_result(
                session,
                call.call_id,
                "Skipped before execution because user steering changed the task.",
            )
            continue

        # Reject reused ids across the *whole active turn*, even when a
        # provider repeats an old call in a later round after a model
        # fallback. Never claim cross-restart exactly-once side effects.
        if (call.call_id in batch_call_ids
                or not execution_guard.claim_tool_call(round_role, call.call_id)):
            skipped = "Error: duplicate tool-call id in this turn; execution skipped."
            ports.emit_status(session, call.call_id, status="refused", text=skipped)
            ports.runtime_event(
                "tool.dispatch.blocked", session,
                data={"kind": "batch", "call_id": call.call_id,
                      "tool": call.name, "reason": "duplicate_call_id"},
            )
            ports.append_result(session, call.call_id, skipped)
            continue
        batch_call_ids.add(call.call_id)
        try:
            arguments = call.validated_arguments()
        except (ValueError, TypeError):
            rejected = "Error: tool arguments must be a complete JSON object. No tool was executed."
            ports.emit_call(session, call.call_id, call.name, {})
            ports.emit_status(session, call.call_id, status="failed", text=rejected)
            ports.runtime_event("tool.dispatch.blocked", session, data={
                "call_id": call.call_id, "tool": call.name, "reason": "invalid_arguments",
            })
            ports.append_result(session, call.call_id, rejected)
            continue
        specialist_attempt_index = None
        if session.native is not None and session.native.has_tool(call.name):
            try:
                from ..cardinal.specialist_receipt_contracts import TASK_TO_TOOL
                if session.native.canonical_name(call.name) in frozenset(TASK_TO_TOOL.values()):
                    specialist_attempt_index = execution_guard.begin_specialist_attempt()
            except (AttributeError, ValueError, TypeError):
                # Native dispatch still owns the actual tool. Missing
                # telemetry must never grant or replay a paid operation.
                pass
        if call.name == DEFERRED_TOOL_SEARCH_NAME:
            tool_search_calls += 1
            result_text, waited_ms, newly_loaded = ports.dispatch.search(session, arguments)
            mcp_wait_ms += waited_ms
            tool_search_loaded += newly_loaded
            # Discovery may wait on a live Crew catalogue. A control
            # event arriving during the final search still belongs to this
            # batch, not to the next provider round.
            if session.cancel_event.is_set():
                return batch_outcome(cancelled=True)
            if session.steer_event.is_set():
                steered_during_tools = True
                ports.append_result(
                    session, call.call_id,
                    "Interrupted during tool discovery because user steering changed the task.",
                )
                continue
            outcome = "ok"
        else:
            if session.native is not None and session.native.has_tool(call.name):
                native_calls += 1
                canonical = session.native.canonical_name(call.name)
                arguments = execution_guard.pin_specialist_input(canonical, arguments)
                result_text, elapsed_ms, outcome = ports.dispatch.native(session, call, arguments)
                if not outcome and not session.cancel_event.is_set() and not session.steer_event.is_set():
                    execution_guard.remember_specialist_artifact(canonical, arguments, result_text)
            else:
                result_text, elapsed_ms, outcome = ports.dispatch.mcp(session, call, arguments)
            tool_ms += elapsed_ms
            # Stage 4: the existing Crew-gated specialist call is observed
            # after dispatch. Record fixed enums only: no prompts, paths,
            # audio, provider replies, credentials, or new execution layer.
            if (options_for(session).allows_learning and session.native is not None
                    and session.native.has_tool(call.name)):
                # An already-authorized paid tool must NEVER be replayed or
                # marked failed because optional telemetry cannot be written.
                try:
                    from ..specialist_tool_evidence import specialist_tool_observations
                    observations = specialist_tool_observations(
                        session.native.canonical_name(call.name), result_text,
                        interrupt=outcome, arguments=arguments,
                    )
                    if specialist_attempt_index is not None:
                        execution_guard.complete_specialist_attempt(specialist_attempt_index, observations)
                    if observations:
                        from ..models.deployment_binding import execution_binding
                        binding = execution_binding(round_provider, round_model)
                        for observation in observations:
                            ports.runtime_event(
                                "tool.specialist.observed", session,
                                data={"provider_id": round_provider.id,
                                      "model": round_model.model_id,
                                      "deployment_binding": binding,
                                      **observation},
                            )
                except Exception:
                    # Metadata is best-effort; never change the tool outcome.
                    pass
            if outcome == "cancelled":
                return batch_outcome(cancelled=True)
        from .mcp_result_media import stage_images
        result_text = stage_images(session, call.call_id, result_text, round_provider, round_model, round_role)
        ports.append_result(session, call.call_id, result_text)
        if outcome == "uncertain":
            # The remote operation was attempted, but its result is not
            # confirmed. No remaining calls or new inference may replay it.
            return batch_outcome(cancelled=False, uncertain=True)
        decision, notice, reason = ports.observe_guard(
            session,
            execution_guard,
            round_role=round_role,
            call=call,
            arguments=arguments,
            result_text=result_text,
            step=step,
            provider_rounds_total=provider_rounds_total,
        )
        # Novelty is not proof of tool success or task completion. It is
        # only a conservative relaxation signal after actual dispatch.
        if (decision.action == "continue" and decision.repeated_count == 1
                and not decision.cycle_length and not outcome
                and isinstance(result_text, str) and not result_text.startswith("Error:")):
            novel_actions += 1
        pending_replan_notice = notice or pending_replan_notice
        guard_reason = reason or guard_reason
        guard_replan_requested = guard_replan_requested or decision.action == "warn"
        guard_stop_requested = guard_stop_requested or decision.action == "halt"
        if outcome == "steered":
            steered_during_tools = True

    return batch_outcome(cancelled=False)


class ToolBatchExecutionMixin:
    def _observe_tool_execution_guard(
        self,
        session: Any,
        execution_guard: ExecutionGuard,
        *,
        round_role: str,
        call: Any,
        arguments: Any,
        result_text: str,
        step: int,
        provider_rounds_total: int,
    ) -> tuple[Any, str, str]:
        """Observe one tool result and return decision + optional notices."""
        # A display-only description must not make repeated native executions
        # look like new work to the runaway/stagnation guard. MCP tools may
        # legitimately define their own "description" executable argument.
        signature_args = arguments
        if (isinstance(arguments, dict) and session.native is not None
                and session.native.has_tool(getattr(call, "name", ""))):
            signature_args = {key: value for key, value in arguments.items() if key != "description"}
        decision = execution_guard.observe(
            f"{round_role}:{getattr(call, 'name', '')}", signature_args, result_text
        )
        pending_replan_notice = ""
        execution_guard_reason = ""
        if decision.adaptive_threshold_reached:
            self._runtime_event(
                "execution.guard.adaptive_threshold",
                session,
                data={
                    "tool_calls_seen": decision.tool_calls_seen,
                    "step": step,
                    "attempt": provider_rounds_total,
                    "role": round_role,
                },
            )
        if decision.action == "warn":
            pending_replan_notice = (
                "Execution guard: recent tool actions are repeating without new "
                "information. Re-evaluate the plan before using another tool. "
                "Do not repeat the same call/result cycle; either take a different "
                "productive action or conclude/hand back with what is already known."
            )
        elif decision.action == "halt":
            execution_guard_reason = decision.reason
        if decision.action in {"warn", "halt"}:
            self._runtime_event(
                "execution.guard.replan_requested" if decision.action == "warn"
                else "execution.guard.halt_requested",
                session,
                data={
                    "reason": decision.reason,
                    "tool_calls_seen": decision.tool_calls_seen,
                    "repeated_count": decision.repeated_count,
                    "cycle_length": decision.cycle_length,
                    "step": step,
                    "role": round_role,
                    "tool": getattr(call, "name", ""),
                },
            )
        return decision, pending_replan_notice, execution_guard_reason

    def _execute_tool_batch_impl(
        self,
        session: Any,
        *,
        tool_calls: tuple[Any, ...] | list[Any],
        round_role: str,
        round_provider: Any,
        round_model: Any,
        step: int,
        execution_guard: ExecutionGuard,
        provider_rounds_total: int,
    ) -> _ToolBatchOutcome:
        """Compatibility adapter for the protocol-independent batch driver."""
        return execute_tool_batch(
            ToolBatchPorts.bind(self), session, tool_calls=tool_calls,
            round_role=round_role, round_provider=round_provider, round_model=round_model,
            step=step, execution_guard=execution_guard,
            provider_rounds_total=provider_rounds_total,
        )
