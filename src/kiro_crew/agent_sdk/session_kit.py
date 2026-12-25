"""The MCP servers a session mounts, as their spec entries, for code outside the ACP layer.

The auto events shim (``channel_host.auto_boot``) starts its own copy of a kit server
only when the session's harness would mount that server itself, so it asks here
rather than importing ``acp.session_mcp`` and re-deriving the session's kit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def session_kit_entries(
    agent: str, work_dir: str | Path | None, session_key: str
) -> dict[str, dict[str, Any]]:
    """``{server: spec entry}`` for each server a session of *agent* in *work_dir* mounts.

    The entries are the effective spec's (a trusted project spec for *work_dir*
    included), less every server ``acp.session_mcp.session_mcp_projection`` withholds:
    switched off in any scope, the spec's own exclusions, and any server its ``tools``
    allowlist does not reference. Blocking: it parses the spec and the settings file.
    """
    from kiro_crew.acp.session_mcp import session_mcp_projection

    projection = session_mcp_projection(agent, work_dir=work_dir, session_key=session_key)
    mounted = {e.get("name") for e in projection.servers if isinstance(e, dict)}
    spec = projection.agent_spec
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {str(k): dict(v) for k, v in servers.items() if k in mounted and isinstance(v, dict)}


def tools_allowlist_grants(spec: Any, server: str) -> bool:
    """Whether *spec*'s ``tools`` allowlist references *server*, which is when kiro-cli
    loads it (``@server``, ``@server/tool`` or the bare ``*``). A spec with no list
    references nothing, as ``acp.session_mcp_tools_allowlist.ToolsAllowlist`` reads it."""
    from kiro_crew.agent_sdk.mcp_refs import parse_tools_refs

    tools = spec.get("tools") if isinstance(spec, dict) else None
    grant_all, refs = parse_tools_refs(tools if isinstance(tools, list) else [])
    return grant_all or server in refs


def mate_kit_entries(spec: Any) -> dict[str, dict[str, Any]]:
    """``{server: entry}`` a mate-owned Bot's own *spec* mounts: those its ``tools``
    references (:func:`tools_allowlist_grants`), less those its own exclusions
    withhold whole (``@server``, ``@server/*``, every server), as
    ``acp.default_crew_servers.withheld_whole`` reads them for a session array."""
    from kiro_crew.acp.default_crew_servers import withheld_whole

    declared = spec.get("mcpServers") if isinstance(spec, dict) else None
    if not isinstance(declared, dict):
        return {}
    withheld = withheld_whole(spec, declared)
    return {
        str(k): dict(v)
        for k, v in declared.items()
        if isinstance(v, dict) and tools_allowlist_grants(spec, str(k)) and k not in withheld
    }
