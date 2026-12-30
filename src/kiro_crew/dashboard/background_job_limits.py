"""The run-time limit of KAS background jobs: a job runs for at most :data:`MAX_RUN_SECS`.

``dashboard.background_tasks.install`` builds one :class:`RunTimeLimit` per gateway. One
timer serves every job, so a gateway with many jobs polls nothing and holds one handle.
The number of running jobs is not limited. A server is stopped like any other job: KAS
does not say which command is one.

Contract: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 4).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt

logger = logging.getLogger(__name__)

#: How long a job may run, from the moment it became a job, on the clock a host sleep
#: does not move (``bt.awake_now``; the processes do not run while the host sleeps). The
#: chat notice below, the model's contract (``context_assembly/sections.py``) and the
#: dashboard's label say it in words.
MAX_RUN_SECS = 2 * 60 * 60
#: A due job that could not be asked to stop is looked at again after this long.
RETRY_SECS = 60.0

_TIME_LIMIT_NOTICE = (
    '⚠ Kiro Crew is stopping the background job "{description}" in this chat: it ran for '
    "2 hours, the most a background job may run. Ask the agent to start it again if you "
    "still need it."
)


class RunTimeLimit:
    """Stops each KAS job still running :data:`MAX_RUN_SECS` after it became one.

    Event loop only. A stop is asked once per job: one KAS refuses or does not answer is
    told in the chat (``crew_stop``), and the job then runs on. ``_asked`` is this limit's
    own, apart from the record's ``stop_failed``, so another limit's failed stop leaves
    the job under this one.
    """

    def __init__(self, state: Any) -> None:
        self._state = state
        self._handle: asyncio.TimerHandle | None = None
        self._asked: set[tuple[str, str]] = set()

    def arm(self) -> None:
        """A job started. A set timer stays: no new job is due before the ones it serves."""
        if self._handle is None:
            self._schedule(MAX_RUN_SECS)

    def check(self) -> None:
        """Stop each job that is due, then set the timer for the next one.

        The timer runs on the loop's clock, which on Windows counts a host sleep: one
        that fires before a job is due on :func:`bt.awake_now` sets itself again for
        what is left, and one that fires late stops what is due by then.
        """
        self.close()
        now = bt.awake_now()
        running = sorted(
            (
                (sid, task)
                for sid in bt.STORE.busy_session_ids()
                for task in bt.STORE.running(sid)
                if task.backend == bt.BACKEND_KAS
            ),
            key=lambda row: row[1].started_awake,
        )
        self._asked &= {(sid, task.id) for sid, task in running}
        waits: list[float] = []
        for sid, task in running:
            if (sid, task.id) in self._asked:
                continue
            left = task.started_awake + MAX_RUN_SECS - now
            if left > 0:
                waits.append(left)
            elif task.stop_reason is None and self._stop(sid, task, now):
                self._asked.add((sid, task.id))
            else:
                # Its session has no provider now, or another stop is open and may roll back.
                waits.append(RETRY_SECS)
        if waits:
            self._schedule(min(waits))

    def close(self) -> None:
        """Drop the timer."""
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None

    def _stop(self, session_id: str, task: bt.BackgroundTask, now: float) -> bool:
        """Ask for *task*'s stop; whether it was asked. Never raises: the timer serves the rest."""
        try:
            notice = _TIME_LIMIT_NOTICE.format(description=task.description or task.id)
            asked = dash_bt.crew_stop(self._state, session_id, task, bt.STOP_TIME_LIMIT, notice)
        except Exception:  # noqa: BLE001 -- looked at again after RETRY_SECS
            logger.warning(
                "background job %s: the time limit's stop failed", task.id, exc_info=True
            )
            return False
        if asked and task.stop_reason is None:
            # Nothing recorded: the macOS swap watch holds the job's stop. A kill that
            # failed gives it back, so look again after RETRY_SECS.
            return False
        if asked:
            logger.info(
                "background job %s of %s: stopping it after %.0f s (%s)",
                task.id,
                bt.STORE.session_key_of(session_id) or session_id,
                now - task.started_awake,
                bt.STOP_TIME_LIMIT,
            )
        return asked

    def _schedule(self, secs: float) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # off the loop: the next job's start sets it
            logger.warning("background jobs: no event loop, so the run-time limit is not set")
            return
        self._handle = loop.call_later(secs, self.check)
