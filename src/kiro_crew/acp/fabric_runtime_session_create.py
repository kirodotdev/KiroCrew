"""The runtime fabric's half of :func:`kiro_crew.acp.runtime_session_create.create_session`.

Fabric-only: ``create_session`` and ``load_session`` import it inside their switch
branch, so main's start path never loads it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.call_origin import stamp_session_origin
from kiro_crew.mcp_gateway.crew_placement import crew_spec_side_of, drop_crew_spec_side
from kiro_crew.member_mate_tools import without_idle_mate_elements
from kiro_crew.start_priority import StartPriority
from kiro_crew.worker_mcp_selection import without_withheld_elements

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


async def placed_pooled_servers(
    runtime: AcpRuntime,
    pooled: list[dict[str, Any]],
    agent: str | None,
    start_priority: StartPriority,
    session_key: str,
) -> tuple[frozenset[str], list[dict[str, Any]]]:
    """The spec-side names and the pooled stubs with them dropped and the start stamped.

    Both halves of the array take this one answer: the stubs dropped here and the names
    the projection then leaves to the spec. The stubs carry the start's priority and the
    conductor origin (``call_origin``).

    On KAS two kinds of stub go too: ``kirocrew-mate`` where no tool of it answers the
    session (``session_uses_mate_tools``), and each server a worker's ``mcp_servers``
    selection does not keep. The projection withdraws both by the same rules, but only
    after the grant went out, and gatewayd starts each server a grant names.
    """
    if runtime.acp_backend == ACP_BACKEND_KAS:
        pooled = without_idle_mate_elements(pooled, agent, session_key)
        pooled = await asyncio.to_thread(without_withheld_elements, pooled, agent, session_key)
    spec_side = await asyncio.to_thread(crew_spec_side_of, runtime)
    pooled = drop_crew_spec_side(pooled, spec_side)
    pooled = await stamp_session_origin(pooled, agent, start_priority, session_key)
    return spec_side, pooled


async def scoped_kas(
    kas_agents: list[dict[str, Any]] | None, mcp_servers: list[Any], session_key: str
) -> tuple[list[dict[str, Any]] | None, list[Any]]:
    """KAS's custom agents and the array, each session's own lists carried now.

    KAS shares a stdio server two sessions declare identically: each session's own
    differ (``kas_mcp_session_scope``) and carry its lists now (``kas_mcp_list_ask``).
    """
    from kiro_crew.acp.kas_mcp_list_ask import scoped_current  # noqa: PLC0415 -- patch seam

    return await scoped_current(kas_agents, mcp_servers, session_key)
