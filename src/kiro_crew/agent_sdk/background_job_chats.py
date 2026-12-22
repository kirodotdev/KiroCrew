"""Which chats get background jobs, and which sessions started with them on.

Two answers other modules ask for by session key: whether a kind of chat gets jobs at all
(:func:`chat_kind`, :func:`chat_gets_jobs`), read when a KAS session starts, and what that
start then stated (:func:`record_session_jobs`), read when the session's operating contract
is rendered (:func:`contract_jobs_on`).

``agent_sdk.background_tasks`` serves every name here and is the path callers and tests
use; this module imports nothing from it.
"""

from __future__ import annotations

import threading
from typing import Final, Literal, Union

#: The kinds of chat :func:`chat_kind` tells apart. Each kind that gets jobs is named in
#: :data:`JOB_CHAT_KINDS`; a kind is added there only with the wake reader and the
#: lifetime rules its path needs.
CHAT_PLAIN = "plain"
CHAT_WORKER = "worker"
CHAT_CONDUCTOR = "conductor"
#: A Bot's thread, app turn, worker or conductor: a non-owner starts the job.
CHAT_BOT = "bot"
#: A messaging channel's own session (``slack:``, ``discord:``, ...): its turns do not
#: run on a dashboard slot, so nothing reads a wake there.
CHAT_CHANNEL = "channel"
#: A native Slack thread's own session (``slack:<thread ts>``) that its last typed turn
#: ran with no Bot binding (:func:`slack_thread_unbound`), on no worker or conductor
#: agent: the Slack handler reads its wake (``slack.wake_turns``).
CHAT_SLACK_THREAD = "slack_thread"
#: A cron run (``cron:<job>``): its session ends with the run.
CHAT_CRON = "cron"
#: A ``spawn_run`` sub-agent (``subagent:<id>``): its session ends with its task.
CHAT_SUBAGENT = "subagent"
#: Any other key shape: off, as every shape not named is.
CHAT_OTHER = "other"

#: The kinds whose sessions get jobs: each has a reader of the turn a job's end starts
#: (a dashboard slot, or the Slack handler for a native thread).
JOB_CHAT_KINDS: frozenset[str] = frozenset(
    {CHAT_PLAIN, CHAT_WORKER, CHAT_CONDUCTOR, CHAT_SLACK_THREAD}
)


def chat_kind(session_key: str, agent: str) -> str:
    """Which kind of chat *session_key* / *agent* is, for which sessions get jobs.

    A positive test per kind: only a key the owner's gateway minted
    (``is_owner_minted_session_key``) can be a plain chat, a worker or a conductor, and
    only ``slack:<thread ts>`` (``messaging.link.is_legacy_slack_key`` on its thread)
    a native Slack thread. Every other key shape is a kind that stays off.
    """
    from kiro_crew.constants import (
        CHANNEL_SESSION_NAMESPACES,
        SLACK_NAMESPACE,
        is_owner_minted_session_key,
    )
    from kiro_crew.crew_mode import conductor_agents
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
    from kiro_crew.members import is_member_app_turn_key, is_member_session_key
    from kiro_crew.messaging.link import is_legacy_slack_key
    from kiro_crew.worker_guidance import WORKER_AGENT

    key = session_key or ""
    if (
        is_member_session_key(key)
        or is_member_app_turn_key(key)
        or agent in (MATE_WORKER_AGENT, MATE_CONDUCTOR_AGENT)
    ):
        return CHAT_BOT
    if not is_owner_minted_session_key(key):
        namespace, _, thread = key.partition(":")
        if (
            namespace == SLACK_NAMESPACE
            and is_legacy_slack_key(thread)
            # A worker or conductor in a thread, and a thread a Bot or a Crew agent
            # record ran (or no typed turn recorded), stay a channel's session.
            and agent != WORKER_AGENT
            and agent not in conductor_agents()
            and slack_thread_unbound(key)
        ):
            return CHAT_SLACK_THREAD
        if namespace == "cron":
            return CHAT_CRON
        if namespace == "subagent":
            return CHAT_SUBAGENT
        if namespace in CHANNEL_SESSION_NAMESPACES:
            return CHAT_CHANNEL
        return CHAT_OTHER
    if agent == WORKER_AGENT:
        return CHAT_WORKER
    if agent in conductor_agents():
        return CHAT_CONDUCTOR
    return CHAT_PLAIN


def _bound_to_another_crew(session_key: str) -> bool:
    """Whether the work ledger binds *session_key* to another crew's item. BLOCKING read.

    Such a session (any agent) was dispatched here by another crew's conductor, and that
    crew reads its liveness as the turn only, so a running job would read there as a
    stall. shortcut: no jobs for it until peer job liveness lands (follow-up B1d).
    Through the mailbox's own read (``remote_dispatch_mailbox.bound_mailbox``); a read
    that fails answers True, which keeps the session as on main.
    """
    from kiro_crew.remote_dispatch_mailbox import WorkLedgerError, bound_mailbox

    try:
        return bound_mailbox(session_key, strict=True) is not None
    except (OSError, WorkLedgerError):
        # A path the store refuses (a binding outside its directory) is unknown too.
        return True


def is_bot_thread(session_key: str, agent: str) -> bool:
    """Whether *session_key* / *agent* is a Bot's own thread on the dashboard.

    The ``member-<slug>`` slot (``members.is_member_session_key``), which only the members
    thread endpoint mints, under the owner-minted ``dashboard`` namespace, on the Bot's
    own conductor (``mate_worker.MATE_CONDUCTOR_AGENT``), whose spec starts no
    sub-agent, task or workflow (``MATE_CONDUCTOR_EXCLUDED_TOOLS``). Never an app's
    turn for a Bot (no slot reads its wake), a worker, or a Bot still on another agent.
    A :data:`CHAT_BOT` kind still: other people write in this thread, so a turn a job
    starts there asks nobody, and every card it raises is declined
    (``dashboard.background_tasks.wake_asks_nobody``).
    """
    from kiro_crew.constants import is_owner_minted_session_key
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
    from kiro_crew.members import is_member_app_turn_key, is_member_session_key

    key = session_key or ""
    return (
        agent == MATE_CONDUCTOR_AGENT
        and is_owner_minted_session_key(key)
        and is_member_session_key(key)
        and not is_member_app_turn_key(key)
    )


def chat_gets_jobs(session_key: str, agent: str) -> bool:
    """Whether *session_key* / *agent* is a kind of chat jobs are for (:data:`JOB_CHAT_KINDS`)
    or a Bot's own thread (:func:`is_bot_thread`), and is not bound to another crew's
    item. BLOCKING: reads the session's binding."""
    eligible = chat_kind(session_key, agent) in JOB_CHAT_KINDS or is_bot_thread(session_key, agent)
    return eligible and not _bound_to_another_crew(session_key)


#: Native Slack thread key -> whether its last typed turn ran it bound to a Bot or a
#: Crew agent record (``note_slack_binding``), newest last. Bounded: the oldest goes.
_SLACK_BINDINGS: dict[str, bool] = {}
_SLACK_BINDINGS_CAP = 1024
_SLACK_BINDINGS_LOCK = threading.Lock()


def note_slack_binding(session_key: str, *, bound: bool) -> None:
    """Record, before a Slack thread's session starts, whether a Bot binding runs it."""
    if not session_key:
        return
    with _SLACK_BINDINGS_LOCK:
        _SLACK_BINDINGS.pop(session_key, None)
        if len(_SLACK_BINDINGS) >= _SLACK_BINDINGS_CAP:
            _SLACK_BINDINGS.pop(next(iter(_SLACK_BINDINGS)), None)
        _SLACK_BINDINGS[session_key] = bound is True


def slack_thread_unbound(session_key: str) -> bool:
    """Whether the thread's last typed turn ran it with no Bot binding; unknown is False.

    A session no typed turn started (a key the record forgot, or one another path opened)
    reads as bound, so it states jobs off.
    """
    with _SLACK_BINDINGS_LOCK:
        return _SLACK_BINDINGS.get(session_key) is False


def jobs_need_cold_start(session_key: str, agent: str | None) -> bool:
    """Whether a new KAS session for *session_key* must skip the warm pool.

    A pooled KAS session started for no session key, so it stated jobs off and its
    queue reads no wake; a chat that gets jobs cold-starts instead. Blocking (config
    reads).
    """
    from kiro_crew.acp.kas_background_jobs import run_reads_jobs, started_turns_on

    return started_turns_on() and (
        chat_gets_jobs(session_key, agent or "") or run_reads_jobs(session_key)
    )


#: What a KAS session's start stated for background jobs, as its contract reads it:
#: False (off), True (on, a chat of :func:`chat_gets_jobs`), :data:`RUN_JOBS` (on, a
#: cron run or a sub-agent that reads its own jobs) or :data:`MOVED_JOBS` (on, a chat
#: whose Auto background switch is off: KAS's shell tool then takes no
#: ``start_in_background``, so a job starts only when the person moves a call).
JobsStated = Union[bool, Literal["run", "moved"]]
RUN_JOBS: Final = "run"
MOVED_JOBS: Final = "moved"

#: Session key -> what its KAS session's last start or load stated
#: (``kas_background_jobs.kas_jobs_on``), newest last. Bounded: the oldest key goes.
_STARTED_WITH_JOBS: dict[str, JobsStated] = {}
_STARTED_WITH_JOBS_CAP = 1024
_STARTED_WITH_JOBS_LOCK = threading.Lock()


def record_session_jobs(session_key: str, on: JobsStated) -> None:
    """Record what the KAS session start for *session_key* stated; no key, nothing."""
    if not session_key:
        return
    with _STARTED_WITH_JOBS_LOCK:
        _STARTED_WITH_JOBS.pop(session_key, None)
        if len(_STARTED_WITH_JOBS) >= _STARTED_WITH_JOBS_CAP:
            _STARTED_WITH_JOBS.pop(next(iter(_STARTED_WITH_JOBS)), None)
        _STARTED_WITH_JOBS[session_key] = on if on in (RUN_JOBS, MOVED_JOBS) else on is True


def session_jobs_record(session_key: str) -> JobsStated | None:
    """What :func:`record_session_jobs` holds for *session_key*; None when nothing."""
    with _STARTED_WITH_JOBS_LOCK:
        return _STARTED_WITH_JOBS.get(session_key)


def restore_session_jobs(session_key: str, value: JobsStated | None) -> None:
    """Put back *value* (from :func:`session_jobs_record`) for a start that was not applied."""
    if value is None:
        with _STARTED_WITH_JOBS_LOCK:
            _STARTED_WITH_JOBS.pop(session_key, None)
        return
    record_session_jobs(session_key, value)


def contract_jobs_on(provider_label: str | None, session_key: str) -> JobsStated:
    """Which background-jobs text a session's operating contract carries; False for none.

    Only a KAS session whose start stated jobs on, the whole gate included
    (``agent.agent_started_turns``, a kind of chat jobs are for or a run that reads its
    own, the engine floor and its ``initialize`` answer). A session not started yet, or
    started with jobs off, keeps the shipped contract; so does one that can start no job
    itself (:data:`MOVED_JOBS`).
    """
    from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS

    if provider_label != PROVIDER_LABEL_KAS or not session_key:
        return False
    stated = session_jobs_record(session_key)
    return False if stated is None or stated == MOVED_JOBS else stated
