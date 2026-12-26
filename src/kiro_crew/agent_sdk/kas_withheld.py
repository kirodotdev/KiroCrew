"""What a KAS session on a spec will not be handed, for code outside the ACP layer.

Application code reaches the agent backend through :mod:`kiro_crew.agent_sdk`, so a
Bot's capability surfaces (``mate_capability_catalog.spec_unusable``) ask here rather
than importing the KAS projection themselves.
"""

from __future__ import annotations

from typing import Any


def spec_withheld(agent: str, spec: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """``(server, reason code)`` for each server a KAS session of *agent* on *spec*
    will not get, decided before any session starts
    (``acp.harness.kas_spec_projection.spec_withheld``). Blocking."""
    from kiro_crew.acp.harness.kas_spec_projection import spec_withheld as _spec_withheld

    return _spec_withheld(agent, spec)
