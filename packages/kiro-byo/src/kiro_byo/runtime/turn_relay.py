"""Extracted responsibility with stable compatibility entry points."""
from __future__ import annotations

from typing import Any, Callable
from ..session.session_affinity import SESSION_LEAD_KEY

def _relay_teammate(
    decision: Any, provider: Any, model: Any, *,
    route_collaboration: Callable[..., Any], model_in_tier: Callable[..., bool],
    config: Any = None, signals: Any = None,
    excluded_models: set[tuple[str, str]] | None = None,
) -> Any:
    """Pick a relay teammate without reusing the leader's task ranking.

    When the routing config is available, worker selection is recomputed
    from the current subtask signals and the policy's collaboration tier.
    Provider affinity is a preference only. The legacy candidate scan is
    retained for direct/internal callers that do not pass a config.
    """
    if config is not None and decision is not None:
        worker = route_collaboration(
            config, decision.execution_intent, signals or decision.signals,
            leader_provider=provider, leader_model=model,
            excluded_models=excluded_models,
            use_runtime_evidence=getattr(decision, "use_runtime_evidence", True),
        )
        if worker is not None:
            return worker.provider, worker.model
        return None
    for row in getattr(decision, "candidates", ()) or ():
        if row.provider.id != provider.id or row.model.model_id == model.model_id:
            continue
        if not model_in_tier(row.model, "fast"):
            continue
        return row.provider, row.model
    return None


def _model_handoff_notice(session: Any, provider: Any, model: Any, role: str) -> str:
    """Prompt-only continuity hint when a *successful* prior lead changes.

    No additional model call or durable memory is introduced. The visible
    transcript remains authoritative; provider-private states are filtered
    separately by _messages_for_provider.
    """
    pins = getattr(session, "route_pins", None) or {}
    prior = pins.get(SESSION_LEAD_KEY) if isinstance(pins, dict) else None
    current = (getattr(provider, "id", None), getattr(model, "model_id", None))
    if role != "lead" or not prior or tuple(prior) == current:
        return ""
    return (
        "Model handoff in this session: continue the existing user task from the "
        "visible transcript and verified tool results. The previous model's private "
        "reasoning state is unavailable. Do not assume unfinished external actions "
        "succeeded or repeat potentially mutating actions without checking state."
    )


def _insert_handoff_notice(cls, messages: list[dict[str, Any]], index: int,
                           session: Any, provider: Any, model: Any, role: str) -> int:
    note = cls._model_handoff_notice(session, provider, model, role)
    if note:
        messages.insert(index, {"role": "system", "content": note})
    return int(bool(note))


def _relay_subtask_snapshot(messages: list[dict[str, Any]]) -> tuple[str, int, int]:
    """Describe the concrete gathering subtask behind the next relay call.

    A read-only worker receives the continuation after one or more
    information-gathering tool calls.  The whole user turn may be very hard,
    while the *current* relay job can be as small as reading one file (or the
    reverse: several lookups may need non-trivial synthesis).  Reasoning
    therefore needs a local signal derived from the most recent tool batch,
    not just the original turn-level complexity.

    Returns ``(subtask_text, tool_call_count, tool_result_chars)``. Provider
    private continuation blobs are deliberately ignored.
    """
    rows = list(messages or [])
    assistant_index = -1
    calls: list[dict[str, Any]] = []
    for index in range(len(rows) - 1, -1, -1):
        message = rows[index]
        if not isinstance(message, dict):
            continue
        raw_calls = message.get("tool_calls")
        if str(message.get("role") or "") == "assistant" and isinstance(raw_calls, list) and raw_calls:
            assistant_index = index
            calls = [call for call in raw_calls if isinstance(call, dict)]
            break
        # Crossing a newer user request means an older tool batch no longer
        # describes the active subtask.
        if str(message.get("role") or "") == "user":
            break

    if assistant_index < 0 or not calls:
        return "", 0, 0

    parts: list[str] = []
    call_ids: set[str] = set()
    for call in calls:
        call_id = str(call.get("id") or "")
        if call_id:
            call_ids.add(call_id)
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(fn.get("name") or "tool").strip()
        arguments = str(fn.get("arguments") or "").strip()
        item = f"{name}: {arguments}" if arguments else name
        parts.append(item[:1600])

    result_chars = 0
    for message in rows[assistant_index + 1:]:
        if not isinstance(message, dict) or str(message.get("role") or "") != "tool":
            continue
        tool_call_id = str(message.get("tool_call_id") or "")
        if call_ids and tool_call_id and tool_call_id not in call_ids:
            continue
        result_chars += len(str(message.get("content") or ""))

    return "\n".join(parts), len(calls), result_chars


def _relay_subtask_signals(session: Any, base_signals: Any = None, *,
                           snapshot: Callable[..., Any], build_signals: Callable[..., Any]) -> Any:
    """Build per-subtask routing signals for a read-only worker invocation.

    The local tool batch determines task shape/code cues.  Result volume and
    fan-out add bounded complexity because comparing several large read
    results is harder than one tiny lookup, but large file contents alone do
    not inherit the original turn's full difficulty.
    """
    with session.state_lock:
        text, call_count, result_chars = snapshot(list(session.messages))
    if not text:
        return base_signals

    local = build_signals(
        text,
        [],
        has_image=False,
        # A read-only worker exists specifically to continue an information-
        # gathering tool sequence. If tools are available, tool capability
        # is therefore a requirement for worker selection, not merely an
        # ambient agent capability.
        tools_required=bool(getattr(base_signals, "tools_available", False)),
        tools_available=bool(getattr(base_signals, "tools_available", False)),
        # Preserve an explicit Crew effort lock so worker routing cannot
        # pick a model that cannot express the user's requested level.
        reasoning_effort=str(getattr(base_signals, "reasoning_effort", "") or ""),
    )
    complexity = float(local.complexity)
    if call_count >= 2:
        complexity += 0.08
    if call_count >= 4:
        complexity += 0.06
    if result_chars >= 12_000:
        complexity += 0.05
    if result_chars >= 60_000:
        complexity += 0.05
    complexity = max(0.0, min(1.0, complexity))

    # Avoid importing dataclasses.replace into the hot module namespace;
    # RoutingSignals is immutable, so reconstruct through its concrete type.
    return type(local)(
        prompt_chars=local.prompt_chars,
        history_chars=local.history_chars,
        history_messages=local.history_messages,
        has_image=local.has_image,
        tools_available=local.tools_available,
        tools_required=local.tools_required,
        reasoning_effort=local.reasoning_effort,
        code_task=local.code_task,
        complexity=complexity,
        # Preserve the actual batch's declared task hints and profile;
        # rebuilding the immutable signal previously erased both.
        task_intents=local.task_intents,
        task_profile=local.task_profile,
        estimated_input_tokens=max(
            local.estimated_input_tokens,
            max(1, int(result_chars / 3.6)) if result_chars else 1,
        ),
    )
