"""End the run in flight of a cron job that was just removed.

``CronService.remove_job*`` leaves a running run alone (the goal-reminder resync
relies on that), and a removed job's row takes its Cancel run with it, so a run
left going would keep its turn until its timeout and still deliver a result for a
job that was removed. Every surface a person deletes a job from (the Schedule
page's delete routes, the chat ``cron remove`` replies, the ``cron_remove`` and
``cron_remove_all`` tools route) calls :func:`end_removed_runs` after the removal
has persisted, so they end the run the same way Cancel run does. The cancel is
told the job is gone, so it writes no state or history for it and disables a
copy still in the service's cached job list. The job's approval mode ends with it for
what its last run left going, a sub-agent or a workflow (``run_mode.forget``). ``kirocrew cron remove`` runs in a
process that holds none of the gateway's runs, so it asks the gateway's Cancel
run route before its removal instead (``cli_commands_gateway_api._stop_cron_run``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from kiro_crew.cron_service import run_mode

logger = logging.getLogger("kiro_crew.cron")


async def end_removed_runs(cron_service: Any, job_ids: Iterable[str]) -> None:
    """Cancel each of *job_ids* that is still running, after its removal.

    A cancel that raises is logged and does not stop the rest: the removal has
    already happened and is what the caller reports. ``getattr`` because the chat
    replies take a duck-typed service that need not carry ``is_running`` or
    ``cancel``.
    """
    job_ids = list(job_ids)
    for job_id in job_ids:
        run_mode.forget(job_id)
    is_running = getattr(cron_service, "is_running", None)
    cancel = getattr(cron_service, "cancel", None)
    if not callable(is_running) or not callable(cancel):
        return
    for job_id in job_ids:
        if is_running(job_id) is not True:
            continue
        try:
            await cancel(job_id, job_removed=True)
        except Exception:
            logger.warning("Could not stop the run of deleted cron job %s", job_id, exc_info=True)
