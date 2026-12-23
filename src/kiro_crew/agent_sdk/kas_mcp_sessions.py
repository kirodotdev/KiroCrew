"""What application code reads of KAS's per-session MCP scope and launch cache.

The agent-SDK boundary in front of ``acp.kas_mcp_session_scope`` and
``acp.kas_mcp_lazy_launch``: the gateway's per-chat copy names a chat's scope the
way the launcher does, finds the launcher's record directory and reads a server's
opt-out of it, and the sub-agent
start paths share a parent's scope with its child. Each name is read from its ACP
owner on every import (:pep:`562`), so a caller gets the owner's own object, a patch
on the owner reaches it, and importing this module loads no ACP module.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.kas_mcp_lazy_launch import cache_dir as cache_dir
    from kiro_crew.acp.kas_mcp_lazy_launch import opted_out as opted_out
    from kiro_crew.acp.kas_mcp_session_scope import SESSION_SCOPE_ENV as SESSION_SCOPE_ENV
    from kiro_crew.acp.kas_mcp_session_scope import session_scope as session_scope
    from kiro_crew.acp.kas_mcp_session_scope import share_parent_scope as share_parent_scope

_OWNED = {
    "SESSION_SCOPE_ENV": "kiro_crew.acp.kas_mcp_session_scope",
    "cache_dir": "kiro_crew.acp.kas_mcp_lazy_launch",
    "opted_out": "kiro_crew.acp.kas_mcp_lazy_launch",
    "session_scope": "kiro_crew.acp.kas_mcp_session_scope",
    "share_parent_scope": "kiro_crew.acp.kas_mcp_session_scope",
}

__all__ = ["SESSION_SCOPE_ENV", "cache_dir", "opted_out", "session_scope", "share_parent_scope"]


def __getattr__(name: str) -> Any:
    """Read *name* from the ACP module that owns it."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)
