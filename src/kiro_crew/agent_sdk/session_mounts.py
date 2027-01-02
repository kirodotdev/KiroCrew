"""The MCP entries a live session was sent, as ``(name, entry)`` pairs.

Which entries a session mounted is ACP knowledge (the array a handle recorded once it
was sent, the KAS agent entry the session runs now, the array a session-array client
was sent, and Crew's KAS launcher), so it is read here and the caller gets plain
entries: one KAS starts through the launcher comes back as the launch its snapshot
holds, and only when it is exactly the launcher entry Crew wrote.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on


def mounted_mcp_entries(client: Any) -> list[tuple[Any, Any]]:
    """``(name, entry)`` for each MCP server *client*'s session was sent.

    *client* is a turn's provider or client. Never resolves a cold array cache.
    Blocking (a launch snapshot is read).
    """
    from kiro_crew.acp.kas_agents import active_registered_entry
    from kiro_crew.acp.kas_env_launch import launched_from

    runtime = getattr(client, "_client", None)
    named: list[tuple[Any, Any]] = []
    for holder in (client, runtime):
        for source in (
            getattr(getattr(holder, "_handle", None), "_mcp_wire_servers", None),
            getattr(holder, "_session_mcp_cache", None),
        ):
            for element in source if isinstance(source, list) else ():
                named.append((element.get("name") if isinstance(element, dict) else None, element))
    entries = getattr(client, "kas_registered_agents", None)
    if isinstance(entries, list) and entries:
        agent = getattr(client, "kas_projected_agent", "")
        mode = getattr(client, "kas_active_mode_id", "")
        entry = active_registered_entry(
            entries, agent if isinstance(agent, str) else "", mode if isinstance(mode, str) else ""
        )
        servers = entry.get("mcpServers") if isinstance(entry, dict) else None
        named.extend(servers.items() if isinstance(servers, dict) else ())
    if runtime_fabric_on():
        # Each session's own server starts through one more launcher, outside that one.
        from kiro_crew.acp.kas_mcp_lazy_launch import unwrapped

        named = [(name, unwrapped(raw) or raw) for name, raw in named]
    return [(name, launched_from(raw) or raw) for name, raw in named]
