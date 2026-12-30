"""The ``kirocrew-core`` calls a per-chat :class:`~kiro_crew.acp.client_class.AcpClient`
has open in the turn it runs now, for ``agent_sdk.open_calls``.

A chat on the shared runtime keeps these in its handle's tool tracker. A chat with its own
process has no handle, so without this record no call of its turn is ever found open, and
a wake-up a claude chat schedules for itself arrives untrusted. Only a claude client
keeps the record; another backend's calls vouch for nothing, as before. It is the same
:class:`~kiro_crew.acp.liveness_tool_state.InFlightToolTracker`, holding only the
client's ``kirocrew-core`` calls under :func:`liveness_key`, each with the arguments its
own frames gave it:

* a call opens at its harness frame, on this session and for no native child. A claude
  frame may be a sub-agent's sent here first (``native_child_stamp.names_no_owner_yet``),
  so a claude call vouches for nothing until its own update names this session;
* it vouches only for the latest arguments its own frames give it, which may only grow
  (``own_update``, which the shared runtime's handle uses too): a set that changes a
  field bars it;
* a frame of an open call that is not this session's own (another session, none, or a
  native child's) makes it vouch for nothing. A frame of a call not open is no call of
  this turn and is kept nowhere;
* it closes at its terminal result, and a taken call vouches for no other request;
* all of it drops when a turn starts or ends.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
    MAX_ACTIVE_TOOL_CALLS,
    liveness_key,
)
from kiro_crew.acp.liveness import InFlightToolTracker, ToolCallState

logger = logging.getLogger(__name__)

#: The longest arguments, as JSON, a call keeps: a longer set vouches for nothing.
MAX_RETAINED_ARGS_CHARS = 32768


def tracker_of(client: Any) -> InFlightToolTracker | None:
    """*client*'s record of open ``kirocrew-core`` calls, or None before its first."""
    tracker = getattr(client, "_core_call_tracker", None)
    return tracker if isinstance(tracker, InFlightToolTracker) else None


def args_of(tracker: InFlightToolTracker, key: str) -> dict[str, Any] | None:
    """The arguments the open call *key* vouches for, or None."""
    entry = tracker.active_calls.get(key)
    args = getattr(entry[0], "vouched_args", None) if entry is not None else None
    return args if isinstance(args, dict) else None


def _tracker(client: Any) -> InFlightToolTracker:
    tracker = tracker_of(client)
    if tracker is None:
        tracker = InFlightToolTracker(max_calls=MAX_ACTIVE_TOOL_CALLS)
        client._core_call_tracker = tracker
    return tracker


def _kept_args(raw: object, key: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    try:
        size = len(json.dumps(raw, default=str, ensure_ascii=False))
    except (TypeError, ValueError):
        return None
    if size > MAX_RETAINED_ARGS_CHARS:
        # Said by size only: the arguments may hold what the owner typed.
        logger.warning(
            "open call %s: arguments of %d characters pass the %d kept; it vouches for"
            " no request",
            key,
            size,
            MAX_RETAINED_ARGS_CHARS,
        )
        return None
    return dict(raw)


def own_update(state: Any, raw_input: object, key: str) -> None:
    """This session's own frame for the open call *state* carried *raw_input*.

    Only a frame with the arguments says the call is this session's, and the call
    vouches only for the latest set, grown field by field as claude streams it
    (``ToolCallState.vouch``); a set that changes a field bars it. A frame with no
    arguments settles nothing, and a set too long to keep bars the call.
    """
    if not isinstance(raw_input, dict) or not raw_input:
        return
    args = _kept_args(raw_input, key)
    if args is None:
        state.barred = True
    else:
        state.vouch(args)


def bar(client: Any, call_id: object) -> None:
    """A frame for *call_id* is not this session's own: an open call of that id vouches
    for nothing from now on."""
    tracker = tracker_of(client)
    key = liveness_key(call_id)
    if tracker is not None and key:
        tracker.bar(key)


def note_dispatched(client: Any, event: Any, update: dict, *, own_frame: bool) -> None:
    """Open *event*'s call when it is a ``kirocrew-core`` call of this claude session's
    turn.

    *own_frame*: the frame names this session and serves no native child.
    """
    from kiro_crew.acp.native_child_stamp import names_no_owner_yet
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
    from kiro_crew.session_directive import CORE_MCP_SERVER

    claude = getattr(client, "backend", None) == ACP_BACKEND_CLAUDE
    if not claude:
        return
    key = liveness_key(getattr(event, "tool_call_id", ""))
    if not key:
        return
    names = getattr(client, "_harness_mcp_server_names", None)
    servers = tuple(names()) if callable(names) else ()
    server, tool = ToolCallState.identity_of(
        event, backend=getattr(client, "backend", None), servers=servers
    )
    if server != CORE_MCP_SERVER or not tool:
        if not own_frame:
            bar(client, getattr(event, "tool_call_id", ""))
        return
    tracker = _tracker(client)
    if tracker.is_spent(key):
        return
    if not own_frame:
        # A native child's call, or another session's: it vouches for nothing, but it is
        # kept open, so a request ``take_only_open_call`` cannot tell from it takes neither.
        tracker.dispatch(
            key,
            ToolCallState(
                mcp_server_name=server,
                tool_name=tool,
                dispatch_boot_ts=None,
                dispatch_parked_secs=0.0,
                owner_confirmed=False,
                barred=True,
            ),
        )
        return
    raw = next(
        (update[k] for k in ("rawInput", "input", "params") if update.get(k) is not None),
        None,
    )
    # This record only vouches for a call; it never attributes a process, so
    # the attribution inputs take their decline-to-attribute values.
    owned = not names_no_owner_yet(update)
    state = ToolCallState(
        mcp_server_name=server,
        tool_name=tool,
        dispatch_boot_ts=None,
        dispatch_parked_secs=0.0,
        owner_confirmed=False,
        needs_own_id=not owned,
    )
    if owned:
        # A frame that names its owner gives the arguments its harness runs.
        state.owner_confirmed = True
        own_update(state, raw, key)
    tracker.dispatch(key, state)


def note_refined(client: Any, call_id: object, raw_input: object, *, own_frame: bool) -> None:
    """This session's own update for an open call (``own_update``). Another frame bars
    the call."""
    if not own_frame:
        bar(client, call_id)
        return
    tracker = tracker_of(client)
    key = liveness_key(call_id)
    entry = tracker.active_calls.get(key) if tracker is not None and key else None
    if entry is not None:
        own_update(entry[0], raw_input, key)


def note_settled(client: Any, call_id: object) -> None:
    """Close *call_id*: a finished call has no request left to vouch for."""
    tracker = tracker_of(client)
    key = liveness_key(call_id)
    if tracker is not None and key:
        tracker.result(key, terminal=True)


def reset(client: Any) -> None:
    """Drop every call (a turn starts or ends)."""
    tracker = tracker_of(client)
    if tracker is not None:
        tracker.clear()
