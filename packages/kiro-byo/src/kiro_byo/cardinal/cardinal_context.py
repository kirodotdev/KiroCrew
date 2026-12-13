"""Cardinal's provider-neutral continuation ownership and transcript projection.

Provider codecs retain ownership of their opaque data. This module binds it
only to the actual resolved transport and model/deployment, never a brand.
No persisted transcript is rewritten by projection.
"""
from __future__ import annotations

from typing import Any

from .context_budget import SUMMARY_PREFIX
from .wire_limits import apply_tool_result_limits, configured_tool_result_limit
from ..config import read_raw_config, normalize_context_limit, effective_context_window
from ..models.deployment_binding import continuation_binding
from ..providers.transport_binding import _effective_provider
from ..session.tool_transcript_repair import repair_tool_result_gaps


def scope_provider_context(raw: Any, provider: Any, model: Any, *, branch: str = "main") -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("data"), dict):
        return None
    effective = _effective_provider(provider, model)
    # Never relabel a response from a different transport as belonging here.
    if raw.get("provider_id") != effective.id or raw.get("transport") != effective.type:
        return None
    return {**raw, "model_id": model.model_id, "branch": str(branch or "main"),
            "continuation_binding": continuation_binding(provider, model, effective.type)}


def messages_for_provider(messages: list[dict[str, Any]], provider: Any, model: Any, *, branch: str = "main") -> list[dict[str, Any]]:
    effective = _effective_provider(provider, model)
    binding = continuation_binding(provider, model, effective.type)
    out: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        copied = dict(message)
        content = copied.get("content")
        if copied.get("role") == "system" and isinstance(content, str) and content.startswith(SUMMARY_PREFIX):
            copied["role"] = "user"
        if "_kiro_provider_context" in copied:
            raw = copied["_kiro_provider_context"]
            matches = (isinstance(raw, dict) and raw.get("provider_id") == effective.id
                       and raw.get("transport") == effective.type
                       and raw.get("model_id") == model.model_id
                       and raw.get("branch") == branch and isinstance(raw.get("data"), dict)
                       and (raw.get("continuation_binding") == binding or
                            (branch == "main" and "continuation_binding" not in raw
                             and not getattr(provider, "connection_revision", "")
                             and effective.type == provider.type)))
            # Legacy records have no endpoint tag; retain only the previous
            # exact provider/model/transport rule for unrevised connections.
            # A legacy mislabeled auto-binding is not safe to reconstruct.
            if not matches:
                copied.pop("_kiro_provider_context", None)
        out.append(copied)
    repaired = repair_tool_result_gaps(out)
    limited, _ = apply_tool_result_limits(repaired, configured_tool_result_limit())
    return limited


def configured_context_limit() -> int | None:
    # Read the same atomic configuration as management; no management dependency.
    raw = read_raw_config()
    prefs = raw.get('preferences')
    return normalize_context_limit(prefs.get('context_limit') if isinstance(prefs, dict) else None)


def recover_checkpoint(events: list[dict[str, Any]], *, token_budget: int = 8192) -> list[dict[str, Any]]:
    """Local, bounded, read-only checkpoint projection; never dispatched automatically.

    Restore only the latest pre-compaction view, not deleted or replaced history.
    Provider-private continuation and tool-call envelopes are never replayed.
    Callers must apply the current Crew privacy and provider authorization before
    using any recovered content outside the local session boundary.
    """
    from ..session.session_events import derive_messages, validate_events
    from .context_budget import _token_estimate
    from ..host.crew_context_probe import crew_section_flags

    if type(token_budget) is not int or token_budget <= 0 or not validate_events(events):
        return []
    token_budget = min(token_budget, 32768)
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if event["type"] in {"transcript/clear", "transcript/reset", "transcript/truncate"}:
            return []
        if event["type"] != "compaction/summary":
            continue
        checkpoint = event.get("data", {}).get("checkpoint")
        if not isinstance(checkpoint, dict) or checkpoint.get("version") != 1 or checkpoint.get("source_end") != index:
            return []
        result = []
        used = 0
        for row in reversed(derive_messages(events[:index])):
            content = row.get("content")
            role = row.get("role")
            # Local reference text only; no tools, media, host envelopes or
            # executable continuation. Do not claim to reconstruct raw media.
            if role not in {"user", "assistant"} or not isinstance(content, str) or not content:
                continue
            if role == "user" and (any(crew_section_flags([row]).values()) or "[CURRENT USER REQUEST" in content or "[REINJECTED AFTER COMPACTION" in content):
                continue
            clean = {"role": role, "content": content}
            cost = 8 + _token_estimate(clean)
            if used + cost > token_budget:
                break
            result.append(clean)
            used += cost
        return list(reversed(result))
    return []
