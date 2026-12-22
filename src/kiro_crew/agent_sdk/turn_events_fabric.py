"""The Runtime Fabric's reads of ACP turn events, through the agent-backend boundary.

:mod:`kiro_crew.messaging.driver_fabric` reads the re-send's events by value; they are the
objects :mod:`kiro_crew.acp.types` binds. :mod:`kiro_crew.spawn_receipts_fabric` reads a
kiro-cli result's text with main's own parser. Only those two import this module, and
both load only with the fabric on.
"""

from __future__ import annotations

from kiro_crew.acp._dispatch_parts.tool_result_events import _mcp_result_text
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, EVENT_STEER_CONSUMED, AcpEvent

__all__ = ["EVENT_PERMISSION_REQUEST", "EVENT_STEER_CONSUMED", "AcpEvent", "_mcp_result_text"]
