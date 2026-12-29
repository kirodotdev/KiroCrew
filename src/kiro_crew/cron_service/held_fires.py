"""The deadline a model cron run waits for its KAS background jobs until.

A run that waits for its background jobs (``agent_sdk.background_settle``) waits
until its own execution deadline, less a margin to stop its jobs and deliver its
result (:func:`background_jobs_until`).

shortcut: a scheduled fire that comes due while a run waits is held by the run's
claim, as for any running job, and is not named in its result; naming it is a
follow-up.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.cron_service.model import CronJob
    from kiro_crew.late_approvals import LateApprovals

#: Most of the budget kept for stopping jobs and delivering the result, in seconds.
_DEADLINE_MARGIN_SECS = 60.0


def background_jobs_until(job: CronJob) -> tuple[float, float]:
    """``(until, margin)``: the ``background_settle.awake()`` time a run of *job* stops waiting.

    The run's execution deadline as armed (``_RunClaim.deadline_awake``, on the awake
    clock the deadline reads), less the margin it keeps to stop its jobs and deliver:
    a tenth of its per-wake budget (``effective_wake_budget``) or 60 seconds, whichever
    is less; already past when the run is inside its margin. A run with no armed
    deadline (a test, the CLI) counts its budget from now.
    """
    from kiro_crew import platform_compat
    from kiro_crew.cron_service.claims import RUN_CLAIM
    from kiro_crew.cron_service.execution import effective_wake_budget

    budget = float(effective_wake_budget(job))
    own = RUN_CLAIM.get()
    claim = own[1] if own is not None else None
    awake = platform_compat.awake_now()
    armed = getattr(claim, "deadline_awake", None)
    deadline = float(armed) if isinstance(armed, (int, float)) else awake + budget
    margin = min(_DEADLINE_MARGIN_SECS, budget / 10)
    # Not clamped to now: a run already inside its margin has no time to wait or stop.
    # On the awake clock, as the deadline: a host sleep spends none of the budget.
    return deadline - margin, margin


def before_deadline() -> bool:
    """Whether the run this is called in has a deadline armed that has not passed."""
    from kiro_crew import platform_compat
    from kiro_crew.cron_service.claims import RUN_CLAIM

    own = RUN_CLAIM.get()
    armed = getattr(own[1], "deadline_awake", None) if own is not None else None
    return armed is not None and platform_compat.awake_now() < armed


#: The least time an approval card of a run stays open, in seconds.
_CARD_MIN_SECS = 180.0


def approval_card_secs(job: CronJob) -> float:
    """How long an approval card of *job*'s run may stay open while the run goes on.

    Until the run would stop waiting for its background jobs (:func:`background_jobs_until`),
    or a minute before the job's next scheduled run when that comes first: a run still open
    then holds it. Never less than :data:`_CARD_MIN_SECS`.
    """
    from kiro_crew import platform_compat
    from kiro_crew.cron_service.schedule import compute_next_run_ts

    until, _margin = background_jobs_until(job)
    left = until - platform_compat.awake_now()
    if job.schedule.kind == "every":
        # Counted from the end of a run, so only a wait longer than the interval is late.
        left = min(left, float(job.schedule.every_secs or left))
    else:
        now = time.time()
        due = compute_next_run_ts(job, now) if job.schedule.kind == "cron" else None
        if due is not None:
            left = min(left, due - now - _DEADLINE_MARGIN_SECS)
    return max(_CARD_MIN_SECS, left)


def late_approvals_of(job: CronJob) -> LateApprovals:
    """The open approval cards of one turn of *job*'s run, which goes on without them.

    ``_cron_stream_with_posttoken_resume`` closes it. What is waited for is on the job
    already (``fields.approval_wait_marker``), and nobody else speaks into a run.
    """
    from kiro_crew.late_approvals import LateApprovals

    return LateApprovals(
        waiting=lambda _waits: None,
        authority=lambda: "",
        window=lambda: approval_card_secs(job),
    )


__all__ = [
    "approval_card_secs",
    "background_jobs_until",
    "before_deadline",
    "late_approvals_of",
]
