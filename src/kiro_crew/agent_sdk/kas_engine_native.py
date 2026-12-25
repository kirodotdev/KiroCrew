"""What application code reads of a KAS engine's MCP servers before a session joins it.

The agent-SDK boundary in front of ``acp.kas_engine_native``: the session verdict
(``fabric_session_verdict``) asks it at a placement and before a child takes its
parent's engine. The ACP owner is looked up when called, so a patch on it is reached.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.fabric_session_verdict import Tri


logger = logging.getLogger(__name__)


def engine_native(backend: str, agent: str, work_dir: str | Path | None, session_key: str) -> Tri:
    """:func:`kiro_crew.acp.kas_engine_native.engine_native`. Blocking."""
    from kiro_crew.acp import kas_engine_native

    return kas_engine_native.engine_native(backend, agent, work_dir, session_key)


def child_outgrows(
    runtime: Any,
    parent: tuple[str, str | Path | None, str],
    child: tuple[str, str | Path | None, str],
) -> bool:
    """:func:`kiro_crew.acp.kas_deferral_share_fabric.child_outgrows`. Blocking."""
    from kiro_crew.acp import kas_deferral_share_fabric

    return kas_deferral_share_fabric.child_outgrows(runtime, parent, child)


async def warm_tool_lists(agent_cfg: Any) -> None:
    """At gateway start: read the installed agents and make the tool lists their chats share
    an engine by (:func:`kiro_crew.acp.kas_deferral_share_fabric.warm`), so the first chat
    does not wait for it. On the background pool; a failure leaves it to that chat."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, resolve_selected_backend
    from kiro_crew.agent_sdk.tool_search import ToolSearchSettings
    from kiro_crew.executors import maintenance_executor

    try:
        settings = ToolSearchSettings.from_config(
            agent_cfg.tool_search, agent_cfg.tool_search_min_pct, agent_cfg.tool_search_min_tokens
        )
        if settings.enabled and resolve_selected_backend(agent_cfg.acp_backend) == ACP_BACKEND_KAS:
            from kiro_crew.acp import kas_deferral_share_fabric

            await asyncio.get_running_loop().run_in_executor(
                maintenance_executor(), kas_deferral_share_fabric.warm, settings
            )
    except Exception:  # noqa: BLE001 - the first chat reads them itself
        logger.debug("the agents' tool lists were not made ahead", exc_info=True)


__all__ = ["child_outgrows", "engine_native", "warm_tool_lists"]
