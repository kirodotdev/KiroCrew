"""The tab row of a cron run that ended without a result.

Delivery writes a run's prompt and result rows into its ``cron-{id}`` tab
(:func:`~kiro_crew.dashboard.cron_inject.inject_cron_result_to_dashboard`). A run
its deadline ended, or whose turn raised, never reaches delivery; this module
writes the same pair for it, saying how the run ended.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.dashboard.cron_inject import (
    ensure_cron_slot,
    inject_cron_result_to_dashboard,
    prefetch_cron_history,
    stored_cron_line,
)
from kiro_crew.dashboard.state import DashboardState

if TYPE_CHECKING:
    from kiro_crew.cron import CronJob

logger = logging.getLogger(__name__)


#: Opening of the result row a run that ended without a result gets.
RUN_ENDED_WITHOUT_RESULT = "The run ended without a result:"


#: The run-ending writes in flight, held so a started task is not collected.
_RUN_ENDING_WRITES: set["asyncio.Task[None]"] = set()


def inject_cron_run_ending_to_dashboard(state: DashboardState, job: "CronJob", reason: str) -> None:
    """Write a run that ended without a result into its tab, as delivery writes one that did.

    The gateway calls this where it learns of such an ending: the timeout alert,
    which both deadline arms reach (``_alert_cron_timeout``), and the failure
    handler of a single-agent turn that raised (``_cron_single_failure``).
    Delivery never runs for those runs, so without this the tab and the
    ``cron:{id}`` transcript a follow-up turn replays show nothing for them.

    The run is written as delivery writes it: its prompt row, then a result row
    that opens with :data:`RUN_ENDED_WITHOUT_RESULT` and gives *reason*, through
    :func:`inject_cron_result_to_dashboard`, which redacts both rows and writes
    them as one grouped append. The pair is stamped with the time the ending is
    written, since ``last_result_ts`` still names an earlier run.

    Gated as delivery's tab write is (``persistent_session`` on, ``hide_in_chat``
    off), and only for a single-agent job: a script or command job, a multi-agent
    sequence and a ``new_chat_per_run`` job are left as they are. A run that
    recorded a result (``result_produced``) and then failed in its delivery is
    not one that ended without a result, so it gets nothing here.

    At most one pair per run. A reaped run can reach both callers, so the first
    one marks the job object (``_cron_ending_written``, set back to False by the
    gateway's cron callback when a run starts) in the same step it checks it.
    shortcut: the mark and ``result_produced`` ride the job object, and the
    reaper alerts with the store's copy. After a store reload during the run
    that copy is fresh, so both callers can write a pair, or a reaped run that
    recorded its result can get an ending row. Hand the alert the run's own
    object (``taken.job``) or move the mark to the claim if that shows up.

    The write runs as its own task and the call returns at once, as the
    service's timeout alert does: the reaper cancels the run's task when its
    kill is done, which must not cut the write short, and the caller's alert
    must not wait on a tab mint. Best-effort: a failure is logged.
    """
    from kiro_crew.cron_service.identity import agent_sequence_dispatches

    if not (job.persistent_session and not job.hide_in_chat):
        return
    if job.script or job.command or job.new_chat_per_run:
        return
    if agent_sequence_dispatches(job.agent_sequence) or job.result_produced:
        return
    if getattr(job, "_cron_ending_written", False):
        return
    job._cron_ending_written = True  # type: ignore[attr-defined]
    task = asyncio.get_running_loop().create_task(
        _write_run_ending(
            state, job, f"{RUN_ENDED_WITHOUT_RESULT} {reason or 'no reason reported'}", time.time()
        )
    )
    _RUN_ENDING_WRITES.add(task)
    task.add_done_callback(_RUN_ENDING_WRITES.discard)


async def _write_run_ending(
    state: DashboardState, job: "CronJob", text: str, ended_at: float
) -> None:
    """Bind the job's tab and write the ending pair, as delivery's tab write does."""
    try:
        try:
            await ensure_cron_slot(state, job)
        except Exception:
            # As delivery: the injection below binds the tab itself.
            logger.warning("Cron '%s': tab bind before the ending failed", job.id, exc_info=True)
        inject_cron_result_to_dashboard(
            state,
            job,
            text,
            history=await prefetch_cron_history(state, job.id, fresh=job.on_tab_close == "fresh"),
            stored_line=await stored_cron_line(state, job.id),
            run_ts=ended_at,
        )
    except Exception:
        logger.warning(
            "Cron '%s': the run's ending was not written to its tab", job.id, exc_info=True
        )
