"""When an MCP page switch may write a server's whole-server grant, and dropping one.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. A grant is written only onto the entry the
same enable copies in from the row's own config key; anything else is mounted
without one, so its tools ask until the next rebuild decides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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
    """Whether enabling row *name* copies its own entry in, so the grant lands on it.

    Yes only when every config file in *scopes* was read (``None`` is a failed read),
    exactly one key of them maps to the alias and every file holding it holds the
    same entry, no other config key or mount of the agent spec's *mounts* shares a
    ``<base>-<n>`` family with the alias (either way round), and *mounts* holds no entry under the alias at
    all (not even ``null``), so this enable is the one that writes it.
    """
    from kiro_crew.agent import _is_alias_family  # the materialization's facade

    alias = mcp_server_alias(name)
    if any(scope is None for scope in scopes) or not isinstance(mounts, dict):
        return False
    if alias in mounts:
        return False
    named = [(k, v) for scope in scopes if isinstance(scope, dict) for k, v in scope.items()]
    own = [(k, v) for k, v in named if isinstance(k, str) and mcp_server_alias(k) == alias]
    if len({k for k, _ in own}) != 1 or any(v != own[0][1] for _, v in own):
        return False
    others = {mcp_server_alias(k) for k, _ in named if isinstance(k, str)} | set(mounts)
    return not any(
        o != alias and (_is_alias_family(o, alias) or _is_alias_family(alias, o)) for o in others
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
