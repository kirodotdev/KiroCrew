"""Pure projection of a provider turn into a diagnostic telemetry record.

This module has no ACP transport, permission, session persistence, or tool
execution responsibilities. It does not mutate the run/turn state.
"""

from __future__ import annotations

from typing import Any, Callable

from ..policy_packs import execution_policy_sha256
from ..diagnostics.telemetry import (
    TurnTelemetry, estimate_tool_schema_tokens, usage_meta_payload,
)
from ..diagnostics.resource_attribution import attribute_session
from ..diagnostics.utility_purpose import purpose_for_source
from ..cardinal.reasoning_control import concrete_thinking_preference


def route_diagnostics(decision: Any, *, served_provider: str, served_model: str) -> dict:
    from ..cardinal.mode_router import route_diagnostics as project_route

    return project_route(decision, served_provider=served_provider, served_model=served_model)


def _safe_type_policy_digest(decision: Any) -> str:
    """Optional Type provenance must never discard reported Provider usage."""
    if decision is None:
        return ""
    from ..cardinal.mode_router import RouteDecision

    if not isinstance(decision, RouteDecision) or decision.selection_source == "ai_form_decision":
        return ""
    try:
        from ..policy_packs import PolicyDefinition, UserPolicySemantics
        policy = decision.policy_definition
        if not isinstance(policy, PolicyDefinition):
            policy = PolicyDefinition(decision.policy, UserPolicySemantics('', '', '', ''), policy)
        return execution_policy_sha256(decision.pack, policy)
    except Exception:
        # The authoritative Run has already been committed; diagnostics are
        # best-effort and must not swallow its token/cost accounting.
        return ""


def _safe_type_route_diagnostics(decision: Any, *, provider: str, model: str) -> dict | None:
    """A broken auxiliary drawer/diagnostic cannot erase a successful turn."""
    if decision is None:
        return None
    from ..cardinal.mode_router import RouteDecision

    if not isinstance(decision, RouteDecision):
        return None
    if decision.selection_source == "ai_form_decision":
        from ..diagnostics.routing_events import selected_reasoning_plan
        return {"pack": decision.pack, "policy": decision.policy, "policy_label": decision.policy_label,
                "selection_source": decision.selection_source,
                "form_decision": decision.form_decision_audit or {"status": "ai"},
                "selected_model": {"provider_id": decision.provider.id, "model": decision.model.model_id},
                "served_model": {"provider_id": provider, "model": model},
                **selected_reasoning_plan(decision, decision.provider, decision.model)}
    try:
        return route_diagnostics(decision, served_provider=provider, served_model=model)
    except Exception as exc:
        # Metadata only. Do not leak prompt content, runtime locals or URLs.
        return {"status": "projection_failed", "error_type": type(exc).__name__}


def _context_usage(state: Any) -> tuple[int | None, str]:
    """Exact current-prompt occupancy only; cumulative counters never qualify."""
    value = getattr(state, "context_used_tokens", None)
    if type(value) is int and value > 0:
        return value, "runtime_state"
    return None, "unavailable"


def _context_window(model: Any) -> tuple[int | None, str]:
    """Declared model window, optionally capped by the user's context limit.

    An unknown limit or model window stays unknown. No reference window is
    synthesized, because Crew treats ``usage_update.size`` as authoritative.
    """
    declared = getattr(model, "context_window", None)
    if type(declared) is not int or declared <= 0:
        return None, "unavailable"
    try:
        from ..cardinal.cardinal_context import configured_context_limit
        from ..config import effective_context_window
        limit = configured_context_limit()
        window = effective_context_window(declared, limit)
    except Exception:
        # Diagnostics must never turn a completed provider turn into a failure.
        return None, "unavailable"
    if type(window) is not int or window <= 0:
        return None, "unavailable"
    if type(limit) is int and limit < declared:
        return window, "served_model_capped_by_config"
    return window, "served_model_declared"


def _decision_usage(state: Any) -> dict[str, int] | None:
    """Routing-decision call usage, kept separate from provider-round totals.

    Crew's PromptResponse totals include this receipt (it is a real billed call),
    while ``state.input_tokens`` does not. ``None`` means nothing was reported.
    """
    raw = getattr(state, "decision_usage", None)
    if not isinstance(raw, dict):
        return None
    out: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "cached_tokens",
                "cache_write_tokens", "reasoning_tokens"):
        value = raw.get(key)
        if type(value) is int and value > 0:
            out[key] = value
    return out or None


def _tool_token_fields(state: Any, schema_bytes: Any) -> dict[str, Any]:
    """Exact schema bytes plus a labelled estimate; never invent call tokens."""
    estimate = estimate_tool_schema_tokens(schema_bytes)
    call_tokens = getattr(state, "tool_call_tokens", None)
    if type(call_tokens) is not int or call_tokens < 0:
        call_tokens = None
    return {
        "tool_schema_token_estimate": estimate,
        "tool_schema_token_basis": (
            "estimated_bytes_div_4" if estimate is not None else "unavailable"),
        "tool_call_tokens": call_tokens,
        "tool_call_token_basis": (
            "provider_reported" if call_tokens is not None else "unavailable"),
    }


def usage_meta_from_state(state: Any) -> dict[str, Any] | None:
    """Compact ``_meta`` usage projection from live loop state, or None.

    The terminal PromptResponse is built from this same state, so reusing the
    telemetry breakdown keeps the wire payload and the turn ledger in one
    vocabulary. Returns None when the turn reported no usage at all, which
    keeps empty/cancelled-before-invoke responses byte-light.
    """
    receipt = _decision_usage(state)
    used, used_basis = _context_usage(state)
    if not (
        receipt or used
        or int(getattr(state, "input_tokens", 0) or 0)
        or int(getattr(state, "output_tokens", 0) or 0)
        or int(getattr(state, "cached_tokens", 0) or 0)
        or int(getattr(state, "cache_write_tokens", 0) or 0)
        or int(getattr(state, "reasoning_tokens", 0) or 0)
    ):
        return None
    session = getattr(state, "turn_session", None)
    window = int(getattr(state, "context_window_tokens", 0) or 0)
    tool_tokens = _tool_token_fields(state, getattr(state, "tool_schema_bytes", 0))
    turn = TurnTelemetry(
        timestamp=0.0,
        session_id=str(getattr(session, "session_id", "") or ""),
        outcome="",
        requested_model=str(getattr(session, "model", "") or ""),
        provider_id=str(getattr(state, "served_provider_id", "") or ""),
        served_model=str(getattr(state, "served_model_id", "") or ""),
        effort="",
        total_ms=0.0,
        first_visible_ms=0.0,
        upstream_ms=float(getattr(state, "upstream_ms", 0.0) or 0.0),
        tool_ms=float(getattr(state, "tool_ms", 0.0) or 0.0),
        mcp_wait_ms=float(getattr(state, "mcp_wait_ms", 0.0) or 0.0),
        tool_calls=int(getattr(state, "tool_calls_total", 0) or 0),
        native_calls=int(getattr(state, "native_tool_calls_total", 0) or 0),
        tool_search_calls=int(getattr(state, "tool_search_calls_total", 0) or 0),
        active_tools=int(getattr(state, "active_tools_count", 0) or 0),
        tool_schema_bytes=int(getattr(state, "tool_schema_bytes", 0) or 0),
        stream_chunks=int(getattr(state, "stream_chunks", 0) or 0),
        stream_chars=int(getattr(state, "stream_chars", 0) or 0),
        input_tokens=int(getattr(state, "input_tokens", 0) or 0),
        output_tokens=int(getattr(state, "output_tokens", 0) or 0),
        cached_tokens=int(getattr(state, "cached_tokens", 0) or 0),
        cache_write_tokens=int(getattr(state, "cache_write_tokens", 0) or 0),
        reasoning_tokens=int(getattr(state, "reasoning_tokens", 0) or 0),
        cache_observed_input_tokens=getattr(state, "cache_observed_input_tokens", None),
        cache_observed_read_tokens=getattr(state, "cache_observed_read_tokens", None),
        cache_usage_reported=bool(getattr(state, "cache_usage_reported", False)),
        cache_write_usage_reported=bool(getattr(state, "cache_write_usage_reported", False)),
        reasoning_usage_reported=bool(getattr(state, "reasoning_usage_reported", False)),
        decision_usage=receipt,
        context_used_tokens=used,
        context_window_tokens=window if window > 0 else None,
        context_usage_basis=used_basis if used is not None else "",
        context_window_basis="runtime_state" if window > 0 else "unavailable",
        **tool_tokens,
    )
    return usage_meta_payload(turn)


def build_turn_telemetry(
    session: Any, state: Any, *, outcome: str,
    completed_at: float, total_ms: float, first_ms: float,
    routing_decision: Any = None, error_kind: str = "",
    error_category: str = "", error_site: str = "",
    reasoning_summary: Callable[[set[str]], str],
) -> TurnTelemetry:
    """Build a record without committing it to storage."""
    selected_route = None
    if routing_decision is not None:
        selected_route = next((
            row for row in getattr(routing_decision, "candidates", ())
            if row.provider.id == state.served_provider_id
            and row.model.model_id == state.served_model_id
        ), None)
    served_spec = (
        getattr(selected_route, "model", None)
        if selected_route is not None else state.model
    )
    # Snapshot only an exact served identity; never relabel a provider substitution.
    served_name = ""
    if (getattr(served_spec, "provider_id", None) == state.served_provider_id
            and state.served_model_id in (getattr(served_spec, "model_id", None),
                                          getattr(served_spec, "wire_model_id", None))):
        served_name = str(getattr(served_spec, "name", "") or "")[:256]
    provider_name = ""
    if state.served_provider_id and getattr(served_spec, "provider_id", None) == state.served_provider_id:
        provider_name = str(getattr(served_spec, "provider_name", "") or "").strip()[:256]
    source, basis, parent = attribute_session(session)
    route_details = _safe_type_route_diagnostics(routing_decision, provider=state.served_provider_id, model=state.served_model_id)
    if route_details is not None and getattr(state, "dynamic_transitions", None):
        route_details["dynamic_transitions"] = list(state.dynamic_transitions[:17])
    context_used, context_used_basis = _context_usage(state)
    context_window, context_window_basis = _context_window(served_spec)
    tool_tokens = _tool_token_fields(state, getattr(state, "tool_schema_bytes", 0))
    return TurnTelemetry(
        request_source=source, request_source_basis=basis, request_parent_session_id=parent,
        request_utility_purpose=purpose_for_source(getattr(session, "active_utility_purpose", ""), source),
        timestamp=completed_at,
        session_id=session.session_id,
        outcome=outcome,
        requested_model=session.model,
        is_background_role=(str(getattr(getattr(session, "agent", None), "agent_id", "") or "") == "kirocrew-lite"),
        provider_id=state.served_provider_id,
        provider_name=provider_name,
        served_model=state.served_model_id,
        served_model_name=served_name,
        effort=reasoning_summary(state.observed_efforts),
        thinking_mode=reasoning_summary(state.observed_thinking_modes),
        requested_effort_mode=str(getattr(state, "requested_effort_mode", "") or ""),
        requested_effort_level=str(getattr(state, "requested_effort_level", "") or ""),
        reasoning_calls=(list(state.reasoning_calls) if isinstance(getattr(state, "reasoning_calls", None), list) else None),
        reasoning_call_count=getattr(state, "reasoning_call_count", None),
        reasoning_completed_modes=sorted(state.reasoning_completed_modes) if isinstance(getattr(state, "reasoning_completed_modes", None), (set, frozenset)) else None,
        reasoning_completed_efforts=sorted(state.reasoning_completed_efforts) if isinstance(getattr(state, "reasoning_completed_efforts", None), (set, frozenset)) else None,
        reasoning_completed_preferences=sorted(state.reasoning_completed_preferences) if isinstance(getattr(state, "reasoning_completed_preferences", None), (set, frozenset)) else None,
        total_ms=total_ms,
        first_visible_ms=first_ms,
        first_visible_basis="acp_reply_enqueued" if first_ms >= 0 else "no_reply",
        upstream_ms=state.upstream_ms,
        tool_ms=state.tool_ms,
        mcp_wait_ms=state.mcp_wait_ms,
        tool_calls=state.tool_calls_total,
        native_calls=state.native_tool_calls_total,
        tool_search_calls=state.tool_search_calls_total,
        active_tools=state.active_tools_count,
        tool_schema_bytes=state.tool_schema_bytes,
        stream_chunks=state.stream_chunks,
        stream_chars=state.stream_chars,
        provider_usage=getattr(state, "provider_usage", None),
        decision_usage=_decision_usage(state),
        input_tokens=state.input_tokens,
        direct_input_tokens=getattr(state, "direct_input_tokens", None),
        peak_direct_input_tokens=getattr(state, "peak_direct_input_tokens", None),
        direct_input_observations=getattr(state, "direct_input_observations", None),
        direct_usage_rounds=getattr(state, "direct_usage_rounds", None),
        child_input_tokens=getattr(state, "child_input_tokens", None),
        output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens,
        cache_write_tokens=state.cache_write_tokens,
        reasoning_tokens=state.reasoning_tokens,
        cache_observed_input_tokens=getattr(state, "cache_observed_input_tokens", None),
        cache_observed_read_tokens=getattr(state, "cache_observed_read_tokens", None),
        cache_usage_reported=state.cache_usage_reported,
        cache_write_usage_reported=state.cache_write_usage_reported,
        reasoning_usage_reported=state.reasoning_usage_reported,
        context_used_tokens=context_used,
        context_window_tokens=context_window,
        context_usage_basis=context_used_basis,
        context_window_basis=context_window_basis,
        **tool_tokens,
        error_kind=error_kind,
        error_category=error_category,
        error_site=error_site,
        transport_retries=state.transport_retries_total,
        fallbacks=state.fallbacks_total,
        cancel_source=str(getattr(session, "cancel_source", "") or ""),
        run_id=state.turn_run_id,
        turn_id=state.turn_trace_id,
        mode_pack=(
            str(getattr(routing_decision, "pack", ""))
            if routing_decision is not None else ""
        ),
        mode_type=(
            str(getattr(routing_decision, "policy", ""))
            if routing_decision is not None else "concrete"
        ) or "concrete",
        task_profile=(
            str(getattr(getattr(routing_decision, "signals", None), "task_profile", ""))
            if routing_decision is not None else "concrete"
        ) or "concrete",
        policy_execution_sha256=_safe_type_policy_digest(routing_decision),
        specialist_execution_state=(
            getattr(getattr(state, "execution_guard", None), "specialist_execution_state", "not_observed")
            if getattr(getattr(state, "execution_guard", None), "specialist_execution_state", "not_observed")
            in {"not_observed", "outputs_reported", "pending", "unconfirmed"}
            else "unconfirmed"
        ),
        agent_join_status=(
            getattr(session, "active_agent_join_status", "not_observed")
            if getattr(session, "active_agent_join_status", "not_observed")
            in {"not_observed", "completed", "failed", "cancelled"}
            else "not_observed"
        ),
        routing_score=(
            float(selected_route.score) if selected_route is not None else 0.0
        ),
        routing_confidence=(
            selected_route.runtime_confidence if selected_route is not None else ""
        ),
        started_at=max(0.0, completed_at - (total_ms / 1000.0)),
        completed_at=completed_at,
        selection_kind=str(getattr(session, "selection_kind", "") or ""),
        selection_source=str(getattr(session, "selection_source", "") or ""),
        selection_requested=str(getattr(session, "selection_requested", "") or ""),
        background_mode_pack=str(getattr(session, "background_mode_pack", "") or ""),
        background_mode_type=str(getattr(session, "background_mode_type", "") or ""),
        thinking_preference=concrete_thinking_preference(served_spec, session) if served_spec is not None else "",
        overlay_sha256=str(getattr(routing_decision, 'overlay_sha256', '') or ''),
        route_replay_snapshot=None,
        route_diagnostics=route_details,
        route_signals=(
            {
                key: round(max(0.0, min(1.0, float(getattr(routing_decision.signals, key, 0.0)))), 4)
                for key in (
                    "complexity", "breadth", "parallelizability", "risk",
                    "tool_intensity", "write_intensity", "context_demand",
                    "verification_value", "latency_sensitivity",
                )
                if isinstance(getattr(routing_decision.signals, key, None), (int, float))
            }
            if routing_decision is not None else None
        ),
    )


def background_accounting_allowed(session: Any) -> bool:
    """Persistent, confirmed, independent Crew utility only. No privacy upgrade.

    A system utility's explicit no-memory option is not a request to learn from
    it. Retain only its actual usage; private, linked, unknown and read-only
    sessions keep the original no-telemetry contract.
    """
    from ..host.crew_session_options import options_for
    options = options_for(session)
    agent = getattr(session, "agent", None)
    return bool(
        getattr(options, "crew_managed", False) and getattr(options, "confirmed", False)
        and getattr(options, "memory_mode", "") == "persistent"
        and getattr(options, "include_memory", None) is False
        and not getattr(options, "side_read_only", True)
        and not getattr(session, "host_options_pending", True)
        and not getattr(session, "host_work_link", None)
        and getattr(options, "attribution_channel", "") in ("", "background", "consolidation")
        and not getattr(options, "orchestration_role", "")
        and getattr(agent, "agent_id", "") in {"kirocrew-lite", "kirocrew-knowledge"}
        and getattr(agent, "explicit_zero_tools", False)
        and not getattr(agent, "allowed_tools", ())
    )


def build_background_accounting_telemetry(session: Any, state: Any, *, outcome: str,
                                           completed_at: float, total_ms: float) -> TurnTelemetry:
    """No prompt, route features, tool details, parent or reasoning history."""
    source, basis, _ = attribute_session(session)
    return TurnTelemetry(
        timestamp=completed_at, session_id=session.session_id, outcome=outcome,
        requested_model="", provider_id=state.served_provider_id, served_model=state.served_model_id,
        effort="", total_ms=total_ms, first_visible_ms=-1, upstream_ms=0, tool_ms=0,
        mcp_wait_ms=0, tool_calls=0, native_calls=0, tool_search_calls=0, active_tools=0,
        tool_schema_bytes=0, stream_chunks=0, stream_chars=0,
        input_tokens=state.input_tokens, output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens, cache_write_tokens=state.cache_write_tokens,
        reasoning_tokens=state.reasoning_tokens,
        cache_usage_reported=state.cache_usage_reported,
        cache_write_usage_reported=state.cache_write_usage_reported,
        reasoning_usage_reported=state.reasoning_usage_reported,
        provider_usage=getattr(state, "provider_usage", None),
        decision_usage=_decision_usage(state),
        run_id=state.turn_run_id, turn_id=state.turn_trace_id,
        request_source=source, request_source_basis=basis,
        request_utility_purpose=purpose_for_source(getattr(session, "active_utility_purpose", ""), source),
        is_background_role=True, accounting_only=True,
    )
