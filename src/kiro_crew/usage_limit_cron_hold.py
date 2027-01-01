"""A scheduled agent job that meets a spent usage limit waits for its reset.

The cron half of :mod:`kiro_crew.usage_limit_pause`, called by the agent run's one
failure path (``slack/gateway_runtime/cron_failure._cron_single_failure``) before
it alerts and charges. When the rule applies (an agent job, a spent limit that
whose reset is known), the run:

- is not charged: ``consecutive_failures`` does not move, so the job does not
  march toward auto-pause or the failure backoff;
- holds the job until the reset (``CronJob.limit_hold_until``, or ``usage_hold_until``
  for a reset read off the account's usage), which every
  schedule reader honours through ``CronJob.failure_backoff_until`` (the
  Schedule board does not show it as failures);
- writes its ending into the job's tab, and rings the bell once per window,
  not once per job (:func:`kiro_crew.usage_limit_pause.first_notice`).

A command or script job and a one-shot (``at``, ``delete_after_run``) are not held.
Anything else returns ``None`` and the failure path runs as before.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from kiro_crew.cron_service.model import USAGE_LIMIT_HELD_KIND, usage_limit_wait
from kiro_crew.cron_service.schedule import _job_tz, job_follows_host

logger = logging.getLogger(__name__)


def _when(reset_at: float, job: Any) -> str:
    """The reset in *job*'s own zone, for the tab row and the bell.

    The zone the job's run stamp and schedule label use. A job that follows the
    host reads the host's clock.
    """
    try:
        if not job_follows_host(job):
            return datetime.fromtimestamp(reset_at, tz=_job_tz(job)).strftime("%Y-%m-%d %H:%M %Z")
    except Exception:
        logger.debug("Cron '%s': reset in the job's zone failed", job.name, exc_info=True)
    # The host's own clock, not _job_tz: before the host zone is detected _job_tz reads UTC.
    return datetime.fromtimestamp(reset_at).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def hold_for_usage_limit(job: Any, exc: BaseException, dashboard_state: Any) -> float | None:
    """Hold *job* until the spent limit on *exc* resets; the reset, or ``None`` to fail as usual.

    Never raises past the hold itself: the tab row and the bell are best-effort.
    """
    from kiro_crew.usage_limit_pause import (
        first_notice,
        hold_account,
        limit_reset_at,
        note_hold,
        reset_from_usage,
    )

    # A one-shot is parked or paused after a failed run and never runs again, so a
    # hold would promise a next run that never comes: it keeps today's failure alert.
    if job.command or job.script or job.schedule.kind == "at" or job.delete_after_run:
        return None
    reset_at = limit_reset_at(exc)
    if reset_at is None:
        return None
    if reset_from_usage(exc):
        # The newest reading replaces an older one's reset, another account's included.
        job.usage_hold_until, job.usage_hold_account = reset_at, hold_account()
    elif (
        isinstance(current := job.limit_hold_until, bool)
        or not isinstance(current, (int, float))
        or current < reset_at
    ):
        job.limit_hold_until = reset_at
    # This run's own outcome: its history row reads ``held`` (``execution.close_run``).
    job.usage_limit_held_run = True
    note_hold(reset_at, from_usage=reset_from_usage(exc))
    when = _when(reset_at, job)
    logger.warning(
        "Cron '%s': usage limit spent; its next run waits for the reset at %s", job.name, when
    )
    if dashboard_state is None:
        return reset_at
    try:
        from kiro_crew.dashboard.cron_run_ending import inject_cron_run_ending_to_dashboard

        inject_cron_run_ending_to_dashboard(
            dashboard_state,
            job,
            f"Usage limit reached. The next run starts after {when}.",
        )
    except Exception:
        logger.debug("Cron '%s': usage-limit tab row failed", job.name, exc_info=True)
    if job.silent or not first_notice(reset_at):
        return reset_at
    try:
        dashboard_state.notify(
            "cron",
            "Scheduled jobs wait for your usage limit",
            f"Scheduled jobs run again after {when}. These runs don't count as failures.",
            meta={"job_id": job.id},
        )
    except Exception:
        logger.debug("Cron '%s': usage-limit notice failed", job.name, exc_info=True)
    return reset_at


__all__ = ["USAGE_LIMIT_HELD_KIND", "hold_for_usage_limit", "usage_limit_wait"]
