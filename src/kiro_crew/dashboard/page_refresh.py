"""A Bot page's refresh scripts: the script crons that keep its outside data current.

A page reads outside data (CI, tickets) from ``custom.latest.<type>``, which a script
cron bound to the Bot writes with ``ctx.crew_log_append`` and no model turn. A refresh
job is one such cron the gateway owns for the page, keyed by
:func:`managed_key` (``dashboard-refresh:<slug>:<type>``) and bound to the Bot
(``member_id``).

:func:`run_for_heartbeat` runs a Bot's refresh jobs when its Heartbeat fires
(``goal_reminder.fire``), so the page is current on every heartbeat with no job the
user set up and no model turn: a heartbeat that ends quietly still leaves fresh data.
Only the page's own refresh jobs run; another script cron bound to the Bot keeps its
own schedule, so a poll the user wrote is never run twice.

Nothing here writes a field or knows who shows one. A refresh lands in the Bot's crew
log, and its fold publishes on the crew-log bus; the open Dashboard tab
(``member_dashboard_fields.LivePage`` over ``dashboard_feed.DashboardFeed``) is one
subscriber of that bus. Another place that shows the page subscribes the same way,
through its own ``DashboardFeed(on_change=...)``, with no change here.
"""

from __future__ import annotations

import logging
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The installer key prefix of a page refresh job.
MANAGED_PREFIX: Final[str] = "dashboard-refresh:"


def managed_key(slug: str, type_name: str) -> str:
    """The installer key of Bot *slug*'s refresh job for ``custom`` type *type_name*."""
    return f"{MANAGED_PREFIX}{slug}:{type_name}"


def is_refresh_job(job: Any, slug: str, member: str) -> bool:
    """Whether *job* is an enabled refresh job of Bot *slug* that runs as *member*."""
    managed = getattr(job, "managed_by", "")
    return (
        isinstance(managed, str)
        and managed.startswith(f"{MANAGED_PREFIX}{slug}:")
        and getattr(job, "member_id", "") == member
        and bool(getattr(job, "script", ""))
        and getattr(job, "enabled", False) is True
    )


async def run_for_heartbeat(crons: Any, slug: str, member: str) -> int:
    """Start each refresh job of Bot *slug* now; returns how many started.

    *crons* is the gateway's cron service (``state.crons``), ``None`` when there is
    none. A job with a run in flight is left to that run (``trigger_run`` answers
    False). TOTAL: a heartbeat never fails because a refresh could not start.
    """
    if crons is None:
        return 0
    try:
        jobs = await crons.list_jobs_async()
    except Exception:
        logger.warning("page refresh for %s: the cron list could not be read", slug, exc_info=True)
        return 0
    started = 0
    for job in jobs:
        if not is_refresh_job(job, slug, member):
            continue
        try:
            if crons.trigger_run(job.id):
                started += 1
        except Exception:
            logger.warning("page refresh for %s: job %s did not start", slug, job.id, exc_info=True)
    return started
