"""Carry a registered sub-agent's own stdio MCP servers in a KAS session's ``mcpServers`` array.

KAS ignores ``versionNegotiation`` in a ``customAgents`` entry and probes every
stdio server there with ``server/discover`` first, so a server that speaks only
the classic ``initialize`` is started, killed and started again. The session's
own agent's servers move to the session-level array for that
(:func:`kas_agents_session_hoist.hoist_servers_for_session`); a registered
sub-agent's (:mod:`kas_subagent_targets`) move here on the same terms
(:func:`kas_agents_session_hoist._user_element`), with two more.

The array reaches every agent the session runs, so a server moves only when
every agent that can run is an entry of the batch (:func:`_runs_only_batch`), and
each other entry, the session's own included, then gets ``@<server>`` in its
``excludedTools``. A server another entry declares, or Kiro Crew's own or an app's,
stays in the block.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from kiro_crew.acp.kas_agents_session_hoist import _mounts_whole, _user_element
from kiro_crew.acp.kas_app_identity import without_noop_restrictions
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.kas_subagent_targets import _SUBAGENT_TOOL_NAMES, _excluding_switched_off
from kiro_crew.agent_files import kas_wire_agent_id


def hoist_target_servers(
    agents: list[dict[str, Any]],
    agent_id: str,
    taken: set[str],
    *,
    kept_names: frozenset[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """*agents* with each registered sub-agent's movable servers out, and their elements.

    *agent_id* is the session's own agent, whose servers are not read here.
    *taken* is every name the session-level array already carries; each name moved
    joins it. *kept_names* never move: Kiro Crew's own servers, app servers, and
    the ``mcp.json`` servers the session's own entry's stamp names. A target moves
    a server only with its own settings stamp, when the server is no ``mcp.json``
    server it names, no other entry declares it, and the target reaches it whole
    (:func:`_mounts_whole`). Pure: changed entries are copies.
    """
    if not _runs_only_batch(agents):
        return agents, []
    declared_by = Counter(
        name for a in agents if isinstance(a.get("mcpServers"), dict) for name in a["mcpServers"]
    )
    elements: list[dict[str, Any]] = []
    owner: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    for descriptor in agents:
        servers = descriptor.get("mcpServers")
        stamp = descriptor.get(CREW_SETTINGS_MCP_KEY)
        file_servers = stamp.get("fileServers") if isinstance(stamp, dict) else None
        budget = stamp.get("timeout") if isinstance(stamp, dict) else None
        if (
            descriptor.get("id") == agent_id
            or not isinstance(servers, dict)
            or not isinstance(file_servers, dict)
            or not isinstance(budget, int)
        ):
            out.append(descriptor)
            continue
        remaining: dict[str, Any] = {}
        for name, entry in servers.items():
            element = None
            if (
                name not in kept_names
                and name not in taken
                and name not in file_servers
                and declared_by[name] == 1
                and _mounts_whole(descriptor, name)
            ):
                element = _user_element(name, without_noop_restrictions(entry), budget)
            if element is None:
                remaining[name] = entry
                continue
            elements.append(element)
            taken.add(name)
            owner[name] = descriptor.get("id")
        if len(remaining) == len(servers):
            out.append(descriptor)
            continue
        copied = {k: v for k, v in descriptor.items() if k != "mcpServers"}
        if remaining:
            copied["mcpServers"] = remaining
        out.append(copied)
    if not owner:
        return agents, []
    out = [
        _excluding_switched_off(
            a, frozenset(name for name, who in owner.items() if who != a.get("id"))
        )
        for a in out
    ]
    return out, elements


def _runs_only_batch(agents: list[dict[str, Any]]) -> bool:
    """Whether no entry of *agents* can run a sub-agent the batch does not hold.

    An agent the engine runs from its own roster is no entry, so no ``excludedTools``
    keeps a moved server from it. Each entry must deny every sub-agent, deny every
    one but batch ids named literally, or mount no sub-agent tool at all.
    """
    ids = {a.get("id") for a in agents} | {
        kas_wire_agent_id(a["id"]) for a in agents if isinstance(a.get("id"), str)
    }
    return all(_spawns_within(a, ids) for a in agents)


def _spawns_within(entry: dict[str, Any], ids: set[Any]) -> bool:
    """Whether *entry* can run no sub-agent but one whose id is in *ids*."""
    block = entry.get("permissions")
    rules = block.get("rules") if isinstance(block, dict) else None
    for rule in rules if isinstance(rules, list) else ():
        if not (
            isinstance(rule, dict)
            and rule.get("capability") == "subagent"
            and rule.get("effect") == "deny"
        ):
            continue
        match, exclude = rule.get("match"), rule.get("exclude")
        if match is None and exclude is None:
            return True
        if match == ["*"] and isinstance(exclude, list) and all(e in ids for e in exclude):
            return True
    tools = entry.get("tools")
    return isinstance(tools, list) and not any(_may_select_subagent(t) for t in tools)


def _may_select_subagent(tool: Any) -> bool:
    """Whether tool-list entry *tool* may select a sub-agent tool (a pattern counts)."""
    return isinstance(tool, str) and (
        tool in _SUBAGENT_TOOL_NAMES or "subagent" in tool or "*" in tool or "?" in tool
    )
