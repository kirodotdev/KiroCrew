"""What an array session on a spec will not be handed, read from the spec alone.

The session array's own withhold rule (``session_mcp.session_mcp_servers``
*withheld_out*), asked before any session starts, so a Bot's capability surfaces
can name a server its worker on claude or codex will not get
(``mate_capability_catalog.spec_unusable``, through ``agent_sdk.array_withheld``).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp.mcp_relay_launch import hideable_tools
from kiro_crew.acp.mcp_session_report import WITHHELD_TOOL_LIMIT
from kiro_crew.acp.session_mcp import (
    CONTROL_PLANE_SERVERS,
    _global_settings,
    session_mcp_disabled_servers,
    session_mcp_disabled_tools,
    session_mcp_servers,
)


def spec_withheld(
    agent: str, spec: dict[str, Any], *, tool_limit_withheld: bool
) -> tuple[tuple[str, str], ...]:
    """``(server, reason code)`` for each server of *spec* an array session of *agent*
    will not get, decided before any session starts.

    The same rule the session array applies (``session_mcp.session_mcp_servers``
    *withheld_out*, with only the ``disabled`` switches muted, as
    ``SessionMcpProjection.withheld`` keeps them). *tool_limit_withheld* adds each
    server a switched-off tool withholds whole, for a harness that hides one through
    Crew's relay: a pattern the relay cannot match (codex: ``codex_withheld_servers``).

    shortcut: a withdrawn worker stub and a work-ledger server narrowed per tool
    depend on the start, so a live session's report names those. Blocking (reads the
    global settings and the MCP config).
    """
    settings = _global_settings()
    held: dict[str, str] = {}
    session_mcp_servers(
        agent,
        spec=spec,
        muted=session_mcp_disabled_servers(spec, settings),
        withheld_out=held,
    )
    if tool_limit_withheld:
        disabled_tools = session_mcp_disabled_tools(agent, spec=spec, settings=settings)
        _hidden, unhideable = hideable_tools(disabled_tools)
        for name in sorted(unhideable - frozenset(CONTROL_PLANE_SERVERS)):
            if name in _servers_of(spec):
                held.setdefault(name, WITHHELD_TOOL_LIMIT)
    return tuple(held.items())


def _servers_of(spec: Any) -> dict[str, Any]:
    """*spec*'s ``mcpServers`` block, or ``{}``."""
    raw = spec.get("mcpServers") if isinstance(spec, dict) else None
    return raw if isinstance(raw, dict) else {}
