"""Which KAS chats that defer MCP tools behind the engine's own loader may share an engine.

KAS reads ``toolSearch`` once per process, at ``initialize``: a later ``initialize`` and a
session's own settings change nothing (run on 0.66.179). A spec that names no
``tool_search`` and defers (:mod:`kiro_crew.acp.kas_engine_loader`) sends its own
never-defer list there, so the process serves the chats that would have sent the same
settings. The list only decides which of a session's granted tools are described up front:
every other one is in that session's catalogue, which holds its own agent's tools alone.

:func:`deferral_surface` answers a start's settings before its placement, as one key value
that stands in place of the agent and its spec; :func:`surface_of` answers what an engine
was in fact sent. Fabric-only.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.acp import chat_runtime_sharing_fabric, kas_engine_loader
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import kas_client_meta_settings, spec_grants_tool_search

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.tool_search import ToolSearchSettings

logger = logging.getLogger(__name__)

SURFACE_PREFIX: Final = "tool-search:"


def deferral_surface(
    tool_search: "ToolSearchSettings | None",
    agent: str,
    work_dir: str | Path | None,
    session_key: str,
) -> str:
    """The key value of a KAS chat of *agent* that would defer, or ``""``. Blocking.

    The spec, the gate and the list are the handshake's own
    (``runtime_spawn_launch._handshake_client_capabilities``), asked for this chat, so a
    chat that joins passes every row of the gate its engine's founder passed. Anything
    unreadable is ``""``: the chat keeps its agent and spec keyed.
    """
    if tool_search is None or not tool_search.enabled:
        return ""
    from kiro_crew.acp.default_crew_servers import crew_added_servers
    from kiro_crew.acp.harness.kas import resolve_projected_spec
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        spec, _ = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)
        engine = SimpleNamespace(
            bundle_engine_version=chat_runtime_sharing_fabric._bundle_engine_version() or ""
        )
        if spec_grants_tool_search(spec) or not kas_engine_loader.defers_behind_engine_loader(
            engine, agent, spec, session_key, ACP_BACKEND_KAS, str(work_dir) if work_dir else None
        ):
            return ""
        never_defer = kas_engine_loader.never_defer_ids(
            agent, spec, crew_added_servers(agent, spec)
        )
        return _digest(
            kas_client_meta_settings(tool_search, loader_granted=False, never_defer=never_defer)
        )
    except Exception:  # noqa: BLE001 - unreadable: keyed by its own agent, as before
        logger.debug("deferral surface unreadable for %s", agent, exc_info=True)
        return ""


def surface_of(runtime: Any) -> str:
    """The same value for what *runtime* was sent at its handshake, ``""`` when it does
    not defer this way."""
    if getattr(runtime, "defers_mcp_tools", False) is not True:
        return ""
    return _digest(getattr(runtime, "_tool_search_wire", None))


def _digest(settings: Any) -> str:
    text = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return SURFACE_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()
