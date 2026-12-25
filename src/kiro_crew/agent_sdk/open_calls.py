"""Which calls of Kiro Crew's own tools the turn a session runs now has open.

Such a tool reaches the gateway over HTTP and names its session, not its turn: the call of
a turn that was cancelled can arrive while the next one runs. The session's handle knows
the difference. It opens a call at the harness's own frame, drops it at its result, and
drops all of them when the next prompt starts.
"""

from __future__ import annotations

from typing import Any


def take_open_call(provider: Any, tool: str, args: dict[str, Any]) -> bool:
    """Whether the running turn of *provider*'s session has a call of ``kirocrew-core``'s
    *tool* open with each of *args*, that nobody took before. It is taken with this.

    Only a call of the session's own counts, whose server and tool the harness itself named:
    a frame with no owner may be another session's. A session with no such handle has none.
    """
    from kiro_crew.acp._dispatch import scoped_tool_cache_key
    from kiro_crew.session_directive import CORE_MCP_SERVER

    handle: Any = getattr(getattr(provider, "_client", None), "_handle", None)
    tracker: Any = getattr(handle, "_tool_tracker", None)
    if tracker is None:
        return False
    for call_id, state in tracker.states():
        if (state.mcp_server_name, state.tool_name) != (CORE_MCP_SERVER, tool):
            continue
        if call_id in tracker.taken or call_id not in handle._counted_tool_call_ids:
            continue
        raw = handle._tool_call_raw_params.get(scoped_tool_cache_key(handle._session_id, call_id))
        # Tool Search and some harnesses wrap what the tool gets.
        inner = raw.get("arguments") if isinstance(raw, dict) else None
        for given in (raw, inner):
            if isinstance(given, dict) and all(
                name in given and given[name] == value for name, value in args.items()
            ):
                tracker.taken.add(call_id)
                return True
    return False
