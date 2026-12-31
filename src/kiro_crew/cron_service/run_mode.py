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
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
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
#: chat key -> the job whose routine's run goes on there, for as long as it does.
_ROUTINES: dict[str, str] = {}
#: chat key -> how to read that job's mode, which its run follows until :func:`take_back`.
_LENT: dict[str, Callable[[], str]] = {}
#: Whose turns in that chat are the routine's own work: its start, and its sub-agents' results.
ROUTINE_TURNS = frozenset({"gateway", "subagent"})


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
    for chat, routine in list(_ROUTINES.items()):
        if routine == job_id:
            take_back(chat)


def own_turn(session_key: str) -> bool:
    """Whether the job's own turn holds *session_key* now: its run, or the turn that hands
    it a sub-agent's result (``cron_turn_agents``)."""
    return session_key in _RUNS or cron_turn_agents.own_turn_runs(session_key)


@contextmanager
def lent_to_chat(slot_key: str, job_id: str, mode: Callable[[], str]) -> Iterator[None]:
    """The routine *job_id* runs in the chat *slot_key*, whose calls and sub-agents follow *mode*
    until the run ends or something takes it back (``dashboard.desktop_routine``). The chat's own
    mode is never written, so it holds as it was however the run ends, a gateway that went down
    in the middle included."""
    _ROUTINES[slot_key], _LENT[slot_key] = job_id, mode
    try:
        yield
    finally:
        _ROUTINES.pop(slot_key, None)
        _LENT.pop(slot_key, None)


def take_back(chat: str) -> None:
    """End what a routine lent *chat* (its key, or its session's), for good, for the chat's own
    turns and for every sub-agent under it. Called where it happens, never found out later: other
    words are let in there, the run is stopped. The run itself goes on."""
    _LENT.pop(chat.removeprefix("dashboard:"), None)


def taken_over(chat: str) -> None:
    """A turn that is not the routine's own starts in *chat*: someone else goes on there. What
    the routine lent is over, and so are its two minutes at a card (:func:`routine_runs`)."""
    take_back(chat)
    _ROUTINES.pop(chat.removeprefix("dashboard:"), None)


def jobs_stored(jobs: Sequence[Any]) -> None:
    """*jobs* are what the store holds now, written here or read after someone else wrote (the
    CLI): a routine that is off Trust there, or no routine, or gone, lends nothing any more."""
    if not _LENT:
        return
    trusted = {j.id for j in jobs if j.works_in_apps and j.approval_mode == approval_modes.TRUST}
    for chat, job_id in list(_ROUTINES.items()):
        if job_id not in trusted:
            take_back(chat)


def routine_runs(slot_key: str) -> bool:
    """Whether a routine's run goes on in the chat *slot_key*. Its turn waits at each card, so
    the run can end there (``desktop_routine.CARD_SECS``)."""
    return slot_key in _ROUTINES


def routine_trusts(slot: Any) -> bool:
    """Whether a routine on Trust runs in *slot*'s chat: its calls and its deny rules are then
    judged as in any chat on Trust, whose own mode stays unwritten."""
    lent = _LENT.get(getattr(slot, "key", ""))
    return lent is not None and _is_trust(lent)


def lends_tab(slot: Any) -> bool:
    """Whether the job behind the tab *slot* is on Trust and *slot*'s running turn hands it a
    sub-agent's result, or a routine lends it its own (:func:`lent_to_chat`). The tab's own mode
    is for a turn a person starts there, or puts words in (``cron_turn_agents.end_report_note``)."""
    lent = _LENT.get(getattr(slot, "key", ""))
    if lent is not None:
        return _is_trust(lent)
    if not cron_turn_agents.report_runs(getattr(slot, "key", "")):
        return False
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return trusts(effective_session_key(slot))


def trusts(session_key: str) -> bool:
    """Whether the job behind *session_key* is on Trust now. From memory; a mode that
    cannot be read grants nothing. The caller asks it for the job's own turn
    (:func:`own_turn`) and for what such a turn started alone."""
    mode = _RUNS.get(session_key) or _JOBS.get(_job_id(session_key))
    return mode is not None and _is_trust(mode)


def _is_trust(mode: Callable[[], str]) -> bool:
    try:
        return mode() == approval_modes.TRUST
    except Exception:  # noqa: BLE001 -- an unreadable job grants nothing
        logger.debug("Could not read a scheduled job's mode", exc_info=True)
        return False
