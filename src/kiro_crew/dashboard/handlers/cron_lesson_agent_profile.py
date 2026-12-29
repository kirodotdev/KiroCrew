"""Whether the agent a lesson or pinned memory save comes from may write durable memory.

The ``learn_add``, ``learn_update`` and ``pinned_memory`` tools ask
``capabilities.memory_writes`` in a process that knows no agent. The gateway knows
which agents the caller's session runs as (``_caller_agents``), so ``POST`` and
``PATCH /api/lessons`` and ``pinned_memory``'s ``remember_and_pin`` ask each of them
that has a ``task`` profile here, after the tool's own ask: a ``task`` profile can
refuse a save, never permit what that ask refused.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")


def _agents_deny_memory_writes(session_key: str, agents: tuple[str, ...], tool: str) -> bool:
    """Whether the ``task`` profile of one of *agents* turns durable memory writes off.

    Each of *agents* a ``task`` profile is bound to is asked under that profile
    alone. Degrades as the tool's own ask does: an invalid composition refuses; any
    other evaluation error permits, audited. Blocking.
    """
    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.platform.governance_profiles import (
        audit_governance_degraded,
        resolve_task_bound_profile,
        vet_and_audit,
    )

    try:
        for agent in agents:
            if resolve_task_bound_profile(agent) is None:
                continue
            decision = vet_and_audit(
                "capabilities.memory_writes",
                "",
                session_key=session_key,
                tool_name=tool,
                agent=agent,
            )
            if not getattr(decision, "permitted", False):
                return True
    except PlatformCompositionError:
        logger.warning("agent memory-writes governance is misconfigured", exc_info=True)
        return True
    except Exception:
        logger.warning("agent memory-writes governance check failed", exc_info=True)
        audit_governance_degraded(
            tool,
            session_key=session_key,
            scope="capabilities.memory_writes",
            log_warning=False,
        )
    return False


async def _agent_memory_writes_refusal(
    state: DashboardState, session_key: str, tool: str
) -> web.Response | None:
    """403 when an agent the caller under *session_key* runs as may not write memory.

    A person's own write is not asked: the Memory page and the CLI send
    ``dashboard:ui``, whose folded name a tab of any agent may hold.
    """
    from kiro_crew.dashboard.handlers.messaging import _caller_agents

    agents = () if session_key == "dashboard:ui" else _caller_agents(state, session_key)
    if not agents or not await asyncio.to_thread(
        _agents_deny_memory_writes, session_key, agents, tool
    ):
        return None
    return web.json_response(
        {"error": "durable memory writes blocked by governance policy", "code": "policy_denied"},
        status=403,
    )
