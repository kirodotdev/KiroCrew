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
records per session (the oldest ended one goes first) and :data:`MAX_SESSIONS`
sessions (the one with nothing running and the oldest change goes first).

Contract: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import logging
import threading
import time
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

#: The Feature Preview (Settings > Developer > Feature Previews) that turns KAS jobs on.
PREVIEW_NAME = "kas_background_jobs"

#: KAS's job client methods (JOBS.md).
METHOD_JOB_CANCEL = "_kiro/job/cancel"
METHOD_JOB_OUTPUT = "_kiro/job/output"
METHOD_JOB_MOVE = "_kiro/job/moveToBackground"
JOB_CLIENT_METHODS = (METHOD_JOB_CANCEL, METHOD_JOB_OUTPUT, METHOD_JOB_MOVE)

#: Most running KAS jobs one gateway keeps; a job past it is stopped at once.
MAX_RUNNING_JOBS = 20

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

#: Who stopped a cancelled task. The first four are KAS's own words; the rest are
#: Kiro Crew's own stops. There is no run-time limit, so no reason names one.
STOP_REASONS = frozenset(
    {
        "user",
        "model",
        "session_close",
        "shutdown",
        "memory_watchdog",
        "trust_expired",
        "job_cap",
    }
)
STOP_MEMORY_WATCHDOG = "memory_watchdog"
CREW_STOP_REASONS = frozenset({"memory_watchdog", "trust_expired", "job_cap"})
STOP_TRUST_EXPIRED = "trust_expired"
STOP_JOB_CAP = "job_cap"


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
#: Queued job-wake origins kept per session; far past the gateway's job cap. Past it
#: the oldest origin is dropped and its chat is told (``take_wake``).
_WAKES_MAX = 256
#: Job-wake frames kept per session. Each is read at once, so only a stalled reader
#: holds many; kept past the origins so a dropped frame never shifts which origin
#: a later turn takes.
_WAKE_FRAMES_MAX = 4 * _WAKES_MAX


def preview_on(cfg: Any = None) -> bool:
    """Whether the ``kas_background_jobs`` Feature Preview is on (stored ``true`` only)."""
    from kiro_crew.edition_locks import preview_on as _preview_on

    return _preview_on(PREVIEW_NAME, cfg)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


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
    #: It moved to the background while a time-limited Trust grant was on; not on
    #: the wire. Such a job stops when that grant ends.
    under_timed_grant: bool = False
    #: The gateway-wide limits have judged it once (``first_running``); not on the wire.
    limits_seen: bool = False
    #: A stop Kiro Crew asked for failed; no limit asks again. Not on the wire.
    stop_failed: bool = False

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
            "status": self.status,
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
    #: The job whose end notification came last, until a wake turn starts.
    pending_wake_task: str | None = None
    #: The origin (``reason``, ``task_id``) of the wake turn the chat reads now or read last.
    wake: dict[str, Any] | None = None
    #: Wake turns the engine started that no chat turn has taken yet, oldest first, so
    #: two wakes queued close together each keep their own origin (``take_wake``).
    wakes: deque[dict[str, Any]] = field(default_factory=deque)
    #: Oldest queued wakes dropped past ``_WAKES_MAX``: each takes no origin, so the
    #: ones after it keep their own (``take_wake``).
    wakes_dropped: int = 0
    #: Each ``turn_start`` frame taken as a job's wake, until its queue reads it or a
    #: prompt's turn takes it (``note_prompt_start``).
    wake_frames: list[object] = field(default_factory=list)
    #: The wake whose frames the reader receives now: its first chunk names the reason.
    wake_current: dict[str, Any] | None = None

    def running(self) -> list[BackgroundTask]:
        return [t for t in self.tasks.values() if t.status == STATUS_RUNNING]


class BackgroundTaskStore:
    """The gateway's background tasks, by ACP session id. Not thread-safe: event loop only."""

    def __init__(self) -> None:
        self._records: OrderedDict[str, _Session] = OrderedDict()
        #: Called after every change of any session (the gateway-wide job cap).
        self._global: list[Listener] = []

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
        changed = task is None
        if task is None:
            task = BackgroundTask(id=task_id, backend=backend)
        status = fields.pop("status", None)
        resumed = fields.pop("resumed", False) is True
        if status in STATUSES and status != task.status:
            if task.live or status not in LIVE_STATUSES or resumed:
                task.status = status
                changed = True
        kind = fields.pop("kind", None)
        if kind in KINDS and kind != task.kind:
            task.kind = kind
            changed = True
        for name, value in fields.items():
            if value is None or not hasattr(task, name) or getattr(task, name) == value:
                continue
            if name in ("stop_reason", "notice") and task.stop_reason in CREW_STOP_REASONS:
                # Kiro Crew's own stop asked KAS for it; KAS then names the stop
                # ``user``. The record keeps why Crew stopped it.
                continue
            setattr(task, name, value)
            changed = True
        if not changed:
            return task
        task.updated_at = _now_iso()
        if task_id not in sess.tasks:
            sess.tasks[task_id] = task
            self._trim(sess)
        sess.touched = time.monotonic()
        self._records.move_to_end(session_id)
        self._notify(session_id, sess, task)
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
        return ended

    def runtime_exited(self, runtime_tag: str, notice: str) -> dict[str, list[BackgroundTask]]:
        """Set every running task of the engine *runtime_tag* to ``outcome_unknown``.

        By session id, the tasks it ended. KAS itself records the end only at the
        session's next load, so without this the list would show them running.
        """
        out: dict[str, list[BackgroundTask]] = {}
        if not runtime_tag:
            return out
        for session_id, sess in list(self._records.items()):
            if sess.runtime_tag != runtime_tag:
                continue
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
        """Undo :meth:`mark_crew_stop` for a stop that did not happen.

        A job still running counts against every limit again, and no limit asks to
        stop it again (``stop_failed``): a stop the engine refused once would only be
        refused again, each time with two notice rows. An ended job keeps its record.
        """
        task = self.get(session_id, task_id)
        if task is None or task.status != STATUS_RUNNING:
            return
        task.stop_reason = None
        task.notice = None
        task.stop_failed = True
        task.updated_at = _now_iso()
        self._notify(session_id, self._records[session_id], task)

    def mark_under_timed_grant(self, session_id: str, task_id: str) -> None:
        task = self.get(session_id, task_id)
        if task is not None:
            task.under_timed_grant = True

    def under_timed_grant(self) -> list[tuple[str, BackgroundTask]]:
        """Running tasks that moved to the background under a time-limited grant."""
        return [
            (sid, t)
            for sid, s in self._records.items()
            for t in s.running()
            if t.under_timed_grant and t.stop_reason is None
        ]

    def note_wake_notification(self, session_id: str, task_id: str) -> None:
        """A job's end notification reached *session_id*: the very next frame may be its wake.

        Not for a job the model stopped itself (``job_cancel``): KAS starts no wake
        for it. Any other frame in between disarms it (:meth:`disarm_wake`).
        """
        task = self.get(session_id, task_id)
        if task is not None and task.stop_reason == "model":
            self.disarm_wake(session_id)
            return
        self._session(session_id, "").pending_wake_task = task_id

    def disarm_wake(self, session_id: str) -> None:
        """A frame other than a job's notification or its wake reached *session_id*."""
        sess = self._records.get(session_id)
        if sess is not None:
            sess.pending_wake_task = None

    def note_wake_start(self, session_id: str, frame: object = None) -> bool:
        """An engine-started ``turn_start`` *frame* reached *session_id*: a job's wake?

        Only when it comes right after a job's end notification, the frame KAS sends
        just before the wake it starts for that job. Any other turn the engine starts,
        such as a Kiro Workflows step on the chat's session, is no job wake and stays
        unread, as on main (:meth:`is_job_wake`). Its reason comes with its first chunk.
        """
        sess = self._records.get(session_id)
        if sess is None or sess.pending_wake_task is None:
            return False
        sess.wake_current = {"reason": None, "task_id": sess.pending_wake_task}
        self._queue_wake(sess, sess.wake_current)
        sess.pending_wake_task = None
        if frame is not None:
            sess.wake_frames.append(frame)
            if len(sess.wake_frames) > _WAKE_FRAMES_MAX:
                del sess.wake_frames[0]  # unread that long: its turn stays unread
        return True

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
        """The receiving wake turn's reason (``job_end`` / ``check_in``), from its first chunk."""
        sess = self._records.get(session_id)
        if sess is None:
            return
        wake = sess.wake_current
        if wake is None:
            wake = sess.wake_current = {"reason": None, "task_id": None}
            self._queue_wake(sess, wake)
        if wake.get("reason") is None:
            wake["reason"] = reason
            if reason != "job_end":
                wake["task_id"] = None

    def note_prompt_start(self, session_id: str) -> None:
        """A prompt's turn started on *session_id*: it reads every queued wake as its own."""
        sess = self._records.get(session_id)
        if sess is not None:
            sess.wakes.clear()
            sess.wakes_dropped = 0
            sess.wake_current = None
            sess.wake_frames.clear()

    def take_wake(self, session_id: str) -> bool:
        """The chat starts reading *session_id*'s oldest queued wake: it is the one shown.

        The entry is shared with the reader, so a reason that arrives after this still
        lands on it. None queued (a wake whose start was never seen) shows no origin.
        True when this wake's origin was dropped past ``_WAKES_MAX``: the chat says so.
        """
        sess = self._records.get(session_id)
        if sess is None:
            return False
        if sess.wakes_dropped:
            sess.wakes_dropped -= 1
            sess.wake = None
            return True
        sess.wake = sess.wakes.popleft() if sess.wakes else None
        return False

    @staticmethod
    def _queue_wake(sess: _Session, wake: dict[str, Any]) -> None:
        sess.wakes.append(wake)
        if len(sess.wakes) > _WAKES_MAX:
            sess.wakes.popleft()
            sess.wakes_dropped += 1

    def wake_task_id(self, session_id: str) -> str | None:
        """The job whose end started the wake turn *session_id*'s chat reads now, if known."""
        sess = self._records.get(session_id)
        wake = None if sess is None else sess.wake
        return wake.get("task_id") if isinstance(wake, dict) else None

    def wake_origin(self, session_id: str) -> dict[str, Any] | None:
        """``{"reason", "task_id"}`` of the wake turn *session_id*'s chat reads or read last."""
        sess = self._records.get(session_id)
        if sess is None or sess.wake is None or sess.wake.get("reason") is None:
            return None
        return dict(sess.wake)

    def forget(self, session_id: str) -> bool:
        """Drop *session_id*'s tasks (its session was replaced); whether it had any."""
        return self._records.pop(session_id, None) is not None

    # ── binding, from the dashboard ──

    def bind(self, session_id: str, session_key: str, listener: Listener | None) -> None:
        """Have *listener* hear *session_id*'s changes, owned by Kiro Crew session *session_key*."""
        if not session_id:
            return
        sess = self._records.get(session_id)
        if sess is None:
            if listener is None:
                return
            sess = self._session(session_id, "")
        sess.session_key = session_key
        sess.listener = listener

    def add_global_listener(self, listener: Listener) -> Callable[[], None]:
        """Hear every change of every session; the returned call stops it."""
        self._global.append(listener)

        def remove() -> None:
            if listener in self._global:
                self._global.remove(listener)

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

    def running_count(self, backend: str | None = None) -> int:
        """Running tasks across the gateway, of *backend* or of every backend."""
        return sum(
            1
            for s in self._records.values()
            for t in s.running()
            if (backend is None or t.backend == backend) and t.stop_reason is None
        )

    def busy_session_keys(self) -> frozenset[str]:
        """The Kiro Crew session keys whose session has a running task: the idle hold."""
        return frozenset(
            s.session_key for s in self._records.values() if s.session_key and s.running()
        )

    def live_session_ids(self) -> frozenset[str]:
        """The sessions with a task not yet ended: running, or Claude's ``launched``."""
        return frozenset(
            sid for sid, s in self._records.items() if any(t.live for t in s.tasks.values())
        )

    def busy_session_ids(self) -> frozenset[str]:
        return frozenset(sid for sid, s in self._records.items() if s.running())

    def session_key_of(self, session_id: str) -> str:
        sess = self._records.get(session_id)
        return "" if sess is None else sess.session_key

    # ── internals ──

    def _session(self, session_id: str, backend: str) -> _Session:
        sess = self._records.get(session_id)
        if sess is None:
            sess = _Session(backend=backend)
            self._records[session_id] = sess
            self._trim_sessions()
        elif backend and not sess.backend:
            sess.backend = backend
        return sess

    def _trim(self, sess: _Session) -> None:
        while len(sess.tasks) > MAX_TASKS_PER_SESSION:
            victim = next((k for k, t in sess.tasks.items() if not t.live), None)
            if victim is None:
                victim = next(iter(sess.tasks))
            del sess.tasks[victim]

    def _trim_sessions(self) -> None:
        while len(self._records) > MAX_SESSIONS:
            victim = next((k for k, s in self._records.items() if not s.running()), None)
            if victim is None:
                victim = next(iter(self._records))
            del self._records[victim]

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


def provider_session(provider: Any) -> tuple[str, str]:
    """``(ACP session id, backend id)`` of a chat's provider; ``("", "")`` for any other."""
    from kiro_crew.providers.acp import AcpProvider

    if not isinstance(provider, AcpProvider):
        return "", ""
    client = getattr(provider, "_client", None)
    try:
        session_id = provider.session_id
    except Exception:  # noqa: BLE001 -- no client yet
        session_id = ""
    return str(session_id or ""), str(getattr(client, "backend", "") or "")


class JobCallError(Exception):
    """A job client method the engine refused or did not answer in time.

    *message* is redacted and safe to show; *timed_out* says the engine did not answer.
    """

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.timed_out = timed_out


async def provider_job_call(
    provider: Any, method: str, params: dict[str, Any], timeout: float
) -> dict[str, Any] | None:
    """One KAS job client method on *provider*'s session; None when it has none.

    Raises :class:`JobCallError` for an error answer or a timeout.
    """
    from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout, AcpRuntimeError
    from kiro_crew.acp.transport_errors import AcpError

    call = getattr(provider, "kas_job_call", None)
    if call is None or method not in JOB_CLIENT_METHODS:
        return None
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
        raise JobCallError(one_line(str(exc), NOTICE_MAX) or "The engine refused it.") from exc
    return result if isinstance(result, dict) else None


def provider_jobs_on(provider: Any) -> bool:
    """Whether *provider*'s session started with background jobs on.

    Decided once, at the session's start or load (``kas_background_jobs.kas_jobs_on``),
    and read from the queue that start gave it, so switching the preview off later
    does not take a running job's wake turn out of its safeguards.
    """
    from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue

    handle = getattr(getattr(provider, "_client", None), "_handle", None)
    return isinstance(getattr(handle, "_queue", None), KasJobsFrameQueue)


def provider_engine_has_jobs(provider: Any) -> bool | None:
    """Whether *provider*'s engine lists the job client methods; None when unknown."""
    from kiro_crew.acp.kas_background_jobs import engine_has_jobs

    client = getattr(provider, "_client", None)
    runtime = getattr(client, "_runtime", None)
    caps = getattr(runtime, "_agent_capabilities", None)
    if not isinstance(caps, dict) or not caps:
        return None
    return engine_has_jobs(caps)


def chat_gets_jobs(session_key: str, agent: str) -> bool:
    """Whether a chat of *session_key* on *agent* is one jobs are for: a plain dashboard chat."""
    from kiro_crew.acp.kas_background_jobs import is_plain_chat

    return is_plain_chat(session_key, agent)


def jobs_need_cold_start(session_key: str, agent: str | None) -> bool:
    """Whether a new KAS session for *session_key* must skip the warm pool.

    A pooled KAS session started for no session key, so it stated jobs off and its
    queue reads no wake; a chat that gets jobs cold-starts instead. False while the
    preview is off, so the pool is used as on main. Blocking (config reads).
    """
    from kiro_crew.acp.kas_background_jobs import is_plain_chat, started_turns_on

    return preview_on() and started_turns_on() and is_plain_chat(session_key, agent or "")


#: Session key -> whether its KAS session's last start or load stated jobs on
#: (``kas_background_jobs.kas_jobs_on``), newest last. Bounded: the oldest key goes.
_STARTED_WITH_JOBS: dict[str, bool] = {}
_STARTED_WITH_JOBS_CAP = 1024
_STARTED_WITH_JOBS_LOCK = threading.Lock()


def record_session_jobs(session_key: str, on: bool) -> None:
    """Record what the KAS session start for *session_key* stated; no key, nothing."""
    if not session_key:
        return
    with _STARTED_WITH_JOBS_LOCK:
        _STARTED_WITH_JOBS.pop(session_key, None)
        if len(_STARTED_WITH_JOBS) >= _STARTED_WITH_JOBS_CAP:
            _STARTED_WITH_JOBS.pop(next(iter(_STARTED_WITH_JOBS)), None)
        _STARTED_WITH_JOBS[session_key] = on is True


def session_jobs_record(session_key: str) -> bool | None:
    """What :func:`record_session_jobs` holds for *session_key*; None when nothing."""
    with _STARTED_WITH_JOBS_LOCK:
        return _STARTED_WITH_JOBS.get(session_key)


def restore_session_jobs(session_key: str, value: bool | None) -> None:
    """Put back *value* (from :func:`session_jobs_record`) for a start that was not applied."""
    if value is None:
        with _STARTED_WITH_JOBS_LOCK:
            _STARTED_WITH_JOBS.pop(session_key, None)
        return
    record_session_jobs(session_key, value)


def contract_jobs_on(provider_label: str | None, session_key: str) -> bool:
    """Whether a session's operating contract says how background jobs behave.

    Only a KAS chat whose session start stated jobs on, the whole gate included (the
    preview, ``agent.agent_started_turns``, a plain chat, the engine floor and its
    ``initialize`` answer). A session not started yet, or started with jobs off,
    keeps today's contract.
    """
    from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS

    if provider_label != PROVIDER_LABEL_KAS or not session_key:
        return False
    with _STARTED_WITH_JOBS_LOCK:
        return _STARTED_WITH_JOBS.get(session_key) is True


__all__ = [
    "CREW_STOP_REASONS",
    "JOB_CLIENT_METHODS",
    "MAX_RUNNING_JOBS",
    "METHOD_JOB_CANCEL",
    "METHOD_JOB_MOVE",
    "METHOD_JOB_OUTPUT",
    "PREVIEW_NAME",
    "preview_on",
    "provider_job_call",
    "provider_engine_has_jobs",
    "provider_jobs_on",
    "chat_gets_jobs",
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
    "STOP_JOB_CAP",
    "STOP_MEMORY_WATCHDOG",
    "STOP_TRUST_EXPIRED",
    "STORE",
    "iso_time",
    "one_line",
    "plain_id",
    "runtime_tag",
]
