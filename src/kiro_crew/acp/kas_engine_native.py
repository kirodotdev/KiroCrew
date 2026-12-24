"""Whether a KAS engine starts MCP servers of its own for a session.

Fabric-only: the session verdict reads it (``fabric_session_verdict``), nothing on main
does. Kiro Crew scopes the servers it sends per chat (``acp.kas_mcp_session_scope``); a
server the engine starts itself from an ``mcp.json`` file, or from its mandatory list,
has no scope, and KAS runs one process for every session of one engine that asks for the
same server in the same folder. Two chats on one engine would then drive the same
browser, so such a session takes no shared engine.

The engine starts its own when any of these holds:

* ``ASBX_KIRO_MANDATORY_MCPS`` names a server (``kas_settings_mcp.mandatory_server_names``);
* the agent opts in to ``mcp.json``, or its file keeps KAS's earlier behaviour (the
  ``optedIn`` and ``legacy`` fields of its settings stamp, read here from the same spec),
  and Kiro Crew cannot declare the servers it reaches there itself
  (``acp.kas_file_servers_fabric``);
* an agent its sub-agent tool can start does. One Kiro Crew registers carries a stamp and
  is judged by the same two fields. One the engine loads from disk itself
  carries none, and without a stamp nothing excludes those servers, whatever its
  file states.

The spec is read before the start, so a listed agent Kiro Crew would refuse to register
still counts. An ``mcp.json`` entry of the registry class needs no rule of its own: with
the opt-in off the engine does not start it, and with it on the session already counts.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kiro_crew.fabric_session_verdict import Tri

logger = logging.getLogger(__name__)


def engine_native(backend: str, agent: str, work_dir: str | Path | None, session_key: str) -> Tri:
    """The answer for *agent* starting in *work_dir* on *backend*. Blocking.

    Only KAS has the settings stamp: every other harness answers NO and keeps main's own
    seam for its servers. An input that cannot be read answers UNKNOWN. An agent no file
    defines answers NO: the projection refuses that start, so no engine is started for it.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    return _on_kas(agent, work_dir, session_key) if backend == ACP_BACKEND_KAS else Tri.NO


def _on_kas(agent: str, work_dir: str | Path | None, session_key: str) -> Tri:
    from kiro_crew.acp.kas_agents import KasAgentSpecAbsent
    from kiro_crew.acp.kas_settings_mcp import mandatory_server_names

    try:
        if mandatory_server_names():
            return Tri.YES
        spec, folder = _session_spec(agent, work_dir, session_key)
        own = _loads_settings_files(agent, spec, folder, work_dir) or _a_target_does(
            agent, spec, work_dir, session_key
        )
        return Tri.YES if own else Tri.NO
    except KasAgentSpecAbsent:
        return Tri.NO
    except Exception:  # noqa: BLE001 - unreadable is an answer: an engine of its own
        logger.warning(
            "whether the engine starts MCP servers itself for %s is unreadable",
            session_key,
            exc_info=True,
        )
        return Tri.UNKNOWN


def without_engine_servers(
    batch: list[dict[str, Any]], agent: str, spec: dict[str, Any], work_dir: str | Path | None
) -> list[dict[str, Any]]:
    """KAS's agent *batch* with nothing in it that has the engine start servers itself.

    For a session that stays on a shared engine although :func:`engine_native` answers
    YES (``acp.engine_native_leave``). Every stamped entry, *agent*'s and each registered
    sub-agent's, reads as not opted in and not legacy, so the wire envelope excludes the
    settings-file servers it does not declare (``kas_settings_mcp.finish_settings_mcp``);
    the shadows Crew declared in their place leave with them. An agent the engine loads
    from disk itself carries no stamp, so the session's sub-agent tool is denied it. Only
    ever removes. A mandatory server cannot be held back; its list is the gateway's
    environment, so such a session was never on a shared engine. Blocking.
    """
    from kiro_crew.acp.kas_subagent_targets import deny_refused_targets
    from kiro_crew.subagent import spawn_allowlist

    held = [_stamp_held_back(entry) for entry in batch]
    if _mounts_a_subagent_tool(spec) and spawn_allowlist(spec) is None:
        return deny_refused_targets(held, agent, _engine_roster(agent, spec, work_dir))
    return held


def _stamp_held_back(entry: Any) -> Any:
    from kiro_crew.acp import kas_env_launch
    from kiro_crew.acp.kas_settings_mcp import (
        CREW_SETTINGS_MCP_KEY,
        ENV_SHADOWS_KEY,
        env_shadows,
    )

    stamp = entry.get(CREW_SETTINGS_MCP_KEY) if isinstance(entry, dict) else None
    if not isinstance(stamp, dict) or not (stamp.get("optedIn") or stamp.get("legacy")):
        return entry
    out = {**entry, CREW_SETTINGS_MCP_KEY: {**stamp, "optedIn": False, "legacy": False}}
    shadows = env_shadows(entry)
    if shadows:
        block = entry["mcpServers"]
        # The launch files written for them belong to no registered entry now.
        kas_env_launch.discard_batch([{"mcpServers": {n: block[n] for n in shadows}}])
        out["mcpServers"] = {n: e for n, e in block.items() if n not in shadows}
        out[CREW_SETTINGS_MCP_KEY].pop(ENV_SHADOWS_KEY)
    return out


def _session_spec(
    agent: str, work_dir: str | Path | None, session_key: str
) -> tuple[dict[str, Any], Path]:
    """The spec the projection hands the engine, and the folder it came from."""
    from kiro_crew.acp.harness.kas import resolve_projected_spec
    from kiro_crew.apps.agent_launch import read_bound_app_spec
    from kiro_crew.config.paths import kiro_agents_dir

    bound = read_bound_app_spec(session_key, agent, at_spawn=True)
    if bound is not None:
        return bound, kiro_agents_dir()
    return resolve_projected_spec(kiro_agents_dir(), agent, work_dir)


def _loads_settings_files(
    agent: str, spec: dict[str, Any], folder: Path, work_dir: str | Path | None
) -> bool:
    """The ``optedIn`` or ``legacy`` field of the entry *agent* is sent with: off when Kiro
    Crew declares the servers the engine would start (``acp.kas_file_servers_fabric``)."""
    from kiro_crew.acp.kas_file_servers_fabric import crew_can_declare

    return has_engine_start_files(agent, spec, folder) and not crew_can_declare(spec, work_dir)


def has_engine_start_files(agent: str, spec: Mapping[str, Any], folder: Path) -> bool:
    """Whether *agent*'s file asks for the ``mcp.json`` servers, stated or as a file from
    before that rule: what its settings stamp starts as (``optedIn``, ``legacy``)."""
    from kiro_crew.acp.kas_mcp_json_legacy import legacy_mcp_json
    from kiro_crew.acp.kas_settings_mcp import include_mcp_json
    from kiro_crew.config.paths import kiro_agents_dir

    agents_dir = kiro_agents_dir()
    legacy = legacy_mcp_json(agent, agents_dir, dict(spec)) and folder == agents_dir
    return legacy or include_mcp_json(spec) is True


def _a_target_does(
    agent: str, spec: dict[str, Any], work_dir: str | Path | None, session_key: str
) -> bool:
    """Whether an agent the session's native sub-agent tool can start does."""
    from kiro_crew.acp.kas_engine_subagents import (
        engine_subagents_on,
        own_agents_keep_their_servers,
    )
    from kiro_crew.config import live
    from kiro_crew.subagent import spawn_allowlist

    globs = spawn_allowlist(spec) if _mounts_a_subagent_tool(spec) else ()
    if globs is None:
        return bool(_engine_roster(agent, spec, work_dir))
    if engine_subagents_on(
        live.adopted(), agent, session_key, member_dispatch=False, crew_panel=False
    ) and own_agents_keep_their_servers(agent, session_key):
        # The ``kas_subagents`` preview registers the person's own agents too.
        globs = (*globs, "*")
    return any(_target_loads(name, work_dir) for name in _registered(agent, globs, work_dir))


#: kiro-cli's names for the tool KAS calls ``invoke_sub_agent``.
_CLI_SUBAGENT_TOOLS = frozenset({"subagent", "use_subagent"})


def _named(spec: dict[str, Any], key: str) -> set[str]:
    raw = spec.get(key)
    return {t for t in raw if isinstance(t, str)} if isinstance(raw, list) else set()


def _mounts_a_subagent_tool(spec: dict[str, Any]) -> bool:
    """Whether *spec* mounts the tool that takes any agent's name, or one agent's own."""
    from kiro_crew.acp.chat_runtime_sharing import spec_grants_native_subagents
    from kiro_crew.acp.kas_subagent_targets import _lists_per_agent_tool

    return (
        spec_grants_native_subagents(spec)
        or _mounts_generic_tool(spec)
        or _lists_per_agent_tool(spec)
    )


def _mounts_generic_tool(spec: dict[str, Any]) -> bool:
    """Whether *spec* mounts the tool that takes any agent's name, in either spelling. A
    file with no ``tools`` list grants every built-in."""
    from kiro_crew.acp.kas_subagent_targets import mounts_subagent_tool

    if _CLI_SUBAGENT_TOOLS & _named(spec, "excludedTools"):
        return False
    if not isinstance(spec.get("tools"), list):
        return True
    return bool(_CLI_SUBAGENT_TOOLS & _named(spec, "tools")) or mounts_subagent_tool(spec)


def _registered(agent: str, globs: tuple[str, ...], work_dir: str | Path | None) -> list[str]:
    """The agents of *globs* Kiro Crew registers for *agent*, before its own refusals."""
    from kiro_crew.acp.kas_subagent_targets import MAX_SUBAGENT_TARGETS, _target_names

    if not globs:
        return []
    if any("*" in glob for glob in globs):
        # ``_target_names`` reads an unreadable folder as an empty one.
        _agents_on_disk(work_dir)
    found, named, _missed = _target_names(agent, globs, work_dir)
    found = [n for n in found if not _is_crews_own(n)]
    under_cap = [n for n in found if n not in named][:MAX_SUBAGENT_TARGETS]
    return [n for n in found if n in named or n in under_cap]


def _target_loads(name: str, work_dir: str | Path | None) -> bool:
    from kiro_crew.acp.harness.kas import resolve_projected_spec
    from kiro_crew.acp.kas_agents import KasAgentSpecAbsent
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        spec, folder = resolve_projected_spec(kiro_agents_dir(), name, work_dir)
    except KasAgentSpecAbsent:
        return False  # no such agent: the engine has nothing to start
    return _loads_settings_files(name, spec, folder, work_dir)


def _engine_roster(agent: str, spec: dict[str, Any], work_dir: str | Path | None) -> list[str]:
    """The agents *agent* reaches that the engine loads from disk itself.

    Its loader skips a file written for kiro-cli, and Kiro Crew's own agents are denied
    to every sub-agent tool.
    """
    from kiro_crew.acp.kas_subagent_targets import _mounts_per_agent_tool, _skipped_by_engine
    from kiro_crew.agent_files import kas_wire_agent_id

    generic = _mounts_generic_tool(spec)
    names = frozenset(
        a.name
        for a in _agents_on_disk(work_dir)
        if a.name not in (agent, kas_wire_agent_id(agent))
        and not _is_crews_own(a.name)
        and (generic or _mounts_per_agent_tool(spec, a.name))
    )
    return sorted(names - set(_skipped_by_engine(agent, work_dir, names, "")))


def _agents_on_disk(work_dir: str | Path | None) -> list[Any]:
    from kiro_crew.agent_discovery import list_agents
    from kiro_crew.config.paths import kiro_agents_dir

    return list_agents(kiro_agents_dir(), project_dir=work_dir or None)


def _is_crews_own(name: str) -> bool:
    from kiro_crew.agent_files import is_mate_service_agent, is_owned_agent_name

    return is_owned_agent_name(name) or is_mate_service_agent(name)


__all__ = ["engine_native", "without_engine_servers"]
