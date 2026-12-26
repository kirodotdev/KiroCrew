"""Which background-jobs text a KAS session's operating contract carries.

A session's start states background jobs on or off and, with them on, whether a long
call moves to a job by itself (``acp.kas_background_jobs.kas_jobs_on``). The start's own
record (``background_tasks.record_session_jobs``) holds what it stated, and the contract
renderer (``context_assembly.agent_spec``) reads it here: no jobs text, a chat's, or the
text for a run that waits for its own jobs (a cron run, a ``spawn_run`` sub-agent).
"""

from __future__ import annotations

from typing import Final, Literal, Union

#: What a KAS session's start stated for background jobs: False (off), True (on), or
#: :data:`MOVED_JOBS` (on, with ``autoMoveToBackground`` off: KAS's shell tool then
#: takes no ``start_in_background``, so a job starts only when the person moves a call).
JobsStated = Union[bool, Literal["moved"]]
MOVED_JOBS: Final = "moved"

#: How a session's operating contract tells of its background jobs
#: (:func:`contract_jobs_mode`): not at all, to a chat, or to a run that reads them.
CONTRACT_JOBS_OFF: Final = ""
CONTRACT_JOBS_CHAT: Final = "chat"
CONTRACT_JOBS_RUN: Final = "run"


def started_with_jobs(session_key: str) -> bool:
    """Whether the last start for *session_key* stated jobs on, moved calls only included."""
    from kiro_crew.agent_sdk.background_tasks import session_jobs_record

    return session_jobs_record(session_key) in (True, MOVED_JOBS)


def contract_jobs_mode(provider_label: str | None, session_key: str) -> str:
    """How *session_key*'s operating contract tells of its background jobs.

    :data:`CONTRACT_JOBS_OFF` where ``background_tasks.contract_jobs_on`` is false. A
    cron run or a sub-agent that reads its own jobs (``kas_background_jobs.run_reads_jobs``)
    is told the run waits for them (:data:`CONTRACT_JOBS_RUN`); every other session with
    jobs, as a chat (:data:`CONTRACT_JOBS_CHAT`).
    """
    from kiro_crew.acp.kas_background_jobs import run_reads_jobs
    from kiro_crew.agent_sdk.background_tasks import contract_jobs_on

    if not contract_jobs_on(provider_label, session_key):
        return CONTRACT_JOBS_OFF
    return CONTRACT_JOBS_RUN if run_reads_jobs(session_key) else CONTRACT_JOBS_CHAT
