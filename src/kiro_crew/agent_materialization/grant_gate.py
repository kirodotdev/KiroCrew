"""The gate a NEW grant on a user's MCP server passes at commit (rules: docs/architecture/mcp.md)."""

from __future__ import annotations

import contextvars
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import agent as agent_mod
from kiro_crew.agent_materialization import mcp_sources
from kiro_crew.agent_spec_format import without_volatile_mcp_env
from kiro_crew.mcp_cleanup import mcp_entry_installs_server, mcp_entry_is_registry_governed
from kiro_crew.mcp_utils import mcp_server_alias

FINAL_PASS: contextvars.ContextVar[bool] = contextvars.ContextVar("grant_gate_final", default=False)
_OVERLAID = ("args", "env", "headers", "headersHelper", "type")  # a commandless entry sets


class SourcesMoved(Exception):
    """The MCP files moved while read: rebuild again; on the second pass (FINAL_PASS), keep."""


def servers_read() -> tuple:
    """The user MCP files' server maps, nonce-free: the rest of a file changes on its own."""
    return tuple(
        json.dumps(without_volatile_mcp_env({"mcpServers": mcp_sources._load_scope(p)[0]}))
        for p in mcp_sources.user_mcp_files()
    )


class Gate(NamedTuple):
    """What the commit needs from the rebuild that assembled the spec."""

    servers_read: tuple
    resolve: Callable[[str, dict | None], tuple[str | None, str]]
    spec_locked: bool


def _map(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _tools(value: Any) -> set:
    return {t for t in value if isinstance(t, str)} if isinstance(value, list) else set()


def _launch_matches(entry: dict, decl: dict, alias: str, gate: Gate) -> bool:
    """Whether *entry* launches *decl*; a same-named program takes the one *decl* names."""
    if mcp_entry_is_registry_governed(decl) and mcp_entry_is_registry_governed(entry):
        return entry.get("type") == decl.get("type")
    command = decl.get("command")
    if not (isinstance(command, str) and command):
        return mcp_sources._same_launch(entry, decl, server=alias)
    command = mcp_sources.expand_spec_args([command], server=alias)[0]
    if not mcp_sources._same_launch({**entry, "command": command}, decl, server=alias):
        return False
    mounted = entry.get("command")
    declared, _ = mcp_sources._resolve_spec_command(
        command, decl.get("env"), gate.resolve, server=alias
    )
    norm = os.path.normcase
    # The name counts: two shims of one version manager are one file and two programs.
    if not (isinstance(mounted, str) and declared) or norm(os.path.basename(mounted)) != norm(
        os.path.basename(declared)
    ):
        return False
    if norm(os.path.realpath(mounted)) != norm(os.path.realpath(declared)):
        agent_mod.logger.info("MCP %s: the declared %s replaces %s", alias, declared, mounted)
        entry["command"] = declared
    return True


def judge_new_grants(
    path: Path, config: dict, sources: Any, mounted: Mapping[str, str], gate: Gate, *, clean: bool
) -> None:
    """Withhold each new grant the gate does not pass; raise :class:`SourcesMoved` when the
    MCP files moved, unless a second pass finds no usable spec: that writes, grant-free."""

    try:
        on_disk = _map(json.loads(agent_mod.read_bytes_with_retry(path))) or None
    except (OSError, ValueError):
        on_disk = None
    disk = None if clean else on_disk
    old_grants = {r for r in (disk or {}).get("allowedTools") or [] if isinstance(r, str)}
    old_servers = _map((disk or {}).get("mcpServers"))
    servers = _map(config.get("mcpServers"))
    owned = set(sources.managed_names) | set(sources.edition_claims)
    decls: dict[str, list[dict]] = {}
    over: dict[str, dict] = {}  # _OVERLAID, laid over lower scopes
    for scope in (sources.kirocrew, sources.kiro_global, sources.provider_global):
        for name, decl in scope.items():
            alias = mounted.get(name) or mcp_server_alias(name)
            if isinstance(decl, dict) and mcp_entry_installs_server(decl):
                decl = {} if name in owned else {**decl, **over.get(alias, {})}
                decls.setdefault(alias, []).append(decl)
            elif isinstance(decl, dict):
                over.setdefault(alias, {k: decl[k] for k in _OVERLAID if k in decl})

    def _old_auto(alias: str) -> set:
        return _tools(_map(old_servers.get(alias)).get("autoApprove"))

    new_refs: dict[str, list[str]] = {}
    for ref in config.get("allowedTools") or []:
        if isinstance(ref, str) and ref.startswith("@") and ref not in old_grants:
            alias = ref[1:].partition("/")[0]
            if alias in decls:
                new_refs.setdefault(alias, []).append(ref)
    for alias in decls:
        if _tools(_map(servers.get(alias)).get("autoApprove")) - _old_auto(alias):
            new_refs.setdefault(alias, [])
    # Checked with no new grant too: a stale map would also undo a mute written meanwhile.
    moved = servers_read() != gate.servers_read
    if moved and (not FINAL_PASS.get() or on_disk is not None):
        raise SourcesMoved
    if not new_refs:
        return
    withheld = []
    for alias, refs in new_refs.items():
        entry = servers.get(alias)
        if (
            gate.spec_locked
            and sources.store_answered
            and not moved
            and isinstance(entry, dict)
            and any(not d or _launch_matches(entry, d, alias, gate) for d in decls[alias])
        ):
            continue
        drop = set(refs)
        config["allowedTools"] = [r for r in config.get("allowedTools") or [] if r not in drop]
        if isinstance(entry, dict) and isinstance(entry.get("autoApprove"), list):
            entry["autoApprove"] = [t for t in entry["autoApprove"] if t in _old_auto(alias)]
        withheld.append(alias)
    if withheld:
        agent_mod.logger.info("MCP servers %s mounted without a new auto-approval", withheld)
