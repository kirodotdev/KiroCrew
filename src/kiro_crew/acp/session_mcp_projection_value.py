"""What a backend derives from the agent spec for one session, from one parse of it.

Built by :func:`kiro_crew.acp.session_mcp.session_mcp_projection`, whose module stays the
import path callers use (``session_mcp.SessionMcpProjection``).
"""

from __future__ import annotations

from typing import Any, NamedTuple

from kiro_crew.acp.session_mcp_tools_allowlist import ToolsAllowlist


class SessionMcpProjection(NamedTuple):
    """Everything a backend derives from the agent spec, from ONE parse of it."""

    #: The translated ``mcpServers`` array (:func:`session_mcp_servers`).
    servers: list[dict[str, Any]]
    #: Servers whose per-tool narrowing forces withholding them
    #: (:func:`session_mcp_restricted_servers`).
    restricted: frozenset[str]
    #: Every ``(server, tool)`` the spec switches off, no server exempt
    #: (:func:`session_mcp_disabled_tools`).
    disabled_tools: frozenset[tuple[str, str]]
    #: Servers switched off WHOLE by ``disabled: true``
    #: (:func:`session_mcp_disabled_servers`). Separate from ``restricted`` because
    #: no backend has a per-call form for it, so nothing may mount one.
    disabled_servers: frozenset[str]
    #: The ``tools`` allowlist the translated half was filtered by, so a caller
    #: appending elements of its own (pooled stubs) can hold them to the same one.
    #: Its ``muted`` adds the servers the agent's own exclusions withhold whole, kept
    #: out of ``disabled_servers``, which KAS's member paths read too.
    allowlist: ToolsAllowlist
    #: The ``agent.DerivedSpecSnapshot`` the spec above was verified against, or
    #: ``None`` for an agent that mirrors nothing. The array IS where an array-backed
    #: host consumes the spec, so the caller re-verifies THIS after ``session/new`` /
    #: ``session/load`` -- one snapshot per consumed load.
    derived_spec_snapshot: Any = None
    #: Whether the spec declares ``"tools": []`` -- an explicit, empty list, not a
    #: missing key (which means "no restriction stated", the ordinary default). The
    #: allowlist above already reduces both to "mount nothing", which answers the
    #: MCP-array question; this answers a different one an ``AcpClient`` session
    #: asks of the SAME parse: does this agent claim zero tools at all, including
    #: the harness's own native ones the array has no opinion on. See
    #: ``AcpClient._spec_zero_tools``.
    zero_tools: bool = False
    agent_spec: dict[str, Any] | None = None
    #: ``(server, reason code)`` per spec server :attr:`servers` leaves out; a mute only
    #: when it is a ``disabled`` switch, since the agent's own exclusions are not one.
    withheld: tuple[tuple[str, str], ...] = ()
