"""Whether a pull request watch's wake on MCP events may still run when the chat takes it.

A watch row (``events.pr_watch``, ``events.pr_watch_gated``) sends one wake at a time, and
an inbox cannot take a sent event back. So the chat's wake-up inbox asks at delivery
(``channel_host.wake_batch``): a wake whose row ended, whose runtime budget stopped it, or
which a newer wake of that row replaced is not its wake in flight now, and is dropped
with no turn, as a loop's queued fire is dropped once its loop ended
(``scheduling.loops.at_delivery``). The bound source is read from ``sys.modules`` only,
so asking never imports the Event service.
"""

from __future__ import annotations

import sys


def watch_wake_held(row_id: str, occurrence: str) -> bool | None:
    """True while *occurrence* is watch row *row_id*'s wake in flight, False once it is
    not. True as well while MCP event subscriptions are off (the default): nothing
    tracks a watch wake then, so it is delivered as it was before this check. None when
    nobody can tell now (the source is starting, away, or has not read its rows yet, or
    the question failed): the wake then waits and is asked again, never dropped."""
    module = sys.modules.get("kiro_crew.dashboard.mcp_watch_turns")
    bound = getattr(module, "_SOURCE", None) if module is not None else None
    if not bound:
        return None if _events_on() else True
    try:
        live = bound[0].wake_live(row_id, occurrence)
    except Exception:  # noqa: BLE001 - unreadable is "cannot tell"
        return None
    return None if live is None else bool(live)


def watch_wake_in_chat_mode(row_id: str, occurrence: str, inbox: str) -> bool:
    """Whether the bound source says the wake *occurrence* of watch row *row_id* may run
    in the chat of *inbox*'s mode now (``McpSource.wake_in_chat_mode``). No when no source
    is bound, it has not read its rows, or the question failed: unlike
    :func:`watch_wake_held`, nothing here ever says yes for want of a source."""
    module = sys.modules.get("kiro_crew.dashboard.mcp_watch_turns")
    bound = getattr(module, "_SOURCE", None) if module is not None else None
    if not bound:
        return False
    try:
        return bound[0].wake_in_chat_mode(row_id, occurrence, inbox) is True
    except Exception:  # noqa: BLE001 - unreadable is "no": the wake runs untrusted
        return False


def _events_on() -> bool:
    """Whether MCP event subscriptions are on in the config the gateway runs with (the
    in-memory snapshot; off when none is loaded yet)."""
    from kiro_crew.config import live

    cfg = live.snapshot()
    subscriptions = getattr(getattr(cfg, "mcp_gateway", None), "event_subscriptions", None)
    return bool(getattr(subscriptions, "enabled", False))
