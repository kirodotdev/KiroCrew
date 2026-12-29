"""The runs that wait for a person to approve their start, when the gateway stops.

Such a run has started nothing and has no record on disk, so the next start cannot find it:
the stop itself says that it ended (``dashboard/approval_news.py``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: How long the stop waits for the task queue.
_ROWS_SECS = 2.0


def close_waiting(manager: Any) -> list[Any]:
    """End each run of *manager* that waits for its start approval; the runs it ended.

    An answer that comes after this starts nothing. Ending the wait closes the card on every
    surface, and nothing is reported to the parent: the caller tells it.
    """
    # Imported here: ``kiro_crew.subagent`` imports this package.
    from kiro_crew.subagent import _parked_at_spawn_approval

    agents, tasks = getattr(manager, "_agents", None), getattr(manager, "_tasks", None)
    if not isinstance(agents, dict) or not isinstance(tasks, dict):
        return []
    ended = []
    for info in list(agents.values()):
        task = tasks.get(info.id)
        if info.done or task is None or task.done() or not _parked_at_spawn_approval(info):
            continue
        # The mark of an intended cancel. Not ``done``: a run that asked for this one still
        # counts it as its child, so the stop does not record that run to go on.
        info.reaped = True
        manager._cancel_task_intentionally(task, info, reason="shutdown start card")
        ended.append(info)
    return ended


async def cancel_rows(manager: Any, runs: list[Any]) -> list[Any]:
    """Cancel the task queue's row of each of *runs*; those the queue keeps as never started.

    Admission marks a row ``starting`` before the person is asked, so the next start would
    take the run for one that may have run. Only a row still at the run's own claim is
    cancelled. A run whose row could not be cancelled is left out: the next start settles it
    as unknown, so no chat may be told that it never started. A run that saves nothing has no
    row. Bounded; never raises.
    """
    from kiro_crew.taskq import CANCELLED, STARTING

    admission = getattr(manager, "_admission", None)
    store = admission.taskq_store() if runs and admission is not None else None
    if store is None:
        return runs
    settled = {run.id for run in runs if run.memory_mode != "persistent"}
    claims = [(run.id, run._taskq_generation or None) for run in runs if run.id not in settled]

    def cancel(run_id: str, generation: int | None) -> bool:
        left = store.cancel(
            run_id,
            reason="gateway_stop",
            only_from=frozenset({STARTING}),
            generation=generation,
        )
        return left is not None or store.state_of(run_id) in (None, CANCELLED)

    async def cancel_each() -> None:
        for run_id, generation in claims:
            if await store.run(cancel, run_id, generation):
                settled.add(run_id)

    try:
        await asyncio.wait_for(cancel_each(), timeout=_ROWS_SECS)
    except Exception:  # noqa: BLE001 -- on a stop path: those rows read as unknown, as before
        logger.warning("start cards: a queue row was not cancelled at the stop", exc_info=True)
    return [run for run in runs if run.id in settled]


__all__ = ["cancel_rows", "close_waiting"]
