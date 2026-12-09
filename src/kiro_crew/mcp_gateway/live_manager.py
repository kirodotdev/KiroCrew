"""The broker manager this process's gateway runs right now, or None.

The gateway orchestrator keeps its manager on itself, and the dashboard state keeps
a copy for the dashboard's routes. Code that holds neither (the KAS readiness
barrier, ``acp/mcp_spawn_gate_read.py``) reads it here. The broker publishes its
manager at the one point where a start succeeded and clears it at the one point
where it stops (``slack/gateway_runtime/mcp_broker.py``), so a stopped or
restarting broker reads as None, never as the old manager.

Imports nothing: a process without a gateway reads None at no cost.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.manager import GatewayManager

_LIVE_MANAGER: Optional["GatewayManager"] = None


def set_live_manager(manager: Optional["GatewayManager"]) -> None:
    """Publish the manager whose start succeeded, or clear it on broker stop."""
    global _LIVE_MANAGER
    _LIVE_MANAGER = manager


def live_manager() -> Optional["GatewayManager"]:
    return _LIVE_MANAGER
