"""When an MCP page switch may write a server's whole-server grant, and dropping one.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. A grant is written only onto the row's own
copy: the entry the same enable copies in from the row's config key, or an earlier
copy of it that still launches the same server. Anything else is mounted without
one, so its tools ask until the next rebuild decides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kiro_crew.mcp_provenance import COPIED_KEY, DERIVED_KEY, SOURCE_KEY
from kiro_crew.mcp_utils import mcp_server_alias, without_mcp_refs
from kiro_crew.user_json import loads_user_jsonc


def read_store_servers(path: Path) -> dict | None:
    """The store's ``mcpServers``: ``{}`` when the file is absent, ``None`` when unreadable."""
    try:
        data = loads_user_jsonc(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    servers = data.get("mcpServers", {}) if isinstance(data, dict) else None
    return servers if isinstance(servers, dict) else None


def row_maps_to_one_mount(name: str, mounts: Any, *scopes: Any) -> bool:
    """Whether the grant for row *name* lands on the row's own copy of its server.

    Yes only when every config file in *scopes* was read (``None`` is a failed read),
    exactly one key of them maps to the alias and every file holding it holds the
    same entry, and no other config key or mount of the agent spec's *mounts* shares a
    ``<base>-<n>`` family with the alias (either way round). The mount under the alias
    must then be absent (this enable copies the entry in) or Kiro Crew's own copy of
    it: stamped :data:`~kiro_crew.mcp_provenance.COPIED_KEY`, carrying no app or
    provenance stamp, and launching what the entry declares: the same
    launch keys as written, or as the rebuild renders them (``mcp_sources._same_launch``,
    with ``env.PATH`` left out as the rebuild's stale-copy check does). A ``null`` or any other mount gets nothing.
    """
    from kiro_crew.agent import _is_alias_family  # the materialization's facade
    from kiro_crew.agent import mcp_aliases, mcp_sources

    alias = mcp_server_alias(name)
    if any(scope is None for scope in scopes) or not isinstance(mounts, dict):
        return False
    named = [(k, v) for scope in scopes if isinstance(scope, dict) for k, v in scope.items()]
    own = [(k, v) for k, v in named if isinstance(k, str) and mcp_server_alias(k) == alias]
    if len({k for k, _ in own}) != 1 or any(v != own[0][1] for _, v in own):
        return False
    others = {mcp_server_alias(k) for k, _ in named if isinstance(k, str)} | set(mounts)
    if any(
        o != alias and (_is_alias_family(o, alias) or _is_alias_family(alias, o)) for o in others
    ):
        return False
    if alias not in mounts:
        return True
    mounted, entry = mounts[alias], own[0][1]
    if not (isinstance(mounted, dict) and isinstance(entry, dict)):
        return False
    if mounted.get(COPIED_KEY) is not True or SOURCE_KEY in mounted or DERIVED_KEY in mounted:
        return False
    from kiro_crew.mcp_cleanup import _LAUNCH_KEYS

    if all(mounted.get(k) == entry.get(k) for k in _LAUNCH_KEYS):  # the enable's raw copy
        return mcp_sources._declares_server(entry)
    sans_path = mcp_aliases._sans_env_path
    return mcp_sources._same_launch(sans_path(mounted), sans_path(entry), server=alias)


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
