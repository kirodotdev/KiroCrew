"""What application code reads of a KAS engine's MCP servers before a session joins it.

The agent-SDK boundary in front of ``acp.kas_engine_native``: the session verdict
(``fabric_session_verdict``) asks it at a placement and before a child takes its
parent's engine. The ACP owner is looked up when called, so a patch on it is reached.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.fabric_session_verdict import Tri


def engine_native(backend: str, agent: str, work_dir: str | Path | None, session_key: str) -> Tri:
    """:func:`kiro_crew.acp.kas_engine_native.engine_native`. Blocking."""
    from kiro_crew.acp import kas_engine_native

    return kas_engine_native.engine_native(backend, agent, work_dir, session_key)


def child_outgrows(
    runtime: Any,
    parent: tuple[str, str | Path | None, str],
    child: tuple[str, str | Path | None, str],
) -> bool:
    """:func:`kiro_crew.acp.kas_deferral_share_fabric.child_outgrows`. Blocking."""
    from kiro_crew.acp import kas_deferral_share_fabric

    return kas_deferral_share_fabric.child_outgrows(runtime, parent, child)


__all__ = ["child_outgrows", "engine_native"]
