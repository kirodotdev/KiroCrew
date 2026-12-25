"""A turn's one-off notes on its surroundings: the return from hibernation, the MCP
servers it cannot use yet, what works for AWS here, and a worker's MCP servers.

Part of ``turn_message.build_message``, which decides where in the turn they go.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.context_assembly import aws_access as _aws_access
from kiro_crew.context_assembly import mcp_servers as _mcp_servers
from kiro_crew.context_assembly import worker_mcp as _worker_mcp


def append_rail_blocks(
    builder: Any,
    parts: list[str],
    *,
    session_key: Any,
    agent: Any,
    member: Any,
    project: Any,
    minimal_context: bool,
    rebuilt: bool,
    has_history: bool,
    child_window: bool,
    provider_type: str | None,
    aws_project: str | None,
) -> None:
    """Append each block this turn needs to *parts*, in order.

    *rebuilt*: the turn opens a context window (a new session, or the first turn after
    a compaction). *child_window*: it opens a fresh session, not a resumed one.
    *aws_project*: the turn's project, or its template's folder. *minimal_context* leaves out every block but the return note.
    """
    from kiro_crew import turn_timing
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.session_hibernate import return_note  # noqa: PLC0415 -- on only

        if _note := return_note(session_key, has_history=has_history):
            parts.append(_note)
    turn_timing.segment("rails.parts")
    if minimal_context:
        return
    # The MCP servers this session cannot use yet, so the model waits for a server
    # that is still starting instead of saying it does not exist.
    if _mcp_block := _mcp_servers.turn_block(builder, session_key, rebuilt=rebuilt):
        parts.append(_mcp_block)
    turn_timing.segment("rails.mcp")
    # What works for AWS in this chat, once per context window, so the model does
    # not reach for a profile flag after a failed lookup. A sub-agent's session gets
    # its one line on a fresh session's first message.
    if _aws_block := _aws_access.turn_block(
        builder,
        session_key,
        agent,
        rebuilt=rebuilt,
        child_window=child_window,
        provider_type=provider_type,
        project=aws_project,
    ):
        parts.append(_aws_block)
    turn_timing.segment("rails.aws")
    # A conductor's worker's MCP servers, so it dispatches instead of saying it
    # lacks one. Once per window and again when the names change.
    if _worker_block := _worker_mcp.turn_block(
        builder, session_key, agent, member, rebuilt=rebuilt, project=project
    ):
        parts.append(_worker_block)
    turn_timing.segment("rails.worker_mcp")
