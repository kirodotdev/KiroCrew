"""Which calls of Kiro Crew's own tools the turn a session runs now has open.

Such a tool reaches the gateway over HTTP and names its session, not its turn: the call of
a turn that was cancelled can arrive while the next one runs. The session's handle knows
the difference. It opens a call at the harness's own frame, drops it at its result, and
drops all of them when the next prompt starts.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any


def _own_args(args: dict[str, Any]) -> dict[str, Any]:
    """*args* without the reserved ``__`` keys a harness adds (the tool-use purpose)."""
    return {name: value for name, value in args.items() if not name.startswith("__")}


def _open_calls(provider: Any, tool: str) -> Iterator[tuple[Any, str, Any]]:
    """The tracker, the id and the raw arguments of each call of ``kirocrew-core``'s *tool*
    the running turn of *provider*'s session has open and nobody took."""
    from kiro_crew.acp._dispatch import scoped_tool_cache_key
    from kiro_crew.session_directive import CORE_MCP_SERVER

    handle: Any = getattr(getattr(provider, "_client", None), "_handle", None)
    tracker: Any = getattr(handle, "_tool_tracker", None)
    if tracker is None:
        return
    for call_id, state in tracker.states():
        if (state.mcp_server_name, state.tool_name) != (CORE_MCP_SERVER, tool):
            continue
        if tracker.is_spent(call_id):
            continue
        key = scoped_tool_cache_key(handle._session_id, call_id)
        yield tracker, call_id, handle._tool_call_raw_params.get(key)


def take_only_open_call(provider: Any, tool: str, **args: Any) -> dict[str, Any] | None:
    """The arguments of the one call of *tool* the running turn has open, which is taken
    with this. None with no such call, with two, as which one asks is then not known, and with
    one that says something else for one of *args*, which is left."""
    calls = list(_open_calls(provider, tool))
    if len(calls) != 1:
        return None
    tracker, call_id, raw = calls[0]
    if not isinstance(raw, dict):
        return None
    inner = raw.get("arguments")
    said = _own_args(inner if isinstance(inner, dict) else raw)
    if any(str(said.get(name)) != str(value) for name, value in args.items()):
        return None
    return said if tracker.spend(call_id) else None


def take_open_call(provider: Any, tool: str, args: dict[str, Any], *, exact: bool = False) -> bool:
    """Whether the running turn of *provider*'s session has a call of ``kirocrew-core``'s
    *tool* open with each of *args*, that nobody took before. It is taken with this. With
    *exact*, the call's arguments must be *args* and nothing more, the reserved ``__`` keys
    left out, so a request that leaves one out cannot borrow the call.

    Only a call whose frame names this session, the server and the tool counts: one with no
    session id may be another session's. A session with no such handle has none.
    """
    for tracker, call_id, raw in _open_calls(provider, tool):
        # Tool Search and some harnesses wrap what the tool gets.
        inner = raw.get("arguments") if isinstance(raw, dict) else None
        for given in (raw, inner):
            if not isinstance(given, dict):
                continue
            if exact:
                matched = _own_args(given) == _own_args(args)
            else:
                matched = all(
                    name in given and given[name] == value for name, value in args.items()
                )
            if matched:
                return tracker.spend(call_id)
    return False
