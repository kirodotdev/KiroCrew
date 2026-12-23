"""The backend a spawn starts on, main's sub-agent cap for a start on it, and the
agent-budget slot a run holds: plain functions, taking no ``self``, that
``admission.fairness_fabric`` and ``run_lifecycle`` import with the runtime fabric on. Not
a ``_GateMixin`` owner: nothing here is bound on the gate facade. Each function imports
every name it uses inside its body.
"""

from __future__ import annotations

from typing import Any, AsyncContextManager


def spawn_backend(execution: Any, backend: str | None) -> str | None:
    """The backend a spawn starts on (``mate_worker.subagent_start_backend``), for the
    lifts it is judged by (``limits_off.arriving``). *execution* is its record or a
    queued row's stored form; ``None`` when unreadable, which keeps main's limits."""
    from kiro_crew.config import live
    from kiro_crew.execution_context import execution_from_record
    from kiro_crew.mate_worker import subagent_start_backend

    try:
        record = isinstance(execution, dict)
        stored = {"execution_context": execution}  # a queued row's ``to_record`` payload
        execution = execution_from_record(stored, required=False) if record else execution
        return subagent_start_backend(live.adopted(), execution, backend)
    except Exception:  # noqa: BLE001 - an unknown backend keeps main's limits
        return None


def main_cap(start_backend: str | None) -> int | None:
    """Main's sub-agent cap for a start on *start_backend* (:func:`spawn_backend`): the cap
    judged under its arrival, so a start off a sharing backend meets main's 32 where the
    gateway's raised one is 64. ``None`` where only the gateway's own cap holds, as before:
    a start on the sharing backend (KAS), the owner's own number (main's too), or an
    unreadable one."""
    from kiro_crew import limits_off
    from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import SHARING_ON_BY_DEFAULT
    from kiro_crew.config import live
    from kiro_crew.subagent import _auto_ceiling, _configured_max_subagents

    if start_backend in SHARING_ON_BY_DEFAULT:
        return None
    try:
        if _configured_max_subagents(cfg := live.adopted()) > 0:
            return None  # the owner's own number is main's too; the gate holds it
        with limits_off.arriving(start_backend):  # no memory read: the gate's is off-loop
            return int(_auto_ceiling(cfg))
    except Exception:  # noqa: BLE001 - the gateway's own cap still holds
        return None


def dedicated_on_own_engine(info: Any) -> bool:
    """Whether *info*'s dedicated start takes a KAS engine of its own: its start backend
    (:func:`spawn_backend`, as :func:`run_held` prices it) is KAS, by positive identity. A
    sub-agent's origin is never pooled (``chat_runtime_sharing_fabric``), so that session
    holds the engine alone and weighs ``OWN_ENGINE_WEIGHT`` (``weigh_whole``). Any other
    backend keeps its price (``main_price``), and an unreadable one, ``None``, one slot."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    return bool(info.start_backend(spawn_backend) == ACP_BACKEND_KAS)


def run_held(
    manager: Any, info: Any, session_key: str, parent_key: str
) -> AsyncContextManager[None]:
    """A sub-agent run's slot in the agent budget (``agent_budget.hold``), as its parent's
    child, from before its session exists to its last turn. A dedicated session's own
    claim on the same key adds nothing; its release at teardown ends the slot. A person's
    own sub-agent waits ahead of other children: the class its spawn latched
    (``info.person_child``), never read again here; any other waits behind those, ahead of
    background work, while its parent holds a slot. It waits for the throttles of the
    account its own process loads (``claims_fabric.child_throttle``), whether or not its
    parent's turn still runs."""
    import asyncio

    from kiro_crew.agent_budget import (
        PRIORITY_CHILD,
        PRIORITY_PERSON_CHILD,
        PRIORITY_RUNNING_CHILD,
        hold,
        main_price,
    )
    from kiro_crew.claims_fabric import child_throttle
    from kiro_crew.worker_mcp_selection import subagent_can_be_lean

    host = manager._get_parent_runtime(parent_key)
    backend = info.start_backend(spawn_backend) or ""

    async def lean() -> bool:
        return bool(await asyncio.to_thread(subagent_can_be_lean, host, info))

    async def throttle() -> Any:
        return await child_throttle(
            manager._sessions, session_key, parent_key, backend, shares=info._admitted_shared
        )

    rank = PRIORITY_RUNNING_CHILD if parent_key else PRIORITY_CHILD
    return hold(
        session_key,
        parent=parent_key,
        priority=PRIORITY_PERSON_CHILD if info.person_child else rank,
        lean=lean,
        own_engine=main_price(info.start_backend(spawn_backend)),
        bound=manager._subagent_queue_max_wait_secs,
        throttle=throttle,
    )
