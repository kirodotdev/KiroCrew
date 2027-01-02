"""The one-time platform grants on an existing default spec.

Two platform sets ship on every crewmate and dashboard session: the guide
(``@kirocrew-guide`` with :data:`kiro_crew.agent._GUIDE_AUTO_GRANTS`) and the
crewmate's own record (``@kirocrew-mate`` with
:data:`kiro_crew.agent._MATE_AUTO_GRANTS`). A fresh install's shipped defaults
carry both; an existing spec is given each set ONCE, the way the defaults would
have, so a user who later removes either keeps that choice. Each set has its own
marker: an install that already received the guide still receives the mate set
the first time it rebuilds on a build that ships it. A tool that joins a set after
installs received it gets a marker of its own: ``restyle_as_owner``
(:func:`grant_restyle_once`).

A spec that took the mate set before ``command_picture`` shipped gains that one
grant, once, and only beside a ``decision_card`` grant the user still keeps
(``kiro_crew.command_picture_grant``, which only a rebuild imports for it).

An edition-supplied server (``extra_mcp_servers()``) gets the same treatment per
server: one the edition starts supplying after the first install gains its
``@name`` ref in ``tools`` once, recorded by name, and never again after.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew import agent as agent_mod

#: One-time marker for :func:`grant_guide_platform_once`, under the data home.
GUIDE_GRANT_MARKER = "guide_platform_granted.json"
#: One-time marker for :func:`grant_mate_platform_once`, under the data home.
MATE_GRANT_MARKER = "mate_platform_granted.json"
#: One-time marker for :func:`grant_restyle_once`, under the data home. Its own: an
#: install that received the mate set before ``restyle_as_owner`` joined it already has
#: :data:`MATE_GRANT_MARKER`, so the mate set never grants that tool there.
RESTYLE_GRANT_MARKER = "mate_restyle_granted.json"
#: The edition servers :func:`grant_edition_refs_once` has offered, under the data home.
EDITION_REFS_MARKER = "edition_mcp_refs_offered.json"


def _marker(name: str):
    return agent_mod.config_dir() / name


def _mark(name: str) -> None:
    from kiro_crew.atomic_write import atomic_write

    atomic_write(_marker(name), '{"version": 1}\n')


def _grant_platform_set_once(
    config: dict[str, Any],
    *,
    server: str,
    grants: tuple[str, ...],
    marker: str,
    fresh_install: bool,
) -> bool:
    """Reference *server* and its *grants* on the default spec, once.

    A fresh build already carries both from the shipped defaults. An existing
    spec gains ``@<server>`` in ``tools`` and *grants* in ``allowedTools`` the
    first time, and is left as the user keeps it from then on. The caller's final
    ceiling pass still filters the grants, so a governance ceiling that denies a
    tool keeps it out.

    Returns whether the one-time grant is still to be recorded: the caller marks
    it only after the spec is written, so a write that fails leaves the grant to
    the next rebuild. A spec whose ``mcpServers`` does not carry the server yet
    gains nothing and records nothing, so the grant still lands on the rebuild
    that adds the server.
    """
    if _marker(marker).exists():
        return False
    if fresh_install:
        return True
    if server not in (config.get("mcpServers") or {}):
        return False
    ref = f"@{server}"
    tools = [t for t in config.get("tools") or [] if isinstance(t, str)]
    added = [] if ref in tools else [f"{ref} added to tools"]
    if added:
        tools.append(ref)
    config["tools"] = tools
    allowed = list(config.get("allowedTools") or [])
    granted = [g for g in grants if g not in allowed]
    allowed.extend(granted)
    config["allowedTools"] = allowed
    added += [f"{g} added to allowedTools" for g in granted]
    if added:
        # Like every other writer that adds a reference or a pre-approval to an
        # existing spec, the grant leaves an audit record.
        agent_mod.sel().log_api_access(
            caller="system",
            operation="mcp_tools_added",
            outcome="ok",
            source="install_agent",
            resources=f"{'; '.join(added)} (existing config upgrade)",
        )
    return True


def grant_guide_platform_once(config: dict[str, Any], *, fresh_install: bool) -> bool:
    """The guide set (``@kirocrew-guide`` + :data:`agent._GUIDE_AUTO_GRANTS`), once."""
    return _grant_platform_set_once(
        config,
        server=agent_mod._GUIDE_SERVER,
        grants=agent_mod._GUIDE_AUTO_GRANTS,
        marker=GUIDE_GRANT_MARKER,
        fresh_install=fresh_install,
    )


def mark_guide_platform_granted() -> None:
    """Record that :func:`grant_guide_platform_once` has run on a written spec."""
    _mark(GUIDE_GRANT_MARKER)


def grant_mate_platform_once(config: dict[str, Any], *, fresh_install: bool) -> bool:
    """The mate set (``@kirocrew-mate`` + :data:`agent._MATE_AUTO_GRANTS`), once."""
    return _grant_platform_set_once(
        config,
        server=agent_mod._MATE_SERVER,
        grants=agent_mod._MATE_AUTO_GRANTS,
        marker=MATE_GRANT_MARKER,
        fresh_install=fresh_install,
    )


def mark_mate_platform_granted() -> None:
    """Record that :func:`grant_mate_platform_once` has run on a written spec."""
    _mark(MATE_GRANT_MARKER)


def grant_restyle_once(config: dict[str, Any], *, fresh_install: bool) -> bool:
    """``@kirocrew-mate/restyle_as_owner`` in ``allowedTools`` of an existing spec, once.

    Only on a spec that still references ``@kirocrew-mate``: a user who took the
    server off keeps that choice, and this grant waits for a rebuild that finds the
    reference. Returns whether the grant is still to be recorded, as
    :func:`_grant_platform_set_once` does.
    """
    if _marker(RESTYLE_GRANT_MARKER).exists():
        return False
    if fresh_install:
        return True
    server = agent_mod._MATE_SERVER
    tools = [t for t in config.get("tools") or [] if isinstance(t, str)]
    if server not in (config.get("mcpServers") or {}) or f"@{server}" not in tools:
        return False
    grant = f"@{server}/restyle_as_owner"
    allowed = list(config.get("allowedTools") or [])
    if grant not in allowed:
        allowed.append(grant)
        config["allowedTools"] = allowed
        agent_mod.sel().log_api_access(
            caller="system",
            operation="mcp_tools_added",
            outcome="ok",
            source="install_agent",
            resources=f"{grant} added to allowedTools (existing config upgrade)",
        )
    return True


def mark_restyle_granted() -> None:
    """Record that :func:`grant_restyle_once` has run on a written spec."""
    _mark(RESTYLE_GRANT_MARKER)


def _offered_edition_servers() -> set[str] | None:
    """The edition servers already offered, or ``None`` when the record is unreadable.

    An unreadable record grants nothing: re-offering every server would re-add a
    ref the user removed.
    """
    path = _marker(EDITION_REFS_MARKER)
    if not path.exists():
        return set()
    try:
        names = json.loads(path.read_text(encoding="utf-8")).get("servers")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(names, list):
        return None
    return {n for n in names if isinstance(n, str)}


def grant_edition_refs_once(
    config: dict[str, Any],
    *,
    fresh_install: bool,
    gated_off: frozenset[str],
    mounted_aliases: dict[str, str],
) -> list[str]:
    """Reference each newly supplied edition server in ``tools``, once.

    A fresh build's ref comes from ``managed_mcp.register_managed_refs``; an
    existing spec gains ``@<name>`` (never an ``allowedTools`` grant) the first
    rebuild the server is mounted, gated off and ``opt_in`` servers excluded the way
    emission excludes them. Returns the names to record: the caller records them
    only after the spec is written, so a failed write offers them again.
    """
    from kiro_crew.agent_materialization import managed_mcp

    offered = _offered_edition_servers()
    tools = config.get("tools")
    if offered is None or not isinstance(tools, list):
        return []
    mounted = config.get("mcpServers") or {}
    pending = [
        name
        for name, spec in agent_mod._extra_mcp_servers().items()
        if name not in offered
        and name not in agent_mod._MANAGED_MCP_SERVERS
        and mounted_aliases.get(name, name) in mounted
        and managed_mcp._mcp_server_emission_eligible(name, spec, gated_off=gated_off)
    ]
    if fresh_install:
        return pending
    # A server the user still refs, whole or as ``@name/<tool>``, keeps its refs.
    added = [
        f"@{alias}"
        for alias in (mounted_aliases.get(name, name) for name in pending)
        if not any(
            isinstance(t, str) and (t == f"@{alias}" or t.startswith(f"@{alias}/")) for t in tools
        )
    ]
    tools.extend(added)
    if added:
        agent_mod.sel().log_api_access(
            caller="system",
            operation="mcp_tools_added",
            outcome="ok",
            source="install_agent",
            resources=f"{', '.join(added)} added to tools (edition server newly supplied)",
        )
    return pending


def mark_edition_refs_offered(names: list[str]) -> None:
    """Record that :func:`grant_edition_refs_once` offered *names* on a written spec."""
    from kiro_crew.atomic_write import atomic_write

    offered = _offered_edition_servers() or set()
    doc = {"version": 1, "servers": sorted(offered | set(names))}
    atomic_write(_marker(EDITION_REFS_MARKER), json.dumps(doc) + "\n")
