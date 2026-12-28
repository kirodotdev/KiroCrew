"""What the default agent's spec lets run without a card, and Ask on one of its tools.

A server added on the MCP Servers page gets a whole-server ``@server`` grant in the
default agent's ``allowedTools``, so its tools run with no approval card and no entry in
the grant list of :mod:`kiro_crew.dashboard.always_allow_tool`. The tool lists read both
places. Asking first for one tool takes the whole-server grant away with the mount-only
stamp (``mcp_provenance.MOUNT_ONLY_KEY``) and writes one ``@server/tool`` entry for each
of the server's other tools, so those keep running as they did.
"""

from __future__ import annotations

from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import Any

#: Why no tool of a server can be set to Ask here: its whole-server grant comes from
#: Kiro Crew, an app or another config file, and the next rebuild would write it back.
ASK_REFUSAL_NOT_ADDED_HERE = "not_added_here"

#: The tool part that stands for a whole-server grant.
_WHOLE_SERVER = "*"
#: Characters KAS reads no grant from in an entry's tool part (``kas_permissions``).
_NOT_A_GRANT = frozenset("?[]{}!\\")


def _tool_part(entry: Any, alias: str) -> str:
    """The tool pattern an ``allowedTools`` *entry* grants for *alias*, or ``""``."""
    if entry == f"@{alias}":
        return _WHOLE_SERVER
    prefix = f"@{alias}/"
    if not isinstance(entry, str) or not entry.startswith(prefix):
        return ""
    part = entry[len(prefix) :]
    return "" if _NOT_A_GRANT.intersection(part) else part


def allowed_tools(server: str) -> list[str]:
    """The tool patterns of *server* the default agent runs without asking (blocking I/O).

    ``["*"]`` is the whole-server grant. An entry the governance ceiling withholds now is
    left out, and so is a server a Connection bridges, whose gateway proxy asks itself.
    """
    from kiro_crew.agent import AGENT_FILENAME, kiro_agents_dir_path
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.connections.crew_oauth_proxy import serves_connection
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.governance import may_skip_gate_now

    if serves_connection(server):
        return []
    spec = _read_agent_spec(
        kiro_agents_dir_path() / AGENT_FILENAME, operation="tool_grants", source="dashboard"
    )
    listed = (spec or {}).get("allowedTools")
    alias = mcp_server_alias(server)
    parts = [
        part
        for entry in (listed if isinstance(listed, list) else ())
        if (part := _tool_part(entry, alias)) and may_skip_gate_now(entry)
    ]
    return [_WHOLE_SERVER] if _WHOLE_SERVER in parts else list(dict.fromkeys(parts))


def covers(patterns: list[str], tool: str) -> bool:
    """Whether *patterns* (:func:`allowed_tools`) let *tool* run without asking."""
    return any(fnmatchcase(tool, pattern) for pattern in patterns)


def ask_refusal(server: str, patterns: list[str]) -> str:
    """Why no tool of *server* can be set to Ask, or ``""`` (blocking I/O)."""
    from kiro_crew.dashboard.always_allow_tool import server_is_crew_owned
    from kiro_crew.dashboard.handlers.mcp_config_entries import _get_kirocrew_entry
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server

    if not patterns:
        return ""
    if server_is_crew_owned(server) or (
        _WHOLE_SERVER in patterns and not mcp_entry_installs_server(_get_kirocrew_entry(server))
    ):
        return ASK_REFUSAL_NOT_ADDED_HERE
    return ""


def _ask_in_spec(server: str, tool: str, others: list[str]) -> None:
    """Replace each entry that covers *tool* with one per tool of *others* it covered."""
    from kiro_crew.agent import AGENT_FILENAME, kiro_agents_dir_path
    from kiro_crew.apps.bridges import _mcp_lock
    from kiro_crew.atomic_write import read_bytes_with_retry
    from kiro_crew.dashboard.agent_admin.agent_config import _write_installed_config
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.user_json import loads_mcp_config

    alias = mcp_server_alias(server)
    path = kiro_agents_dir_path() / AGENT_FILENAME
    with _mcp_lock(target=path):
        cfg = loads_mcp_config(read_bytes_with_retry(path).decode("utf-8"))
        listed = cfg.get("allowedTools")
        kept: list[Any] = []
        for entry in listed if isinstance(listed, list) else []:
            part = _tool_part(entry, alias)
            if not part or not fnmatchcase(tool, part):
                kept.append(entry)
        kept += [ref for name in others if (ref := f"@{alias}/{name}") not in kept]
        cfg["allowedTools"] = kept
        _write_installed_config(path, cfg)


def ask_first(server: str, tool: str, still: Callable[[], bool]) -> None:
    """Write what makes *tool* of *server* ask before it runs; :func:`now_asks` follows.

    Blocking; run under the MCP config file lock. The stamp is written before the spec:
    a write that fails in between leaves tools asking, never one running unasked. A tool
    the server's last check did not name asks too. *still*, a teammate's recheck, is
    asked right before the first write and raises ``always_allow_tool.AccessEnded``.
    """
    from kiro_crew.dashboard.always_allow_tool import AccessEnded, tool_ref
    from kiro_crew.dashboard.handlers.mcp_config_entries import (
        _get_kirocrew_entry,
        _replace_kirocrew_spec,
    )
    from kiro_crew.mcp_discovery_probe_state import probe_metadata
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

    patterns = allowed_tools(server)
    checked = probe_metadata(server)
    others = [
        name
        for name in (checked.tools if checked else [])
        if name != tool and tool_ref(server, name) and covers(patterns, name)
    ]
    if not still():
        raise AccessEnded
    if _WHOLE_SERVER in patterns:
        entry = _get_kirocrew_entry(server)
        if entry is None or not _replace_kirocrew_spec(server, {**entry, MOUNT_ONLY_KEY: True}):
            return
    _ask_in_spec(server, tool, others)


def now_asks(server: str, tool: str) -> bool:
    """Rebuild the agent specs, then say whether *tool* asks (blocking, off the lock)."""
    from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec

    rebuild_agent_spec("MCP tool set to Ask")
    return not covers(allowed_tools(server), tool)
