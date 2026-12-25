"""Whether a scheduled job is on Trust now, by the session key its runs use.

A tool that asks on a card of its own (the browser's ``js``, ``cdp``, ``http_get`` and
``upload``), a turn that hands the job its sub-agents' results, a sub-agent and a
workflow the job started all follow the job, and see only its session. That session has
no chat, so the job's own mode says whether a card is needed: its ``auto``, or the Trust
its Bot's Profile lends it (``owner_grant.fire_approval_mode``). A job an app made is
read like any other.

Each run hands over how to read that mode (:class:`JobMode`), which reads the
scheduler's current record of the job at each call, and it stays readable after the run
ends, for as long as anything the run started goes on. So a job switched off Trust asks
at the next call, in its run and in what the run started.

Other people's turns run on a job's session too: a Slack reply under its post, a turn
typed in its tab. The job's Trust is never theirs (:func:`own_turn`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from kiro_crew import cron_turn_agents
from kiro_crew.cron_service import approval_modes

logger = logging.getLogger("kiro_crew.cron")

#: Jobs whose reader is kept after their run; the one that ran longest ago goes first.
_MAX_JOBS = 512
#: session key -> how to read the mode of the job whose run holds that session now.
_RUNS: dict[str, Callable[[], str]] = {}
#: job id -> how to read the mode of the job, from its latest run.
_JOBS: dict[str, Callable[[], str]] = {}


class JobMode:
    """How to read *job*'s mode now, for one run of it and for what that run started.

    *mode_of* gives the mode of a record of the job, or of ``None``. The record is the
    scheduler's current one, so a job switched off Trust, or removed, answers no more. A
    one-shot leaves the scheduler once it ran: what it started keeps the mode its record
    held then.
    """

    def __init__(self, cron_svc: Any, job: Any, mode_of: Callable[[Any], str]) -> None:
        self._cron_svc, self._job, self._mode_of = cron_svc, job, mode_of
        #: The record of a one-shot whose run ended.
        self._ran: Any = None

    def _record(self) -> Any:
        from kiro_crew.cron_service.fields import current_job

        return current_job(self._cron_svc, self._job)

    def __call__(self) -> str:
        record = self._record()
        return self._mode_of(self._ran if record is None else record)

    def run_ended(self) -> None:
        """The run is over: keep the record a one-shot is about to lose."""
        record = self._record()
        self._ran = record if getattr(record, "delete_after_run", False) is True else None


def _job_id(session_key: str) -> str:
    # circular import: ``cron`` composes this package.
    from kiro_crew.cron import cron_job_id_from_session_key

    return cron_job_id_from_session_key(session_key)


def begin(session_key: str, mode: Callable[[], str]) -> None:
    """The job's run holds *session_key* until :func:`end`, and *mode* reads its mode."""
    _RUNS[session_key] = mode
    job_id = _job_id(session_key)
    _JOBS.pop(job_id, None)
    while len(_JOBS) >= _MAX_JOBS:
        del _JOBS[next(iter(_JOBS))]
    _JOBS[job_id] = mode


def end(session_key: str, mode: Callable[[], str]) -> None:
    """The run that began with *mode* on *session_key* is over; a later run's stays."""
    if _RUNS.get(session_key) is mode:
        del _RUNS[session_key]
    if isinstance(mode, JobMode):
        mode.run_ended()


def forget(job_id: str) -> None:
    """A person removed the job, so its mode ends for what its last run left going."""
    _JOBS.pop(job_id, None)


def own_turn(session_key: str) -> bool:
    """Whether the job's own turn holds *session_key* now: its run, or the turn that hands
    it a sub-agent's result (``cron_turn_agents``)."""
    return session_key in _RUNS or cron_turn_agents.own_turn_runs(session_key)


def lends_tab(slot: Any) -> bool:
    """Whether the job behind the tab *slot* is on Trust and *slot*'s running turn hands it a
    sub-agent's result. The tab's own mode is for a turn a person starts there, or puts
    words in (``cron_turn_agents.end_report_note``)."""
    if not cron_turn_agents.report_runs(getattr(slot, "key", "")):
        return False
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return trusts(effective_session_key(slot))


def trusts(session_key: str) -> bool:
    """Whether the job behind *session_key* is on Trust now. From memory; a mode that
    cannot be read grants nothing. The caller asks it for the job's own turn
    (:func:`own_turn`) and for what such a turn started alone."""
    mode = _RUNS.get(session_key) or _JOBS.get(_job_id(session_key))
    if mode is None:
        return False
    try:
        return mode() == approval_modes.TRUST
    except Exception:  # noqa: BLE001 -- an unreadable job grants nothing
        logger.debug("Could not read a scheduled job's mode", exc_info=True)
        return False
