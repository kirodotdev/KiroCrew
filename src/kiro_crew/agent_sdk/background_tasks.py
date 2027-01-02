"""One backend-neutral record of a chat's background tasks, fed by per-backend adapters.

A background task is work an agent started that keeps running after the turn that
started it stopped waiting for it: a KAS job (``_kiro/job/update``), a Claude Code
``run_in_background`` shell (``acp.raw_sdk_tasks``). Each adapter turns its backend's
frames into :class:`BackgroundTask` records here, keyed by the ACP session id, and the
dashboard lists them, follows them and offers only the actions a record's backend has
(:data:`BACKEND_ACTIONS`).

This module holds no I/O and imports nothing from the ACP layer: the KAS adapter
(``acp.kas_background_jobs``) and the Claude adapter (``acp.raw_sdk_tasks``) call in,
and the dashboard (``dashboard.background_tasks``) reads out. Every value an adapter
hands in is backend-authored, so text is folded to one printable line and redacted
here, once, before it is stored.

The store is per gateway process and bounded: at most :data:`MAX_TASKS_PER_SESSION`
records per session (the oldest ended one goes first, a running KAS job's never) and
:data:`MAX_SESSIONS` sessions (the one with nothing running and the oldest change first).

Contract: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import logging
import threading
import time
import unicodedata
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.background_job_contract import MOVED_JOBS, JobsStated
from kiro_crew.agent_sdk.pending_wakes import PendingNotice, PendingWakes
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.agent_sdk import background_job_moves

logger = logging.getLogger(__name__)

#: KAS's job client methods (JOBS.md).
METHOD_JOB_CANCEL = "_kiro/job/cancel"
METHOD_JOB_OUTPUT = "_kiro/job/output"
METHOD_JOB_MOVE = "_kiro/job/moveToBackground"
JOB_CLIENT_METHODS = (METHOD_JOB_CANCEL, METHOD_JOB_OUTPUT, METHOD_JOB_MOVE)
#: The note on a stopped job, whose id is this prefix and a random part.
METHOD_STEER = "_session/steer"
NOTE_ID_PREFIX = "notify-crew-stop-"
#: What a job call may send: the engine's job methods and that note.
JOB_CALL_METHODS = (*JOB_CLIENT_METHODS, METHOD_STEER)

BACKEND_KAS = "kas"
BACKEND_CLAUDE = "claude"
BACKEND_CODEX = "codex"

KIND_SHELL = "shell"
KIND_SUBAGENT = "subagent"
KIND_TOOL = "tool"
KINDS = frozenset({KIND_SHELL, KIND_SUBAGENT, KIND_TOOL})

STATUS_RUNNING = "running"
#: A Claude shell whose end Claude Code has not reported (yet).
STATUS_LAUNCHED = "launched"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_TIMED_OUT = "timed_out"
STATUS_OUTCOME_UNKNOWN = "outcome_unknown"
STATUS_DETACHED = "detached"
#: Claude Code's stopped / killed.
STATUS_STOPPED = "stopped"
STATUSES = frozenset(
    {
        STATUS_RUNNING,
        STATUS_LAUNCHED,
        STATUS_COMPLETED,
        STATUS_FAILED,
        STATUS_CANCELLED,
        STATUS_TIMED_OUT,
        STATUS_OUTCOME_UNKNOWN,
        STATUS_DETACHED,
        STATUS_STOPPED,
    }
)
LIVE_STATUSES = frozenset({STATUS_RUNNING, STATUS_LAUNCHED})

#: Who stopped a cancelled task. The first four are KAS's own words; the rest are Kiro
#: Crew's own: ``time_limit`` (``dashboard.background_job_limits``), ``run_deadline`` when
#: the run that waits for its jobs ended or reached any limit of its own
#: (``agent_sdk.background_settle.stop_running``).
STOP_REASONS = frozenset(
    {
        "user",
        "model",
        "session_close",
        "shutdown",
        "memory_watchdog",
        "trust_expired",
        "time_limit",
        "run_deadline",
    }
)
STOP_MEMORY_WATCHDOG = "memory_watchdog"
CREW_STOP_REASONS = frozenset({"memory_watchdog", "trust_expired", "time_limit", "run_deadline"})
STOP_TRUST_EXPIRED = "trust_expired"
STOP_TIME_LIMIT = "time_limit"
STOP_RUN_DEADLINE = "run_deadline"
STOP_SESSION_CLOSE = "session_close"


def runtime_tag(runtime: Any) -> str:
    """The name the store keeps for the engine process that runs a session.

    The runtime object's identity: its pid may already be gone when its death is
    announced (``runtime_death.subscribe``), and a respawn gives its sessions new ids.
    """
    return f"{id(runtime):x}"


@dataclass(frozen=True)
class BackendActions:
    """What a backend lets the dashboard do with its tasks."""

    cancel: bool = False
    move: bool = False
    output: bool = False

    def to_wire(self) -> dict[str, bool]:
        return {"cancel": self.cancel, "move": self.move, "output": self.output}


NO_ACTIONS = BackendActions()
#: Per backend. Codex has the adapter seam only (no signal yet), so no row and no action.
BACKEND_ACTIONS: dict[str, BackendActions] = {
    BACKEND_KAS: BackendActions(cancel=True, move=True, output=True),
    BACKEND_CLAUDE: NO_ACTIONS,
    BACKEND_CODEX: NO_ACTIONS,
}

MAX_TASKS_PER_SESSION = 100
MAX_SESSIONS = 512
DESCRIPTION_MAX = 200
NOTICE_MAX = 300
_ID_MAX = 256
#: A wake's reason from KAS's ``notification-rewake``: a job's end once its start was
#: taken for a job (:meth:`note_wake_start`), else a check-in.
WAKE_REASON_REWAKE = "rewake"
#: Queued job-wake origins kept per session. Past it the oldest origin is dropped and its
#: chat is told (``take_wake``).
_WAKES_MAX = 256
#: Job-wake frames kept per session. Each is read at once, so only a stalled reader
#: holds many; kept past the origins so a dropped frame never shifts which origin
#: a later turn takes.
_WAKE_FRAMES_MAX = 4 * _WAKES_MAX
#: The ``turn_end`` frames, and the drained wake ranges, a session keeps.
_WAKE_ENDS_MAX = 64
#: How long after a job ends its wake may still be on the way (:meth:`wake_may_follow`).
WAKE_GRACE_SECS = 30.0
#: How long a native Slack thread's unread wake holds its session from idle expiry
#: (:meth:`BackgroundTaskStore.busy_session_keys`). A thread a dashboard chat took over,
#: or one in review or off that gets no further message, may never read it.
WAKE_HOLD_SECS = 3600.0
#: The key prefix of a native Slack thread's own session (``constants.SLACK_NAMESPACE``).
_NATIVE_SLACK_PREFIX = "slack:"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def awake_now() -> float:
    """Now on a clock that stands still while the host sleeps (``platform_compat``)."""
    from kiro_crew import platform_compat

    return float(platform_compat.awake_now())


def one_line(value: Any, limit: int) -> str:
    """*value* as one printable, redacted line of at most *limit* characters, or ``""``.

    Control and format characters become spaces (so a newline or a bidi override
    cannot forge a row), runs of space collapse, credentials and exfiltration URLs
    are redacted, and only then is it cut: a cut taken first could sever a credential.
    """
    if not isinstance(value, str) or not value:
        return ""
    spaced = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in value)
    folded = " ".join(spaced.split())
    if not folded:
        return ""
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    return redact_exfiltration_urls_then_credentials(folded)[:limit]


def plain_id(value: Any) -> str | None:
    """A backend-authored id when it is a short printable string, else None."""
    if not isinstance(value, str) or not value or len(value) > _ID_MAX:
        return None
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zs", "Zl", "Zp") for ch in value):
        return None
    return value


def iso_time(value: Any) -> str | None:
    """A backend-authored ISO 8601 time, re-written in UTC, or None when it does not parse."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


#: Interrupted jobs kept across a gateway restart: per chat, and chats.
INTERRUPTED_PER_CHAT = 20
INTERRUPTED_CHATS = 256
_PERSISTED_FIELDS = (
    "id",
    "backend",
    "kind",
    "description",
    "started_at",
    "ended_at",
    "tool_call_id",
    "notice",
)


#: The saved file's entry for what its bounds left out; never a session key.
OMITTED_KEY = "~omitted"
_COUNT_MAX = 1_000_000


def _count_of(value: Any) -> int | None:
    """A saved count: a whole number from 0 to a million, else None."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _COUNT_MAX:
        return None
    return value


def _one_per_id(tasks: "list[BackgroundTask]") -> "list[BackgroundTask]":
    """*tasks* with one row per id: the last one, at its place, so newer wins."""
    by_id: dict[str, BackgroundTask] = {}
    for task in tasks:
        by_id.pop(task.id, None)
        by_id[task.id] = task
    return list(by_id.values())


def _persisted(task: "BackgroundTask") -> dict[str, Any]:
    return {name: getattr(task, name) for name in _PERSISTED_FIELDS}


def _restored(row: Any) -> "BackgroundTask | None":
    """A saved row back as an ``outcome_unknown`` task; None for a row that is not one."""
    if not isinstance(row, dict):
        return None
    task_id = plain_id(row.get("id"))
    backend = row.get("backend")
    kind = row.get("kind")
    if task_id is None or backend not in BACKEND_ACTIONS or kind not in KINDS:
        return None
    return BackgroundTask(
        id=task_id,
        backend=backend,
        kind=kind,
        description=one_line(row.get("description"), DESCRIPTION_MAX),
        status=STATUS_OUTCOME_UNKNOWN,
        started_at=iso_time(row.get("started_at")),
        ended_at=iso_time(row.get("ended_at")),
        tool_call_id=plain_id(row.get("tool_call_id")),
        notice=one_line(row.get("notice"), NOTICE_MAX) or None,
    )


@dataclass
class BackgroundTask:
    """One background task. Field meanings: the contract's record table."""

    id: str
    backend: str
    kind: str = KIND_SHELL
    description: str = ""
    status: str = STATUS_RUNNING
    stop_reason: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    tool_call_id: str | None = None
    notice: str | None = None
    updated_at: str = field(default_factory=_now_iso)
    #: Monotonic start, for picking the oldest running task; not on the wire.
    started_mono: float = field(default_factory=time.monotonic)
    #: Start on :func:`awake_now`, which a host sleep does not move: the run-time limit
    #: counts on it (``dashboard.background_job_limits``); not on the wire.
    started_awake: float = field(default_factory=awake_now)
    #: It moved to the background while a time-limited Trust grant was on, and stops when
    #: that grant ends; held by the chat whose YOLO a note or answered card named (``""``:
    #: the gateway's alone; None: no note). Neither is on the wire.
    under_timed_grant: bool = False
    timed_grant_holder: str | None = None
    #: Trust approves its call with no card (``dashboard.background_grant_end``). Not on the wire.
    trusted_call: bool = False
    #: The gateway-wide limits have judged it once (``first_running``); not on the wire.
    limits_seen: bool = False
    #: A stop Kiro Crew asked for failed; the memory relief asks no more. Not on the wire.
    stop_failed: bool = False
    #: When it was seen to end (``time.monotonic``), until KAS's notice of that end comes;
    #: 0.0 while none is to come. Not on the wire.
    untold_since: float = 0.0

    @property
    def live(self) -> bool:
        return self.status in LIVE_STATUSES

    def to_wire(self, slot: str) -> dict[str, Any]:
        actions = BACKEND_ACTIONS.get(self.backend, NO_ACTIONS)
        return {
            "id": self.id,
            "slot": slot,
            "backend": self.backend,
            "kind": self.kind,
            "description": self.description,
            # The dashboard shows a Claude ``running`` task as launched (its end may
            # never be reported), so ``launched`` stays a record-only state.
            "status": STATUS_RUNNING if self.status == STATUS_LAUNCHED else self.status,
            "stop_reason": self.stop_reason,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_ms": self.duration_ms,
            "exit_code": self.exit_code,
            "tool_call_id": self.tool_call_id,
            "can_cancel": actions.cancel and self.status == STATUS_RUNNING,
            "can_read_output": actions.output,
            "notice": self.notice,
            "updated_at": self.updated_at,
        }


#: Called with ``(session_id, task)`` after each change; must not raise.
Listener = Callable[[str, BackgroundTask], None]


@dataclass
class _Session:
    backend: str
    tasks: OrderedDict[str, BackgroundTask] = field(default_factory=OrderedDict)
    #: The Kiro Crew session key that owns this ACP session, once a chat bound it.
    session_key: str = ""
    #: Who reads this session's changes (the chat slot's broadcaster).
    listener: Listener | None = None
    #: The engine process that runs it, so its exit can end its jobs (``runtime_exited``).
    runtime_tag: str = ""
    touched: float = field(default_factory=time.monotonic)
    #: The job notices whose turn the engine has not started yet.
    pending: PendingWakes = field(default_factory=PendingWakes)
    #: The origin (``reason``, ``task_id``) of the wake turn the chat reads now or read last.
    wake: dict[str, Any] | None = None
    #: Wake turns the engine started that no chat turn has taken yet, oldest first, so
    #: two wakes queued close together each keep their own origin (``take_wake``).
    wakes: deque[dict[str, Any]] = field(default_factory=deque)
    #: When the newest of ``wakes`` was queued (monotonic): the unread hold's clock.
    wakes_queued_at: float = 0.0
    #: The thread moved to another chat: its unread wakes keep their origins (an
    #: unlink routes the thread back) but stop holding it idle, until one is queued.
    wake_hold_released: bool = False
    #: Oldest queued wakes dropped past ``_WAKES_MAX``: each takes no origin, so the
    #: ones after it keep their own (``take_wake``).
    wakes_dropped: int = 0
    #: Each ``turn_start`` frame taken as a job's wake, until its queue reads it or a
    #: prompt's turn takes it (``note_prompt_start``).
    wake_frames: list[object] = field(default_factory=list)
    #: The wake whose frames the reader receives now: its first chunk names the reason.
    wake_current: dict[str, Any] | None = None
    #: Every wake ever started on this session, read or not (:meth:`wakes_unread_since`).
    wake_starts: int = 0
    #: The part of ``wake_starts`` whose wake has not ended yet (no ``turn_end`` seen):
    #: its frames may still reach a typed turn's stream (:meth:`wake_mark`).
    wake_open: int = 0
    #: Each ``turn_end`` frame that ended wakes (a weak reference: the store keeps no
    #: payload), with the wakes it ended (``(lo, hi]`` of ``wake_starts``).
    wake_ends: list[tuple[Any, int, int]] = field(default_factory=list)
    #: Wakes (``(lo, hi]`` of ``wake_starts``) whose ``turn_end`` a pre-turn drain
    #: discarded: no frame of theirs reaches the turn that drain started.
    wakes_drained: list[tuple[int, int]] = field(default_factory=list)
    #: Which record this is: one made again after its eviction counts wakes from 0.
    generation: int = 0
    #: When a job last ended with no wake started since (monotonic), else 0.
    ended_awaiting_wake: float = 0.0
    #: A job's wake turn runs in the engine now, whoever reads it (or nobody yet): from
    #: its ``turn_start`` to its ``turn_end``, the engine's exit or the session's end.
    wake_running: bool = False
    #: Every job that may still run here comes from a turn the owner's own message opened
    #: (:meth:`BackgroundTaskStore.note_opener`). A session no owner opened yet reads False.
    owner_opened: bool = False
    #: The log said this session runs more KAS jobs than :data:`MAX_TASKS_PER_SESSION`.
    over_bound_logged: bool = False
    #: The prompt that goes on from a failed wake runs, or is about to (``slack.failed_wake``).
    wake_prompt: bool = False
    #: Its conversation is over (:meth:`BackgroundTaskStore.conversation_over`).
    over: bool = False

    def running(self) -> list[BackgroundTask]:
        return [t for t in self.tasks.values() if t.status == STATUS_RUNNING]

    def unattended(self) -> bool:
        """Whether a job's wake turn, or the prompt that goes on from a failed one, runs."""
        return self.wake_running or self.wake_prompt


def _goes_on(sess: _Session) -> bool:
    """Whether the chat's next session is told what *sess* leaves unread.

    Not once its conversation is over. Nor is a scheduled job's next run told of the last
    one: a run binds no listener, and the job's open tab, which binds one for each run, has
    the job's own ``cron:`` key.
    """
    return sess.listener is not None and not sess.over and not sess.session_key.startswith("cron:")


def _end_is_news(task: BackgroundTask) -> bool:
    """Whether *task*'s end is news to its chat: not when the model or a person stopped it,
    who know, nor when its session's close did (``dashboard.interrupted_job_turns``)."""
    return task.backend == BACKEND_KAS and (
        task.stop_reason is None or task.stop_reason in CREW_STOP_REASONS
    )


def _write_untold(session_id: str, sess: _Session) -> None:
    """*sess* ended: keep a notice of Kiro Crew's own of each job whose notice was still to
    come (``held_job_notices.note_untold``). KAS saves a notice before it sends it, and no
    frame of a closed session is read."""
    from kiro_crew.agent_sdk import held_job_notices  # it imports this module

    for task in sess.tasks.values():
        since, task.untold_since = task.untold_since, 0.0
        if since and time.monotonic() - since < WAKE_GRACE_SECS:
            held_job_notices.note_untold(session_id, task.id, task.status, task.description)


def _holds_wake(sess: _Session) -> bool:
    """Whether *sess* runs a job's wake turn now, holds one ended and not read yet, or
    (a native Slack thread's) awaits one a job ended for under :data:`WAKE_GRACE_SECS` ago."""
    ended = sess.ended_awaiting_wake
    return (
        sess.unattended()
        or bool(sess.wakes)
        or bool(
            ended
            and sess.session_key.startswith(_NATIVE_SLACK_PREFIX)
            and time.monotonic() - ended < WAKE_GRACE_SECS
        )
    )


def _holds_slack_wake_now(sess: _Session) -> bool:
    """Whether *sess*'s wake holds it from idle expiry: due (a job ended under
    :data:`WAKE_GRACE_SECS` ago and no wake started yet), running, or unread for under
    :data:`WAKE_HOLD_SECS` (past that, the session expires as it would on main)."""
    if sess.wake_running:
        return True
    ended = sess.ended_awaiting_wake
    if ended and time.monotonic() - ended < WAKE_GRACE_SECS:
        return True
    return (
        bool(sess.wakes)
        and not sess.wake_hold_released
        and time.monotonic() - sess.wakes_queued_at < WAKE_HOLD_SECS
    )


def _retire_wakes(sess: _Session) -> None:
    """*sess*'s engine or session is gone: none of its wakes runs or will be read."""
    sess.wake_running = False
    sess.wakes.clear()
    sess.wake_frames.clear()
    sess.wake_current = None
    sess.pending = PendingWakes()


def never_stops(_session_id: str, _tool_call_id: str) -> bool:
    """:attr:`BackgroundTaskStore.stops_at_once` while no limit is installed."""
    return False


class BackgroundTaskStore:
    """The gateway's background tasks, by ACP session id. Not thread-safe: event loop only."""

    def __init__(self) -> None:
        self._records: OrderedDict[str, _Session] = OrderedDict()
        #: The bound ones by chat (``background_tasks_fabric``); empty with the fabric off.
        self._by_chat: dict[str, tuple[_Session, ...]] = {}
        #: The last record's :attr:`_Session.generation`; 0 names no record.
        self._generation = 0
        #: A dropped record's (generation, wake starts), newest last, as many as
        #: :data:`MAX_SESSIONS`: a turn's mark still reads its count.
        self._dropped_wakes: OrderedDict[str, tuple[int, int]] = OrderedDict()
        #: Jobs a gateway stop interrupted, by Kiro Crew session key: the engine that
        #: ran them is gone, so no session of this process holds them
        #: (``restore_interrupted``).
        self._interrupted: OrderedDict[str, list[BackgroundTask]] = OrderedDict()
        #: Per chat in :attr:`_interrupted`, how many jobs the per-chat bound left
        #: out; and how many chats the chat bound left out (``interrupted_snapshot``).
        self._interrupted_omitted: dict[str, int] = {}
        self._interrupted_chats_omitted = 0
        #: Called after every change of any session (the gateway-wide limits).
        self._global: list[Listener] = []
        #: Called with the id of each session that ended with a job's end unread.
        self._unread: list[Callable[[str], None]] = []
        #: ``(session id, tool call id)`` -> whether Kiro Crew's own limits would stop the
        #: job that call moves to as it starts. Installed with the limits themselves
        #: (``dashboard.background_tasks``); with none, no job is stopped.
        self.stops_at_once: Callable[[str, str], bool] = never_stops
        #: Call and job ids a person moved to the background, when each running call began,
        #: and how many of those starts the bound dropped (``background_job_moves``).
        self.hand_moved: OrderedDict[str, background_job_moves.Move] = OrderedDict()
        self.calls_running: OrderedDict[str, float] = OrderedDict()
        self.calls_dropped = 0

    # ── writes, from adapters ──

    def upsert(
        self,
        session_id: str,
        backend: str,
        task_id: str,
        *,
        runtime_tag: str = "",
        **fields: Any,
    ) -> BackgroundTask | None:
        """Create or update one task with *fields*; the stored task, or None when refused.

        An ended task is never put back to running by a late frame of the same run:
        only a field that is not ``status`` changes it then. A ``status`` outside
        :data:`STATUSES` and a ``kind`` outside :data:`KINDS` are dropped.
        """
        if not session_id or not task_id:
            return None
        sess = self._session(session_id, backend)
        if runtime_tag:
            sess.runtime_tag = runtime_tag
        task = sess.tasks.get(task_id)
        changed = seen_first = task is None
        if task is None:
            task = BackgroundTask(id=task_id, backend=backend)
        status = fields.pop("status", None)
        resumed, was_live = fields.pop("resumed", False) is True, task.live
        if resumed and not task.live:
            # A resumed task's new run: the earlier run's end is not its own.
            task.ended_at = task.exit_code = task.duration_ms = None
            task.stop_reason = task.notice = None
            changed = True
        if status in STATUSES and status != task.status:
            if task.live or status not in LIVE_STATUSES or resumed:
                task.status = status
                changed = True
                if not task.live:
                    sess.ended_awaiting_wake = time.monotonic()
        kind = fields.pop("kind", None)
        if kind in KINDS and kind != task.kind:
            task.kind = kind
            changed = True
        for name, value in fields.items():
            if value is None or not hasattr(task, name) or getattr(task, name) == value:
                continue
            if name in ("stop_reason", "notice") and task.stop_reason in CREW_STOP_REASONS:
                # Kiro Crew's own stop, which KAS names ``user``: the record keeps why.
                continue
            setattr(task, name, value)
            changed = True
        if changed and not task.live and task.ended_at is None:
            # A backend that names no end time: the record's own, so the recent list keeps it.
            task.ended_at = _now_iso()
        if not changed:
            return task
        task.updated_at = _now_iso()
        if task_id not in sess.tasks:
            sess.tasks[task_id] = task
            self._trim(sess)
            self._settle_interrupted(sess.session_key, (task_id,))
        sess.touched = time.monotonic()
        self._records.move_to_end(session_id)
        self._notify(session_id, sess, task)
        if was_live and not task.live:
            if not seen_first and _end_is_news(task):
                task.untold_since = time.monotonic()
            self._trim(sess, keep=task_id)  # after the notify; its end's turn is still read
        return task

    def end_running(
        self,
        session_id: str,
        status: str,
        *,
        stop_reason: str | None = None,
        notice: str | None = None,
        task_ids: Iterable[str] | None = None,
    ) -> list[BackgroundTask]:
        """End *session_id*'s live tasks (or the named ones) with *status*; those ended."""
        sess = self._records.get(session_id)
        if sess is None:
            return []
        wanted = None if task_ids is None else set(task_ids)
        ended: list[BackgroundTask] = []
        for task in [t for t in sess.tasks.values() if t.live]:
            if wanted is not None and task.id not in wanted:
                continue
            task.status = status
            task.stop_reason = stop_reason
            if notice:
                task.notice = one_line(notice, NOTICE_MAX) or None
            task.ended_at = task.ended_at or _now_iso()
            task.updated_at = _now_iso()
            ended.append(task)
            self._notify(session_id, sess, task)
        if ended:
            self._trim(sess)
        return ended

    def sessions_of(self, runtime_tag: str) -> list[str]:
        """The sessions the engine *runtime_tag* served, by id."""
        if not runtime_tag:
            return []
        return [sid for sid, sess in self._records.items() if sess.runtime_tag == runtime_tag]

    def runtime_exited(self, runtime_tag: str, notice: str) -> dict[str, list[BackgroundTask]]:
        """Set every running task of the engine *runtime_tag* to ``outcome_unknown``; by
        session id, those ended. KAS records the end only at the session's next load, so
        without this the list would show them running."""
        out: dict[str, list[BackgroundTask]] = {}
        for session_id in self.sessions_of(runtime_tag):
            _retire_wakes(self._records[session_id])  # the engine that ran it is gone
            ended = self.end_running(session_id, STATUS_OUTCOME_UNKNOWN, notice=notice)
            if ended:
                out[session_id] = ended
        return out

    def mark_crew_stop(self, session_id: str, task_id: str, reason: str, notice: str) -> None:
        """Record that Kiro Crew is stopping *task_id* for *reason*, before it asks KAS."""
        task = self.get(session_id, task_id)
        if task is None or reason not in CREW_STOP_REASONS:
            return
        task.stop_reason = reason
        task.notice = one_line(notice, NOTICE_MAX) or None
        task.updated_at = _now_iso()
        sess = self._records[session_id]
        self._notify(session_id, sess, task)

    def first_running(self, session_id: str, task_id: str) -> bool:
        """True once per task, the first time it is seen running: when limits judge it."""
        task = self.get(session_id, task_id)
        if task is None or task.limits_seen or task.status != STATUS_RUNNING:
            return False
        task.limits_seen = True
        return True

    def clear_crew_stop(self, session_id: str, task_id: str) -> None:
        """Undo :meth:`mark_crew_stop` for a stop that did not happen. The memory relief
        does not ask a job still running again (``stop_failed``): the engine would refuse
        again, each time with two notice rows. The run-time limit still asks once. An ended
        job keeps its record."""
        task = self.get(session_id, task_id)
        if task is None or task.status != STATUS_RUNNING:
            return
        task.stop_reason = task.notice = None
        task.stop_failed = True
        task.updated_at = _now_iso()
        self._notify(session_id, self._records[session_id], task)

    def mark_under_timed_grant(
        self, sid: str, task_id: str, holder: str | None = None, *, trusted: bool = False
    ) -> None:
        task = self.get(sid, task_id)
        if task is not None:
            task.under_timed_grant = True
            task.trusted_call = trusted
            task.timed_grant_holder = task.timed_grant_holder if holder is None else holder

    def under_timed_grant(self) -> list[tuple[str, BackgroundTask]]:
        """Running tasks that moved to the background under a time-limited grant."""
        return [
            (sid, t)
            for sid, s in self._records.items()
            for t in s.running()
            if t.under_timed_grant and t.stop_reason is None
        ]

    def note_wake_notification(
        self,
        session_id: str,
        task_id: str,
        *,
        check_in: bool = False,
        notice_id: str | None = None,
        held: bool = False,
    ) -> bool:
        """A job's notification, its end or a *check_in* on it, reached *session_id*: whether
        a wake to come names it. *held*: KAS holds it for the running turn. Not for a job the
        model stopped (``job_cancel``): KAS starts no wake for it. Nor for one the record has
        no room for (:meth:`PendingWakes.add`): the wake that tells of it does not name it."""
        task = self.get(session_id, task_id)
        if task is not None and task.stop_reason == "model":
            return False
        return self._session(session_id, "").pending.add(
            notice_id or task_id, PendingNotice(task_id, check_in=check_in, held=held)
        )

    def note_end_told(self, session_id: str, task_id: str) -> None:
        """KAS's notice of *task_id*'s end came (:attr:`BackgroundTask.untold_since`)."""
        task = self.get(session_id, task_id)
        if task is not None:
            task.untold_since = 0.0

    def pending_wakes(self, session_id: str) -> PendingWakes:
        """*session_id*'s notices whose turn has not started. A session no job was seen
        on gets an empty record that is not kept: KAS reports a job before its notices."""
        sess = self._records.get(session_id)
        return PendingWakes() if sess is None else sess.pending

    def wake_may_follow(self, session_id: str) -> bool:
        """Whether a job's wake may still reach *session_id*: a job ended under
        :data:`WAKE_GRACE_SECS` ago, its end notification included, and no wake started."""
        sess = self._records.get(session_id)
        if sess is None:
            return False
        ended = sess.ended_awaiting_wake
        return bool(ended) and time.monotonic() - ended < WAKE_GRACE_SECS

    def note_wake_start(self, session_id: str, frame: object = None) -> bool:
        """An engine-started ``turn_start`` *frame* reached *session_id*: a job's wake?

        Only while a job's notification waits for its turn (``agent_sdk.pending_wakes``).
        Any other, such as a Kiro Workflows step's, stays unread (:meth:`is_job_wake`).
        Its reason comes with its first chunk.
        """
        sess = self._records.get(session_id)
        told = sess.pending.note_turn_start(prompt=False) if sess is not None else []
        if sess is None or not told:
            return False
        if told[0].check_in:
            # KAS names its check-in turns ``job-end-wake`` too, so the mark says what
            # the turn is (:meth:`wake_check_in`, :meth:`note_wake_reason`), and it names
            # no job: the job, still running, has not ended.
            sess.wake_current = {"reason": None, "task_id": None, "check_in": True}
        else:
            ended = [n.job_id for n in told if not n.check_in]
            sess.wake_current = {"reason": None, "task_id": ended[0], "ended": ended}
        self._queue_wake(sess, sess.wake_current)
        sess.wake_starts += 1
        sess.wake_open += 1
        sess.ended_awaiting_wake = 0.0
        if frame is not None:
            sess.wake_frames.append(frame)
            if len(sess.wake_frames) > _WAKE_FRAMES_MAX:
                del sess.wake_frames[0]  # unread that long: its turn stays unread
        return True

    def note_wake_running(self, session_id: str, running: bool) -> None:
        """A job's wake turn on *session_id* started (*running*) or ended."""
        sess = self._records.get(session_id)
        if sess is not None:
            sess.wake_running = running

    def note_wake_prompt(self, session_id: str, running: bool) -> None:
        """The prompt that goes on from *session_id*'s failed wake opens (*running*) or ended."""
        sess = self._records.get(session_id)
        if sess is not None:
            sess.wake_prompt = running

    def unattended_wake_keys(self) -> frozenset[str]:
        """The native Slack session keys a job's wake turn, or the prompt that goes on
        from a failed one, runs on now, unattended.

        Only a native Slack thread's own key (``slack:<thread ts>``): a dashboard chat's
        job-end turn keeps main's rules. Read by the owner-data gate
        (``dashboard.shared_turn``).
        """
        return frozenset(
            sess.session_key
            for sess in list(self._records.values())
            if sess.unattended() and sess.session_key.startswith(_NATIVE_SLACK_PREFIX)
        )

    def note_opener(self, session_key: str, *, owner: bool) -> None:
        """A person's message opens a turn on *session_key*, or enters its running one.

        Anyone but the owner (*owner* False) marks it: a job that turn starts is not the
        owner's. The owner's message ends the mark only once no job is left whose turn is
        still to come, since the jobs from then on are the owner's. As a dashboard chat's
        ``end_outside_mark``. In memory: no job outlives the engine that runs it.
        """
        for sess in list(self._records.values()):
            if sess.session_key != session_key:
                continue
            if not owner:
                sess.owner_opened = False
            elif not (sess.running() or _holds_wake(sess) or sess.pending.waiting):
                sess.owner_opened = True

    def owner_opened(self, session_id: str) -> bool:
        """Whether every job that may still run on *session_id* is the owner's own turns'."""
        sess = self._records.get(session_id)
        return sess is not None and sess.owner_opened

    def holds_job_wake(self, session_id: str, frame: object) -> bool:
        """Whether *frame* is a job's wake :meth:`is_job_wake` has not taken yet."""
        sess = self._records.get(session_id)
        return sess is not None and any(taken is frame for taken in sess.wake_frames)

    def is_job_wake(self, session_id: str, frame: object) -> bool:
        """Whether :meth:`note_wake_start` took *frame* as a job's wake (once per frame)."""
        sess = self._records.get(session_id)
        if sess is None:
            return False
        for n, taken in enumerate(sess.wake_frames):
            if taken is frame:
                del sess.wake_frames[n]
                return True
        return False

    def note_wake_reason(self, session_id: str, reason: str) -> None:
        """The receiving wake turn's reason (``job_end`` / ``check_in``), from its first chunk.

        A wake no start frame showed (a check-in) is counted here, and so is every
        later chunk that names a reason (a second check-in, or more of this one): a
        typed turn whose stream reads one asks nobody. A drain takes no wake back:
        the rest of that turn may still reach the typed turn's stream.
        """
        sess = self._records.get(session_id)
        if sess is None:
            return
        wake = sess.wake_current
        if wake is None:
            # A wake turn whose start no frame showed (a check-in): counted as one.
            wake = sess.wake_current = {"reason": None, "task_id": None}
            self._queue_wake(sess, wake)
            sess.wake_starts += 1
            sess.wake_open += 1
        elif wake.get("reason") is not None:
            sess.wake_starts += 1
            sess.wake_open += 1
        if wake.get("reason") is None:
            if reason == WAKE_REASON_REWAKE:
                reason = "job_end" if wake.get("task_id") else "check_in"
            wake["reason"] = "check_in" if wake.get("check_in") is True else reason
            if wake["reason"] != "job_end":
                wake["task_id"] = None

    def note_prompt_start(self, session_id: str) -> None:
        """A prompt's turn started on *session_id*: it reads every queued wake as its own."""
        sess = self._records.get(session_id)
        if sess is not None:
            sess.pending.note_turn_start(prompt=True)
            sess.wakes.clear()
            sess.wakes_dropped = 0
            sess.wake_current = None
            sess.wake_open = 0
            sess.wake_frames.clear()

    def note_turn_end(self, session_id: str, frame: object = None) -> None:
        """A ``turn_end`` *frame* reached *session_id*: the wake the reader received has ended.

        Every frame of it is then in the queue or read, so a typed turn that will not
        be handed it reads none of it (:meth:`wake_mark` with *ended_taken*), and one
        whose pre-turn drain discards *frame* reads none of it either
        (:meth:`note_drained`).
        """
        sess = self._records.get(session_id)
        if sess is not None and sess.wake_current is not None:
            if frame is not None and sess.wake_open:
                try:
                    ref = weakref.ref(frame)
                except TypeError:
                    ref = None  # not referable: its wake stays counted
                if ref is not None:
                    sess.wake_ends = [e for e in sess.wake_ends if e[0]() is not None]
                    sess.wake_ends.append(
                        (ref, sess.wake_starts - sess.wake_open, sess.wake_starts)
                    )
                    del sess.wake_ends[:-_WAKE_ENDS_MAX]
            sess.wake_current = None
            sess.wake_open = 0

    def note_drained(self, session_id: str, frames: list[object]) -> None:
        """A pre-turn drain on *session_id* discarded *frames*, which no turn reads.

        A wake whose ``turn_end`` is among them had every frame before it in the
        queue the drain emptied, so none of it reaches the turn starting now: it no
        longer counts as unread (:meth:`wakes_unread_since`). A wake whose end is not
        among them (still open, or handed over) still counts.
        """
        sess = self._records.get(session_id)
        if sess is None or not sess.wake_ends or not frames:
            return
        kept = []
        for entry in sess.wake_ends:
            live = entry[0]()
            if live is not None and any(live is f for f in frames):
                sess.wakes_drained.append((entry[1], entry[2]))
            elif live is not None:
                kept.append(entry)
        sess.wake_ends = kept
        del sess.wakes_drained[:-_WAKE_ENDS_MAX]

    def wake_mark(self, session_id: str, *, ended_taken: bool = False) -> tuple[int, int]:
        """(record, wakes taken) on *session_id*: the wakes a chat turn already took.

        A typed turn records it before its prompt; a wake still queued then, or
        started after, is one its stream may read (:meth:`wakes_unread_since`).
        ``(0, <the last record's generation>)`` when the session has no record now:
        a record of it made later has a higher one.

        *ended_taken*: the turn will not be handed a pending agent turn, so the
        pre-turn drain discards every frame of a wake that already ended; only a
        wake still open can reach its stream.
        """
        sess = self._records.get(session_id)
        if sess is None:
            return (0, self._generation)
        unread = len(sess.wakes) + sess.wakes_dropped
        if ended_taken:
            # Of the wakes no turn took, only the one still open stays unread.
            unread = min(unread, sess.wake_open)
        return (sess.generation, sess.wake_starts - unread)

    def wakes_unread_since(self, session_id: str, mark: tuple[int, int]) -> bool:
        """Whether a wake started on *session_id* that no turn took before *mark*.

        A record dropped since *mark* was taken (``_trim_sessions``) is read from
        the count it left; one whose count is gone too counts as one, so the turn
        keeps asking nobody. A record made again counts its own wakes.
        """
        generation, taken = mark
        sess = self._records.get(session_id)
        if sess is not None and sess.generation == generation:
            return self._undrained_since(sess, taken)
        if sess is not None and sess.wake_starts > 0:
            # A wake started on the record made since: every one of its wakes counts.
            return self._undrained_since(sess, 0)
        dropped = self._dropped_wakes.get(session_id)
        if generation == 0:
            # No record at the mark: only a record made after it, since dropped, counts.
            return dropped is not None and dropped[0] > taken and dropped[1] > 0
        if dropped is None or dropped[0] != generation:
            return True  # its count is gone: unknown
        return dropped[1] > taken

    @staticmethod
    def _undrained_since(sess: _Session, taken: int) -> bool:
        """Whether a wake *sess* counted after its first *taken* is one no drain discarded."""
        drained = [r for r in sess.wakes_drained if r[1] > taken]
        return any(
            not any(lo < n <= hi for lo, hi in drained)
            for n in range(taken + 1, sess.wake_starts + 1)
        )

    def take_wake(self, session_id: str) -> bool:
        """The chat starts reading *session_id*'s oldest queued wake: it is the one shown.

        The jobs it tells of are told (``held_job_notices.note_taken``). The entry is
        shared with the reader, so a reason that arrives after this still
        lands on it. None queued (a wake whose start was never seen) shows no origin.
        True when this wake's origin was dropped past ``_WAKES_MAX``: the chat says so.
        """
        from kiro_crew.agent_sdk import held_job_notices  # it imports this module

        sess = self._records.get(session_id)
        if sess is None:
            return False
        if sess.wakes_dropped:
            sess.wakes_dropped -= 1
            sess.wake = None
            return True
        if sess.wakes:
            sess.wake = sess.wakes.popleft()
            held_job_notices.note_taken(session_id, sess.wake.get("ended") or ())
        else:
            # A wake turn whose start no frame showed yet: counted and taken now, and
            # its reason lands on this entry (:meth:`note_wake_reason`), shown as none.
            sess.wake, sess.wake_current = None, {"reason": None, "task_id": None}
            sess.wake_starts += 1
            sess.wake_open += 1
        return False

    def release_wake_hold(self, session_id: str) -> None:
        """No reader takes *session_id*'s queued wakes now: they stop holding it idle.

        Their origins stay, for a reader the thread routes back to. A wake turn still
        running keeps ``wake_running`` (the owner-data gate reads it) until its
        ``turn_end``.
        """
        sess = self._records.get(session_id)
        if sess is not None:
            sess.wake_hold_released = True

    @staticmethod
    def _queue_wake(sess: _Session, wake: dict[str, Any]) -> None:
        sess.wakes.append(wake)
        sess.wakes_queued_at = time.monotonic()
        sess.wake_hold_released = False
        if len(sess.wakes) > _WAKES_MAX:
            sess.wakes.popleft()
            sess.wakes_dropped += 1

    def wake_task_id(self, session_id: str) -> str | None:
        """The job whose end started the wake turn *session_id*'s chat reads now, if known."""
        sess = self._records.get(session_id)
        wake = None if sess is None else sess.wake
        return wake.get("task_id") if isinstance(wake, dict) else None

    def wake_ended_ids(self, session_id: str) -> list[str]:
        """Every job whose end the wake turn *session_id* reads now tells of."""
        sess = self._records.get(session_id)
        return list(sess.wake.get("ended") or ()) if sess is not None and sess.wake else []

    def wake_origin(self, session_id: str) -> dict[str, Any] | None:
        """``{"reason", "task_id"}`` of the wake turn *session_id*'s chat reads or read last."""
        sess = self._records.get(session_id)
        wake = None if sess is None else sess.wake
        if wake is None:
            return None
        # A check-in is known from its notification, before (or without) a chunk.
        reason = "check_in" if wake.get("check_in") is True else wake.get("reason")
        if reason is None:
            return None
        return {"reason": reason, "task_id": wake.get("task_id")}

    def wake_check_in(self, session_id: str) -> bool:
        """Whether the wake turn *session_id*'s chat reads now is a check-in on a running
        job, known from its notification before any chunk names a reason."""
        sess = self._records.get(session_id)
        return (
            sess is not None and isinstance(sess.wake, dict) and sess.wake.get("check_in") is True
        )

    def forget(self, session_id: str) -> bool:
        """Drop *session_id*'s tasks (its session was replaced); whether it had any."""
        return self._drop(session_id) is not None

    # ── binding, from the dashboard ──

    def bind(self, session_id: str, session_key: str, listener: Listener | None) -> None:
        """Have *listener* hear *session_id*'s changes, owned by Kiro Crew session *session_key*.

        What no turn of the chat's session before this one read is owed to this one's
        prompts (``held_job_notices.move``), when the chat goes on (:func:`_goes_on`).
        """
        from kiro_crew.agent_sdk import held_job_notices  # it imports this module

        if not session_id:
            return
        sess = self._records.get(session_id)
        if sess is None:
            if listener is None:
                return
            sess = self._session(session_id, "")
        if runtime_fabric_on():
            from kiro_crew.agent_sdk import background_tasks_fabric  # noqa: PLC0415 -- on only

            background_tasks_fabric.move(self._by_chat, sess, session_key)
        sess.session_key = session_key
        sess.listener = listener
        sess.over = False
        if session_key:
            for other_id, other in list(self._records.items()):
                if other is not sess and other.session_key == session_key:
                    # The key's session was replaced: the old one runs no turn now,
                    # and no reader will take its unread wakes (the idle hold reads them).
                    _retire_wakes(other)
                    if _goes_on(sess) and _goes_on(other):
                        _write_untold(other_id, other)
                        held_job_notices.move(other_id, session_id)
        self._settle_interrupted(session_key, sess.tasks)

    def session_keys(self) -> frozenset[str]:
        """Every Kiro Crew session key a session here is bound to."""
        return frozenset(s.session_key for s in list(self._records.values()) if s.session_key)

    def conversation_over(self, session_key: str) -> None:
        """The conversation of *session_key* is over: deleted, started afresh or cut by an edit.

        The key's next session starts another one, so it is told nothing the sessions here
        left unread, nor what their end still adds (:meth:`bind`, :meth:`owe_unread`).
        """
        from kiro_crew.agent_sdk import held_job_notices  # it imports this module

        for session_id, sess in list(self._records.items()):
            if session_key and sess.session_key == session_key:
                sess.over = True
                held_job_notices.forget(session_id)

    def is_over(self, session_id: str) -> bool:
        """Whether the conversation *session_id* ran is over (:meth:`conversation_over`)."""
        sess = self._records.get(session_id)
        return sess is not None and sess.over

    def owe_unread(self, session_id: str) -> bool:
        """*session_id* ended: what no turn of it read is owed to its chat's next prompt, when
        the chat goes on. Whether a job's end is among it (``held_job_notices.owe_unread``).
        """
        from kiro_crew.agent_sdk import held_job_notices  # it imports this module

        sess = self._records.get(session_id)
        return (sess is None or _goes_on(sess)) and held_job_notices.owe_unread(session_id)

    def session_closed(self, session_id: str) -> None:
        """*session_id* ended, with its engine or on one that lives on for other sessions.

        What no turn of it read is owed (:meth:`owe_unread`), and when a job's end is among
        it, each listener of :meth:`add_unread_listener` hears the session id.
        """
        sess = self._records.get(session_id)
        if sess is not None and _goes_on(sess):
            _write_untold(session_id, sess)
        if not self.owe_unread(session_id):
            return
        for listener in list(self._unread):
            try:
                listener(session_id)
            except Exception:  # noqa: BLE001 -- a listener must not stop the session's end
                logger.warning("background task unread listener failed", exc_info=True)

    def _settle_interrupted(self, session_key: str, task_ids: Any) -> None:
        """Drop from *session_key*'s interrupted rows each job a live session of it holds.

        That session's own row tells how the job ended now, and keeps telling it
        after the session is forgotten: the restored row does not come back.
        """
        rows = self._interrupted.get(session_key) if session_key else None
        if not rows:
            return
        kept = [t for t in rows if t.id not in task_ids]
        if kept:
            self._interrupted[session_key] = kept
        else:
            del self._interrupted[session_key]

    def watched(self) -> bool:
        """Whether a gateway-wide listener (Kiro Crew's own job limits) is installed."""
        return bool(self._global)

    def add_global_listener(self, listener: Listener) -> Callable[[], None]:
        """Hear every change of every session; the returned call stops it."""
        self._global.append(listener)

        def remove() -> None:
            if listener in self._global:
                self._global.remove(listener)

        return remove

    def add_unread_listener(self, listener: Callable[[str], None]) -> Callable[[], None]:
        """Hear each session that ended with a job's end unread (:meth:`session_closed`); the
        returned call stops it."""
        self._unread.append(listener)

        def remove() -> None:
            if listener in self._unread:
                self._unread.remove(listener)

        return remove

    # ── reads ──

    def tasks(self, session_id: str) -> list[BackgroundTask]:
        """*session_id*'s tasks, newest start first."""
        sess = self._records.get(session_id)
        if sess is None:
            return []
        return sorted(sess.tasks.values(), key=lambda t: t.started_mono, reverse=True)

    def get(self, session_id: str, task_id: str) -> BackgroundTask | None:
        sess = self._records.get(session_id)
        return None if sess is None else sess.tasks.get(task_id)

    def running(self, session_id: str) -> list[BackgroundTask]:
        sess = self._records.get(session_id)
        return [] if sess is None else sess.running()

    def busy_session_keys(self) -> frozenset[str]:
        """The Kiro Crew session keys whose session has a running task: the idle hold.

        A native Slack thread whose job's wake turn runs, or ended and is not read yet
        (its origin still queued, ``take_wake``), is held too: its reply is still to be
        read there (``slack.wake_turns``). An unread one holds it for
        :data:`WAKE_HOLD_SECS` at most.
        """
        return frozenset(
            s.session_key
            for s in list(self._records.values())
            if s.session_key
            and (
                s.running()
                or (s.session_key.startswith(_NATIVE_SLACK_PREFIX) and _holds_slack_wake_now(s))
            )
        )

    def running_for_key(self, session_key: str) -> int:
        """Running KAS jobs of the Kiro Crew session *session_key*, either dashboard spelling.

        The work ledger names a session ``chat-1`` and a slot binds it as
        ``dashboard:chat-1``, so both are folded (``session_ledger.ledger_key``). Only
        KAS jobs count: a job's end starts the turn that reports on it.
        """
        from kiro_crew.session_ledger_layout import ledger_key

        want = ledger_key(session_key)
        if not want:
            return 0
        if runtime_fabric_on():
            from kiro_crew.agent_sdk import background_tasks_fabric  # noqa: PLC0415 -- on only

            return background_tasks_fabric.running(self._by_chat, want)
        return sum(
            1
            for s in list(self._records.values())
            if s.session_key and ledger_key(s.session_key) == want
            for t in s.running()
            if t.backend == BACKEND_KAS
        )

    def live_session_ids(self) -> frozenset[str]:
        """The sessions with a task not yet ended: running, or Claude's ``launched``."""
        return frozenset(
            sid for sid, s in self._records.items() if any(t.live for t in s.tasks.values())
        )

    def live_session_keys(self) -> frozenset[str]:
        """:meth:`live_session_ids` by session key, and those a job's wake runs in or may reach."""
        live = self.live_session_ids()
        return frozenset(
            s.session_key
            for sid, s in self._records.items()
            if sid in live or s.unattended() or self.wake_may_follow(sid)
        )

    def interrupted(self, session_key: str) -> list[BackgroundTask]:
        """The jobs of the chat *session_key* that an earlier gateway stop interrupted."""
        return list(self._interrupted.get(session_key, ()))

    def interrupted_snapshot(self) -> dict[str, Any]:
        """By session key, every interrupted job to keep across a gateway restart.

        The ones restored at start, and every ``outcome_unknown`` task of a session a
        chat owns; newest last, at most :data:`INTERRUPTED_PER_CHAT` per chat.
        """
        live: dict[str, list[BackgroundTask]] = {}
        for sess in self._records.values():
            if sess.session_key:
                live.setdefault(sess.session_key, []).extend(sess.tasks.values())
        out: dict[str, list[BackgroundTask]] = {}
        for key, rows in self._interrupted.items():
            # A job its chat's session loaded again is that session's now, ended or not.
            seen = {t.id for t in live.get(key, ())}
            out[key] = [t for t in rows if t.id not in seen]
        for key, tasks in live.items():
            ended = [t for t in tasks if t.status == STATUS_OUTCOME_UNKNOWN]
            out[key] = _one_per_id(out.get(key, []) + ended)
        # Only chats that hold a row count against the bound.
        chats = [(key, rows) for key, rows in out.items() if rows]
        kept = chats[-INTERRUPTED_CHATS:]
        saved: dict[str, Any] = {
            key: [_persisted(t) for t in rows[-INTERRUPTED_PER_CHAT:]] for key, rows in kept
        }
        # What the bounds left out is counted, so the list can say so.
        omitted = {
            key: n
            for key, rows in kept
            if (
                n := self._interrupted_omitted.get(key, 0)
                + max(0, len(rows) - INTERRUPTED_PER_CHAT)
            )
        }
        chats_left_out = self._interrupted_chats_omitted + len(chats) - len(kept)
        if omitted or chats_left_out:
            saved[OMITTED_KEY] = {"chats": omitted, "dropped_chats": chats_left_out}
        return saved

    def interrupted_omitted(self, session_key: str) -> int:
        """How many of *session_key*'s interrupted jobs the kept bound left out."""
        return self._interrupted_omitted.get(session_key, 0)

    def restore_interrupted(self, saved: Any) -> int:
        """Load what :meth:`interrupted_snapshot` saved; how many rows. Bad rows drop."""
        if not isinstance(saved, dict):
            return 0
        left_out = saved.get(OMITTED_KEY)
        counts = left_out.get("chats") if isinstance(left_out, dict) else None
        chats = [
            (key, rows)
            for key, rows in saved.items()
            if isinstance(key, str) and key and key != OMITTED_KEY and isinstance(rows, list)
        ]
        dropped = left_out.get("dropped_chats") if isinstance(left_out, dict) else 0
        self._interrupted_chats_omitted = (_count_of(dropped) or 0) + max(
            0, len(chats) - INTERRUPTED_CHATS
        )
        count = 0
        for key, rows in chats[-INTERRUPTED_CHATS:]:
            kept = _one_per_id(
                [t for t in (_restored(r) for r in rows[-INTERRUPTED_PER_CHAT:]) if t]
            )
            # A job a live session of the chat already holds is that session's.
            held = {tid for s in self._records.values() if s.session_key == key for tid in s.tasks}
            kept = [t for t in kept if t.id not in held]
            n = (_count_of(counts.get(key)) if isinstance(counts, dict) else None) or 0
            n += max(0, len(rows) - INTERRUPTED_PER_CHAT)
            if kept:
                self._interrupted[key] = kept
                count += len(kept)
                if n:
                    self._interrupted_omitted[key] = n
        return count

    def busy_session_ids(self) -> frozenset[str]:
        return frozenset(sid for sid, s in self._records.items() if s.running())

    def session_key_of(self, session_id: str) -> str:
        sess = self._records.get(session_id)
        return "" if sess is None else sess.session_key

    # ── internals ──

    def _session(self, session_id: str, backend: str) -> _Session:
        sess = self._records.get(session_id)
        if sess is None:
            self._generation += 1
            sess = _Session(backend=backend, generation=self._generation)
            self._records[session_id] = sess
            self._trim_sessions(keep=session_id)
        elif backend and not sess.backend:
            sess.backend = backend
        return sess

    def _trim(self, sess: _Session, keep: str = "") -> None:
        rows = sess.tasks
        while len(rows) > MAX_TASKS_PER_SESSION:
            # Ended rows bar *keep* go first, then live non-KAS ones: a KAS row times its job.
            victim = next((k for k, t in rows.items() if not t.live and k != keep), None) or next(
                (k for k, t in rows.items() if t.backend != BACKEND_KAS), None
            )
            if victim is None:
                if not sess.over_bound_logged:
                    sess.over_bound_logged = True
                    logger.warning("background tasks: over %d jobs run in one chat", len(rows) - 1)
                return
            if rows[victim].live:
                logger.info("background tasks: dropped live task %s past the bound", victim)
            del rows[victim]

    def _trim_sessions(self, *, keep: str = "") -> None:
        while len(self._records) > MAX_SESSIONS:
            # *keep*, the record just created, is never the one evicted. Then, in order:
            # an idle record; one whose ended wake is unread (only its idle hold goes,
            # as on main); one with a running job; the oldest. A session whose wake
            # turn runs goes last: the owner-data gate reads that turn's mark from it
            # (``unattended_wake_keys``).
            others = [(k, s) for k, s in self._records.items() if k != keep]
            if not others:
                return
            victim = next(
                (k for k, s in others if not s.running() and not _holds_wake(s)),
                None,
            )
            if victim is None:
                victim = next(
                    (k for k, s in others if not s.running() and not s.unattended()), None
                )
            if victim is None:
                victim = next((k for k, s in others if not s.unattended()), others[0][0])
            if jobs := len(self._records[victim].running()):
                logger.warning("background tasks: dropped a session with %d running jobs", jobs)
            self._drop(victim)

    def _drop(self, session_id: str) -> _Session | None:
        """Drop *session_id*'s record, keeping its wake count (:meth:`wakes_unread_since`)."""
        sess = self._records.pop(session_id, None)
        if sess is not None and runtime_fabric_on():
            from kiro_crew.agent_sdk import background_tasks_fabric  # noqa: PLC0415 -- on only

            background_tasks_fabric.move(self._by_chat, sess, "")
        if sess is not None:
            self._dropped_wakes[session_id] = (sess.generation, sess.wake_starts)
            self._dropped_wakes.move_to_end(session_id)
            while len(self._dropped_wakes) > MAX_SESSIONS:
                self._dropped_wakes.popitem(last=False)
        return sess

    def _notify(self, session_id: str, sess: _Session, task: BackgroundTask) -> None:
        snapshot = replace(task)
        for listener in (sess.listener, *self._global):
            if listener is None:
                continue
            try:
                listener(session_id, snapshot)
            except Exception:  # noqa: BLE001 -- a listener must not cost the adapter its frame
                logger.debug("background task listener failed", exc_info=True)


#: The gateway's one store.
STORE = BackgroundTaskStore()


def _session_client(provider: Any) -> Any:
    """The session provider that holds *provider*'s session handle, or None.

    A chat's ``AcpProvider`` keeps it on ``_client``; a ``spawn_run`` sub-agent on its
    parent's shared runtime runs on a bare ``AcpSessionProvider``
    (``subagent_manager.run_start``), which is that session provider itself.
    """
    from kiro_crew.acp.session_provider import AcpSessionProvider

    if isinstance(provider, AcpSessionProvider):
        return provider
    return getattr(provider, "_client", None)


def provider_session(provider: Any) -> tuple[str, str]:
    """``(ACP session id, backend id)`` of a chat's or a shared sub-agent session's
    provider; ``("", "")`` for any other."""
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider

    if not isinstance(provider, (AcpProvider, AcpSessionProvider)):
        return "", ""
    client = _session_client(provider)
    try:
        session_id = provider.session_id
    except Exception:  # noqa: BLE001 -- no client yet
        session_id = ""
    return str(session_id or ""), str(getattr(client, "backend", "") or "")


def provider_running_jobs(provider: Any) -> int:
    """Running KAS jobs of *provider*'s live session: what ending that session stops.

    Read by session id, so a job a retired session of the same chat left in the
    store is not counted. Synchronous, so a caller can read it in a lock hold.
    """
    session_id, _backend = provider_session(provider)
    if not session_id:
        return 0
    return sum(1 for t in STORE.running(session_id) if t.backend == BACKEND_KAS)


def provider_jobs_held(provider: Any) -> bool:
    """Whether *provider*'s live session runs a background job or holds or awaits its wake.

    A wake is awaited from a job's end until it starts, at most ``WAKE_GRACE_SECS``:
    a job whose wake never comes stops holding the session then. A turn the agent
    started and nobody read yet (``agent_turn_pending``) holds it too. What ending
    that session would lose. Unknown reads as held. Never raises; synchronous, so a
    caller can read it in a lock hold.
    """
    if provider is None:
        return False
    try:
        session_id = provider_session(provider)[0]
        if session_id and (STORE.running(session_id) or STORE.wake_may_follow(session_id)):
            return True
    except Exception:  # noqa: BLE001 -- unknown: the session stays, as a busy one does
        return True
    probe = getattr(provider, "agent_turn_pending", None)
    try:
        return callable(probe) and probe() is True
    except Exception:  # noqa: BLE001 -- unknown: no pending turn, as the runner reads it
        logger.debug("agent_turn_pending probe failed", exc_info=True)
        return False


class JobCallError(Exception):
    """A job client method the engine refused or did not answer in time.

    *message* is redacted and safe to show; *timed_out* says the engine did not answer;
    *refused* says the engine itself answered with an error (``host_refused``), not a
    lost connection or a dead runtime, where it may still have acted.
    """

    def __init__(self, message: str, *, timed_out: bool = False, refused: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.timed_out = timed_out
        self.refused = refused


async def provider_job_call(
    provider: Any, method: str, params: dict[str, Any], timeout: float
) -> dict[str, Any] | None:
    """One KAS job client method on *provider*'s session; None when it has none.

    Raises :class:`JobCallError` for an error answer or a timeout.
    """
    from kiro_crew.acp.session_handle_runtime_contract import (
        AcpRequestTimeout,
        AcpRuntimeError,
        host_refused,
    )
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.agent_sdk import background_job_moves

    call = getattr(provider, "kas_job_call", None)
    if call is None or method not in JOB_CALL_METHODS:
        return None
    moving = method == METHOD_JOB_MOVE
    move = background_job_moves.asking(STORE, params.get("toolCallId")) if moving else None
    result: Any = None
    refused = False
    try:
        result = await call(method, params, timeout)
    except (AcpRuntimeError, AcpError) as exc:
        # The session provider re-raises a runtime error as ``AcpError``; the timeout
        # it came from is then its cause.
        timed_out = isinstance(exc, AcpRequestTimeout) or isinstance(
            exc.__cause__, AcpRequestTimeout
        )
        if timed_out:
            raise JobCallError("The engine did not answer in time.", timed_out=True) from exc
        refused = host_refused(exc) or host_refused(exc.__cause__)
        message = one_line(str(exc), NOTICE_MAX) or "The engine refused it."
        raise JobCallError(message, refused=refused) from exc
    finally:
        if moving:
            background_job_moves.answered(
                STORE, params.get("toolCallId"), move, result, refused=refused
            )
    return result if isinstance(result, dict) else None


def provider_jobs_on(provider: Any) -> bool:
    """Whether *provider*'s session started with background jobs on.

    Decided once, at the session's start or load (``kas_background_jobs.kas_jobs_on``),
    and read from the queue that start gave it, so a later config change does not
    take a running job's wake turn out of its safeguards.
    """
    from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue

    handle = getattr(_session_client(provider), "_handle", None)
    return isinstance(getattr(handle, "_queue", None), KasJobsFrameQueue)


def provider_job_wake_seq(provider: Any) -> tuple[int, int]:
    """``(number of the pending job wake, last one ended)`` on *provider*; ``(0, 0)`` if none.

    The pending wake is the one handed off now (its start frame ``_agent_turn_start``);
    with none pending, the newest started.
    """
    handle = getattr(_session_client(provider), "_handle", None)
    started = getattr(handle, "job_wake_seq", 0)
    ended = getattr(handle, "job_wake_ended_seq", 0)
    if not (isinstance(started, int) and isinstance(ended, int)):
        return 0, 0
    pending = getattr(handle, "_agent_turn_start", None)
    for frame, number in getattr(handle, "job_wake_starts", ()):
        if pending is not None and frame is pending:
            return number, ended
    return started, ended


def provider_waiting_turn(provider: Any) -> object | None:
    """The first frame of the turn *provider*'s agent began, while nobody reads it; else None."""
    return getattr(getattr(_session_client(provider), "_handle", None), "_agent_turn_start", None)


def provider_wake_request(provider: Any, request_id: Any, session_key: str) -> bool:
    """Whether *request_id* on *provider* is an ask a job's wake turn raised.

    Whoever reads it: a prompt whose drain took the wake's frames over asks them too.
    Only on a native Slack thread's own session (``slack:<thread ts>``): a dashboard
    chat's session, a linked thread's included, keeps main's ladder.
    """
    if not (session_key or "").startswith(_NATIVE_SLACK_PREFIX):
        return False
    handle = getattr(_session_client(provider), "_handle", None)
    return request_id in getattr(handle, "wake_request_ids", ())


def provider_engine_has_jobs(provider: Any) -> bool | None:
    """Whether *provider*'s engine lists the job client methods; None when unknown."""
    from kiro_crew.acp.kas_background_jobs import engine_has_jobs

    client = _session_client(provider)
    runtime = getattr(client, "_runtime", None)
    caps = getattr(runtime, "_agent_capabilities", None)
    if not isinstance(caps, dict) or not caps:
        return None
    return engine_has_jobs(caps)


#: The kinds of chat :func:`chat_kind` tells apart. Each kind that gets jobs is named in
#: :data:`JOB_CHAT_KINDS`; a kind is added there only with the wake reader and the
#: lifetime rules its path needs.
CHAT_PLAIN = "plain"
CHAT_WORKER = "worker"
CHAT_CONDUCTOR = "conductor"
#: A Bot's thread, an app's turn for it, its conductor anywhere, and its worker outside
#: an owner-minted chat. Its worker's own chat is a :data:`CHAT_WORKER`.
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
#: A chat that runs one API turn (``remote_turn.is_one_turn``): its caller has the answer
#: when that turn ends, and no later request runs in its session.
CHAT_ONE_TURN = "one_turn"
#: Any other key shape: off, as every shape not named is.
CHAT_OTHER = "other"

#: The kinds whose sessions get jobs: each has a reader of the turn a job's end starts
#: (a dashboard slot, or the Slack handler for a native thread).
JOB_CHAT_KINDS = frozenset({CHAT_PLAIN, CHAT_WORKER, CHAT_CONDUCTOR, CHAT_SLACK_THREAD})


def chat_kind(session_key: str, agent: str) -> str:
    """Which kind of chat *session_key* / *agent* is, for which sessions get jobs.

    A positive test per kind: only a key the owner's gateway minted
    (``is_owner_minted_session_key``) can be a plain chat, a worker (a Bot's included)
    or a conductor, and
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
    from kiro_crew.remote_turn import is_one_turn
    from kiro_crew.worker_guidance import WORKER_AGENT

    key = session_key or ""
    owner_minted = is_owner_minted_session_key(key)
    if (
        is_member_session_key(key)
        or is_member_app_turn_key(key)
        or agent == MATE_CONDUCTOR_AGENT
        or (agent == MATE_WORKER_AGENT and not owner_minted)
    ):
        return CHAT_BOT
    if not owner_minted:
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
    if is_one_turn(key):
        return CHAT_ONE_TURN
    if agent in (WORKER_AGENT, MATE_WORKER_AGENT):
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


def _bot_worker_without_trust(session_key: str, agent: str) -> bool:
    """Whether *session_key* / *agent* is a Bot's worker whose job turns take no Trust.

    A card in a turn a job's end starts in a Bot's chat is declined unasked
    (``dashboard.background_tasks.wake_asks_nobody``), so its worker gets jobs only where
    Trust answers there: the Bot's own mode and the worker's chat are both in Trust, and the
    Shared Crew preview, under which its Bot's sends count as someone else's
    (``creator_vouches``), is off. Any other worker runs its commands in its turn. An
    unreadable record or config reads as no Trust (``creator_grant``), as does a session no
    open chat runs on. A chat that leaves Trust later is reloaded without jobs
    (``dashboard.bot_worker_jobs``). BLOCKING: reads the session's record and the config.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if agent != MATE_WORKER_AGENT:
        return False
    from kiro_crew.cron_service.owner_grant import creator_grant
    from kiro_crew.shared_crew.preview import preview_enabled

    return (
        worker_chat_left_trust(session_key, agent)
        or creator_grant(session_key)[1] != "trust"
        or preview_enabled()
    )


def worker_chat_left_trust(session_key: str, agent: str) -> bool:
    """Whether *session_key* / *agent* is a Bot's worker whose own chat is not in Trust.

    A Bot's cron run or sub-agent on the worker's agent has no chat, and is none.
    """
    from kiro_crew.dashboard.bot_worker_jobs import chat_in_trust
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    return (
        agent == MATE_WORKER_AGENT
        and chat_kind(session_key, agent) == CHAT_WORKER
        and not chat_in_trust(session_key)
    )


def chat_gets_jobs(session_key: str, agent: str) -> bool:
    """Whether *session_key* / *agent* is a kind of chat jobs are for (:data:`JOB_CHAT_KINDS`)
    or a Bot's own thread (:func:`is_bot_thread`), and is neither a Bot's worker
    without Trust nor bound to another crew's item. BLOCKING: reads the session's binding."""
    eligible = chat_kind(session_key, agent) in JOB_CHAT_KINDS or is_bot_thread(session_key, agent)
    return (
        eligible
        and not _bot_worker_without_trust(session_key, agent)
        and not _bound_to_another_crew(session_key)
    )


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
        _STARTED_WITH_JOBS[session_key] = MOVED_JOBS if on == MOVED_JOBS else on is True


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


def contract_jobs_on(provider_label: str | None, session_key: str) -> bool:
    """Whether a session's operating contract says how background jobs behave.

    Only a KAS session whose start stated jobs on, the whole gate included
    (``agent.agent_started_turns``, a kind of chat jobs are for or a run that reads
    its own jobs, the engine floor and its ``initialize`` answer). A session not
    started yet, or started with jobs off, keeps today's contract; so does one whose
    start left the person's Auto background switch off (:data:`MOVED_JOBS`): it can
    start no job itself.
    """
    from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS

    if provider_label != PROVIDER_LABEL_KAS or not session_key:
        return False
    with _STARTED_WITH_JOBS_LOCK:
        return _STARTED_WITH_JOBS.get(session_key) is True


__all__ = [
    "CREW_STOP_REASONS",
    "JOB_CLIENT_METHODS",
    "METHOD_JOB_CANCEL",
    "METHOD_JOB_MOVE",
    "METHOD_JOB_OUTPUT",
    "provider_job_call",
    "provider_engine_has_jobs",
    "provider_jobs_on",
    "CHAT_BOT",
    "CHAT_CHANNEL",
    "CHAT_CONDUCTOR",
    "CHAT_CRON",
    "CHAT_ONE_TURN",
    "CHAT_OTHER",
    "CHAT_PLAIN",
    "CHAT_SLACK_THREAD",
    "CHAT_SUBAGENT",
    "CHAT_WORKER",
    "JOB_CHAT_KINDS",
    "chat_gets_jobs",
    "chat_kind",
    "is_bot_thread",
    "note_slack_binding",
    "slack_thread_unbound",
    "JobsStated",
    "MOVED_JOBS",
    "contract_jobs_on",
    "jobs_need_cold_start",
    "JobCallError",
    "provider_session",
    "BACKEND_ACTIONS",
    "BACKEND_CLAUDE",
    "BACKEND_CODEX",
    "BACKEND_KAS",
    "BackendActions",
    "BackgroundTask",
    "BackgroundTaskStore",
    "KIND_SHELL",
    "KIND_SUBAGENT",
    "KIND_TOOL",
    "NO_ACTIONS",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "STATUS_LAUNCHED",
    "STATUS_OUTCOME_UNKNOWN",
    "STATUS_RUNNING",
    "STOP_MEMORY_WATCHDOG",
    "STOP_SESSION_CLOSE",
    "STOP_TIME_LIMIT",
    "STOP_TRUST_EXPIRED",
    "STORE",
    "awake_now",
    "iso_time",
    "one_line",
    "plain_id",
    "runtime_tag",
]
