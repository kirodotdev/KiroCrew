"""The deadline a model cron run waits for its KAS background jobs until.

A run that waits for its background jobs (``agent_sdk.background_settle``) waits
until its own execution deadline, less a margin to stop its jobs and deliver its
result (:func:`background_jobs_until`).

shortcut: a scheduled fire that comes due while a run waits is held by the run's
claim, as for any running job, and is not named in its result; naming it is a
follow-up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.cron_service.model import CronJob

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


__all__ = ["background_jobs_until"]
