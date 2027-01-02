"""The coalesced background tree pass (row 4.72, Runtime Fabric only).

``runtime_tree_kill._record_tree_in_background`` calls :func:`record_tree_queued` only
with the switch on; off, every ask starts its own pass as on main.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.cpu_lane import outliving_task

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


def record_tree_queued(self: AcpRuntime, *, retry_when_empty: bool = False) -> None:
    """At most one pass runs and one waits per runtime.

    A pass asked for while one runs is queued behind it, and a pass asked for while
    one is queued is the queued one: it has not walked yet, so it sees every child
    forked before it starts. A shared engine running a 1000-step workflow was otherwise
    walked twice a step, a full walk of some 200 processes each time, 15% of the
    gateway's CPU.
    """
    scans = getattr(self, "_start_tree_scans", None)
    if scans is None:
        scans = self._start_tree_scans = set()
    queued = getattr(self, "_tree_scan_queued", None)
    if queued is not None and not queued.done():
        if retry_when_empty:
            self._tree_scan_queued_retry = True
        return
    running = [t for t in scans if not t.done()]
    self._tree_scan_queued_retry = retry_when_empty

    async def _pass() -> None:
        if running:
            await asyncio.wait(running)
        # Walking from here on: a later ask queues a pass of its own.
        self._tree_scan_queued = None
        await self._snapshot_descendants(retry_when_empty=self._tree_scan_queued_retry)

    # Every kill of the runtime waits for it, whichever start asked.
    task = outliving_task(_pass())
    self._tree_scan_queued = task
    scans.add(task)
    task.add_done_callback(scans.discard)
