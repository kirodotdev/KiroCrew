"""What application code reads of the MCP servers a KAS engine starts itself.

The agent-SDK boundary in front of ``acp.kas_engine_native``: the session verdict
(``fabric_session_verdict``) asks it at a placement and before a child takes its
parent's engine. The ACP owner is looked up when called, so a patch on it is reached.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.fabric_session_verdict import Tri


def engine_native(backend: str, agent: str, work_dir: str | Path | None, session_key: str) -> Tri:
    """:func:`kiro_crew.acp.kas_engine_native.engine_native`. Blocking."""
    from kiro_crew.acp import kas_engine_native

    return kas_engine_native.engine_native(backend, agent, work_dir, session_key)


__all__ = ["engine_native"]
