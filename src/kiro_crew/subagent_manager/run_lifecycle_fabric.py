"""The runtime fabric's half of a sub-agent run's lifecycle: the agent-budget slot the
run holds from before its session exists to its last turn.

Loaded only with the runtime fabric on: ``run_lifecycle._run_impl`` reads the switch
first and imports this module only on that branch.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, AsyncContextManager

if TYPE_CHECKING:
    from ..subagent import SubagentInfo


def run_held(
    manager: Any, info: SubagentInfo, session_key: str, parent_key: str
) -> AsyncContextManager[None]:
    """The run's slot in the agent budget (``agent_budget.hold``), as its parent's child.

    It waits in line before any session exists; a dedicated session's own claim on the
    same key adds nothing, and its release at teardown ends the slot. A person's own
    sub-agent waits ahead of other children: the class its spawn latched
    (``info.person_child``), never read again here."""
    from kiro_crew.agent_budget import PRIORITY_CHILD, PRIORITY_PERSON_CHILD, hold, main_price
    from kiro_crew.subagent_manager.admission.start_backend import spawn_backend
    from kiro_crew.worker_mcp_selection import subagent_can_be_lean

    host = manager._get_parent_runtime(parent_key)

    async def lean() -> bool:
        return bool(await asyncio.to_thread(subagent_can_be_lean, host, info))

    return hold(
        session_key,
        parent=parent_key,
        priority=PRIORITY_PERSON_CHILD if info.person_child else PRIORITY_CHILD,
        lean=lean,
        own_engine=main_price(info.start_backend(spawn_backend)),
    )
