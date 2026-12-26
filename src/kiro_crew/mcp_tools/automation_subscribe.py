"""The ``subscribe`` tool: wake this chat on each event of a local MCP server.

``subscribe(server, event, arguments, text)``. The gateway holds the subscription for the
chat the transport attests (``dashboard.mcp_event_sink`` on ``/api/automation``); the tool
carries NO session argument. MCP resources keep their own tool, ``resource_subscribe``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.automation_subscribe import (  # noqa: F401
    _switch_on,
    advertised,
    schemas,
)


def subscribe(name: str, args: dict[str, Any]) -> str:
    # Only the chat's own turn subscribes it; the gateway checks the key again.
    sk, err = mcp_core.require_strict_session_key(name)
    if err or not sk:
        return err or f"{name} works only from the chat's own turn."
    from kiro_crew.mcp_tools.automation import _call

    return _call(name, args)


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {"subscribe": subscribe}
