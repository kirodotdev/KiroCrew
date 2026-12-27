"""Which agent-spec mount an MCP page row stands for, and dropping a server's grant.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. These helpers keep that grant on the server
the row means: a row that maps to no one mount gets none.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_provenance import COPIED_KEY, SOURCE_KEY
from kiro_crew.mcp_utils import mcp_server_alias, without_mcp_refs


def row_maps_to_one_mount(name: str, mounts: Any, *scopes: Any) -> bool:
    """Whether the mount under row *name*'s alias is provably that row's own server.

    Yes only when exactly one key of the row's config files (*scopes*) maps to the
    alias, no ``<n>``-suffixed sibling shares the alias family in the agent spec's
    *mounts* (how the rebuild mounts the second of two servers that share a name),
    and the mount is absent (the enable path copies the row's entry in) or a copy of
    a config file's entry (:data:`~kiro_crew.mcp_provenance.COPIED_KEY`) that no app
    stamped. An app's, the edition's, a built-in or a hand-written entry is none of
    those. A row answered no is mounted without a grant, so its tools ask.
    """
    from kiro_crew.agent import _is_alias_family  # the materialization's facade

    alias = mcp_server_alias(name)
    keys = {
        key
        for scope in scopes
        if isinstance(scope, dict)
        for key in scope
        if isinstance(key, str) and mcp_server_alias(key) == alias
    }
    if len(keys) != 1:
        return False
    mounts = mounts if isinstance(mounts, dict) else {}
    family = (k for k in mounts if k != alias)
    if any(_is_alias_family(k, alias) or _is_alias_family(alias, k) for k in family):
        return False
    mounted = mounts.get(alias)
    if mounted is None:
        return True
    return (
        isinstance(mounted, dict) and mounted.get(COPIED_KEY) is True and SOURCE_KEY not in mounted
    )


def strip_whole_server_grant(cfg: dict, alias: str) -> bool:
    """Drop the bare ``@alias`` from *cfg*'s ``allowedTools``, keeping per-tool grants."""
    granted = cfg.get("allowedTools")
    if not isinstance(granted, list):
        return False
    kept = without_mcp_refs(granted, (alias,), per_tool=False)
    if len(kept) == len(granted):
        return False
    granted[:] = kept
    return True
