"""What a claude, codex or opencode session will not be handed, for code outside the ACP layer.

The twin of :mod:`kiro_crew.agent_sdk.kas_withheld` for the harnesses that are handed
a session array: a Bot's capability surfaces (``mate_capability_catalog.spec_unusable``)
ask here rather than importing ``acp.session_mcp_withheld`` themselves.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX


def array_spec_withheld(
    agent: str, spec: dict[str, Any], backend: str
) -> tuple[tuple[str, str], ...]:
    """``(server, reason code)`` for each server a *backend* session of *agent* on *spec*
    will not get, decided before any session starts (``acp.session_mcp_withheld.spec_withheld``).
    Empty for a backend other than claude and codex, which mounts by its own rule.
    Codex alone withholds a server whole for a switched-off tool, and only for a pattern
    Crew's relay cannot match. Blocking."""
    if backend not in (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX):
        return ()
    from kiro_crew.acp.session_mcp_withheld import spec_withheld

    return spec_withheld(agent, spec, tool_limit_withheld=backend == ACP_BACKEND_CODEX)


def opencode_admitted_stub_servers() -> frozenset[str]:
    from kiro_crew.providers.mirrors.opencode import admitted_stub_servers

    return admitted_stub_servers()
