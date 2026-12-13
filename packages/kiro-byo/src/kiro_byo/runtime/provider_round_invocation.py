"""Provider-facing round invocation and context budget projection.

The turn runner decides retry/cancellation/tool orchestration. This mixin
only builds a single provider request and records its round lifecycle.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from ..cardinal.system import CardinalSystem
from ..host.crew_context_probe import crew_section_flags
from ..host.crew_session_options import options_for
from ..models.deployment_binding import execution_binding
from .mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME, NATIVE_TOOL_CATALOGUE
from ..providers.admission import is_utility_round, provider_admission, UTILITY_SLOTS, QuotaGroup, admitted_dispatch, LocalAdmissionInterrupted
from ..providers.base import ProviderError, ProviderInterrupted
from ..diagnostics.runtime_observations import round_observation_fields, confirmed_host_role
from ..session.session_events import append_lifecycle
from .turn_state import RoundOutcome, RoundDisposition
from .turn_loop_types import _ProviderRoundOutcome
from ..session.tool_transcript_repair import repair_tool_result_gaps


def steer_owns_interruption(session: Any) -> bool:
    """True when a queued steer, never a cancel, caused this interruption.

    A steer deliberately abandons the in-flight round locally so the turn can
    resume with the queued guidance. That is different from an unrequested
    upstream disconnect, which must remain fail-closed. ``steer_restart_pending``
    covers a retract that cleared the event after the adapter had already seen
    it; ``steer_queue`` keeps the check honest if the event was cleared early.
    """
    if session.cancel_event.is_set():
        return False
    return bool(
        session.steer_event.is_set()
        or getattr(session, "steer_restart_pending", False)
        or getattr(session, "steer_queue", ())
    )


class ProviderInvocationMixin:
    def _publish_round_context_usage(self, session: Any, role: str, model: Any, usage: Any) -> None:
        """Only the active lead's provider-reported occupancy drives Crew.

        Worker/reviewer costs remain in their ordinary per-round receipts.
        Missing limits or counters do not fabricate a meter reading.
        """
        window = getattr(model, "context_window", None)
        used = usage.input_tokens + usage.output_tokens
        if role == "lead" and usage.input_tokens > 0 and used > 0:
            size = CardinalSystem.effective_context_window(window, CardinalSystem.configured_context_limit())
            if size:
                self.emit_usage_update(session.session_id, used=used, size=size)

    def _fit_provider_context(self, session: Any, messages: list[dict[str, Any]],
                              tools: list[dict[str, Any]], model: Any, active_from: int) -> list[dict[str, Any]]:
        model_window = getattr(model, "context_window", None)
        window = CardinalSystem.effective_context_window(model_window, CardinalSystem.configured_context_limit())
        projection = CardinalSystem.fit_context(
            messages, tools, context_window=window, max_output_tokens=getattr(model, "max_output_tokens", None),
            active_from=min(len(messages), max(0, active_from)),
            retain_crew_session_context=True,
        ) if window else None
        projected = projection.messages if projection is not None else messages
        # Older ContextProjection builds lack active_clipped; never assume it.
        active_clipped = getattr(projection, "active_clipped", 0)
        # A missing memory marker is itself useful diagnosis. Record it even
        # when Crew sent NO recognizable memory envelope, so that an absent
        # host injection can be distinguished from our budget dropping it.
        # Markers are NOT host authentication and cannot grant tool access.
        before_markers = crew_section_flags(messages)
        after_markers = before_markers.copy() if projected is messages else crew_section_flags(projected)
        incoming_memory = bool(before_markers['memory'] or before_markers['user_profile'])
        projected_memory = bool(after_markers['memory'] or after_markers['user_profile'])
        if projected_memory:
            memory_delivery = 'observed_in_provider_input'
        elif incoming_memory:
            memory_delivery = 'absent_after_context_budget'
        else:
            memory_delivery = 'not_observed_in_acp_transcript'
        self._runtime_event('context.crew_delivery', session, data={
            'observed': before_markers,
            'sent_to_provider_projection': after_markers,
            'memory_delivery': memory_delivery,
            'missing_after_budget': [k for k in before_markers if before_markers[k] and not after_markers[k]],
            'non_authoritative_marker_probe': True,
            'raw_text_recorded': False,
            'context_window': window,
            'model_context_window': model_window,
            'estimate_before': projection.before if projection else None,
            'estimate_after': projection.after if projection else None,
            # Mutually exclusive local estimates from the same budget pass.
            # Crew envelopes in user-role messages stay in their history/active
            # bucket; these are not upstream token receipts or billing fields.
            'estimate_breakdown_before': projection.before_breakdown if projection else None,
            'estimate_breakdown_after': projection.after_breakdown if projection else None,
            'input_budget': projection.input_budget if projection else None,
            'omitted_messages': projection.omitted if projection else 0,
            'clipped_tool_results': projection.clipped_tools if projection else 0,
            'active_turn_clipped_tool_results': active_clipped,
            'estimate_kind': 'local_heuristic' if projection else 'unknown',
        })
        if projection is not None and projection.before != projection.after:
            self._runtime_event("context.budget.applied", session, data={
                "before": projection.before, "after": projection.after, "budget": projection.input_budget,
                "omitted_messages": projection.omitted, "clipped_tool_results": projection.clipped_tools,
                "active_turn_clipped_tool_results": active_clipped,
            })
        return projected

    def _invoke_provider_round_impl(
        self,
        session: Any,
        *,
        step: int,
        round_role: str,
        round_stage: str,
        round_provider: Any,
        round_model: Any,
        round_effort: str,
        round_thinking: str,
        round_reasoning_signals: Any,
        tools: list[dict[str, Any]],
        runtime_mode_context: str,
        pending_replan_notice: str,
        on_text: Any,
        on_reasoning: Any,
        history_start: int | None = None,
    ) -> _ProviderRoundOutcome:
        """Execute exactly one model/provider round.

        The turn engine owns *when* another round is needed.  This helper owns
        only the provider-facing request construction, invocation and the
        provider-round lifecycle/diagnostic events.  It deliberately lets
        ProviderError/ProviderInterrupted escape so fallback, steering and
        cancellation remain turn-level decisions rather than transport policy.
        """
        # Tool order is the caller's visibility order and is passed through
        # unchanged. The ACP surface (and its tests) treats it as stable input,
        # and the active catalogue is already built in a deterministic order.
        model_accepts_tools = getattr(round_model, "tool_use", None) is not False
        offered_tool_names = {str((tool.get("function") or {}).get("name") or "") for tool in tools}
        if model_accepts_tools:
            from ..cardinal.specialist_receipt_contracts import capability_execution_context
            context = capability_execution_context(tools)
            if context:
                runtime_mode_context += "\n" + context
        visibility = getattr(session, "specialist_visibility", {})
        if round_role == "lead":
            from ..cardinal.specialist_receipt_contracts import SPECIALIST_TOOLS
            requested = set(visibility.get("requested", ()))
            offered = requested & offered_tool_names if model_accepts_tools else set()
            if step == 1:
                self._runtime_event("specialist.visibility", session, data={
                    **visibility, "offered": sorted(offered),
                    "offered_specialists": sorted(SPECIALIST_TOOLS & offered_tool_names) if model_accepts_tools else [],
                    "exposure_policy": "qualified_default_visible",
                    "model_accepts_tools": model_accepts_tools,
                    "provider_id": round_provider.id, "model": round_model.model_id,
                })
            if requested and not offered:
                runtime_mode_context += (
                    "\nA specialist model operation is requested, but the matching BYO tool is not "
                    "in the current callable tool definitions. Check the BYO specialist catalogue if available; "
                    "if it is unavailable, explain the limitation or clarify the requested capability. "
                    "Do not substitute shell, OS tools, package installs, or scripts without user agreement.\n"
                )
        with session.state_lock:
            cardinal_system = self._cardinal()
            policy = options_for(session)
            projected_messages = cardinal_system.project_messages(cardinal_system.snapshot(session).messages, policy)
            # Recognition is a context-usability hint only, never evidence
            # that an ACP prompt came from Crew or that a tool is authorized.
            memory_marks = crew_section_flags(projected_messages)
            deferred_tool_search = model_accepts_tools and DEFERRED_TOOL_SEARCH_NAME in offered_tool_names
            crew_instructions = ()
            if (policy.crew_managed and policy.confirmed and model_accepts_tools
                    and hasattr(session.mcp, "crew_server_instructions")):
                crew_instructions = session.mcp.crew_server_instructions(
                    allowed=lambda binding: self._mcp_visible_to_agent(session, binding)
                    and (binding.public_name in offered_tool_names or deferred_tool_search)
                )
            crew_memory_tools = tuple(sorted({
                binding.tool_name for name in offered_tool_names
                if (binding := getattr(session.mcp, "bindings", {}).get(name)) is not None
                and binding.server_name == "kirocrew-core"
                and binding.tool_name in {"memory_recall", "learn_add", "learn_list", "learn_update", "learn_remove", "pinned_memory"}
                and (not hasattr(session.mcp, "is_live_binding") or session.mcp.is_live_binding(name))
                and self._mcp_visible_to_agent(session, binding)
            })) if policy.allows_memory and model_accepts_tools and session.mcp is not None else ()
            wire_history = self._messages_for_provider(projected_messages, round_provider, round_model)
            history_wire_start = min(len(projected_messages), max(0, history_start or 0))
            # A repaired historical tool group may insert rows before the new
            # user message. The durable index is not a wire-projection index.
            # Only rebase at a user boundary (or end of transcript), where the
            # replay repair necessarily closes any pending tool group. Keep the
            # conservative old boundary for unusual mid-group callers.
            if (history_wire_start and len(wire_history) != len(projected_messages)
                    and (history_wire_start == len(projected_messages)
                         or projected_messages[history_wire_start].get("role") == "user")):
                history_wire_start = len(repair_tool_result_gaps(projected_messages[:history_wire_start]))
            provider_messages = [
                *([{"role": "system", "content": session.agent.prompt}] if session.agent.prompt else []),
                self._runtime_system_message(
                    round_provider,
                    round_model,
                    round_effort,
                    thinking_mode=round_thinking,
                    deferred_tool_search=deferred_tool_search,
                    mcp_server_names=(
                        ((NATIVE_TOOL_CATALOGUE,) if getattr(session, "active_native_specialists", None) is not None else ())
                        + tuple(session.mcp.servers if session.mcp is not None else ())
                    ) if model_accepts_tools else (),
                    native_tool_names=tuple(
                        sorted({spec.name for spec in session.native.specs()} & offered_tool_names)
                    ) if session.native is not None and model_accepts_tools else (),
                    mode_context=runtime_mode_context,
                    reasoning_language_context=str(
                        getattr(session, "language_instruction", "") or ""
                    ),
                    crew_browser_available=any(
                        str((tool.get("function") or {}).get("name") or "")
                        == "mcp__kirocrew-core__browser"
                        for tool in tools
                    ),
                    crew_memory_reference=policy.allows_memory and bool(
                        memory_marks['user_profile'] or memory_marks['memory']
                    ),
                    crew_memory_available="memory_recall" in crew_memory_tools,
                    crew_memory_tools=crew_memory_tools,
                    crew_skill_available=model_accepts_tools and any(
                        (skill_binding := getattr(session.mcp, "bindings", {}).get(name)) is not None
                        and skill_binding.server_name == "kirocrew-core"
                        and skill_binding.tool_name == "skill_search"
                        for name in offered_tool_names
                    ),
                    crew_instructions=crew_instructions,
                ),
                *wire_history,
            ]
            # Replay repair may insert missing tool results, so the transcript's
            # original length cannot be used to infer the system-prefix offset.
            prefix_count = 2 if session.agent.prompt else 1
            prefix_count += self._insert_handoff_notice(provider_messages, prefix_count, session, round_provider, round_model, round_role)
            if round_role == "worker":
                provider_messages.insert(
                    prefix_count,
                    {
                        "role": "system",
                        "content": (
                            "Kiro BYO isolated worker: you are a read-only teammate of the lead model. "
                            "Continue ONLY the information gathering the lead started (reading, "
                            "searching, fetching) with the tools available to you. Do not plan "
                            "changes and do not answer the user. When you have gathered what the "
                            "lead needs, stop calling tools and reply with a concise factual "
                            "summary of your findings for the lead."
                        ),
                    },
                )
                prefix_count += 1

        if pending_replan_notice:
            # Trailing placement keeps the system prompt and wire history
            # byte-identical across replans only for adapters that send system
            # rows in place. Adapters that hoist system messages into a
            # top-level field (Responses ``instructions``, Anthropic
            # ``system``) rebuild that block, so only the conversation prefix
            # stays cacheable there. The append index is >= active_from
            # (= prefix_count + history_wire_start), so the context budget
            # still pins this notice as active-round content.
            provider_messages.append({"role": "system", "content": pending_replan_notice})
            self._runtime_event("context.notice.trailing", session, data={
                "step": step,
                "role": round_role,
                "chars": len(pending_replan_notice),
                "placement": "after_history",
            })

        provider_messages = self._fit_provider_context(
            session, provider_messages, tools, round_model,
            prefix_count + history_wire_start,
        )

        # Capture the actual deployment once, before dispatch; all observations
        # of this round must describe the same connection revision.
        binding = execution_binding(round_provider, round_model)
        def observe_admission(status: str, wait_ms: float) -> None:
            self._runtime_event("provider.admission.utility", session, data={
                "step": step, "role": round_role, "provider_id": round_provider.id,
                "model": round_model.model_id, "deployment_binding": binding,
                "status": status, "local_queue_ms": round(wait_ms, 2),
                "local_slot_limit": UTILITY_SLOTS, "scope": "configured_connection",
            })

        utility = is_utility_round(session, role=round_role, tools=tools)
        workload = str(getattr(session, "active_workload", "") or "chat")
        host_role = confirmed_host_role(session)
        def observe_group(status: str, wait_ms: float, group: QuotaGroup | None) -> None:
            self._runtime_event("provider.admission.group", session, data={
                "step": step, "role": round_role, "provider_id": round_provider.id,
                "model": round_model.model_id, "deployment_binding": binding,
                "status": status, "local_queue_ms": round(wait_ms, 2),
                "scope": "explicit_quota_group", "utility": utility,
                "local_slot_limit": group.max_in_flight if group else None,
                "foreground_reserved": group.foreground_reserved if group else None,
            })

        with provider_admission(
            round_provider, utility=utility,
            interrupt=lambda: self._interrupt_requested(session), observe_utility=observe_admission,
            observe_group=observe_group,
        ) as admission:
            append_lifecycle(
                session,
                "model/invoke",
                {
                    "step": step,
                    "role": round_role,
                    "stage": round_stage,
                    "provider_id": round_provider.id,
                    "model": round_model.model_id,
                    "deployment_binding": binding,
                    "thinking_mode": round_thinking or "default",
                    "effort": round_effort or "default",
                },
            )
            self._runtime_event(
                "provider.round.started",
                session,
                data={
                    "step": step,
                    "role": round_role,
                    "provider_id": round_provider.id,
                    "model": round_model.model_id,
                    "deployment_binding": binding,
                    "message_count": len(provider_messages),
                    "local_queue_ms": round(admission.wait_ms, 2) if admission else 0.0,
                    "admission_scope": admission.scope if admission else "no_local_group_limit",
                    "tool_count": len(tools),
                    "effort": round_effort or "default",
                    "thinking_mode": round_thinking or "default",
                    "reasoning_stage": round_stage,
                    "reasoning_complexity": round(
                        float(getattr(round_reasoning_signals, "complexity", 0.0) or 0.0), 4
                    ),
                },
                content={"messages": provider_messages, "tools": tools},
            )
            # Recheck after lifecycle/trace writes and before adapter dispatch.
            if self._interrupt_requested(session):
                if admission is not None and admission.scope == "explicit_quota_group":
                    self._runtime_event("provider.admission.cancelled_before_dispatch", session, data={
                        "scope": admission.scope, "local_queue_ms": round(admission.wait_ms, 2),
                        "provider_id": round_provider.id, "model": round_model.model_id,
                    })
                elif admission is not None:
                    observe_admission("cancelled_before_dispatch", admission.wait_ms)
                raise LocalAdmissionInterrupted(admission.wait_ms if admission else 0.0)
            # Attach transient media after the trace/persistence projection.
            from .mcp_result_media import consume_images
            provider_messages = consume_images(session, provider_messages, round_provider, round_model, round_role, tools)
            wire_effort = self._reasoning_wire_value(round_model, round_thinking, round_effort)
            started = time.perf_counter()
            from ..diagnostics.utility_purpose import utility_output_budget
            wire_provider, wire_model, utility_cap = utility_output_budget(
                session, round_provider, round_model, round_thinking, wire_effort,
                role=round_role, tools=tools,
            )
            if utility:
                # Background utility rounds stay inside Crew's 45s cancel budget:
                # a 15s socket-idle bound on the first attempt leaves room for one
                # 12s retry (15s queue + 15s + 12s = 42s < 45s), so a hung upstream
                # is retried to completion rather than recorded as a failure.
                # Socket idle bound, not a guaranteed wall-clock deadline.
                from dataclasses import replace
                wire_provider = replace(wire_provider, timeout_seconds=min(wire_provider.timeout_seconds, 15.0))
            if utility_cap:
                self._runtime_event("provider.utility.output_budget", session, data={
                    "purpose": session.active_utility_purpose, "max_output_tokens": utility_cap,
                    "provider_id": round_provider.id, "model": round_model.model_id,
                })
            round_receipt = uuid.uuid4().hex
            if getattr(session, "active_turn_id", "") or getattr(session, "active_run_id", ""):
                self._checkpoint_durable_run(session, "provider_round_admitted",
                    data={"round_id": round_receipt}, critical=True)
            else:
                round_receipt = ""
            emitted = False
            call_on_text, call_on_reasoning = on_text, on_reasoning
            if utility:
                def call_on_text(text):
                    nonlocal emitted
                    emitted = True
                    return on_text(text)
                if on_reasoning is not None:
                    def call_on_reasoning(text):
                        nonlocal emitted
                        emitted = True
                        return on_reasoning(text)
            from ..host.crew_workload import commercial_turn_purpose
            def attempt(wp):
                with admitted_dispatch(wp, purpose=commercial_turn_purpose(session, role=round_role, workload=workload)):
                    return self._provider_completion(
                        wp,
                        round_model.model_id,
                        provider_messages,
                        call_on_text,
                        on_reasoning=call_on_reasoning,
                        reasoning_effort=wire_effort or None,
                        thinking_mode=round_thinking,
                        model_spec=wire_model,
                        cache_key=(
                            session.session_id
                            if round_role == "lead"
                            else f"{session.session_id}:relay"
                        ),
                        tools=tools,
                        should_interrupt=lambda: self._interrupt_requested(session),
                        context_prepared=True,
                    )
            def settle_error(exc):
                outcome_unknown = getattr(exc, "outcome_unknown", False)
                # A steer deliberately abandons an admitted round so the turn can
                # resume with the queued guidance. Leaving that round unsettled
                # would block admission of every following round, so settle it
                # with the only main-scope terminal value. This records local
                # abandonment; it makes no claim that the sent request was unsent
                # or unbilled (the request may already have executed upstream).
                steer_abandoned = (
                    isinstance(exc, ProviderInterrupted)
                    and outcome_unknown
                    and steer_owns_interruption(session)
                )
                if round_receipt and (steer_abandoned or not outcome_unknown):
                    self._checkpoint_durable_run(session, "provider_round_settled",
                        data={"round_id": round_receipt, "result": "rejected_or_unsent"}, critical=True)
                # Timing covers the adapter call, not context projection or queueing.
                # Entering an adapter is not proof an HTTP request reached upstream.
                exc.round_observation = round_observation_fields(
                    binding=binding, workload=workload,
                    entered=getattr(exc, "category", "") != "local_capacity",
                    elapsed_ms=(time.perf_counter() - started) * 1000.0,
                    queue_ms=getattr(exc, "local_queue_ms", admission.wait_ms if admission else 0.0),
                    host_role=host_role,
                )
            try:
                turn = attempt(wire_provider)
            except ProviderError as exc:
                # Background utility rounds are zero-tool, read-only generation.
                # If nothing was emitted yet and the host has not cancelled, give
                # a hung or transiently failing upstream one more chance with a
                # tighter idle bound so the task completes inside Crew's 45s
                # budget instead of being recorded as a failure. Cancel/steer,
                # local admission, and outcome-unknown errors are never retried.
                retryable = (
                    utility and not emitted
                    and not isinstance(exc, ProviderInterrupted)
                    and getattr(exc, "category", "") not in ("local_capacity", "control")
                    and not getattr(exc, "outcome_unknown", False)
                    and not self._interrupt_requested(session)
                )
                if not retryable:
                    settle_error(exc)
                    raise
                from dataclasses import replace as _replace
                retry_provider = _replace(wire_provider, timeout_seconds=min(wire_provider.timeout_seconds, 12.0))
                self._runtime_event("provider.utility.retry", session, data={
                    "provider_id": round_provider.id, "model": round_model.model_id,
                    "first_error_category": getattr(exc, "category", ""),
                })
                started = time.perf_counter()
                try:
                    turn = attempt(retry_provider)
                except ProviderError as exc2:
                    settle_error(exc2)
                    raise
            if round_receipt:
                self._checkpoint_durable_run(session, "provider_round_settled",
                    data={"round_id": round_receipt, "result": "response"}, critical=True)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
        append_lifecycle(
            session,
            "model/result",
            {
                "step": step,
                "role": round_role,
                "provider_id": round_provider.id,
                "requested_model": round_model.model_id,
                "deployment_binding": binding,
                "served_model": turn.served_model or round_model.model_id,
                "tool_calls": len(turn.tool_calls),
                "input_tokens": turn.usage.input_tokens,
                "output_tokens": turn.usage.output_tokens,
            },
        )
        self._runtime_event(
            "provider.round.completed",
            session,
            data={
                "step": step,
                "role": round_role,
                "provider_id": round_provider.id,
                "requested_model": round_model.model_id,
                "deployment_binding": binding,
                "served_model": turn.served_model or round_model.model_id,
                "tool_calls": len(turn.tool_calls),
                "input_tokens": turn.usage.input_tokens,
                "output_tokens": turn.usage.output_tokens,
                "cached_tokens": turn.usage.cached_tokens,
                "cache_write_tokens": turn.usage.cache_write_tokens,
                "cached_tokens_reported": turn.usage.cached_tokens_reported,
                "cache_write_tokens_reported": turn.usage.cache_write_tokens_reported,
                "reasoning_tokens": turn.usage.reasoning_tokens,
                "reasoning_tokens_reported": turn.usage.reasoning_tokens_reported,
                # Record the resolved request controls on the existing terminal
                # event. No start/end join, new event, or extra disk write.
                "thinking_mode": round_thinking or "default",
                "effort": wire_effort or "default",
                "reasoning_stage": round_stage,
                "task_profile": getattr(round_reasoning_signals, "task_profile", ""),
                "route_input_tokens": getattr(round_reasoning_signals, "estimated_input_tokens", None),
                **round_observation_fields(binding=binding, workload=workload, entered=True,
                                           elapsed_ms=elapsed_ms,
                                           queue_ms=admission.wait_ms if admission else 0.0, host_role=host_role),
            },
            content={
                "text": turn.text,
                "tool_calls": [
                    {
                        "id": call.call_id,
                        "name": call.name,
                        "arguments": call.arguments_text,
                    }
                    for call in turn.tool_calls
                ],
                "provider_context": turn.provider_context,
            },
        )
        self._publish_round_context_usage(session, round_role, round_model, turn.usage)
        control = RoundOutcome(
            disposition=RoundDisposition.TOOLS if turn.tool_calls else RoundDisposition.FINAL,
            provider_id=str(round_provider.id),
            model_id=str(round_model.model_id),
            served_model_id=str(turn.served_model or round_model.model_id),
            text=str(turn.text or ""),
            tool_call_count=len(turn.tool_calls),
        )
        return _ProviderRoundOutcome(turn=turn, elapsed_ms=elapsed_ms, control=control)
