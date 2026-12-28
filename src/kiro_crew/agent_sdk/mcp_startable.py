"""Judge an MCP server's stdio command by the rule a session's array prune applies.

``acp.mcp_startable.unstartable_reason`` decides which ``session/new`` elements
certainly cannot start. A check outside any session (a scheduled job's MCP check,
``cron_service.mcp_check``) asks the same question of a spec entry, so it reads
that one rule here rather than keeping its own copy. Application code may not
import ``kiro_crew.acp`` (``scripts/check_agent_sdk_boundary.py``), so this module
is the seam. The ACP import is made at call time, as in ``agent_specs``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def agent_carries_default_servers(agent: str) -> bool:
    """Whether *agent*'s spec carries the default agent's MCP servers."""
    from kiro_crew.acp.mcp_prune import _DEFAULT_SERVER_AGENTS

    return agent in _DEFAULT_SERVER_AGENTS


def command_unstartable(command: str, env: Mapping[str, Any] | None = None) -> str:
    """Why *command* certainly cannot start with a spec's *env*, or ``""`` when it may.

    *env* is a spec entry's ``env`` object; it becomes the ``name``/``value`` pairs
    of a ``session/new`` element, so its ``PATH`` (any case) feeds the search path.
    """
    from kiro_crew.acp.mcp_startable import unstartable_reason

    pairs = [{"name": str(k), "value": v} for k, v in (env or {}).items()]
    return unstartable_reason({"command": command, "env": pairs})
