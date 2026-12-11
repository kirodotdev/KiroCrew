"""KAS: defer MCP tools for a spec that names no ``tool_search``, behind the engine's own loader.

KAS gives every session its loader tools itself (``load_resource``, ``tool_load``,
``tool_call``): its tool filter unions each ``@mcp-disclosure`` tool into the
agent's list whatever ``tools`` names, and only ``excludedTools``, subtracted
after, can take them away (``agent_sdk.tool_search.kas_engine_loader_survives``).
So a spec whose ``tools`` lists its servers one by one and no ``tool_search`` can
still load a deferred tool there, and keeping each of its MCP tools in every
request (``loaderless_never_defer_ids``) is what filled a new chat's context with
a few dozen servers.

This module decides, once per KAS spawn, whether such a spec defers instead
(:func:`defers_behind_engine_loader`), what stays loaded when it does
(:func:`never_defer_ids`), and whether a later session on that process can reach
what it defers (:func:`session_reaches_deferred_tools`). It defers only when all
of these hold, and otherwise every granted tool stays loaded as before:

- the engine is one whose filter was run and seen to give the loader
  (:data:`ENGINE_LOADER_MIN_ENGINE_VERSION`, read from the version the harness
  placed before the spawn: the bundle's, or the relay's extract);
- the operator set no ``ASBX_KIRO_MANDATORY_MCPS`` of their own;
- the spec's ``excludedTools``, as KAS receives it (:func:`kas_exclusions`),
  leaves every loader tool;
- every sub-agent its ``availableAgents`` registers on the process leaves the
  loader too (:func:`targets_keep_engine_loader`), since ``neverDefer`` is set
  once for the whole process;
- its ``permissions`` deny no MCP call by capability (:func:`denies_mcp`): the
  engine hides a pinned tool such a rule denies, but a deferred one is still
  listed in the loader's catalogue, and that a call to it is then refused was not
  run.

Process sharing (``chat_runtime_sharing.agent_pins_tool_surface``) keeps reading
the spec's own grant: it cannot know which engine a founder process runs, so a
spec that names no loader still keys its own agent's process.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from kiro_crew.agent_sdk.tool_search import (
    engine_loader_never_defer_ids,
    job_tool_ids,
    kas_engine_loader_survives,
    kas_never_defer_ids,
    one_by_one_ids,
    spec_grants_tool_search,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ENGINE_LOADER_MIN_ENGINE_VERSION",
    "connection_servers",
    "defers_behind_engine_loader",
    "denies_mcp",
    "engine_gives_loader",
    "kas_exclusions",
    "never_defer_ids",
    "session_reaches_deferred_tools",
    "spec_keeps_engine_loader",
    "targets_keep_engine_loader",
]

#: Oldest engine release whose own tool filter was run and gave a spec with no
#: ``tool_search`` the loader tools, while an ``excludedTools`` entry matching one
#: of them took it away: 0.66.104 and 0.66.157 (the pin), and the engine kiro-cli
#: 3.9.0 carries. An older or unread engine keeps every granted tool loaded.
ENGINE_LOADER_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 66, 104)


def engine_gives_loader(harness: object) -> bool:
    """Whether the engine *harness* placed for its last spawn is known to give the loader.

    The bundle's version wins when set, else the relay's
    (``KasHarness.bundle_engine_version``, ``relay_engine_version``), the same
    reading ``kas_engine_features.harness_version_features`` makes. An unread
    version, or another backend's harness, is False.
    """
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    version = getattr(harness, "bundle_engine_version", "") or getattr(
        harness, "relay_engine_version", ""
    )
    text = version.split("-node", 1)[0] if isinstance(version, str) and version else ""
    parsed = parse_kiro_cli_version(text) if text else None
    return parsed is not None and parsed >= ENGINE_LOADER_MIN_ENGINE_VERSION


def kas_exclusions(spec: object) -> list[str]:
    """*spec*'s ``excludedTools`` as the KAS projection sends it.

    The same two steps ``kas_agents.to_client_custom_agent`` takes: each kiro-cli name
    widened to the KAS ids it governs, and an exact ``@*`` turned into ``@mcp`` and
    ``@powers``. A ``disabledTools`` exclusion names one MCP tool and cannot match a
    loader tool, so it is not added.
    """
    excluded = spec.get("excludedTools") if isinstance(spec, dict) else None
    entries = (
        [t for t in excluded if isinstance(t, str) and t] if isinstance(excluded, list) else []
    )
    if not entries:
        return []
    from kiro_crew.acp.kas_agents import _kas_mcp_wildcard  # noqa: PLC0415
    from kiro_crew.platform.tool_names import expand_kiro_cli_tool_exclusions  # noqa: PLC0415

    return _kas_mcp_wildcard(expand_kiro_cli_tool_exclusions(entries))


def denies_mcp(spec: object) -> bool:
    """Whether *spec*'s ``permissions`` hold a ``deny`` rule on capability ``mcp`` or
    ``all``, read as a rule list or a ``{"rules": [...]}`` block. A rule list that
    cannot be read counts as one that does."""
    permissions = spec.get("permissions") if isinstance(spec, dict) else None
    if permissions is None:
        return False
    rules = permissions.get("rules", []) if isinstance(permissions, dict) else permissions
    if not isinstance(rules, list):
        return True
    for rule in rules:
        if not isinstance(rule, dict):
            return True
        if rule.get("effect") == "deny" and rule.get("capability") in ("mcp", "all"):
            return True
    return False


def _entry_defers(excluded: object, entry: object) -> bool:
    """The one test for an agent entry, at spawn and at session start alike: its
    ``excludedTools`` (as KAS receives it) leaves the loader, and its
    ``permissions`` deny no MCP call by capability (:func:`denies_mcp`)."""
    return kas_engine_loader_survives(excluded) and not denies_mcp(entry)


def spec_keeps_engine_loader(spec: object) -> bool:
    """Whether a user-level *spec*, once projected, passes :func:`_entry_defers`."""
    return isinstance(spec, dict) and _entry_defers(kas_exclusions(spec), spec)


def targets_keep_engine_loader(agent: str | None, spec: dict[str, Any], work_dir: Any) -> bool:
    """Whether every sub-agent *spec*'s ``availableAgents`` names keeps the loader too.

    Those targets are registered on the session's process and run under its
    ``neverDefer``, so one whose own ``excludedTools`` removes the loader could not
    reach what the process defers. A target that cannot be read counts as one that
    does not keep it. Blocking: reads agent specs.
    """
    from kiro_crew.subagent_parts.spawn_allowlists import spawn_allowlist  # noqa: PLC0415

    globs = spawn_allowlist(spec)
    if not globs:
        return True
    from kiro_crew.acp.harness.kas import resolve_projected_spec  # noqa: PLC0415
    from kiro_crew.acp.kas_subagent_targets import _target_names  # noqa: PLC0415
    from kiro_crew.config.paths import kiro_agents_dir  # noqa: PLC0415

    try:
        names, _named, _missed = _target_names(agent or "", tuple(globs), work_dir)
        targets = [resolve_projected_spec(kiro_agents_dir(), n, work_dir)[0] for n in names]
    except Exception:  # noqa: BLE001 - an unreadable target keeps every tool loaded
        logger.debug("kas-engine-loader: sub-agent targets unreadable for %s", agent, exc_info=True)
        return False
    return all(spec_keeps_engine_loader(t) for t in targets)


def defers_behind_engine_loader(
    harness: object, agent: str | None, spec: object, work_dir: Any
) -> bool:
    """Whether a KAS spawn for *spec*, which names no loader, may defer its MCP tools.

    The caller has already checked that Tool Search is on and that the host reads
    ``_meta.kiro.settings``. Blocking: reads the sub-agent specs.
    """
    from kiro_crew.acp.harness._common import operator_mandatory_mcps  # noqa: PLC0415

    return (
        isinstance(spec, dict)
        and not spec_grants_tool_search(spec)
        and engine_gives_loader(harness)
        and operator_mandatory_mcps() is None
        and spec_keeps_engine_loader(spec)
        and targets_keep_engine_loader(agent, spec, work_dir)
    )


def connection_servers(spec: dict[str, Any], backend: str) -> frozenset[str]:
    """The servers *spec* declares that Crew serves as a Connection on *backend*.

    The test the session projection makes (``kas_env_launch.crew_connection_slug``).
    A server that test cannot answer for counts as one, so it stays loaded.
    Blocking: reads config.
    """
    from kiro_crew.acp.kas_env_launch import crew_connection_slug  # noqa: PLC0415

    servers = spec.get("mcpServers")
    found: set[str] = set()
    for name, entry in servers.items() if isinstance(servers, dict) else ():
        if not isinstance(name, str) or not name or not isinstance(entry, dict):
            continue
        try:
            if crew_connection_slug(name, entry, backend):
                found.add(name)
        except Exception:  # noqa: BLE001 - unknown stays loaded
            logger.debug("kas-engine-loader: connection test failed for %s", name, exc_info=True)
            found.add(name)
    return frozenset(found)


def never_defer_ids(
    agent: str | None,
    spec: dict[str, Any] | None,
    added: Iterable[str],
    backend: str,
    server_tools: Callable[[str], Iterable[str] | None],
) -> list[str]:
    """``neverDefer`` for a spec :func:`defers_behind_engine_loader` let defer.

    :func:`~kiro_crew.agent_sdk.tool_search.engine_loader_never_defer_ids` (one-by-one
    picks, the still-starting wait, Connection servers) plus the agent's job tools
    (:func:`~kiro_crew.agent_sdk.tool_search.job_tool_ids`, a custom agent's row when
    Crew added servers to it). Blocking: reads config and the probe cache.
    """
    added = tuple(added)
    ids = set(
        engine_loader_never_defer_ids(
            spec,
            server_tools,
            connection_servers=connection_servers(spec, backend) if spec else frozenset(),
            added_servers=added,
        )
    )
    ids.update(job_tool_ids(agent, spec, custom=bool(added)))
    return sorted(ids)


def session_reaches_deferred_tools(
    active_agent: str,
    kas_agents: Iterable[Any],
    harness: object,
    never_defer: Iterable[str] = (),
    session_key: str = "",
) -> bool:
    """Whether a session can load what a deferring KAS process defers.

    True when the session's own projected entry grants ``tool_search``, as before.
    Else only on an engine known to give the loader (:func:`engine_gives_loader`)
    with no operator ``ASBX_KIRO_MANDATORY_MCPS``, when the session's own entry and
    every sub-agent registered beside it in the batch leave the loader tools (their
    ``excludedTools`` is already KAS's), none of them denies MCP by capability, and
    what this session must keep loaded is on the process's *never_defer* list: its
    one-by-one picks and the tools Crew holds names for of each Connection server
    this session's projection bridged (:func:`_session_keeps`). ``neverDefer`` was set at spawn from another
    spec, or from this one before it changed, so a session that needs more is
    refused and gets a runtime of its own. Blocking when the session reaches a
    Connection server: reads the probe cache.
    """
    from kiro_crew.acp.harness._common import operator_mandatory_mcps  # noqa: PLC0415

    entries = [a for a in kas_agents if isinstance(a, dict)]
    own = [a for a in entries if a.get("id") == active_agent]
    if any(spec_grants_tool_search(a) for a in own):
        return True
    if not (own and engine_gives_loader(harness) and operator_mandatory_mcps() is None):
        return False
    if not all(_entry_defers(a.get("excludedTools"), a) for a in entries):
        return False
    listed = {i for i in never_defer if isinstance(i, str)}
    return all(_session_keeps(a, session_key) <= listed for a in own)


def _session_keeps(entry: dict[str, Any], session_key: str) -> set[str]:
    """The ids a session of projected *entry* needs on ``neverDefer``: its one-by-one
    picks, and every tool Crew holds a name for of a server it reaches that a
    Connection bridge serves for THIS session (``crew_oauth_proxy.is_connection_server``,
    registered by its projection; another session's bridge of the same name is not
    this one's). A Connection server Crew holds no names for cannot be listed at
    spawn either, so it adds nothing here."""
    from kiro_crew.connections.crew_oauth_proxy import is_connection_server  # noqa: PLC0415

    keeps = set(one_by_one_ids(entry))
    servers = entry.get("mcpServers")
    names = set(servers) if isinstance(servers, dict) else set()
    tools = entry.get("tools")
    for ref in tools if isinstance(tools, list) else ():
        if isinstance(ref, str) and ref.startswith("@") and "/" not in ref:
            names.add(ref[1:])
    bridged = {
        n for n in names if isinstance(n, str) and n and is_connection_server(session_key, n)
    }
    if bridged:
        from kiro_crew.acp.runtime_spawn_launch import _known_server_tool_names  # noqa: PLC0415

        for tool_id in kas_never_defer_ids(entry, _known_server_tool_names):
            if tool_id.partition("::")[0] in bridged:
                keeps.add(tool_id)
    return keeps
