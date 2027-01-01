"""The runtime fabric's half of :mod:`kiro_crew.acp.runtime_session_setup`.

Fabric-only: each function is reached from one switch branch in its main twin, so
main's start path never loads this module or the HTTP front it calls.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import child_spawn_record
from kiro_crew.acp import claude_strict_fabric as strict_fabric
from kiro_crew.acp.joined_session_folder import _join_crew_folder
from kiro_crew.acp.mcp_session_report import active_custom_agent
from kiro_crew.acp.mcp_start_history_fabric import note_down
from kiro_crew.agent import _mcp_registry_mode
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HTTP_CREW_MCP
from kiro_crew.fabric_session_verdict import SessionFacts, http_replace_scope
from kiro_crew.mcp_gateway import http_listener, http_rule
from kiro_crew.mcp_gateway.crew_placement import (
    crew_spec_side_of,
    drop_crew_spec_side,
    session_confined,
)
from kiro_crew.mcp_gateway.http_session import granted_frame, kept_stubs, serve_over_http

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


async def ensure_joined_folder(runtime: AcpRuntime, resolved: str | Path) -> None:
    """Make the folder of a session joining a process founded elsewhere.

    The spawn never made it; one under the workspace root is made. Both the check and
    the make read the root's file, so both run in the one thread hop.
    """
    if str(resolved) != str(runtime._work_dir):
        await asyncio.to_thread(_join_crew_folder, resolved)


def grants_nothing(kas_agents: list[dict[str, Any]], active_agent: str) -> bool:
    """Whether the session's own entry grants no tool at all (the background agent)."""
    return any(
        isinstance(a, dict)
        and a.get("id") == active_agent
        and a.get("tools") == []
        and not a.get("mcpServers")
        and not a.get("allowedTools")
        for a in kas_agents
    )


def starts_a_server(params: dict[str, Any], wire_agent: str) -> bool:
    """Whether a session sent *params* may start an MCP server, and so report one. A
    tool-free one-liner (a chat's title) on an engine chats share starts none."""
    own = active_custom_agent(params, wire_agent)
    return bool(params.get("mcpServers")) or own is None or not grants_nothing([own], wire_agent)


async def without_spec_side(
    runtime: AcpRuntime, stubbed: frozenset[str], stubs: list[dict[str, Any]]
) -> tuple[frozenset[str], list[dict[str, Any]]]:
    """*stubbed* and *stubs* less the servers the session's spec keeps (one answer)."""
    spec_side = await asyncio.to_thread(crew_spec_side_of, runtime)
    return drop_crew_spec_side(stubbed, spec_side), drop_crew_spec_side(stubs, spec_side)


def note_ref_scope(harness_state: Any, scope: Any) -> None:
    """Hand a Claude shared session the scope its envelope reads."""
    from kiro_crew.acp.claude_shared_session import ClaudeSharedSession

    if isinstance(harness_state, ClaudeSharedSession):
        # Its envelope reads it as the per-session client's compose writes it. Only
        # Claude's state declares the field: Goose's and DeepSeek's are slotted.
        harness_state._mcp_ref_scope = scope
        strict_fabric.arm(harness_state)


async def served_over_http(
    runtime: AcpRuntime,
    session_key: str,
    token: str,
    entries: list[dict[str, Any]],
    work_dir: str | Path | None,
) -> list[dict[str, Any]]:
    """*entries* with the shared servers served over the HTTP front, where it runs.

    KAS speaks Streamable HTTP MCP, so a shared server needs no stub process; without
    a grant the stubs stay. Linux and macOS only: the front's socket is handed to
    gatewayd by descriptor passing. Which entries may be replaced is the session
    verdict's answer (``fabric_session_verdict.http_replace_scope``), asked at every
    assembly: none under a declared MCP registry, and only Kiro Crew's own for a chat
    whose other servers went back to the engine (``http_rule``).
    """
    socket, pid = runtime._mcp_gateway_socket, runtime.pid
    if runtime.acp_backend not in ACP_BACKENDS_HTTP_CREW_MCP or not http_listener.SUPPORTED:
        return entries
    if not socket or not pid:  # the caller sent a claim only with both
        return entries
    facts = SessionFacts(
        registry_declared=await asyncio.to_thread(_mcp_registry_mode),
        org_rule_start=http_rule.start_rule(session_key),
    )
    scope = http_replace_scope(facts)
    if scope == "none":
        return entries
    if scope == "control_plane":
        http_rule.note_handed_back_start(runtime, token, session_key)
    # Off the loop, as ``claim`` asks it: the tier read can touch the governance profile.
    confined = await asyncio.to_thread(session_confined, runtime)
    served = await serve_over_http(
        socket,
        pid,
        session_key,
        token,
        entries,
        _per_chat_launch(runtime, session_key, work_dir or ""),
        confined=confined or scope == "control_plane",
        work_dir=str(work_dir or ""),
    )
    kept = kept_stubs(token)
    # A start that gatewayd granted nothing (too busy to answer, or gone) kept every stub:
    # that says nothing of the processes.
    if kept is not None and granted_frame(token):
        note_down(list(kept.servers))
    return served


def _per_chat_launch(
    runtime: AcpRuntime, session_key: str, work_dir: str | Path
) -> dict[str, Any] | None:
    """The engine's launch for gatewayd's per-chat copies, for a backend with the HTTP front.

    The same membership table ``serve_over_http``'s caller asks. ``None`` keeps
    every stub as it is: another harness, or an engine whose spawn kept no record
    (``acp.child_spawn_record``).
    """
    if runtime.acp_backend not in ACP_BACKENDS_HTTP_CREW_MCP:
        return None
    record = child_spawn_record.record_of(runtime)
    if record is None or not work_dir:
        return None
    from kiro_crew.acp.kas_mcp_session_scope import scope_owner
    from kiro_crew.mcp_gateway.per_chat_copy import launch_wire

    return launch_wire(record, str(work_dir), scope_owner(session_key))
