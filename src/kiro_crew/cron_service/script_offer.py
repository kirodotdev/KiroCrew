"""Offer, once, to turn a scheduled agent job whose runs repeat into a script job.

After an agent job's run lands its history row (``service/run_execution``), the
service folds the job's last :data:`~kiro_crew.cron_service.repeat_runs.RUN_WINDOW`
runs by the cron-cost-optimize skill's rule (``repeat_runs``). When they repeat, it
records the offer in the run history store and awaits the gateway's alert
(``set_script_offer_alert``), which posts one bell note. The record is written
before the alert runs. Once the note is stored, or the runtime resolves the job to an
app, the record stays while the job exists, so a job is offered at most once, across
gateway restarts, and a note the person closes or answers "Not for this job" never
comes back. A note that is not stored removes the record, so a later run can offer
again.

The offer never changes the job. Its note opens the chat that owns the job with a
prompt for that chat's agent to draft the script job, and the person approves the
change there. So only a job a dashboard chat owns is offered: a job no chat owns is
out of every chat's reach (``cron_list`` does not list it there), and only a
dashboard chat has a composer to open.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Callable, Coroutine

from kiro_crew.bot_pause import PAUSED_SKIP
from kiro_crew.cron_service.repeat_runs import RUN_WINDOW, fold_runs, repeated_runs

if TYPE_CHECKING:
    from kiro_crew.cron_history import CronHistoryStore
    from kiro_crew.cron_service.model import CronJob

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")

#: The only session namespace whose chat the offer can open.
DASHBOARD_PREFIX = "dashboard:"

#: The gateway's alert: True when the offer is stored or refused for an app-owned job.
ScriptOfferAlert = Callable[
    ["CronJob", int, int, bool],
    Coroutine[Any, Any, bool],
]


def offer_eligible(job: CronJob) -> bool:
    """Whether *job* may be offered a script job.

    An agent job (no script or command, not a reminder) that runs again (not a
    one-shot), is running on its schedule (enabled, not auto-paused), and is owned
    by a dashboard chat.
    """
    return (
        not job.script
        and not job.command
        and not job.notify_only
        and not job.silent
        and job.schedule.kind != "at"
        and not job.delete_after_run
        and job.enabled
        and not job.auto_paused
        and job.session_key.startswith(DASHBOARD_PREFIX)
        and len(job.session_key) > len(DASHBOARD_PREFIX)
    )


async def offer_after_run(
    history: CronHistoryStore, job: CronJob | None, alert: ScriptOfferAlert | None
) -> None:
    """Offer a script job for *job*, the store's copy after a successful run. Never raises.

    Nothing happens without an alert to deliver the offer, for a job the store no
    longer lists, or for a job :func:`offer_eligible` refuses. Otherwise the job's
    last runs are folded, less the runs a paused Bot skipped, and when they repeat
    the offer is recorded and the alert awaited with the repeated and folded run
    counts and whether every run gave the same answer. The once-per-job record lands
    before the alert runs. A failed note removes that record so a later run can retry;
    an app-owned job settles the offer without a note and keeps the record.
    """
    if alert is None or job is None or not offer_eligible(job):
        return
    claimed = False
    try:
        if await asyncio.to_thread(history.script_offer_claimed_sync, job.id):
            return
        rows, _total = await history.get_job_history(job.id, limit=RUN_WINDOW)
        # A paused Bot's skip lands a success row, though nothing ran.
        ran = [
            r
            for r in rows
            if not (r.get("status") == "success" and r.get("summary") == PAUSED_SKIP)
        ]
        fold = fold_runs(ran)
        repeated = repeated_runs(fold)
        if not repeated:
            return
        record = {"offered_at": time.time(), "repeated": repeated, "runs": fold["runs"]}
        if not await asyncio.to_thread(history.claim_script_offer_sync, job.id, record):
            return
        claimed = True
        settled = await alert(job, repeated, fold["runs"], bool(fold.get("same_every_run")))
        if not settled:
            await asyncio.to_thread(history.release_script_offer_sync, job.id)
            return
        logger.info(
            "Cron '%s': %d of its last %d runs repeated; script job offer settled",
            job.name,
            repeated,
            fold["runs"],
        )
    except Exception:
        if claimed:
            try:
                await asyncio.to_thread(history.release_script_offer_sync, job.id)
            except Exception:
                logger.warning(
                    "Cron '%s': the script job offer record could not be released",
                    job.name,
                    exc_info=True,
                )
        logger.warning("Cron '%s': the script job offer failed", job.name, exc_info=True)
