"""What a remote resource holder may read of a session's remote MCP server.

The agent-SDK boundary in front of the ACP-layer read
``mcp_gateway.resource_holder_http`` needs (rfc-mcp-resource-subscriptions §4.11):
:func:`session_remote_element`, the session's effective MCP array element for one
server, after project trust, the ``tools`` allowlist and switch-offs, the same
array its engine is given, and :func:`session_remote_names`, the remote names in that
array. The holder never reads the engine's grant vault.

Only ``mcp_gateway.resource_holder_http`` (with its split-out
``resource_holder_stored``) imports it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

#: Set on a returned element when any of the server's tools is switched off in
#: the same spec the element was read from, or in the global MCP settings.
TOOLS_SWITCHED_OFF = "kirocrewToolsSwitchedOff"


def session_remote_element(
    agent: str,
    server: str,
    *,
    work_dir: str | Path | None = None,
    session_key: str = "",
    backend: str = "",
) -> Optional[dict[str, Any]]:
    """*server*'s element in the MCP array a session running as *agent* is given. Blocking.

    *session_key* names the session, so a crewmate's worker is read from the spec
    built for it, its Bot's file included, as its engine is given it. *backend* is
    the session's engine: a KAS session's spec is the one KAS launches with
    (``resolve_projected_spec``, Crew's default servers included).

    ``None`` when the array has no element by that name: the spec declares none,
    the project spec is untrusted, the ``tools`` allowlist leaves it out, or it is
    switched off, in the spec or in any MCP config scope (the Crew store
    included); and for a crewmate's worker whose spec cannot be built (no
    readable execution record or Bot), as its engine refuses to start then.
    """
    from kiro_crew.acp.default_crew_servers import narrowed_per_tool
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_servers
    from kiro_crew.mcp_cleanup import mcp_entry_is_remote, mcp_server_muted_in_any_store

    built, spec = _session_spec(agent, work_dir, session_key, backend)
    if not built:
        return None
    for element in session_mcp_servers(agent, work_dir=work_dir, spec=spec):
        if isinstance(element, dict) and element.get("name") == server:
            servers = spec.get("mcpServers") if isinstance(spec, dict) else None
            raw = servers.get(server) if isinstance(servers, dict) else None
            # The gateway's own reading decides local vs remote: a stdio entry that
            # also names a url runs its command, so it is the daemon's, not this one.
            if isinstance(raw, dict) and not mcp_entry_is_remote(raw):
                return None
            if mcp_server_muted_in_any_store(server, raw):
                # Switched off whole in the Crew store or another scope, which a spec
                # an installer owns never carries: KAS withholds it, so does this.
                return None
            element = dict(element)
            if isinstance(raw, dict) and "headersHelper" in raw:
                # The array omits it; the holder runs it (sandboxed) for its bearer.
                element["headersHelper"] = raw["headersHelper"]
            # RFC mcp-events s7, read from this same spec: a rule that denies the
            # server's tools denies its subscriptions, whether it is a disabledTools
            # entry or an excludedTools / permissions deny that may reach one of them.
            pairs = session_mcp_disabled_tools(agent, work_dir=work_dir, spec=spec)
            if any(name == server for name, _tool in pairs) or (
                isinstance(spec, dict) and narrowed_per_tool(spec, server)
            ):
                element[TOOLS_SWITCHED_OFF] = True
            return element
    return None


def session_remote_names(
    agent: str, *, work_dir: str | Path | None = None, session_key: str = "", backend: str = ""
) -> frozenset[str]:
    """The names of the remote (``url``) servers in the MCP array a session running as
    *agent* is given, read from the same spec as :func:`session_remote_element`.
    Blocking. A name here is only a candidate: :func:`session_remote_element` decides
    whether the session may use it (its tools rules included)."""
    from kiro_crew.acp.session_mcp import session_mcp_servers
    from kiro_crew.mcp_cleanup import mcp_entry_is_remote, mcp_server_muted_in_any_store

    built, spec = _session_spec(agent, work_dir, session_key, backend)
    if not built or not isinstance(spec, dict):
        return frozenset()
    servers = spec.get("mcpServers")
    names: set[str] = set()
    for element in session_mcp_servers(agent, work_dir=work_dir, spec=spec):
        name = element.get("name") if isinstance(element, dict) else None
        if not isinstance(name, str):
            continue
        raw = servers.get(name) if isinstance(servers, dict) else None
        if isinstance(raw, dict) and mcp_entry_is_remote(raw):
            if not mcp_server_muted_in_any_store(name, raw):
                names.add(name)
    return frozenset(names)


def _session_spec(
    agent: str, work_dir: str | Path | None, session_key: str, backend: str
) -> tuple[bool, Optional[dict[str, Any]]]:
    """The spec a session's MCP array is built from, and whether it could be built (a
    KAS spec that does not translate, or a crewmate worker whose Bot is unknown, is not:
    its engine refuses to start then)."""
    from kiro_crew.acp.session_mcp import _session_spec_and_snapshot_for
    from kiro_crew.acp.session_mcp_crewmate import _crewmate_worker_spec
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.mate_worker import WorkerKitUnreadable

    spec: Optional[dict[str, Any]]
    if agent and backend == ACP_BACKEND_KAS:
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.acp.kas_agents import KasAgentTranslationError
        from kiro_crew.config.paths import kiro_agents_dir

        try:
            spec = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)[0]
        except KasAgentTranslationError:
            return False, None  # KAS refuses to start a session on it, so does this
    else:
        # The spec a session's array is built from: project trust (a checkout keeps
        # only its switch-offs), approved additions; never the raw checkout spec.
        spec = _session_spec_and_snapshot_for(agent, work_dir)[0] if agent else None
    if session_key:
        try:
            # Fail closed: KAS refuses a worker whose Bot is unknown, so does this.
            spec = _crewmate_worker_spec(
                agent,
                spec,
                session_key,
                tool_limits_honoured=True,
                spec_policy_honoured=True,
                mounted=False,
            )
        except WorkerKitUnreadable:
            return False, None
    return True, spec


__all__ = ["TOOLS_SWITCHED_OFF", "session_remote_element", "session_remote_names"]
