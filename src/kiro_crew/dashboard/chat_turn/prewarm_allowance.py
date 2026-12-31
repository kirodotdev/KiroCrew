"""How many more pre-warmed sessions the host admits now: the memory allowance, the
allowance once one more start is up, the memory-pressure hold, and the admission's
reading of the two allowances and the held cap."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew import resource_status

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import DashboardState, logger


def _prewarm_allowance() -> int:
    """Host-derived cap on idle pre-warmed sessions (see ``resource_status``).

    Reads ``/proc/meminfo`` (or the platform equivalent), so callers on the
    loop run it via ``asyncio.to_thread``. One seam for tests to pin a host
    shape without making the population tests host-dependent.
    """
    return resource_status.prewarm_allowance()


def _prewarm_start_allowance() -> int:
    """The allowance the host would have once one more pre-warm is up.

    The same reading as :func:`_prewarm_allowance` less
    ``resource_status.PREWARM_START_COST_GB``. Admission spawns only when this is
    at least one: the re-probe after registration reads memory with the new
    runtime in it, and a start that takes the host into the critical band is
    ended by that re-probe moments after it began. Off the loop, like the other.
    """
    return resource_status.prewarm_allowance(start_cost_gb=resource_status.PREWARM_START_COST_GB)


async def _admission_allowance(state: "DashboardState", slot_key: str) -> int | None:
    allowance = await asyncio.to_thread(_prewarm_allowance)
    if allowance <= 0:
        return allowance
    fit = await asyncio.to_thread(_prewarm_start_allowance)
    hold = getattr(state, "prewarm_hold", None)
    held_cap = hold.cap() if hold is not None else None
    if fit <= 0 or held_cap == 0:
        # The start itself would take the host critical, or a
        # pre-warm was just ended at the critical band and memory has
        # not stayed ample since. No new runtime; the idle ones live
        # are left to the bands and the pressure sample.
        logger.info(
            "Eager spawn: no room for another pre-warmed session "
            "(after-start allowance %d, held cap %s); leaving slot %s to first turn",
            fit,
            held_cap,
            slot_key,
        )
        return None
    return min(allowance, fit, allowance if held_cap is None else held_cap)


def _pressure_hold_blocks_prewarm(state: "DashboardState") -> bool:
    """Whether the subagent gate's macOS kernel memory-pressure hold applies now.

    Read at a pre-warm's ADMISSION only, never on the re-probe after one
    registered: a speculative runtime must not take the memory held user starts
    wait for, but one that already finished its handshake is not evicted for a
    level that crossed WARN meanwhile. On the loop: the manager's state is
    loop-owned, and the read is a sysctl (plus a cached config read only while
    the level is held).
    """
    subagents = getattr(state, "subagents", None)
    if subagents is None:
        return False
    try:
        return subagents.memory_pressure_hold_active() is True
    except Exception:
        logger.debug("Eager spawn: pressure-hold read failed", exc_info=True)
        return False
