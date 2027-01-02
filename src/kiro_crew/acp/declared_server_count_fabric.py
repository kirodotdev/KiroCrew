"""How many MCP servers a KAS session will connect, read before it is placed on an engine.

The lease table bounds the servers connecting on one engine (``engine_start_load_fabric``);
the placement (``providers.chat_share_fabric``) asks here what the arriving chat brings.
"""

from __future__ import annotations

import logging
from pathlib import Path

from kiro_crew.acp.harness.kas import resolve_projected_spec

logger = logging.getLogger("kiro_crew.runtime_ownership")


def count_declared_servers(agent: str, work_dir: str | Path | None) -> tuple[int, frozenset[str]]:
    """How many MCP servers a KAS session of *agent* in *work_dir* connects, and the names of
    the web ones, which its file gives a ``url``. Blocking.

    The ones its projected spec declares, and the ``mcp.json`` ones it gets beside them
    (``kas_file_servers_fabric``), whoever starts them. Zero and no name when they cannot be
    read: such a start is bounded by the start burst and its engine's free web places alone.
    """
    from kiro_crew.acp.kas_file_servers_fabric import reached_servers
    from kiro_crew.config.paths import kiro_agents_dir
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    try:
        spec, folder = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)
        declared = dict(spec.get("mcpServers") or {})
        servers = {name: e for name, e in declared.items() if not mcp_entry_is_muted(e)}
        servers.update(reached_servers(agent, spec, folder, work_dir))
    except Exception:  # noqa: BLE001 - an uncounted start is placed as before
        logger.debug("MCP servers of %s not counted", agent, exc_info=True)
        return 0, frozenset()
    web = (name for name, entry in servers.items() if isinstance(entry, dict) and entry.get("url"))
    return len(servers), frozenset(web)
