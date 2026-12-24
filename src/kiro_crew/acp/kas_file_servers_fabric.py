"""An agent's ``mcp.json`` servers declared by Kiro Crew, one copy per chat.

An agent that opts in to ``mcp.json``, or whose file keeps KAS's earlier behaviour, has the
engine start every server of those files itself. Such a server carries no session scope, and
KAS runs one for all sessions of an engine, so that chat had to have an engine of its own
(``acp.kas_engine_native``). Here Kiro Crew declares the ones the agent's ``tools`` reach in
the agent's own block, where each gets its session's scope as any declared server does
(``acp.kas_mcp_session_scope``), and the agent then reads as not opted in, so the engine
starts none (run on 0.66.179: one process per chat, the same tools).

The tools are the ones the engine would give: a file server the ``tools`` do not reach is
started for nothing there and gives the agent no tool, so it is not declared. Only a file
server Crew's launcher starts as the engine does is declared. When one the agent reaches is
not such a server, nothing changes and the chat keeps its own engine: one with a ``cwd``, a
reference in ``command``, ``args`` or ``url``, a remote one whose headers the bridge does not
carry or that signs in, a registry entry, or any file that cannot be read or adds powers.

:func:`crew_can_declare` is asked by the verdict before the placement and
:func:`declared_by_crew` applies the answer to the batch, both from one rule
(:func:`_entries`). Fabric-only.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kiro_crew import mcp_cleanup
from kiro_crew.acp import kas_settings_mcp as files_mod
from kiro_crew.acp import kas_settings_mcp_env as shadows_mod
from kiro_crew.acp.default_crew_servers import kas_server_exclusion

logger = logging.getLogger(__name__)

#: The stamp key naming the reached servers the session gets as the gateway's own stub.
_POOLED_KEY = "pooledFileServers"


def crew_can_declare(spec: Mapping[str, Any], work_dir: str | Path | None) -> bool:
    """Whether the engine need start no ``mcp.json`` server for an agent of *spec* that has
    it start them: Kiro Crew can declare each one its ``tools`` reach. Blocking."""
    from kiro_crew.acp.kas_engine_loader import kas_exclusions

    declared = set(files_mod.declared_servers(spec))
    return _entries(spec.get("tools"), kas_exclusions(spec), declared, work_dir) is not None


def declared_by_crew(
    batch: list[dict[str, Any]],
    work_dir: str | Path | None,
    *,
    stub_server_names: frozenset[str],
    session_key: str,
    engine_features: frozenset[str],
    forward_ssh_auth_sock: bool,
    scope_muted: frozenset[str] | None,
) -> list[dict[str, Any]]:
    """KAS's agent *batch* with each stamped entry that has the engine start the
    ``mcp.json`` servers declaring its own instead, where Kiro Crew can. Blocking."""
    from kiro_crew.acp import kas_agents_mcp_servers, kas_env_launch
    from kiro_crew.acp.kas_tool_limits import disabled_tool_exclusions

    def one(entry: dict[str, Any]) -> dict[str, Any]:
        stamp = entry.get(files_mod.CREW_SETTINGS_MCP_KEY) if isinstance(entry, dict) else None
        if not isinstance(stamp, dict) or not (stamp.get("optedIn") or stamp.get("legacy")):
            return entry
        reached = _entries(
            entry.get("tools"),
            entry.get("excludedTools"),
            files_mod._declared_names(entry),
            work_dir,
        )
        if reached is None:
            return entry
        # A pooled server is already the session's own stub; one that is shadowed for its
        # ``${env:NAME}`` is already in the block.
        shadowed = files_mod.env_shadows(entry)
        wanted = {
            n: e for n, e in reached.items() if n not in stub_server_names and n not in shadowed
        }
        # No session key: a file's server is never a Kiro Crew Connection bridge.
        made = kas_agents_mcp_servers._project_mcp_servers(
            {"mcpServers": wanted},
            str(entry.get("id") or ""),
            stub_server_names,
            session_key="",
            launch_key=session_key or kas_env_launch.SHARED_SESSION,
            engine_features=engine_features,
            forward_ssh_auth_sock=forward_ssh_auth_sock,
            scope_muted=scope_muted,
        )
        if made.keys() != wanted.keys():
            kas_env_launch.discard_batch([{"mcpServers": made}])
            logger.warning("agent %r: its mcp.json servers stay the engine's", entry.get("id"))
            return entry
        block, excluded = entry.get("mcpServers"), entry.get("excludedTools")
        refs, _ = disabled_tool_exclusions({"mcpServers": reached})
        return {
            **entry,
            "mcpServers": {**(block if isinstance(block, dict) else {}), **made},
            "excludedTools": list(
                dict.fromkeys([*(excluded if isinstance(excluded, list) else []), *refs])
            ),
            files_mod.CREW_SETTINGS_MCP_KEY: {
                **stamp,
                "optedIn": False,
                "legacy": False,
                # Declared, so nothing excludes it; a shadow, so its file still owns it.
                "declared": sorted({*stamp.get("declared", ()), *reached}),
                files_mod.ENV_SHADOWS_KEY: sorted({*shadowed, *made}),
                _POOLED_KEY: sorted(stub_server_names & reached.keys()),
            },
        }

    return [one(entry) for entry in batch]


def parked_without_files(parking: dict[str, Any], load: dict[str, Any]) -> dict[str, Any]:
    """*parking*, the load that parks a session in the start agent
    (``kas_start_agent.parking_load``), with the servers it takes out of *load* excluded.

    A declaration also keeps the engine from starting an ``mcp.json`` server of that name.
    Without it KAS starts each one the agent's ``tools`` reach, opt-in or not, with no
    session scope, and one whose session is freed while it connects outlives it (0.66.179).
    An exclusion keeps it from starting. Only this load carries it: the one that follows
    sends the agent whole again.
    """
    own = load["_meta"]["kiro"]["customAgents"][0]
    block = own.get("mcpServers")
    taken = {n for n in (block if isinstance(block, dict) else ()) if isinstance(n, str)}
    for element in load.get("mcpServers") or ():
        if isinstance(element, dict) and isinstance(element.get("name"), str):
            taken.add(element["name"])
    kiro = parking["_meta"]["kiro"]
    parked, *others = kiro["customAgents"]
    excluded = parked.get("excludedTools")
    parked = {
        **parked,
        "excludedTools": list(
            dict.fromkeys(
                [
                    *(excluded if isinstance(excluded, list) else []),
                    *(kas_server_exclusion(name) for name in sorted(taken)),
                ]
            )
        ),
    }
    batch = {**kiro, "customAgents": [parked, *others]}
    return {**parking, "_meta": {**parking["_meta"], "kiro": batch}}


def connected_from_files(handle: Any) -> tuple[str, ...]:
    """The ``mcp.json`` servers session *handle* connects by its own agent's entry. The
    session's MCP report declares only what the agent's file does, so the count of servers
    still connecting on an engine (``engine_start_load_fabric``) adds these."""
    agent = getattr(handle, "kas_projected_agent", "")
    names: set[str] = set()
    for entry in getattr(handle, "kas_registered_agents", None) or ():
        if isinstance(entry, dict) and entry.get("id") == agent:
            stamp = entry.get(files_mod.CREW_SETTINGS_MCP_KEY)
            pooled = stamp.get(_POOLED_KEY, ()) if isinstance(stamp, dict) else ()
            block = entry.get("mcpServers")
            made = files_mod.env_shadows(entry) & set(block if isinstance(block, dict) else ())
            names |= made.union(pooled)
    return tuple(sorted(names))


def count_reached(
    agent: str, spec: Mapping[str, Any], folder: Path, work_dir: str | Path | None
) -> int:
    """How many ``mcp.json`` servers a session of *agent* connects beside those its file
    declares: the reached ones Kiro Crew declares, every one the engine starts itself, or
    none for an agent that has neither. Blocking."""
    from kiro_crew.acp.kas_engine_loader import kas_exclusions
    from kiro_crew.acp.kas_engine_native import has_engine_start_files

    if not has_engine_start_files(agent, spec, folder):
        return 0
    declared = set(files_mod.declared_servers(spec))
    reached = _entries(spec.get("tools"), kas_exclusions(spec), declared, work_dir)
    if reached is not None:
        return len(reached)
    files = files_mod._file_servers(work_dir, [])
    return sum(
        1 for n, e in files.items() if n not in declared and not mcp_cleanup.mcp_entry_is_muted(e)
    )


def _entries(
    tools: Any, excluded: Any, declared: set[str], work_dir: str | Path | None
) -> dict[str, Any] | None:
    """The ``mcp.json`` servers an agent reaches and does not declare, by name, or ``None``
    when one of them is not Kiro Crew's to declare."""
    from kiro_crew.acp import kas_agents_mcp_servers
    from kiro_crew.acp.kas_engine_subagent_target import own_servers
    from kiro_crew.acp.kas_tool_limits import disabled_tool_exclusions
    from kiro_crew.mcp_gateway.rewriter_spec import _named_in_tools

    unread: list[str] = []
    files = files_mod._file_servers(work_dir, unread)
    if unread or _adds_powers(work_dir):
        return None
    withdrawn = {t for t in excluded if isinstance(t, str)} if isinstance(excluded, list) else set()
    if withdrawn & shadows_mod._EVERY_SERVER:
        return {}
    reached = _named_in_tools(
        {
            name: entry
            for name, entry in files.items()
            if name not in declared
            and f"@{name}" not in withdrawn
            and name not in mcp_cleanup.KIROCREW_BIN_MCP_SERVERS  # started either way
            and not mcp_cleanup.mcp_entry_is_muted(entry)
        },
        tools,
    )
    if not reached:
        return {}
    user = files_mod._file_servers(None, unread) if work_dir else files
    _, unusable = disabled_tool_exclusions({"mcpServers": reached})
    ours, scope_muted = own_servers(), mcp_cleanup.mcp_scope_muted_aliases()
    if unread or unusable or kas_agents_mcp_servers._registry_governed():
        return None
    for name, entry in reached.items():
        if (
            name in ours
            # One the chat's folder states is held until the person approves it there.
            or user.get(name) != entry
            # Switched off where the projection reads it and the engine does not.
            or mcp_cleanup.mcp_server_muted_in_any_store(name, entry, scope_muted=scope_muted)
            or not _launches_alike(entry)
        ):
            return None
    return reached


def _launches_alike(entry: Any) -> bool:
    """Whether Kiro Crew's launcher starts file *entry* as the engine does."""
    if mcp_cleanup.mcp_entry_is_registry_governed(entry):
        return False
    if shadows_mod._needs_shadow(entry):
        return True
    if not isinstance(entry, dict) or mcp_cleanup.mcp_entry_is_remote(entry):
        return False
    # The same launch with a reference in its ``env``, which is all that rule adds.
    return shadows_mod._needs_shadow({**entry, "env": {"X": "${env:X}"}})


def _adds_powers(work_dir: str | Path | None) -> bool:
    """Whether a settings file KAS reads declares ``powers`` servers, which it starts beside
    ``mcpServers`` and Kiro Crew does not read. One that cannot be read counts."""
    from kiro_crew import agent as agent_mod
    from kiro_crew.acp.session_mcp import _read_mcp_settings
    from kiro_crew.config.paths import kiro_home

    paths = {agent_mod._kiro_mcp_json(), kiro_home() / "settings" / "mcp.json"}
    if work_dir:
        paths.add(Path(work_dir) / ".kiro" / "settings" / "mcp.json")
    try:
        return any(bool(_read_mcp_settings(path).get("powers")) for path in paths)
    except (OSError, ValueError):
        return True


__all__ = [
    "connected_from_files",
    "count_reached",
    "crew_can_declare",
    "declared_by_crew",
    "parked_without_files",
]
