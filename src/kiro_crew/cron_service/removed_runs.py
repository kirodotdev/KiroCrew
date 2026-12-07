"""End the run in flight of a cron job that was just removed.

``CronService.remove_job*`` leaves a running run alone (the goal-reminder resync
relies on that), and a removed job's row takes its Cancel run with it, so a run
left going would keep its turn until its timeout and still deliver a result for a
job that was removed. Every surface a person deletes a job from (the Schedule
page's delete routes, the chat ``cron remove`` replies) calls
:func:`end_removed_runs` after the removal has persisted, so they end the run the
same way Cancel run does.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

logger = logging.getLogger("kiro_crew.cron")


async def end_removed_runs(cron_service: Any, job_ids: Iterable[str]) -> None:
    """Cancel each of *job_ids* that is still running, after its removal.

    A cancel that raises is logged and does not stop the rest: the removal has
    already happened and is what the caller reports. ``getattr`` because the chat
    replies take a duck-typed service that need not carry ``is_running`` or
    ``cancel``.
    """
    is_running = getattr(cron_service, "is_running", None)
    cancel = getattr(cron_service, "cancel", None)
    if not callable(is_running) or not callable(cancel):
        return
    for job_id in job_ids:
        if is_running(job_id) is not True:
            continue
        try:
            await cancel(job_id)
        except Exception:
            logger.warning("Could not stop the run of deleted cron job %s", job_id, exc_info=True)
