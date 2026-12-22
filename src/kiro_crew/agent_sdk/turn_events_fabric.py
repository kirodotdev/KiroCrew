"""Runtime Fabric reads of the engine's turn events, through the agent-backend boundary.

:mod:`kiro_crew.messaging.driver_fabric` reads the re-send's events by value: they are
the objects :mod:`kiro_crew.acp.types` binds. :mod:`kiro_crew.spawn_receipts_fabric`
reads a finished MCP tool call's text as the dispatcher does. Both load only with the
fabric on.
"""

from __future__ import annotations

from kiro_crew.acp._dispatch_parts.tool_result_events import _mcp_result_text as mcp_result_text
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, EVENT_STEER_CONSUMED, AcpEvent

__all__ = ["EVENT_PERMISSION_REQUEST", "EVENT_STEER_CONSUMED", "AcpEvent", "mcp_result_text"]
