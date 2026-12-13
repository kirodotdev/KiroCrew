"""Model-scoped, metadata-only feedback from the existing RuntimeTraceStore.

This projection is intentionally NOT a probe receipt, capability promotion,
quality evaluation, or current connection certification. A provider instance ID
may outlive credential/base-URL edits; historical events are not bound to the
currently configured deployment. Never copy opaque event data or content to UI.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from ..cardinal.specialist_receipt_contracts import TASK_TOOL_PAIRS, TASK_TO_TOOL, TASK_RESULT_STATES

_ALLOWED_EVENTS = frozenset({
    "model.route.selected", "provider.round.started", "provider.round.completed",
    "provider.round.failed", "provider.reasoning.negotiated", "tool.specialist.observed",
})
_EVENT_LABEL = {
    "model.route.selected": "selected",
    "provider.round.started": "started",
    "provider.round.completed": "completed",
    "provider.round.failed": "failed",
    "provider.reasoning.negotiated": "negotiated",
}
_MAX_RECENT = 8


def _bounded_int(value: Any, *, upper: int = 1_000_000) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 <= number <= upper else None


def _timestamp(value: Any) -> str | None:
    try:
        seconds = float(value)
        if not (0 < seconds < 4_102_444_800):
            return None
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def model_runtime_evidence(
    events: Iterable[Mapping[str, Any]], *, provider_id: str, model_id: str,
    trace_mode: str, deployment_binding: str = "",
) -> dict[str, Any]:
    """Aggregate existing provider rounds for one exact configured model identity.

    Only bounded counters, fixed enums and numeric values leave this boundary.
    No prompt text, raw errors, reasoning, credentials or correlation IDs.
    """
    counts = {"selected": 0, "started": 0, "completed": 0, "failed": 0, "negotiated": 0}
    recent: list[dict[str, Any]] = []
    specialist_tasks = {task: {"observed": 0, "output_reported": 0,
                               "pending": 0, "uncertain": 0}
                        for task, _tool in TASK_TOOL_PAIRS}
    specialist_recent: list[dict[str, Any]] = []
    historical_excluded = 0
    for row in events:
        if not isinstance(row, Mapping):
            continue
        event = row.get("event")
        if not isinstance(event, str) or event not in _ALLOWED_EVENTS:
            continue
        data = row.get("data")
        if not isinstance(data, Mapping) or str(data.get("provider_id") or "") != provider_id:
            continue
        wire_model = data.get("resolved_model") if event == "model.route.selected" else (
            data.get("requested_model") if event == "provider.round.completed" else data.get("model")
        )
        if str(wire_model or "") != model_id:
            continue
        # Stage 3: a configured revision partitions historical observations.
        # Old/unbound events and other deployments never count as current.
        # Without a managed revision the legacy view remains explicitly unbound.
        if deployment_binding and data.get("deployment_binding") != deployment_binding:
            historical_excluded += 1
            continue
        if event == "tool.specialist.observed":
            # A native tool was dispatched for this *lead model*. This does not
            # certify the specialist deployment, model capability, or quality.
            task = data.get("task")
            state = data.get("state")
            tool = data.get("tool")
            if (not isinstance(task, str) or not isinstance(tool, str)
                    or not isinstance(state, str) or task not in specialist_tasks
                    or TASK_TO_TOOL.get(task) != tool or state not in TASK_RESULT_STATES[task]
                    or ("action" in data and not isinstance(data["action"], str))):
                continue
            counters = specialist_tasks[task]
            counters["observed"] += 1
            if state in {"output_reported_saved", "text_reported_returned", "schema_validated_returned", "scores_reported"}:
                counters["output_reported"] += 1
            elif state in {"submitted_pending", "remote_pending"}:
                counters["pending"] += 1
            elif state in {"unconfirmed", "interrupted_unknown"}:
                counters["uncertain"] += 1
            safe_specialist = {"task": task, "state": state,
                               "time": _timestamp(row.get("timestamp"))}
            action = data.get("action")
            if (task == "video_generation" and isinstance(action, str)
                    and action in {"submit", "status", "poll", "cancel", "download", "list"}):
                safe_specialist["action"] = action
            specialist_recent.append(safe_specialist)
            if len(specialist_recent) > _MAX_RECENT:
                del specialist_recent[0]
            continue
        category = _EVENT_LABEL[event]
        counts[category] += 1
        safe: dict[str, Any] = {"kind": category, "time": _timestamp(row.get("timestamp"))}
        if event == "model.route.selected":
            # These are bounded, known runtime enum/string names, not user text.
            # Do not forward free-form `reasons` or `selection`.
            for key in ("pack", "policy", "selection_source"):
                value = data.get(key)
                if isinstance(value, str) and len(value) <= 48 and value.isascii() and all(
                    char.isalnum() or char in "_-" for char in value
                ):
                    safe[key] = value
            candidates = data.get("candidates")
            if isinstance(candidates, list):
                for index, candidate in enumerate(candidates):
                    if not isinstance(candidate, Mapping):
                        continue
                    if candidate.get("provider_id") == provider_id and candidate.get("model") == model_id:
                        safe["candidate_rank"] = index + 1
                        score = candidate.get("score")
                        if type(score) in (float, int) and -1_000_000 < score < 1_000_000:
                            safe["score"] = round(score, 4)
                        break
        elif event == "provider.round.started":
            safe["tool_count"] = _bounded_int(data.get("tool_count"))
            # Request initiation is NOT successful tool calling.
            for key in ("thinking_mode", "effort"):
                value = data.get(key)
                if isinstance(value, str) and value in ("on", "off", "auto", "default", "low", "medium", "high", "xhigh", "max", "none"):
                    safe[key] = value
        elif event == "provider.round.completed":
            safe["tool_calls"] = _bounded_int(data.get("tool_calls"))
            safe["input_tokens"] = _bounded_int(data.get("input_tokens"), upper=1_000_000_000)
            safe["output_tokens"] = _bounded_int(data.get("output_tokens"), upper=1_000_000_000)
            # A model may be routed through a proxy to a different served ID;
            # never claim that the requested ID was the actual deployment.
            safe["served_id_matches"] = data.get("served_model") == model_id
        elif event == "provider.round.failed":
            value = data.get("error_category")
            if value in ("auth", "rate_limit", "transport", "provider", "policy", "timeout", "protocol", "validation"):
                safe["failure_category"] = value
            safe["pristine"] = data.get("pristine") is True
        elif event == "provider.reasoning.negotiated":
            # Preserve only a fixed, opaque-free indication; negotiation does
            # not prove that upstream accepted or followed the parameter.
            safe["soft_downgrade"] = True
        recent.append(safe)
        if len(recent) > _MAX_RECENT:
            del recent[0]
    return {
        "scope": "local_retained_trace",
        "verification": "unverified_observation",
        "connection_binding": (
            "revision_scoped_not_attested" if deployment_binding
            else "historical_instance_id_not_current_deployment"
        ),
        "historical_excluded": historical_excluded,
        "binding_schema": "byo-execution-binding-v1" if deployment_binding else "legacy_unbound",
        "quality_verified": False,
        "capability_verified": False,
        "trace_mode": trace_mode if trace_mode in ("off", "metadata", "full") else "unknown",
        "counts": counts,
        "recent": list(reversed(recent)),
        "specialist": {"scope": "turn_model_local_observation_not_specialist_attestation",
                        "tasks": specialist_tasks,
                        "recent": list(reversed(specialist_recent))},
    }
