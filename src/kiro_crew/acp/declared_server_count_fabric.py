"""How many MCP servers a KAS session will connect, read before it is placed on an engine.

The lease table bounds the servers connecting on one engine (``engine_start_load_fabric``);
the placement (``providers.chat_share_fabric``) asks here what the arriving chat brings.
"""

from __future__ import annotations

import logging
from pathlib import Path

from kiro_crew.acp.harness.kas import resolve_projected_spec

logger = logging.getLogger("kiro_crew.runtime_ownership")


def count_declared_servers(agent: str, work_dir: str | Path | None) -> int:
    """How many MCP servers a KAS session of *agent* in *work_dir* connects. Blocking.

    The names its projected spec and the user's own ``mcp.json`` launch, each once. 0 when
    they cannot be read: such a start is bounded by the start burst alone.
    """
    from kiro_crew.config.paths import kiro_agents_dir, kiro_home
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted
    from kiro_crew.user_json import load_mcp_servers

    try:
        spec, _ = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)
        entries = dict(spec.get("mcpServers") or {})
        if spec.get("includeMcpJson") is not False:
            entries = {**load_mcp_servers(kiro_home() / "settings" / "mcp.json"), **entries}
    except Exception:  # noqa: BLE001 - an uncounted start is placed as before
        logger.debug("MCP servers of %s not counted", agent, exc_info=True)
        return 0
    return sum(1 for entry in entries.values() if not mcp_entry_is_muted(entry))
