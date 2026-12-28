"""Mount ``kirocrew-work`` into a conductor-created chat whose agent lacks it.

The fourth session-level mount, beside a Bot's session control, crew panel and
goal tools (:mod:`kiro_crew.acp.member_goal_mount`): the server is added to ONE
session's servers, so the agent file is untouched and every other session on it
keeps its own tool set (rfc-dispatched-agent-worker-tools.md).

Every site decides from the spec its own start CONSUMED (the projection's parse,
which resolves a project-level and a package-named spec as the harness does) and
records the answer (:func:`kiro_crew.worker_tools.record_mount`). The tool policy,
the ledger routes and the ``[WORK ITEM]`` note read that record, so none of them
reopens a spec file or re-reads the setting.

* Array hosts (:data:`ACP_BACKENDS_MEMBER_PANEL` less KAS): one element from the
  member element writer, so it carries this session's identity. Asked on create
  and on load alike, since ``session/load`` re-initializes the servers.
* KAS: the projected spec declares the managed entry and the granted tool refs,
  and grants them in ``allowedTools`` (:func:`with_worker_tools`).

Nothing is mounted when the spec declares the server in any shape, withholds it
whole, may reach one of its tools with an ``excludedTools`` entry or a
``permissions`` deny (:func:`~kiro_crew.acp.default_crew_servers.narrowed_per_tool`),
or declares no tools; when the server or one of its tools is switched off
(``disabled``, ``disabledTools``); or, on a host whose calls Crew's gate does not
see, when Crew does not own the permission surface. A spec that grants the server
one tool at a time keeps only the tools it names.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Collection

from kiro_crew import worker_tools
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKENDS_MEMBER_PANEL
from kiro_crew.worker_tools import WORK_SERVER, WORKER_TOOLS

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger(__name__)

_CAPABILITY = "the worker tools"


def granted_tools(spec: Any) -> frozenset[str]:
    """The worker tools a spec allows Kiro Crew to inject, or an empty set.

    Asks the spec only (the mount site adds the session and the switch-offs).
    """
    from kiro_crew.acp.default_crew_servers import narrowed_per_tool, withheld_whole
    from kiro_crew.agent_sdk.mcp_refs import per_tool_grants

    if not isinstance(spec, dict) or spec.get("tools") == []:
        return frozenset()
    servers = spec.get("mcpServers")
    if isinstance(servers, dict) and WORK_SERVER in servers:
        # The author's own entry, muted or not: its tools and grants stand.
        return frozenset()
    if withheld_whole(spec, [WORK_SERVER]) or narrowed_per_tool(spec, WORK_SERVER):
        return frozenset()
    named = per_tool_grants(spec.get("tools"), WORK_SERVER)
    return WORKER_TOOLS if named is None else WORKER_TOOLS & named


def _decide(session_key: str | None, spec: Any) -> frozenset[str]:
    """The tools this start mounts: the spec's grant, for a selected session. Blocking."""
    tools = granted_tools(spec)
    if not tools or not worker_tools.selected(session_key):
        return frozenset()
    return tools


def _element(session_key: str, stub_token: str) -> dict[str, Any] | None:
    from kiro_crew.members import worker_tools_session_server

    entry = worker_tools_session_server(session_key, stub_token)
    if entry is None:
        logger.warning(
            "session %s: %s server unresolved -- this worker cannot report this session",
            session_key,
            WORK_SERVER,
        )
    return entry


def _with_entry(servers: list[dict[str, Any]], entry: dict[str, Any]) -> list[dict[str, Any]]:
    # A session-level entry outranks a same-named spec entry: drop it, never register twice.
    return [e for e in servers if e.get("name") != entry["name"]] + [entry]


def _mounted(
    session_key: str, servers: list[dict[str, Any]], tools: frozenset[str], stub_token: str
) -> list[dict[str, Any]]:
    entry = _element(session_key, stub_token)
    if entry is None:
        worker_tools.forget_mount(session_key)
        return servers
    worker_tools.record_mount(session_key, tools)
    return _with_entry(servers, entry)


def append_worker_tools_server(
    client: AcpClient,
    servers: list[dict[str, Any]],
    spec: Any,
    restricted: Collection[str] = (),
    disabled: Collection[str] = (),
) -> list[dict[str, Any]]:
    """*servers* with ``kirocrew-work`` appended for a conductor-created chat, else *servers*.

    The client-composed sibling of :func:`mount_worker_tools`. *spec* is the agent
    spec the array was projected from. A per-tool restriction on the server
    (*restricted*) withholds the whole mount here, as it does on the runtime and
    KAS paths. Blocking: it may read a binding file.
    """
    if client.backend not in ACP_BACKENDS_MEMBER_PANEL or client.backend == ACP_BACKEND_KAS:
        return servers
    key = client._session_key or ""
    tools = _decide(key, spec)
    if (
        not tools
        or WORK_SERVER in restricted
        or client._member_mount_withheld(WORK_SERVER, _CAPABILITY, restricted, disabled)
    ):
        worker_tools.forget_mount(key)
        return servers
    return _mounted(key, servers, tools, client._stub_session_token)


def _resolve_spec(agent_name: str, session_work_dir: Any) -> dict[str, Any] | None:
    """The spec a start of *agent_name* in *session_work_dir* runs, when the composition
    carries none of its own: the session's project folder first, then the user's agents
    directory. Blocking.

    shortcut: by file name only. Every runtime-served host in the set has a mirror,
    whose parse (declared names included) is passed as *spec*; resolve by declared
    name here too if a mirror-less host joins the set.
    """
    from kiro_crew.member_mate_tools import _read_template

    if not agent_name:
        return None
    return _read_template(agent_name, "", session_work_dir or None)


async def mount_worker_tools(
    runtime: AcpRuntime,
    mcp_servers: list[dict[str, Any]],
    *,
    session_key: str,
    agent_name: str,
    session_work_dir: Any,
    stub_token: str,
    spec: Any = None,
    permission_surface_owned: bool = False,
) -> list[dict[str, Any]]:
    """The runtime-composed sibling of :func:`append_worker_tools_server`.

    *spec* is the spec this start consumed (the mirror's parse), read again only when
    the composition carries none. *permission_surface_owned* is the same answer the
    mirror was given: on a host whose calls Crew's gate does not see, a surface Crew
    does not own mounts nothing, as the client path refuses it.
    """
    # A comparison first, so a backend outside the set gains no suspension point.
    if not session_key or runtime.acp_backend == ACP_BACKEND_KAS:
        return mcp_servers
    if runtime.acp_backend not in ACP_BACKENDS_MEMBER_PANEL:
        return mcp_servers
    from kiro_crew import acp_tool_gate
    from kiro_crew.acp.runtime_session_setup import _disable_check_scope
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_server_is_disabled

    if not await asyncio.to_thread(worker_tools.enabled):
        worker_tools.forget_mount(session_key)
        return mcp_servers
    if spec is None:
        spec = await asyncio.to_thread(_resolve_spec, agent_name, session_work_dir)
    tools = await asyncio.to_thread(_decide, session_key, spec)
    if not tools:
        worker_tools.forget_mount(session_key)
        return mcp_servers
    if not acp_tool_gate.is_enforced(runtime.acp_backend) and not permission_surface_owned:
        logger.warning(
            "session %s: permission surface not Crew-owned -- %s are not mounted",
            session_key,
            _CAPABILITY,
        )
        worker_tools.forget_mount(session_key)
        return mcp_servers
    scope = _disable_check_scope(runtime.acp_backend, session_work_dir)
    disabled = await asyncio.to_thread(
        session_mcp_server_is_disabled, WORK_SERVER, agent_name, work_dir=scope
    )
    narrowed = await asyncio.to_thread(session_mcp_disabled_tools, agent_name, work_dir=scope)
    if disabled or any(server == WORK_SERVER for server, _tool in narrowed):
        logger.warning(
            "session %s: %s or one of its tools is switched off, so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        worker_tools.forget_mount(session_key)
        return mcp_servers
    return await asyncio.to_thread(_mounted, session_key, mcp_servers, tools, stub_token)


def with_worker_tools(spec: dict[str, Any], agent: str, session_key: str) -> dict[str, Any]:
    """*spec*, projected for KAS, with ``kirocrew-work`` mounted and granted, or *spec*.

    A new dict: the caller's spec, and the file it came from, are never written. Only
    the granted worker tools are referenced and granted; the session's tool policy
    narrows the server to them as well. A global ``disabled`` or ``disabledTools``
    switch-off on the server withholds the mount and the grant together. Blocking:
    called from the KAS harness's off-loop build.
    """
    tools = _decide(session_key, spec)
    if not tools:
        worker_tools.forget_mount(session_key)
        return spec
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_server_is_disabled
    from kiro_crew.agent import managed_mcp_spec_entry

    if session_mcp_server_is_disabled(WORK_SERVER, agent) or any(
        server == WORK_SERVER for server, _tool in session_mcp_disabled_tools(agent)
    ):
        logger.warning(
            "session %s: %s is switched off, so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        worker_tools.forget_mount(session_key)
        return spec
    entry = managed_mcp_spec_entry(WORK_SERVER, include_opt_in=True)
    if not isinstance(entry, dict):
        worker_tools.forget_mount(session_key)
        return spec
    refs = worker_tools.worker_tool_refs(tools)
    servers = spec.get("mcpServers")
    out = {
        **spec,
        "mcpServers": {**(servers if isinstance(servers, dict) else {}), WORK_SERVER: entry},
    }
    listed = spec.get("tools")
    # KAS reads an absent ``tools`` as no tools and the projection fails closed on one,
    # so only a list is widened; ``"*"`` already covers the server.
    if isinstance(listed, list) and "*" not in listed:
        out["tools"] = [*listed, *(r for r in refs if r not in listed)]
    allowed = spec.get("allowedTools")
    # Only a list the author wrote is widened, as for the goal tools: a spec with none
    # grants through its own ``permissions``, which an added allowlist would drop.
    if isinstance(allowed, list):
        out["allowedTools"] = [*allowed, *(g for g in refs if g not in allowed)]
    worker_tools.record_mount(session_key, tools)
    return out
