"""KAS: defer MCP tools for a spec that names no ``tool_search``, behind the engine's own loader.

KAS gives every session its loader tools itself (``load_resource``, ``tool_load``,
``tool_call``): its tool filter unions each ``@mcp-disclosure`` tool into the
agent's list whatever ``tools`` names, and only ``excludedTools``, subtracted
after, can take them away (``agent_sdk.tool_search.kas_engine_loader_survives``).
So a spec whose ``tools`` lists its servers one by one and no ``tool_search`` can
still load a deferred tool there, and keeping each of its MCP tools in every
request (``loaderless_never_defer_ids``) is what filled a new chat's context with
a few dozen servers.

The KAS spawn asks :func:`defers_behind_engine_loader` once. It defers only when
every row of :data:`GATE_ROWS` is sure; any other answer, an input no row names,
or a check that raises keeps every granted tool loaded, as before. A session is
never refused for it: a deferring process is published closed to other chats
(``runtime_spawn_entry``), its sub-agents and run steps take a process of their
own (``kas_subagent_sharing``, ``session_allocation``), and a spec that changes
mid-chat keeps what the spawn decided until the chat's process next starts.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from kiro_crew import verdict_log
from kiro_crew.agent_sdk.tool_search import (
    engine_loader_never_defer_ids,
    job_tool_ids,
    kas_engine_loader_survives,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ENGINE_LOADER_MIN_ENGINE_VERSION",
    "GATE_ROWS",
    "defers_behind_engine_loader",
    "denies_mcp",
    "engine_gives_loader",
    "forget_pin",
    "kas_exclusions",
    "never_defer_ids",
]

#: Oldest engine release whose own tool filter was run and gave a spec with no
#: ``tool_search`` the loader tools, while an ``excludedTools`` entry matching one
#: of them took it away: 0.66.104, 0.66.117 and 0.66.157. An older or unread
#: engine keeps every granted tool loaded.
ENGINE_LOADER_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 66, 104)

#: The closed list, in the order it is asked. Each row is clear (True) or pins;
#: the spawn defers only when every row is clear.
GATE_ROWS: tuple[str, ...] = (
    "founder_is_dashboard_chat",
    "no_operator_mandatory_mcps",
    "engine_gives_loader",
    "spec_mounts_tools",
    "spec_keeps_loader",
    "no_server_named_as_a_loader_tag",
    "no_sub_agents",
    "no_connection_server",
    "no_app",
)


def engine_gives_loader(harness: object) -> bool:
    """Whether the engine *harness* placed for its last spawn is known to give the loader.

    The version is Crew's own engine's (``KasHarness.bundle_engine_version``),
    the same reading ``kas_engine_features.harness_version_features`` makes. An
    unread version, or another backend's harness, is False.
    """
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    version = getattr(harness, "bundle_engine_version", "")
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


def _server_named_as_a_loader_tag(spec: dict[str, Any], work_dir: str | None) -> bool:
    """Whether a server *spec* declares, or one an mcp.json file KAS reads declares,
    has a name whose whole-server exclusion (``@<name>``) takes the loader away. The
    session adds that exclusion after the spawn for a server switched off
    (``kas_subagent_targets._excluding_switched_off``) or an mcp.json server a
    not-opted-in agent does not start (``kas_settings_mcp``); a server named
    ``mcp-disclosure`` is one KAS reads as its loader's own tag."""
    from kiro_crew.acp.kas_settings_mcp import _file_servers  # noqa: PLC0415

    servers = spec.get("mcpServers")
    names = set(servers) if isinstance(servers, dict) else set()
    names |= set(_file_servers(work_dir, []))
    return any(not kas_engine_loader_survives([f"@{name}"]) for name in names)


def _has_sub_agents(spec: dict[str, Any]) -> bool:
    """Whether *spec* may start a sub-agent on its process: ``tools`` absent or ``*``,
    an entry that mounts the generic or a per-agent sub-agent tool (read as KAS reads
    the mounted ids), any ``availableAgents``, or the ``kas_subagents`` preview on.
    ``excludedTools`` is not read: it could only take the tool away, so ignoring it
    pins more, never less."""
    from kiro_crew.acp.kas_engine_subagents import kas_subagents_preview_on  # noqa: PLC0415
    from kiro_crew.acp.kas_subagent_targets import (  # noqa: PLC0415
        _lists_per_agent_tool,
        mounts_subagent_tool,
    )
    from kiro_crew.config.loader import KiroCrewConfig  # noqa: PLC0415
    from kiro_crew.platform.tool_names import expand_kiro_cli_tool_names  # noqa: PLC0415
    from kiro_crew.subagent import spawn_allowlist  # noqa: PLC0415

    tools = spec.get("tools")
    if not isinstance(tools, list) or spawn_allowlist(spec) is not None:
        return True
    mounted = {"tools": expand_kiro_cli_tool_names([t for t in tools if isinstance(t, str)])}
    return (
        mounts_subagent_tool(mounted)
        or _lists_per_agent_tool(mounted)
        or kas_subagents_preview_on(KiroCrewConfig.load())
    )


def _names_connection_server(spec: dict[str, Any], backend: str) -> bool:
    """Whether a server *spec* declares is, or could become by a sign-in through Crew,
    one Crew serves as a Connection on *backend*: a Connection tool called through the
    loader is refused today, so such a spec keeps every tool loaded."""
    from kiro_crew.acp.kas_env_launch import crew_connection_slug  # noqa: PLC0415

    servers = spec.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        return True
    return any(
        not isinstance(entry, dict)
        or bool(crew_connection_slug(str(name), entry, backend))
        or _could_sign_in(str(name), entry, backend)
        for name, entry in (servers or {}).items()
    )


def _could_sign_in(name: str, entry: dict[str, Any], backend: str) -> bool:
    """Whether a sign-in through Crew mid-chat would bridge *entry* on *backend*: the
    entry checks ``crew_oauth.routed_slug`` makes, without a held grant
    (``bridge_serves_entry``), behind the sign-in preview and a bridged backend."""
    from kiro_crew.acp.kas_app_identity import gateway_bound_port  # noqa: PLC0415
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415
    from kiro_crew.connections.oauth_clients import provider_for_server  # noqa: PLC0415

    return (
        bool(gateway_bound_port())
        and crew_oauth.enabled()
        and crew_oauth.serves_backend(backend)
        and crew_oauth.bridge_serves_entry(name, entry, provider_for_server)
    )


def _is_dashboard_chat(session_key: str) -> bool:
    from kiro_crew.messaging.link import telemetry_channel_of  # noqa: PLC0415

    return bool(session_key) and telemetry_channel_of(session_key) == "dashboard"


def _has_app(session_key: str, agent: str | None) -> bool:
    """Whether the founder's session is bound to an app's agent, or an installed app
    declares *agent*: an app's projection reads another spec than the spawn did."""
    from kiro_crew.apps.agent_launch import session_is_app_bound  # noqa: PLC0415
    from kiro_crew.apps.manager import owning_app_for_agent  # noqa: PLC0415

    return session_is_app_bound(session_key) or owning_app_for_agent(agent or "") is not None


def _gate_rows(
    harness: object,
    agent: str | None,
    spec: dict[str, Any],
    founder_session_key: str,
    backend: str,
    work_dir: str | None,
) -> tuple[tuple[str, Callable[[], bool]], ...]:
    """Every input of :func:`defers_behind_engine_loader` is read by a row here."""
    from kiro_crew.acp.harness._common import operator_mandatory_mcps  # noqa: PLC0415
    from kiro_crew.agent_discovery import spec_is_toolless  # noqa: PLC0415

    return (
        ("founder_is_dashboard_chat", lambda: _is_dashboard_chat(founder_session_key)),
        ("no_operator_mandatory_mcps", lambda: operator_mandatory_mcps() is None),
        ("engine_gives_loader", lambda: engine_gives_loader(harness)),
        # A tool-less spec has nothing to defer, and its spawn switches MCP off.
        ("spec_mounts_tools", lambda: not spec_is_toolless(spec)),
        (
            "spec_keeps_loader",
            lambda: kas_engine_loader_survives(kas_exclusions(spec)) and not denies_mcp(spec),
        ),
        (
            "no_server_named_as_a_loader_tag",
            lambda: not _server_named_as_a_loader_tag(spec, work_dir),
        ),
        ("no_sub_agents", lambda: not _has_sub_agents(spec)),
        ("no_connection_server", lambda: not _names_connection_server(spec, backend)),
        ("no_app", lambda: not _has_app(founder_session_key, agent)),
    )


def defers_behind_engine_loader(
    harness: object,
    agent: str | None,
    spec: object,
    founder_session_key: str,
    backend: str,
    work_dir: str | None,
) -> bool:
    """Whether a KAS spawn for *spec*, which names no loader, defers its MCP tools.

    True only when every row of :data:`GATE_ROWS` is clear. Never raises: a check
    that raises pins. The caller has already checked that Tool Search is on and that
    the host reads ``_meta.kiro.settings``. Blocking: reads config and app manifests.
    """
    # Every start of an agent asks again; the same pinning row goes to DEBUG. A start
    # that names no row forgets it, so the next pin is said at INFO.
    pinned = False
    try:
        if not isinstance(spec, dict):
            return False
        rows = _gate_rows(harness, agent, spec, founder_session_key, backend, work_dir)
        if tuple(name for name, _ in rows) != GATE_ROWS:
            logger.warning("kas-engine-loader: gate rows differ from GATE_ROWS; pinning")
            return False
        for name, clear in rows:
            if clear() is not True:
                pinned = True
                verdict_log.say(
                    logger,
                    _pin_verdict(agent),
                    "kas-engine-loader: row %s pins agent=%s",
                    name,
                    agent,
                )
                return False
        return True
    except Exception:  # noqa: BLE001 - any doubt keeps every granted tool loaded
        logger.warning("kas-engine-loader: gate check failed for %s; pinning", agent, exc_info=True)
        return False
    finally:
        if not pinned:
            forget_pin(agent)


def _pin_verdict(agent: str | None) -> tuple[str, str | None]:
    return ("engine loader pin", agent)


def forget_pin(agent: str | None) -> None:
    """Forget *agent*'s pin line: this start named no gate row (a caller that asks none too)."""
    verdict_log.end(logger, _pin_verdict(agent))


def never_defer_ids(
    agent: str | None, spec: dict[str, Any] | None, added: tuple[str, ...]
) -> list[str]:
    """``neverDefer`` for a spec :func:`defers_behind_engine_loader` let defer: its
    one-by-one picks and the still-starting wait (``engine_loader_never_defer_ids``),
    plus its job tools (``job_tool_ids``, a custom agent's row when Crew added
    servers to it)."""
    ids = set(engine_loader_never_defer_ids(spec))
    ids.update(job_tool_ids(agent, spec, custom=bool(added)))
    return sorted(ids)
