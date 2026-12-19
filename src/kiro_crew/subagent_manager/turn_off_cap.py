"""A sub-agent turn's waits that hold no model call, kept off the agent budget's cap.

``run_turn._run_inner_impl`` awaits its dependency park (:func:`park_off_cap`) and its
transient-retry sleep (:func:`sleep_before_retry`) through :func:`off_cap_await`, so a
parked or sleeping run does not hold a place under ``AGENT_BUDGET``'s learned cap while
it waits. The turn body also asks here whether a shared start may take the parent's KAS
place (:func:`may_take_shared_slot`) and lets a throttle teach that cap
(:func:`teach_throttle`). ``turn_`` and not ``run_``: like ``turn_session``, these are
plain functions the turn body calls.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

_T = TypeVar("_T")


async def off_cap_await(session_key: str, start: Callable[[], Awaitable[_T]]) -> _T:
    """Await ``start()`` with ``session_key``'s place released from the agent budget's cap."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    async with AGENT_BUDGET.off_cap(session_key):
        return await start()


async def park_off_cap(session_key: str, manager: Any, info: Any, signal: Any) -> Any:
    """Park on the dependency scope: the run has no model call in flight, so it waits off
    the cap; its lane slot is yielded and re-granted inside as before."""
    return await off_cap_await(session_key, lambda: manager._yield_for_dependency(info, signal))


async def sleep_before_retry(session_key: str, delay: float) -> None:
    """Asleep before its transient retry, the run has no model call in flight."""
    import asyncio

    await off_cap_await(session_key, lambda: asyncio.sleep(delay))


def teach_throttle(exc: BaseException, session_key: str, client: Any) -> None:
    """A throttle teaches the agent budget's learned cap, parked or retried."""
    from kiro_crew.learned_throttle_cap import account_of, teach_from_throttle

    teach_from_throttle(exc, key=session_key, account=account_of(client))


def may_take_shared_slot(turn: Any, info: Any) -> bool:
    """A shared start takes the parent's KAS place only while the parent's places are
    uncapped or its shared slot is free."""
    from kiro_crew.agent_sdk.kas_subagent_runs import parent_places_capped

    return not parent_places_capped() or not turn._kas_shared_slot_taken(info)
