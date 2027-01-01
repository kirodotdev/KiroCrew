"""An installed app's agent runs on KAS with the ``tool_search`` loader.

KAS takes its Tool Search settings and ``neverDefer`` list once per process, in
``initialize``. An app's agent that grants no loader keys its own agent and spec: on a
process started for another agent its deferred tools would sit behind a loader it cannot
call. App agents are written with a short tools list and no loader, so every app turn
would found a KAS process of its own. The loader lets the session load any tool its own
spec grants that the process defers, and grants nothing the spec does not. So an app agent
that has tools gets it and runs on the ordinary chats' process, and the job tools of theirs
it reaches are up front for it too (``kas_deferral_share_fabric._app_tools``).

A spec that mounts nothing (``spec_is_toolless``) keeps pinning: there is nothing for
a loader to load, and on a process with MCP on it would reach servers it never named.
A spec that excludes the loader keeps its author's choice.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kiro_crew.agent_discovery import spec_is_toolless
from kiro_crew.agent_sdk.tool_search import TOOL_SEARCH_LOADER_TOOL, spec_grants_tool_search
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)


def registered_by_app(agent: str, source: Path | None) -> bool:
    """Whether *source*, the file *agent*'s spec was read from, is one an installed app
    registered for that agent. Blocking file I/O.

    An app's agent is registered as ``<app>--<agent>.json`` in the user's agents folder
    and may declare a bare name, so a person's own agent, or a checkout's, can carry the
    same one. The file tells them apart: its stem must be one that app's agents are
    registered under (``manager_lookup._app_agent_names``). Anything unreadable is not an
    app's.
    """
    if source is None or source.suffix != ".json":
        return False
    from kiro_crew.apps import manager

    stem = source.stem
    at = stem.find("--")
    while at > 0:
        try:
            declared = manager._declared_reader()(manager.apps_dir() / stem[:at])
        except Exception:  # noqa: BLE001 - an unreadable app only loses the loader
            logger.debug("app lookup failed for the agent file %s", source, exc_info=True)
            return False
        if declared is not None and {agent, stem} <= declared[2]:
            return True
        at = stem.find("--", at + 1)
    return False


def with_app_tool_search_loader(
    agent: str, spec: Any, source: Path | None = None, *, bound: bool = False
) -> Any:
    """*spec* with ``tool_search`` added to its tools when it is an app's own and has tools.

    *source* is the file *spec* was read from (:func:`registered_by_app`); *bound* says
    the caller read an app's registered file by its path. Every other spec comes back
    unchanged (the same object), a person's own agent of the same name included. Blocking
    file I/O. With the Runtime Fabric off, every spec does: main gives an app agent no
    loader.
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
    if not bound and not registered_by_app(agent, source):
        return spec
    return {**spec, "tools": [*tools, TOOL_SEARCH_LOADER_TOOL]}
