"""The Runtime Fabric's tools a multi-agent channel's agent may never call.

``channel._blocked_tool_named`` matches main's list
(``channel_containment.CHANNEL_AGENT_BLOCKED_TOOLS``) always and, with the switch on,
these as well, with the same tool-boundary rule. Loaded only on.
"""

from __future__ import annotations

import re

#: Adds MCP servers to a running worker and writes a decide on its item:
#: ``work_dispatch``'s containment reason.
FABRIC_BLOCKED_TOOLS: tuple[str, ...] = ("work_grant_mcp",)

# The boundary rule of ``channel._BLOCKED_TOOL_RE``, over the fabric's names.
_FABRIC_BLOCKED_RE = re.compile(
    r"(?<![\w.\-/])(" + "|".join(re.escape(t) for t in FABRIC_BLOCKED_TOOLS) + r")(?![\w.\-/])"
)


def names_fabric_tool(normalized: str) -> bool:
    """Whether *normalized* (``_blocked_tool_named``'s form) names one of these as a tool."""
    return bool(_FABRIC_BLOCKED_RE.search(normalized))
