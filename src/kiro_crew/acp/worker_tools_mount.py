"""Mount ``kirocrew-work`` into a conductor-created chat whose agent lacks it.

The fourth session-level mount, beside a Bot's session control, crew panel and
goal tools (:mod:`kiro_crew.acp.member_goal_mount`): the server is added to ONE
session's servers, so the agent file is untouched and every other session on it
keeps its own tool set. Which sessions qualify is
:func:`kiro_crew.worker_tools.mounts_for`; the tool-policy route narrows the
server there to ``work_brief`` and ``work_report``
(rfc-dispatched-agent-worker-tools.md).

* Array hosts (:data:`ACP_BACKENDS_MEMBER_PANEL` less KAS): one element from the
  member element writer, so it carries this session's identity. Asked on create
  and on load alike, since ``session/load`` re-initializes the servers.
* KAS: the projected spec declares the managed entry and the two tool refs, and
  grants them in ``allowedTools`` (:func:`with_worker_tools`), as the goal tools
  are (:mod:`kiro_crew.acp.kas_member_goal_tools`).

Withheld, as every member mount is, when the spec withholds the server whole, when
it is switched off (``disabled``) or one of its tools is (``disabledTools``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Collection

from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKENDS_MEMBER_PANEL
from kiro_crew.worker_tools import WORK_SERVER, WORKER_TOOL_REFS

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger(__name__)

_CAPABILITY = "the worker tools"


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


def append_worker_tools_server(
    client: AcpClient,
    servers: list[dict[str, Any]],
    spec: Any,
    restricted: Collection[str] = (),
    disabled: Collection[str] = (),
) -> list[dict[str, Any]]:
    """*servers* with ``kirocrew-work`` appended for a conductor-created chat, else *servers*.

    The client-composed sibling of :func:`mount_worker_tools`, asking the member
    mounts' preconditions through ``_member_mount_withheld``. *spec* is the agent
    spec the array was projected from. Blocking: it may read a binding file.
    """
    if client.backend not in ACP_BACKENDS_MEMBER_PANEL or client.backend == ACP_BACKEND_KAS:
        return servers
    from kiro_crew import worker_tools

    if not worker_tools.mounts_for(client._session_key, spec):
        return servers
    if client._member_mount_withheld(WORK_SERVER, _CAPABILITY, restricted, disabled):
        return servers
    entry = _element(client._session_key or "", client._stub_session_token)
    return servers if entry is None else _with_entry(servers, entry)


async def mount_worker_tools(
    runtime: AcpRuntime,
    mcp_servers: list[dict[str, Any]],
    *,
    session_key: str,
    agent_name: str,
    session_work_dir: Any,
    stub_token: str,
) -> list[dict[str, Any]]:
    """The runtime-composed sibling of :func:`append_worker_tools_server`."""
    # A comparison first, so a backend outside the set gains no suspension point.
    if not session_key or runtime.acp_backend == ACP_BACKEND_KAS:
        return mcp_servers
    if runtime.acp_backend not in ACP_BACKENDS_MEMBER_PANEL:
        return mcp_servers
    from kiro_crew import worker_tools
    from kiro_crew.acp.runtime_session_setup import _disable_check_scope
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_server_is_disabled

    if not await asyncio.to_thread(worker_tools.enabled):
        return mcp_servers
    spec = await asyncio.to_thread(worker_tools.read_spec, agent_name, session_work_dir)
    if not await asyncio.to_thread(worker_tools.mounts_for, session_key, spec):
        return mcp_servers
    scope = _disable_check_scope(runtime.acp_backend, session_work_dir)
    if await asyncio.to_thread(
        session_mcp_server_is_disabled, WORK_SERVER, agent_name, work_dir=scope
    ):
        logger.warning(
            "session %s: %s is switched off (disabled), so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        return mcp_servers
    narrowed = await asyncio.to_thread(session_mcp_disabled_tools, agent_name, work_dir=scope)
    if any(server == WORK_SERVER for server, _tool in narrowed):
        logger.warning(
            "session %s: one of %s's tools is switched off, so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        return mcp_servers
    entry = await asyncio.to_thread(_element, session_key, stub_token)
    return mcp_servers if entry is None else _with_entry(mcp_servers, entry)


def with_worker_tools(spec: dict[str, Any], agent: str, session_key: str) -> dict[str, Any]:
    """*spec*, projected for KAS, with ``kirocrew-work`` mounted and granted, or *spec*.

    A new dict: the caller's spec, and the file it came from, are never written.
    Only the two worker tools are referenced and granted; the session's tool
    policy narrows the server to them as well. A global ``disabled`` or
    ``disabledTools`` switch-off on the server withholds the mount and the grant
    together. Blocking: called from the KAS harness's off-loop build.
    """
    from kiro_crew import worker_tools

    if not worker_tools.mounts_for(session_key, spec):
        return spec
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_server_is_disabled
    from kiro_crew.agent_materialization.managed_mcp import managed_mcp_spec_entry

    if session_mcp_server_is_disabled(WORK_SERVER, agent) or any(
        server == WORK_SERVER for server, _tool in session_mcp_disabled_tools(agent)
    ):
        logger.warning(
            "session %s: %s is switched off, so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        return spec
    entry = managed_mcp_spec_entry(WORK_SERVER, include_opt_in=True)
    if not isinstance(entry, dict):
        return spec
    servers = spec.get("mcpServers")
    out = {
        **spec,
        "mcpServers": {**(servers if isinstance(servers, dict) else {}), WORK_SERVER: entry},
    }
    tools = spec.get("tools")
    # KAS reads an absent ``tools`` as no tools and the projection fails closed on one,
    # so only a list is widened; ``"*"`` already covers the server.
    if isinstance(tools, list) and "*" not in tools:
        out["tools"] = [*tools, *(r for r in WORKER_TOOL_REFS if r not in tools)]
    allowed = spec.get("allowedTools")
    # Only a list the author wrote is widened, as for the goal tools: a spec with none
    # grants through its own ``permissions``, which an added allowlist would drop.
    if isinstance(allowed, list):
        out["allowedTools"] = [*allowed, *(g for g in WORKER_TOOL_REFS if g not in allowed)]
    return out
