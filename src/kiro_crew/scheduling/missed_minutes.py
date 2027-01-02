"""A chat's schedule minute the gateway was down for: owed once, late, at the next start.

With ``channel_servers.missed_minute_at_start`` on, :class:`~.chat_wakes.ChatWakes` works out,
once per process after its engine has started, the one minute each eligible schedule missed
(:func:`missed_minute`) and keeps it here. The engine's tick then only asks whether a schedule
still owes one (:meth:`Owed.owes`). A fire of such a schedule names its event by the minute it
stands for (:func:`scheduled_minute`), the same minute a later start would work out, and the
minute is dropped once that event is claimed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.cron_service.model import CronJob

#: How long before a start a cron minute may have begun and still be owed; also how long
#: after the start a minute stays owed.
WINDOW_SECS = 10 * 60
#: How far back a fire looks for the minute it stands for: a late tick's catch-up is at most
#: 10 minutes late, and an owed minute is sent within 10 minutes of a start that began at most
#: 10 minutes after it, plus the time the start took.
_LOOK_BACK_SECS = 3 * WINDOW_SECS


def _counts(job: CronJob, minute: int) -> bool:
    from kiro_crew import cron as seams  # the facade holds the patched names
    from kiro_crew.cron_service.schedule import _job_tz, _minute_counts

    return bool(_minute_counts(job, seams.datetime.fromtimestamp(minute, tz=_job_tz(job))))


def missed_minute(job: CronJob, start: float, until: float) -> int | None:
    """The latest minute of *job*'s cron expression that began less than :data:`WINDOW_SECS`
    before *start* and no later than *until*'s minute, after the job was made, after its last
    run ended and after it was last turned from off to on (``enabled_at``, on the job's own
    record, whichever route turned it on); None when there is none, or
    when the engine's own rules would not run that minute (:func:`is_due` at it: a failure
    backoff, a skip date, the same occurrence as the last run). Blocking: it reads the host's
    zone."""
    from kiro_crew.cron_service.schedule import is_due

    if job.schedule.kind != "cron" or not job.schedule.cron_expr:
        return None
    floor = max(start - WINDOW_SECS, job.created_ts, job.last_run_ts or 0.0, job.enabled_at)
    minute = int(until) // 60 * 60
    while minute > floor:
        if _counts(job, minute):
            return minute if is_due(job, minute + 30) else None
        minute -= 60
    return None


def scheduled_minute(job: CronJob, now: float) -> int | None:
    """The minute of *job*'s cron expression a fire at *now* stands for: the latest one at or
    before *now* within :data:`_LOOK_BACK_SECS`, else None."""
    if job.schedule.kind != "cron" or not job.schedule.cron_expr:
        return None
    minute = int(now) // 60 * 60
    while minute > now - _LOOK_BACK_SECS:
        if _counts(job, minute):
            return minute
        minute -= 60
    return None


class Owed:
    """The minutes owed since this process's start, by job id, each with the time rule its job
    had then. Rows are owed until :data:`WINDOW_SECS` after *start*."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[int, list[Any]]] = {}
        self._start = 0.0

    def fill(self, rows: dict[str, tuple[int, list[Any]]], start: float) -> None:
        self._rows, self._start = dict(rows), start

    def drop(self, job_id: str) -> None:
        self._rows.pop(job_id, None)

    def clear(self) -> None:
        self._rows.clear()

    def owes(self, job: CronJob, rule: list[Any], now: float) -> bool:
        """Whether *job*, with its time rule *rule* now, still owes its minute at *now*. One
        whose rule changed since the start owes none, nor one turned from off to on since (a
        pause and a resume, by any route), nor does any once the window is over."""
        if not self._rows:
            return False
        if now - self._start > WINDOW_SECS:
            self._rows.clear()
            return False
        row = self._rows.get(job.id)
        if row is None:
            return False
        if row[1] != rule or job.enabled_at > self._start:
            self._rows.pop(job.id, None)
            return False
        return True
