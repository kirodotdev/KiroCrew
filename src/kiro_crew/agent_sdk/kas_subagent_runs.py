"""What application code reads of KAS sub-agent runs and engine children.

The agent-SDK boundary in front of ``acp.kas_parent_limits``,
``acp.session_handle_native_children``, ``acp._dispatch``,
``acp._dispatch_parts.tool_call_provenance`` and ``acp.liveness_command``: the
sub-agent manager notes a run's parent session, the session pool asks whether a run is
held to its parents' denies, the dashboard's engine cards bound their roster and key a
child's calls, and the dashboard's dispatch hooks bound what they retain. Each function
looks the ACP owner up when called, so a patch on the owner reaches every caller. The
``DISPATCH_*`` bounds are aliases fixed at import, so a patch on the owner's constant
does not reach them.
"""

from __future__ import annotations

from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
    TOOL_CALL_CACHE_MAX_ENTRIES as DISPATCH_INPUTS_KEPT,
)
from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
    TOOL_CALL_CACHE_MAX_KEY_CHARS as DISPATCH_KEY_MAX_CHARS,
)
from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
    TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS as DISPATCH_INPUT_MAX_CHARS,
)
from kiro_crew.acp.liveness_command import MAX_RETAINED_NAME_CHARS as DISPATCH_NAME_MAX_CHARS
from kiro_crew.acp.session_handle_native_children import NATIVE_CHILD_ROSTER_CAP


def note_parent(run_key: str, parent_key: str, parent_dir: str = "") -> None:
    """Record *parent_key* as the session that started the run on *run_key*."""
    from kiro_crew.acp import kas_parent_limits

    kas_parent_limits.note_parent(run_key, parent_key, parent_dir)


def run_is_held(run_key: str, agent: str, run_dir: str = "") -> bool:
    """Whether the run on *run_key*, on *agent* in *run_dir*, is held to a parent
    agent's denies."""
    from kiro_crew.acp import kas_parent_limits

    return bool(kas_parent_limits.run_is_held(run_key, agent, run_dir))


def liveness_key(tool_call_id: object) -> str:
    """The bounded key the transport keeps a tool call's liveness under."""
    from kiro_crew.acp import _dispatch

    return _dispatch.liveness_key(tool_call_id)


def input_within_bound(params: object) -> bool:
    """Whether *params*, as a hook renders them (``indent=2`` JSON), fit the payload bound.

    The count stops between encoder chunks. One large string is a single chunk, so it is
    encoded whole, bounded by the transport frame; the caller runs this off the event loop.
    A rendering the encoder refuses is not within the bound.
    """
    import json

    seen = 0
    try:
        for chunk in json.JSONEncoder(indent=2).iterencode(params):
            seen += len(chunk)
            if seen > DISPATCH_INPUT_MAX_CHARS:
                return False
    except (TypeError, ValueError, RecursionError):
        return False
    return True


__all__ = [
    "DISPATCH_INPUTS_KEPT",
    "DISPATCH_INPUT_MAX_CHARS",
    "DISPATCH_KEY_MAX_CHARS",
    "DISPATCH_NAME_MAX_CHARS",
    "NATIVE_CHILD_ROSTER_CAP",
    "input_within_bound",
    "liveness_key",
    "note_parent",
    "run_is_held",
]
