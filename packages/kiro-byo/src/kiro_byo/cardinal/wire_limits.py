"""Deterministic wire-only limits for tool results.

A tool result may be large enough to dominate every later provider request.
Trimming it in the provider projection lowers that repeated cost without
changing the stored transcript or anything the UI renders. The same input
always produces the same excerpt, so the prompt prefix stays cacheable.
"""
from __future__ import annotations

from typing import Any

from ..config import read_raw_config

DEFAULT_TOOL_RESULT_WIRE_LIMIT_CHARS = 32_000
_CONFIG_KEY = "tool_result_wire_limit_chars"


def _truncation_marker(omitted: int) -> str:
    """Return a deterministic, English marker placed between the kept parts."""
    return (
        f"\n\n[... {omitted} characters omitted from this tool result to bound "
        "repeated context. Re-read a narrower range if the omitted output is "
        "needed.]\n\n"
    )


def configured_tool_result_limit() -> int | None:
    """Resolve the wire limit from preferences, falling back to the default.

    A missing key or an invalid type keeps the conservative default. An explicit
    ``0``, negative number, or ``null`` disables wire limiting. A broken
    configuration must never break an otherwise usable turn, so read errors are
    treated as "use the default" rather than propagated.
    """
    try:
        raw = read_raw_config()
        prefs = raw.get("preferences")
        if not isinstance(prefs, dict) or _CONFIG_KEY not in prefs:
            return DEFAULT_TOOL_RESULT_WIRE_LIMIT_CHARS
        value = prefs[_CONFIG_KEY]
    except Exception:
        # Wire limiting is an optional cost optimization; it must not kill a turn.
        return DEFAULT_TOOL_RESULT_WIRE_LIMIT_CHARS
    if value is None:
        return None
    # bool is an int subclass, so require the exact type before accepting it.
    if type(value) is not int:
        return DEFAULT_TOOL_RESULT_WIRE_LIMIT_CHARS
    if value <= 0:
        return None
    return value


def cap_tool_result_content(content: str, limit: int | None) -> tuple[str, bool]:
    """Trim one tool result to a bounded head/tail excerpt.

    Returns ``(content, changed)``. A disabled or non-positive limit, or content
    within the limit, is returned unchanged. The marker is measured with the
    widest omitted count this content can produce and reserved up front, so the
    result never exceeds ``limit``. The remaining space is split two-thirds
    head, one-third tail. A limit too small to fit the marker leaves the content
    unchanged rather than returning something longer than the input.
    """
    if limit is None or limit <= 0 or len(content) <= limit:
        return content, False
    # ``omitted`` never exceeds ``len(content)``, so this marker is at least as
    # long as the one finally emitted.
    available = limit - len(_truncation_marker(len(content)))
    if available <= 0:
        return content, False
    head = available * 2 // 3
    tail = available - head
    omitted = len(content) - head - tail
    end = content[-tail:] if tail else ""
    return content[:head] + _truncation_marker(omitted) + end, True


def apply_tool_result_limits(
    messages: list[dict[str, Any]], limit: int | None,
) -> tuple[list[dict[str, Any]], int]:
    """Return a wire projection with over-long string tool results trimmed.

    Only ``role == "tool"`` rows with a string ``content`` are touched. All other
    keys, including ``tool_call_id`` and ``_kiro_provider_context``, are preserved
    on rows that change. When nothing changes the original list is returned
    without a copy. This function is pure and deterministic.
    """
    if limit is None or limit <= 0:
        return messages, 0
    limited: list[dict[str, Any]] | None = None
    clipped = 0
    for index, message in enumerate(messages):
        replacement = message
        if isinstance(message, dict) and message.get("role") == "tool":
            content = message.get("content")
            if isinstance(content, str):
                capped, changed = cap_tool_result_content(content, limit)
                if changed:
                    replacement = {**message, "content": capped}
                    clipped += 1
        if replacement is not message:
            if limited is None:
                limited = messages[:index]
            limited.append(replacement)
        elif limited is not None:
            limited.append(message)
    if limited is None:
        return messages, 0
    return limited, clipped
