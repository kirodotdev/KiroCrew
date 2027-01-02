"""Which tools a session's agent mounts, for the text that depends on one.

The AWS note is shorter for an agent whose access tool explains itself
(``aws_access``), and a turn is told to size its request only when its agent has a tool
that hands a part of it out (``sizing``).
"""

from __future__ import annotations

import logging
from collections.abc import Collection

from kiro_crew.context_assembly import agent_spec as _agent_spec

logger = logging.getLogger("kiro_crew.context")


def session_mounts_tool(
    session_key: str,
    agent: str | None,
    provider_type: str | None,
    project: str | None,
    tools: Collection[tuple[str, str]],
) -> bool:
    """Whether this session's agent mounts one of *tools*, ``(server, tool)`` pairs.

    Read from the spec its prompt is read from, with what a spawn on its harness adds.
    The answer only picks text, and every doubt answers no: a spec that cannot be read,
    one a project checkout declares, a remote session (it mounts no tool that acts on
    this machine), an install whose servers an MCP registry governs, and a server with
    any tool switched off (a harness that cannot leave out one tool leaves out them
    all). Blocking.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_sdk import spec_withholds_server_whole
    from kiro_crew.agent_sdk.agent_specs import session_mcp_server_is_disabled, switched_off_tools
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label
    from kiro_crew.agent_sdk.worker_session_spec import spec_on_backend
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, worker_session_spec
    from kiro_crew.member_essential_context import read_template_spec
    from kiro_crew.member_mate_tools import spec_selects_tool
    from kiro_crew.session_environment import remote_workspace_for

    name = _agent_spec._named_agent(agent)
    try:
        backend = backend_of_provider_label(provider_type)
        if backend is None or remote_workspace_for(session_key) or agent_mod._mcp_registry_mode():
            return False
        found = read_template_spec(name, project, operation="session_tools", source="context")
        if found is None or found[1] is None or _agent_spec._is_checkout_spec(found[0], project):
            return False
        spec = spec_on_backend(name, backend, found[1])
        if name == MATE_WORKER_AGENT:
            # Its Bot's own file is merged per session, and can switch a tool off.
            spec = worker_session_spec({**spec, "prompt": ""}, session_key)
        cut = {server for server, _tool in switched_off_tools(spec)}
        return any(
            spec_selects_tool(spec, server, tool)
            and not spec_withholds_server_whole(spec, server)
            and not session_mcp_server_is_disabled(server, None)
            and server not in cut
            for server, tool in tools
        )
    except Exception:  # noqa: BLE001 - a line of text is never worth a failed turn
        logger.debug("the tools of %r are unreadable", name, exc_info=True)
        return False
