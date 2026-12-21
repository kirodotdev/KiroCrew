"""A scheduled agent job that meets a spent usage limit waits for its reset.

The cron half of :mod:`kiro_crew.usage_limit_pause`, called by the agent run's one
failure path (``slack/gateway_runtime/cron_failure._cron_single_failure``) before
it alerts and charges. When the rule applies (an agent job, a spent limit that
whose reset is known), the run:

- is not charged: ``consecutive_failures`` does not move, so the job does not
  march toward auto-pause or the failure backoff;
- holds the job until the reset (``CronJob.limit_hold_until``), which every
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

logger = logging.getLogger(__name__)

#: ``CronJob.last_error_kind`` of a run that met a spent usage limit and held its job.
USAGE_LIMIT_HELD_KIND = "usage_limit_held"


def _when(reset_at: float) -> str:
    """The reset as this host's local time, for the tab row and the bell."""
    return datetime.fromtimestamp(reset_at).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def hold_for_usage_limit(job: Any, exc: BaseException, dashboard_state: Any) -> float | None:
    """Hold *job* until the spent limit on *exc* resets; the reset, or ``None`` to fail as usual.

    Never raises past the hold itself: the tab row and the bell are best-effort.
    """
    from kiro_crew.usage_limit_pause import first_notice, limit_reset_at, note_hold

    # A one-shot is parked or paused after a failed run and never runs again, so a
    # hold would promise a next run that never comes: it keeps today's failure alert.
    if job.command or job.script or job.schedule.kind == "at" or job.delete_after_run:
        return None
    reset_at = limit_reset_at(exc)
    if reset_at is None:
        return None
    current = job.limit_hold_until
    if isinstance(current, bool) or not isinstance(current, (int, float)) or current < reset_at:
        job.limit_hold_until = reset_at
    # This run's own outcome: its history row reads ``held`` (``execution.close_run``).
    job.usage_limit_held_run = True
    note_hold(reset_at)
    when = _when(reset_at)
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


def usage_limit_wait(job: Any, now: float) -> tuple[bool, float | None]:
    """Whether *job*'s last run met a spent usage limit, and the reset it still waits for.

    ``(held, until)``: *held* when the last run ended ``usage_limit_held`` (that run,
    not an earlier one, held the job), so the Schedule list never shows it as a
    failure; *until* is the reset while it is still ahead of *now* and the job is
    enabled, else ``None``.
    """
    held = (
        getattr(job, "last_status", None) == "error"
        and getattr(job, "last_error_kind", "") == USAGE_LIMIT_HELD_KIND
    )
    at = getattr(job, "limit_hold_until", 0.0)
    ahead = isinstance(at, (int, float)) and not isinstance(at, bool) and at > now
    # A paused job runs at no reset, so it names none; its held outcome stays.
    waits = held and ahead and getattr(job, "enabled", True) is not False
    return held, (float(at) if waits else None)


__all__ = ["USAGE_LIMIT_HELD_KIND", "hold_for_usage_limit", "usage_limit_wait"]
