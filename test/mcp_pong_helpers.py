"""The pong a test's stand-in MCP daemon answers, as one of this gateway's own would."""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_gateway import gatewayd


def pong_mode_fields() -> dict[str, Any]:
    """The pong fields that name the daemon's Runtime Fabric value: none with it off.

    A test whose incumbent is fit to adopt adds these to its pong. Without them the pong
    is a daemon of the other value, which a gateway with the switch on replaces
    (``manager_http_regrant.adopt_or_restart``) after a real probe of the socket path.
    """
    pong = gatewayd._pong_payload()
    return {name: pong[name] for name in ("runtime_fabric", "front_rule") if name in pong}
