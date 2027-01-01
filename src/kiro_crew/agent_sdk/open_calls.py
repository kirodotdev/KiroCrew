"""Which calls of Kiro Crew's own tools the turn a session runs now has open.

Such a tool reaches the gateway over HTTP and names its session, not its turn: the call of
a turn that was cancelled can arrive while the next one runs. The session knows the
difference. It opens a call at the harness's own frame (a claude call only once its own
update names the session), drops it at its result, and lets none count once the turn ends:
on the shared runtime its handle's tool tracker does, and a chat with its own process does
in ``acp.chat_open_calls``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any


def _own_args(args: dict[str, Any]) -> dict[str, Any]:
    """*args* without the reserved ``__`` keys a harness adds (the tool-use purpose)."""
    return {name: value for name, value in args.items() if not name.startswith("__")}


def _open_calls(provider: Any, tool: str) -> Iterator[tuple[Any, str, Any, bool, bool]]:
    """The tracker, the id, the raw arguments, whether it vouches and whether only a request
    naming its id may take it, of each call of ``kirocrew-core``'s *tool* the running turn of
    *provider*'s session has open and nobody took. One that does not vouch may be a
    sub-agent's, so it still competes."""
    from kiro_crew.acp._dispatch import scoped_tool_cache_key
    from kiro_crew.session_directive import CORE_MCP_SERVER

    client: Any = getattr(provider, "_client", None)
    handle: Any = getattr(client, "_handle", None)
    tracker: Any = getattr(handle, "_tool_tracker", None)
    raw_of: Callable[[str, Any], Any]
    if tracker is not None:
        raw_params = handle._tool_call_raw_params
        session_id = handle._session_id

        def raw_of(call_id: str, state: Any) -> Any:
            # The latest set its own frames gave it (``ToolCallState.vouch``).
            vouched = getattr(state, "vouched_args", None)
            if vouched is not None:
                return vouched
            return raw_params.get(scoped_tool_cache_key(session_id, call_id))

    elif handle is None and client is not None:
        from kiro_crew.acp import chat_open_calls

        tracker = chat_open_calls.tracker_of(client)
        if tracker is None:
            return
        chat_tracker = tracker

        def raw_of(call_id: str, state: Any) -> Any:
            return chat_open_calls.args_of(chat_tracker, call_id)

    else:
        return
    for call_id, state in tracker.states():
        if (state.mcp_server_name, state.tool_name) != (CORE_MCP_SERVER, tool):
            continue
        if tracker.is_spent(call_id):
            continue
        # A claude call that may be a sub-agent's vouches for none until its own
        # update says it is this session's (``native_child_stamp.names_no_owner_yet``).
        vouches = getattr(state, "owner_confirmed", True) is not False and not getattr(
            state, "barred", False
        )
        bound = getattr(state, "needs_own_id", False) is True
        yield tracker, call_id, raw_of(call_id, state), vouches, bound


def take_only_open_call(
    provider: Any, tool: str, *, request_id: str = "", **args: Any
) -> dict[str, Any] | None:
    """The arguments of the one call of *tool* the running turn has open, which is taken
    with this. None with no such call, with two, as which one asks is then not known, and with
    one that says something else for one of *args*, which is left. A claude call is taken
    only for the request under its own *request_id*, as :func:`take_open_call` does."""
    # Counted before ownership: with a sub-agent's call open too, which one asks is not known.
    calls = list(_open_calls(provider, tool))
    if len(calls) != 1:
        return None
    tracker, call_id, raw, vouches, bound = calls[0]
    if not vouches or not isinstance(raw, dict):
        return None
    if bound and not _names(request_id, call_id):
        return None
    inner = raw.get("arguments")
    said = _own_args(inner if isinstance(inner, dict) else raw)
    if any(str(said.get(name)) != str(value) for name, value in args.items()):
        return None
    return said if tracker.spend(call_id) else None


def _names(request_id: str, call_id: str) -> bool:
    """Whether a request that came under the harness id *request_id* is the call *call_id*."""
    from kiro_crew.acp._dispatch_parts.tool_call_provenance import liveness_key

    return bool(request_id) and call_id == liveness_key(request_id)


def take_open_call(
    provider: Any,
    tool: str,
    args: dict[str, Any],
    *,
    exact: bool = False,
    request_id: str = "",
) -> bool:
    """Whether the running turn of *provider*'s session has a call of ``kirocrew-core``'s
    *tool* open with each of *args*, that nobody took before. It is taken with this. With
    *exact*, the call's arguments must be *args* and nothing more, the reserved ``__`` keys
    left out, so a request that leaves one out cannot borrow the call.

    Only a call whose frame names this session, the server and the tool counts: one with no
    session id may be another session's. A session that keeps no such record has none. A
    claude call counts only for a request whose *request_id*, the harness id it came under,
    is the call's own: its streamed input may match a late request of the turn before
    (``ToolCallState.needs_own_id``).
    """
    for tracker, call_id, raw, vouches, bound in _open_calls(provider, tool):
        if not vouches:
            continue
        if bound and not _names(request_id, call_id):
            continue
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
