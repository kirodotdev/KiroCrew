"""Match an approved Antigravity ask to the step that ran under another id.

Google Antigravity 1.4.4 asks about a file write (``write_to_file``) under a 32-hex
prompt id, then runs the approved step and reports it ``completed`` under
``<session>:<step>``, an id no permission request named. Read by
``AcpClient._tripwire_pi_gate``, so such a completion is not taken for a call the
gate never saw. Reached only on a session that arms the unasked-call tripwire.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.acp._dispatch_parts.tool_call_identity import (
    _antigravity_named_paths,
    harness_tool_name,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient


logger = logging.getLogger(__name__)

#: Open asks kept per session; the oldest record is dropped past it.
MAX_ASKS_KEPT = 64
#: Files one record may name, and the length of each file and of the ask's id (its
#: name is held to MAX_HARNESS_TOOL_NAME_LEN by ``harness_tool_name``). A call past
#: either is never matched: its targets would be checked only in part.
MAX_PATHS_PER_ASK = 32
MAX_PATH_LEN = 4096
MAX_ASK_ID_LEN = 256


def _on_antigravity(client: AcpClient) -> bool:
    return client.backend == ACP_BACKEND_ANTIGRAVITY


def _paths(params: object) -> frozenset[str] | None:
    """The file targets *params* names, or None when they are past the bounds."""
    if not isinstance(params, dict):
        return frozenset()
    paths = frozenset(_antigravity_named_paths(params))
    if len(paths) > MAX_PATHS_PER_ASK or any(len(path) > MAX_PATH_LEN for path in paths):
        return None
    return paths


def note_antigravity_asked_tool(client: AcpClient, tool_call_id: str, tool_call: dict) -> None:
    """Remember the built-in and the file targets an Antigravity permission request named.

    Read off the request's own ``Run <name>?`` title and ``rawInput``, because the
    prompt id it asks under is named by no ``tool_call`` frame. An ask past a bound
    is not recorded, so it vouches for no other id.
    """
    if not _on_antigravity(client):
        return
    asked_tool = getattr(client, "_antigravity_asked_tool", None)
    if asked_tool is None:
        return
    asked_tool.pop(tool_call_id, None)
    paths = _paths(tool_call.get("rawInput"))
    if paths is None or len(tool_call_id) > MAX_ASK_ID_LEN:
        logger.warning(
            "Google Antigravity gate: an ask is past the bounds of its record, so it "
            "is matched to no step that completes under another id"
        )
        return
    if len(asked_tool) >= MAX_ASKS_KEPT:
        del asked_tool[next(iter(asked_tool))]
        logger.warning(
            "Google Antigravity gate: more than %d open asks; the oldest is matched to "
            "no step that completes under another id",
            MAX_ASKS_KEPT,
        )
    name = harness_tool_name(tool_call, backend=ACP_BACKEND_ANTIGRAVITY)
    asked_tool[tool_call_id] = (name, paths)


def forget_antigravity_ask(client: AcpClient, tool_call_id: str) -> None:
    """Drop the record of an ask whose own call reached its terminal frame."""
    getattr(client, "_antigravity_asked_tool", {}).pop(tool_call_id, None)


def consume_antigravity_step_ask(
    client: AcpClient, update: dict[str, Any], tool_call_id: str
) -> bool:
    """Whether an unasked completed Antigravity call ran under an approved ask's id.

    The completion consumes ONE ask Crew approved (asked, answered, not denied) that
    is still open, named the same built-in and named every file the step names, so
    one approval vouches for one run of the operation it named. An MCP call, a call
    whose name or file targets were never stated, and a call no open approval covers
    match nothing and stay unasked.
    """
    if not _on_antigravity(client):
        return False
    asked_tool = getattr(client, "_antigravity_asked_tool", None)
    if not asked_tool:
        return False
    if getattr(client, "_tool_call_mcp_server", {}).get(tool_call_id):
        return False
    name = getattr(client, "_tool_call_harness_tool_name", {}).get(
        tool_call_id
    ) or harness_tool_name(update, backend=ACP_BACKEND_ANTIGRAVITY)
    stated = _paths(update.get("rawInput"))
    cached = _paths(getattr(client, "_tool_call_params", {}).get(tool_call_id))
    if not name or stated is None or cached is None or not stated | cached:
        return False
    targets = stated | cached
    pending = set(getattr(client, "_pi_gate_request_tool", {}).values())
    for ask_id, (ask_name, ask_paths) in asked_tool.items():
        if (
            ask_name == name
            and targets <= ask_paths
            and ask_id in client._pi_gate_asked_ids
            and ask_id not in client._pi_gate_denied_ids
            and ask_id not in pending
        ):
            client._pi_gate_asked_ids.discard(ask_id)
            del asked_tool[ask_id]
            return True
    return False
