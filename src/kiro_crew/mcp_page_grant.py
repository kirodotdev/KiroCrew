"""Which agent-spec mount an MCP page row stands for, and dropping a server's grant.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. These helpers keep that grant on the server
the row means: a row that maps to no one mount gets none.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.mcp_cleanup import _LAUNCH_KEYS, mcp_entry_names_launch
from kiro_crew.mcp_utils import mcp_server_alias, without_mcp_refs


def _launch_of(entry: Any) -> str | None:
    """What starts *entry*'s server, as one comparable string of every launch field
    (command, args, env, url, headers, transport and OAuth client).

    None when *entry* names no launch. A catalog pointer is resolved by its own key,
    so a pointer under another name is never the same server.
    """
    if not mcp_entry_names_launch(entry):
        return None
    launch = {key: entry[key] for key in _LAUNCH_KEYS if key in entry}
    return json.dumps(launch, sort_keys=True, default=repr)


def mount_is_rows_server(name: str, mounted: Any, *row_entries: Any) -> bool:
    """Whether *mounted*, the spec's entry under *name*'s alias, is the row's server.

    A row named by its own alias is that entry. A row whose name the alias rewrites
    (``ns/notes`` to ``ns-notes``) may share the alias with another server, which the
    rebuild then gives a suffixed alias, so the entry is this row's only when it
    starts exactly what one of *row_entries* (the row's own entries) starts. A launch
    the rebuild rewrote (a resolved command, say) does not match, so that row is
    mounted without a grant and its tools ask.
    """
    if name == mcp_server_alias(name):
        return True
    mine = {_launch_of(entry) for entry in row_entries} - {None}
    return _launch_of(mounted) in mine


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
