"""The update handler's Runtime Fabric reads (row 4.96).

With the switch on, a KAS hook request still being answered (``_hook_tasks``) is the
engine waiting on Kiro Crew, so the stale clock counts it as a call in flight, while
``_tool_dispatched`` reads only the tools and native sub-agents.
``session_handle_updates`` calls these only when the switch is on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.acp.session_handle_native_children import closed_child_sid

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle


def no_tool_in_flight_on(handle: AcpSessionHandle) -> bool:
    """``_no_tool_in_flight`` with a held hook list counted as a call in flight."""
    if getattr(handle, "_hook_tasks", None):
        return False
    return not tool_or_child_running(handle._tool_tracker, handle._kas_subagent_roster)


def tool_or_child_running(tracker: Any, roster: dict) -> bool:
    """A tracked call (or an evicted one) or a running native sub-agent row: what
    :func:`no_tool_in_flight_on` reads besides a held hook list."""
    if tracker.any_active or tracker.evicted:
        return True
    return not all(closed_child_sid(row) for row in roster.values())
