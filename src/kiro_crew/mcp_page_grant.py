"""Which agent-spec mount an MCP page row stands for, and dropping a server's grant.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. These helpers keep that grant on the server
the row means: a row that maps to no one mount gets none.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_provenance import COPIED_KEY
from kiro_crew.mcp_utils import mcp_server_alias, without_mcp_refs


def row_maps_to_one_mount(name: str, mounts: Any, *scopes: Any) -> bool:
    """Whether row *name* stands for exactly one server under its alias.

    Each of these answers no: two keys of the row's config files (*scopes*) share the
    alias; the agent spec's *mounts* hold a ``<alias>-<n>`` sibling, which is how the
    rebuild mounts the second of two servers that share it; or *name* is not its own
    alias (a raw ``ns/notes``) and the alias already holds a server no config file
    was copied from (:data:`~kiro_crew.mcp_provenance.COPIED_KEY`), such as an app's
    or the edition's. A row answered no is mounted without a grant, so its tools ask
    until the next rebuild decides.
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
    if len(keys) > 1:
        return False
    mounts = mounts if isinstance(mounts, dict) else {}
    if any(key != alias and _is_alias_family(key, alias) for key in mounts):
        return False
    if name == alias or alias not in mounts:
        return True
    mounted = mounts[alias]
    return isinstance(mounted, dict) and mounted.get(COPIED_KEY) is True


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
