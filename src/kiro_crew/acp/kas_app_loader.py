"""An installed app's agent runs on KAS with the ``tool_search`` loader.

KAS takes its Tool Search settings and ``neverDefer`` list once per process, in
``initialize``, from the spec that founded it. A spec that grants no loader therefore
keys its own agent (``chat_runtime_sharing.agent_pins_tool_surface``): on another
spec's process its deferred tools would sit behind a loader it cannot call. App agents
are written with a short tools list and no loader, so every app turn founded a KAS
process of its own instead of joining the gateway's one pool. The loader lets the session load
any tool its own spec grants that the process defers, and grants nothing the spec
does not, so an app agent that has tools gets it, and joins.

A spec that mounts nothing (``spec_is_toolless``) keeps pinning: there is nothing for
a loader to load, and on a process with MCP on it would reach servers it never named.
A spec that excludes the loader keeps its author's choice.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_discovery import spec_is_toolless
from kiro_crew.agent_sdk.tool_search import TOOL_SEARCH_LOADER_TOOL, spec_grants_tool_search
from kiro_crew.edition_locks import runtime_fabric_on


def _owning_app(agent: str) -> str:
    """The installed app that declares *agent*, or ``""``. Blocking file I/O."""
    from kiro_crew.acp.mcp_start_wait import owning_app_for_start

    return owning_app_for_start(agent)


def with_app_tool_search_loader(agent: str, spec: Any) -> Any:
    """*spec* with ``tool_search`` added to its tools when *agent* is an app's with tools.

    Every other spec comes back unchanged (the same object). Blocking file I/O. With
    the Runtime Fabric off, every spec does: main gives an app agent no loader.
    """
    if not runtime_fabric_on():
        return spec
    if not isinstance(spec, dict) or spec_is_toolless(spec) or spec_grants_tool_search(spec):
        return spec
    tools = spec.get("tools")
    excluded = spec.get("excludedTools")
    if not isinstance(tools, list) or (
        isinstance(excluded, list) and TOOL_SEARCH_LOADER_TOOL in excluded
    ):
        return spec
    if not _owning_app(agent):
        return spec
    return {**spec, "tools": [*tools, TOOL_SEARCH_LOADER_TOOL]}
