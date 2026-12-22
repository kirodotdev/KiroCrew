"""The gateway's sweep that removes an app's host once its lifetime has passed.

A host an app launched through ``ctx.hosts`` (``apps/hosts_sdk.py``) carries the time it
must be gone by (``LaunchJob.expires_at``), fixed at launch from the owner's
``app_hosts.lifetime_hours``. This loop removes each one past that time through the same
cancel and destroy work as the owner's routes (``hosts_sdk.expire_hosts``), whether or not
the app is still installed, enabled or granted: the lifetime is the owner's limit, not the
app's.

It runs in the gateway only. A host whose gateway is stopped keeps running until the
gateway starts again; the first pass after a start removes it. The first pass waits
:data:`FIRST_SWEEP_DELAY_SECS` so it adds no work to the boot path.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: Seconds between two passes.
SWEEP_INTERVAL_SECS = 300.0
#: Seconds after the gateway starts before the first pass.
FIRST_SWEEP_DELAY_SECS = 120.0
#: The shortest wait between two passes, when a removal's confirmation check is due soon.
MIN_SWEEP_GAP_SECS = 10.0


async def next_wait(state: "DashboardState", *, now: float | None = None) -> float:
    """Seconds until the next pass: the sweep's interval, or sooner when an accepted
    removal is due a confirmation check (``hosts_sdk.next_check_at``)."""
    import time

    from kiro_crew.apps.hosts_sdk import next_check_at

    due = await next_check_at(state)
    if not due:
        return SWEEP_INTERVAL_SECS
    moment = time.time() if now is None else now
    return min(SWEEP_INTERVAL_SECS, max(due - moment, MIN_SWEEP_GAP_SECS))


async def sweep_once(state: "DashboardState") -> list[str]:
    """One pass: remove every app host past its lifetime; return their job ids."""
    from kiro_crew.apps.hosts_sdk import expire_hosts

    removed = await expire_hosts(state)
    if removed:
        logger.info("Removed %d app host(s) past their lifetime", len(removed))
    return removed


async def _rest(wake: asyncio.Event, wait: float) -> None:
    """Sleep *wait* seconds, or less when a removal the lane just accepted sets *wake*."""
    try:
        await asyncio.wait_for(wake.wait(), wait)
    except asyncio.TimeoutError:
        pass


async def run(state: "DashboardState", *, sleep: Any = None) -> None:
    """Sweep forever: every :data:`SWEEP_INTERVAL_SECS`, or sooner when a removal's
    confirmation check is due (:func:`next_wait`); a failed pass waits for the next.

    ``hosts_sdk`` sets ``state.app_hosts_sweep_wake`` when a lane accepts a removal, so a
    pass asleep for the interval wakes to schedule that removal's first check.
    """
    wake = asyncio.Event()
    # Set on the state the seam reads it from (``hosts_sdk._mark_pending``), like its
    # other per-gateway fields; ``DashboardState`` declares none of them.
    holder: Any = state
    holder.app_hosts_sweep_wake = wake
    rest = sleep if sleep is not None else (lambda wait: _rest(wake, wait))
    await (sleep or asyncio.sleep)(FIRST_SWEEP_DELAY_SECS)
    while True:
        wait = SWEEP_INTERVAL_SECS
        wake.clear()
        try:
            await sweep_once(state)
            wait = await next_wait(state)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass must not end the sweep
            logger.warning("App host lifetime sweep failed; retrying later", exc_info=True)
        await rest(wait)


def start(state: "DashboardState") -> asyncio.Task[None]:
    """Start :func:`run` on the running loop, held in the state's background tasks."""
    task = asyncio.create_task(run(state), name="app-hosts-sweep")
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return task


__all__ = [
    "FIRST_SWEEP_DELAY_SECS",
    "MIN_SWEEP_GAP_SECS",
    "SWEEP_INTERVAL_SECS",
    "next_wait",
    "run",
    "start",
    "sweep_once",
]
