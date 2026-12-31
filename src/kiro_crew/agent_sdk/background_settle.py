"""A cron run's or a sub-agent's KAS background jobs: the run waits for them before it ends.

A model cron run and a ``spawn_run`` sub-agent start their KAS session with background jobs on, as a
person's own chat does, so a long call moves to a job
(``kas_background_jobs.jobs_settings``). Nobody reads such a session between
turns, so the run reads it itself: after its turn ends, :func:`next_wake` waits while
a job of the session runs or the turn a job's end starts is still to come, the run
reads each such turn as part of itself, and it ends only when no job runs and the
last of those turns ended. The run's own deadline bounds the wait: at it, the jobs
still running are stopped (:func:`stop_running`) and the run says which.

Only a session key a run admitted before its session started (:func:`admit`) gets
jobs this way, so a cron sequence step, a KAS engine sub-agent and every other
session keep what they had. A run whose session started with jobs off waits for
nothing.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt

logger = logging.getLogger(__name__)

#: What :func:`next_wake` found.
WAKE = "wake"
IDLE = "idle"
DEADLINE = "deadline"

#: How long a run waits, after a job ended, for the turn KAS starts for that end.
WAKE_GRACE_SECS = 15.0
#: How often the wait looks again when no wake callback came.
_POLL_SECS = 1.0
#: How long Kiro Crew's own stop of a job waits for KAS's answer.
_CANCEL_TIMEOUT_SECS = 30.0
#: Most turns a cron run or a sub-agent reads for its jobs, as many as a chat's wake
#: cap allows in an hour (``dashboard.background_tasks.WAKE_CAP``); past it the jobs
#: stop. One turn reads each job's end, so the cap bounds a runaway, not a long task.
MAX_RUN_WAKES = 60
#: The stop reason a cron run's wake turn holds until its own completion replaces it.
WAKE_UNFINISHED = "error: a background job's turn did not finish"

#: How long to wait after a job's turn failed before the prompt that goes on from it: KAS
#: hands back what the turn did not read (``steering_cleared``) just after the turn's end,
#: and the prompt carries it (``held_job_notices.carry_owed``).
FAILED_WAKE_SETTLE_SECS = 2.0
#: What goes on from a turn a job's end started that failed. The notice that opened the
#: turn is in the session's history, so the prompt names no job.
FAILED_WAKE_PROMPT = (
    "[Background job turn failed]\n"
    "Kiro Crew started this turn, not the user. A turn that began for a background job "
    "failed before you finished it, for example on a rate limit or a lost connection. Read "
    "each job notification in this conversation that you have not acted on yet, tell the "
    "result of each job that ended and go on with the task. Do not start a job again that ended or "
    "still runs, and do not repeat a step you finished. If nothing is left to do, say so in "
    "one line."
)

_LOCK = threading.Lock()
#: Session keys whose run reads its own jobs, with how many runs admitted each.
_ADMITTED: dict[str, int] = {}
#: The provider each admitted key's run holds, for Kiro Crew's own stops of its jobs.
_PROVIDERS: dict[str, Any] = {}
#: Set when the agent of an admitted key's session starts a turn on its own.
_EVENTS: dict[str, asyncio.Event] = {}
#: Ended jobs a run already read the turn for (or that start none), by session key.
_SEEN: dict[str, set[str]] = {}
#: Jobs that had ended before each admitted key's run took its session (a kept
#: session's earlier run): not this run's, so its list leaves them out (:func:`run_jobs`).
_EARLIER: dict[str, frozenset[str]] = {}
#: When each admitted key's run started watching its session (``time.monotonic()``).
_STARTED: dict[str, float] = {}
#: Stops :func:`release` started, held until they end.
_STOPPING: set[asyncio.Task[Any]] = set()


def admit(session_key: str) -> None:
    """*session_key*'s run reads its own background jobs: call before its session starts."""
    if not session_key:
        return
    with _LOCK:
        _ADMITTED[session_key] = _ADMITTED.get(session_key, 0) + 1


def release(session_key: str) -> None:
    """The run that admitted *session_key* ended; its watch and records go.

    A run that ended with a job still running (it was stopped, cancelled, or its
    deadline cut it) asks KAS to stop that job now rather than leave it to the
    session's close: a stopped parent stops its sub-agent's jobs.
    """
    if not session_key:
        return
    with _LOCK:
        left = _ADMITTED.get(session_key, 0) - 1
        if left > 0:
            _ADMITTED[session_key] = left
            return
        _ADMITTED.pop(session_key, None)
        provider = _PROVIDERS.pop(session_key, None)
        _STARTED.pop(session_key, None)
        _EVENTS.pop(session_key, None)
        _SEEN.pop(session_key, None)
        _EARLIER.pop(session_key, None)
    if provider is None:
        return
    _unwatch(provider)
    session_id = bt.provider_session(provider)[0]
    if session_id and bt.STORE.running(session_id):
        try:
            task = asyncio.get_running_loop().create_task(
                stop_running(provider, "Stopped: the run ended.", reason=None)
            )
        except RuntimeError:  # no loop: the session's close stops them
            return
        _STOPPING.add(task)
        task.add_done_callback(_STOPPING.discard)


def admitted(session_key: str) -> bool:
    """Whether a run that reads its own jobs holds *session_key* now. Thread-safe."""
    with _LOCK:
        return bool(session_key) and session_key in _ADMITTED


def track(session_key: str, provider: Any) -> bool:
    """Watch *provider*'s session for the turns its jobs start; whether it has jobs.

    Called once the run holds its session, before its prompt, so a wake queued while
    the turn runs is seen when it ends. Nothing is registered for a session that
    started with jobs off.
    """
    if not admitted(session_key) or not bt.provider_jobs_on(provider):
        return False
    from kiro_crew.agent_sdk import watch_agent_turns

    event = asyncio.Event()
    session_id = bt.provider_session(provider)[0]
    # A job that ended before this run (a kept session's earlier run) is not this run's.
    earlier = {t.id for t in bt.STORE.tasks(session_id) if not t.live} if session_id else set()
    with _LOCK:
        _PROVIDERS[session_key] = provider
        _STARTED[session_key] = stamp()
        _EVENTS[session_key] = event
        _SEEN.setdefault(session_key, set()).update(earlier)
        _EARLIER[session_key] = frozenset(earlier)
    try:
        watch_agent_turns(provider, event.set)
    except Exception:  # noqa: BLE001 -- then the poll below still sees a pending turn
        logger.debug("background jobs: the run's wake watch was not registered", exc_info=True)
    return True


def _unwatch(provider: Any) -> None:
    from kiro_crew.agent_sdk import watch_agent_turns

    try:
        watch_agent_turns(provider, None)
    except Exception:  # noqa: BLE001
        logger.debug("background jobs: the run's wake watch was not removed", exc_info=True)


def provider_for_session(session_id: str) -> Any:
    """The provider of the admitted run whose session is *session_id*, or None."""
    found = _run_of_session(session_id)
    return None if found is None else found[1]


def run_key(session_id: str) -> str:
    """The key of the admitted run whose session is *session_id*, or ``""``."""
    found = _run_of_session(session_id)
    return "" if found is None else found[0]


def run_jobs(session_key: str) -> tuple[Any, list[bt.BackgroundTask]]:
    """``(provider, jobs)`` of the run that holds *session_key* now, else ``(None, [])``.

    The jobs of that run's session, as the store keeps them, less the ones that had
    ended before this run took the session (a kept session's earlier run; one still
    running stays, as this run can stop it): what the cron tab and the sub-agent panel
    list while the run is going. Nothing once the run ended
    (:func:`release`): shortcut, a finished run's jobs are not listed; keep them past
    the run if people ask for the record.
    """
    with _LOCK:
        provider = _PROVIDERS.get(session_key) if session_key else None
        earlier = _EARLIER.get(session_key, frozenset())
    if provider is None:
        return None, []
    session_id = bt.provider_session(provider)[0]
    jobs = bt.STORE.tasks(session_id) if session_id else []
    return provider, [t for t in jobs if t.id not in earlier]


#: The last :func:`stamp` handed out.
_LAST_STAMP = [0.0]


def stamp() -> float:
    """``time.monotonic()``, made strictly later than the last call's.

    A run's start and a grant's end are ordered by these: on a coarse clock (Windows
    ticks about every 16 ms) two plain reads can be equal.
    """
    now = max(time.monotonic(), _LAST_STAMP[0] + 1e-6)
    _LAST_STAMP[0] = now
    return now


def run_started(session_id: str) -> float | None:
    """When the admitted run whose session is *session_id* started (monotonic), or None."""
    found = _run_of_session(session_id)
    if found is None:
        return None
    with _LOCK:
        return _STARTED.get(found[0])


def _run_of_session(session_id: str) -> tuple[str, Any] | None:
    if not session_id:
        return None
    with _LOCK:
        runs = list(_PROVIDERS.items())
    for key, provider in runs:
        if bt.provider_session(provider)[0] == session_id:
            return key, provider
    return None


def awake() -> float:
    """Now on the clock a run's cutoff (*until*) is on: ``platform_compat.awake_now``,
    which stands still while the host sleeps, as the run's own execution deadline."""
    from kiro_crew import platform_compat

    return platform_compat.awake_now()


async def awake_bounded(aw: Any, secs: float) -> Any:
    """Await *aw* for at most *secs* of :func:`awake` time, and return its result.

    The cron executor's own awake-time timeout (``run_execution._wait_awake``): a host
    sleep does not spend the bound, as it does not spend the run's deadline.
    """
    from kiro_crew.cron_service.service.run_execution import _wait_awake

    box: list[Any] = []

    async def _keep() -> None:
        box.append(await aw)

    await _wait_awake(_keep(), secs)  # type: ignore[arg-type]
    return box[0]


def turn_pending(provider: Any) -> bool:
    """Whether a turn the engine started waits to be read."""
    probe = getattr(provider, "agent_turn_pending", None)
    try:
        return callable(probe) and probe() is True
    except Exception:  # noqa: BLE001
        return False


def _unread_end(session_key: str, session_id: str) -> bool:
    """Whether a job of *session_id* ended and its turn was not read yet."""
    with _LOCK:
        seen = set(_SEEN.get(session_key, ()))
    for task in bt.STORE.tasks(session_id):
        if task.live or task.id in seen or task.stop_reason == "model":
            continue
        if task.status == bt.STATUS_OUTCOME_UNKNOWN:
            continue  # its engine stopped: no turn comes for it (``lost_note``)
        return True
    return False


def begin_wake(session_key: str, provider: Any) -> None:
    """The run starts reading a turn its jobs started: the oldest queued wake is it.

    Taken off the session's record as a dashboard chat's wake turn takes it
    (``chat_runner._note_kas_wake``), so the next one keeps its own origin; each job
    whose end it tells of is accounted for.
    """
    session_id = bt.provider_session(provider)[0]
    if not session_id:
        return
    bt.STORE.take_wake(session_id)
    # A turn for a job still running (a check-in) is not its end: that stays to read.
    running = {t.id for t in bt.STORE.tasks(session_id) if t.live}
    with _LOCK:
        _SEEN.setdefault(session_key, set()).update(
            i for i in bt.STORE.wake_ended_ids(session_id) if i not in running
        )


def _all_ended_seen(session_key: str, session_id: str) -> None:
    """No turn came for the jobs ended by now: they are accounted for."""
    ended = {
        t.id
        for t in bt.STORE.tasks(session_id)
        if not t.live and t.status != bt.STATUS_OUTCOME_UNKNOWN  # ``lost_note`` names those
    }
    with _LOCK:
        _SEEN.setdefault(session_key, set()).update(ended)


async def next_wake(session_key: str, provider: Any, until: float) -> str:
    """Wait until the run has a turn of its jobs to read, has nothing left, or must stop.

    :data:`WAKE`: a turn the engine started for a job is pending, read it with the
    provider's ``stream_unsolicited``. :data:`IDLE`: no job runs and no ended job's
    turn is still to come, so the run may end. :data:`DEADLINE`: *until* (a
    :func:`awake` value) passed with a job still running or its turn still to
    come. A session that did not start with jobs on is :data:`IDLE` at once.
    """
    with _LOCK:
        event = _EVENTS.get(session_key)
    if event is None or not bt.provider_jobs_on(provider):
        return IDLE
    session_id = bt.provider_session(provider)[0]
    if not session_id:
        return IDLE
    # The run's session owns its jobs, so the memory relief can find them by key.
    if not bt.STORE.session_key_of(session_id):
        bt.STORE.bind(session_id, session_key, None)
    idle_since: float | None = None
    while True:
        if turn_pending(provider):
            return WAKE
        now = awake()
        if bt.STORE.running(session_id):
            idle_since = None
        elif not _unread_end(session_key, session_id):
            return IDLE
        else:
            idle_since = now if idle_since is None else idle_since
            if now - idle_since >= WAKE_GRACE_SECS:
                # KAS started no turn for that end: nothing is left to read.
                _all_ended_seen(session_key, session_id)
                return IDLE
        if now >= until:
            return DEADLINE
        event.clear()
        try:
            await asyncio.wait_for(event.wait(), timeout=max(0.0, min(_POLL_SECS, until - now)))
        except asyncio.TimeoutError:
            pass


async def stop_running(
    provider: Any,
    notice: str,
    *,
    reason: str | None = bt.STOP_RUN_DEADLINE,
    timeout: float = _CANCEL_TIMEOUT_SECS,
    only: str | None = None,
    results: dict[str, str] | None = None,
    left: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[str], list[str]]:
    """Stop each job still running on *provider*'s session: ``(stopped, not confirmed)``.

    *only*: the one job id a person's Stop names; every other job runs on.
    *results*: when given, gets each asked job's id with how its stop ended:
    ``confirmed``, ``left_running``, ``unconfirmed`` (the engine took the stop and did not
    say that the job ended), ``refused`` (the engine itself answered with an error) or
    ``unanswered``, so a person's Stop can say which, job by job. A stop KAS confirmed that
    left a process running in a session of its own, or whose check could not run, is
    ``left_running`` and not confirmed (``agent_sdk.job_leftovers``):
    *left*, when given, gets that job's id with what an answer's row says of it
    (``left_running`` or ``left_unchecked``).

    Each list holds job descriptions. Recorded first as Kiro Crew's own stop (*reason*,
    ``run_deadline``) with *notice*, then asked of KAS, every job at once within one
    *timeout*, so the run keeps the time to report; ``None`` records nothing and KAS
    names the stop. A stop KAS does not answer leaves the job's record as it was, and
    the session's close at the run's end stops it then; a *timeout* of 0 (no time is
    left) asks nothing here, and the run's :func:`release` asks. Confirmed means KAS
    said the job's work ended.
    """
    session_id = bt.provider_session(provider)[0]
    if not session_id:
        return [], []
    running = [t for t in bt.STORE.running(session_id) if only is None or t.id == only]
    # Marked only when a stop is sent, and never over a stop already in progress (a
    # trust expiry, the run-time limit): this request owns only the marks it makes.
    owned = {t.id for t in running if t.stop_reason is None} if timeout > 0 else set()
    for task in running:
        if reason is not None and task.id in owned:
            bt.STORE.mark_crew_stop(session_id, task.id, reason, notice)
    confirmed: set[str] = set()
    unconfirmed: set[str] = set()
    refused: set[str] = set()

    async def stop(task: bt.BackgroundTask) -> None:
        try:
            answer = await bt.provider_job_call(
                provider, bt.METHOD_JOB_CANCEL, {"jobId": task.id}, timeout
            )
        except Exception as exc:  # noqa: BLE001 -- the session's close stops it
            answer = None
            if isinstance(exc, bt.JobCallError) and exc.refused:
                refused.add(task.id)
            logger.warning("background job %s: the run's stop failed", task.id, exc_info=True)
        if answer is None:
            unanswered.add(task.id)
        elif (said := _confirmed(answer, task.id)) is not None:
            (confirmed if said else unconfirmed).add(task.id)

    deadline = time.monotonic() + timeout
    unanswered = {t.id for t in running} if timeout <= 0 else set()
    if timeout > 0:
        try:
            await asyncio.wait_for(asyncio.gather(*(stop(t) for t in running)), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("background jobs: KAS did not answer the run's stops in time")
            unanswered |= {t.id for t in running if t.id not in confirmed}
    demoted = await _demote_left(
        provider, session_id, running, confirmed, left, deadline - time.monotonic()
    )
    if reason is not None:
        # A stop KAS never answered did not happen; one it answered stands, as the
        # chat's own stops read it (``dashboard.background_tasks.crew_stop``).
        for task_id in unanswered & owned:
            bt.STORE.clear_crew_stop(session_id, task_id)
    if results is not None:
        for t in running:
            if t.id in confirmed:
                results[t.id] = "confirmed"
            elif t.id in demoted:
                results[t.id] = "left_running"
            elif t.id in refused:
                results[t.id] = "refused"
            elif t.id in unconfirmed:
                results[t.id] = "unconfirmed"
            else:
                results[t.id] = "unanswered"
    names = [(t.id in confirmed or t.id in demoted, t.description or t.id) for t in running]
    return [n for ok, n in names if ok], [n for ok, n in names if not ok]


async def _demote_left(
    provider: Any,
    session_id: str,
    running: list[bt.BackgroundTask],
    confirmed: set[str],
    left: dict[str, dict[str, Any]] | None,
    timeout: float,
) -> set[str]:
    """Drop from *confirmed* each job whose stop left a process, or could not be checked;
    the ids dropped."""
    from kiro_crew.agent_sdk import job_leftovers as jl

    stopped = [t for t in running if t.id in confirmed]
    if not stopped or not jl.checks_here():
        return set()
    checks = None
    if timeout > 0:
        try:
            checks = await asyncio.wait_for(
                asyncio.to_thread(jl.check_jobs, provider, session_id, stopped),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            pass
    demoted: set[str] = set()
    for task in stopped:
        check = (checks or {}).get(task.id, jl.LeftCheck(False))
        if check.checked and not check.left:
            continue
        confirmed.discard(task.id)
        demoted.add(task.id)
        if left is not None:
            left[task.id] = (
                jl.wire_fields(check.left) if check.checked else {"left_unchecked": True}
            )
    return demoted


async def stop_after_run(provider: Any, text: str) -> str:
    """*text*, a turn's reply on a session whose run already ended, with any job it left.

    A scheduled run's session kept for a sub-agent's report (its reset deferred) has
    no run left to read a job's wake turn, so a job that report's turn started is
    stopped now and named after *text*. With no job running, *text* as it is.

    shortcut: the job's outcome is not read; reading it there is a follow-up.
    """
    why = "the scheduled run had already ended"
    left: dict[str, dict[str, Any]] = {}
    stopped = await stop_running(provider, f"Stopped: {why}.", left=left)
    note = stopped_note(stopped, why=why, left=left)
    return "\n\n".join(p for p in (text, note) if p)


def _named(jobs: list[str]) -> str:
    """*jobs*, each quoted as ``bt.one_line`` prints it, comma-separated."""
    return ", ".join(f'"{bt.one_line(name, bt.DESCRIPTION_MAX)}"' for name in jobs)


def stopped_note(
    stopped: tuple[list[str], list[str]],
    *,
    why: str,
    unread: bool = False,
    error: str = "",
    asked: bool = True,
    left: dict[str, dict[str, Any]] | None = None,
) -> str:
    """The line a run's result carries for what :func:`stop_running` did, else ``""``.

    *asked* False: no time was left to ask KAS, so the run's end (:func:`release`)
    asks it to stop what is left.

    *unread*: a turn a job's end started, or one still to come, was not read, so a
    job's outcome may be missing even when no job was left to stop. *error*: why the
    last such turn could not be read.
    """
    done, unconfirmed = stopped
    parts: list[str] = []
    if done:
        parts.append(
            f"Kiro Crew stopped {len(done)} background job(s) still running ({why}): "
            f"{_named(done)}."
        )
    for job_id, detail in (left or {}).items():
        if detail.get("left_unchecked"):
            parts.append(f"Kiro Crew could not check whether job {job_id} left a process running.")
        elif detail.get("left_running"):
            pids = ", ".join(f"pid {p['pid']}" for p in detail["left_running"])
            total = detail["left_running_total"]
            parts.append(
                f"Job {job_id} may have left {total} processes running in a session "
                f"of their own: {pids}. Kiro Crew did not stop them."
            )
    if unconfirmed and asked:
        parts.append(
            f"Kiro Crew asked to stop {len(unconfirmed)} background job(s) ({why}), but the "
            f"engine did not confirm it: {_named(unconfirmed)}."
        )
    elif unconfirmed:
        parts.append(
            f"{len(unconfirmed)} background job(s) were still running ({why}); Kiro Crew "
            f"asks the engine to stop them as the run ends: {_named(unconfirmed)}."
        )
    if error:
        parts.append(
            "Kiro Crew could not read a turn a background job's end started: "
            f"{bt.one_line(error, bt.NOTICE_MAX)}."
        )
    elif unread:
        parts.append(
            f"A turn a background job's end started was not read ({why}), so its outcome "
            "is not in this result."
        )
    return " ".join(parts)


def _confirmed(answer: dict[str, Any], task_id: str) -> bool | None:
    """Whether KAS's ``_kiro/job/cancel`` *answer* says *task_id*'s work ended, ``None``
    when it says nothing of the job."""
    rows = answer.get("results") if isinstance(answer.get("results"), list) else answer.get("jobs")
    said = [
        row.get("confirmed") is True
        for row in (rows if isinstance(rows, list) else ())
        if isinstance(row, dict) and row.get("jobId") == task_id
    ]
    return any(said) if said else None


def has_work(session_key: str, provider: Any) -> bool:
    """Whether the run has a job running, a turn of its jobs pending, or one still to come."""
    session_id = bt.provider_session(provider)[0]
    if not session_id or not bt.provider_jobs_on(provider):
        return False
    return (
        bool(bt.STORE.running(session_id))
        or turn_pending(provider)
        or _unread_end(session_key, session_id)
    )


def lost_note(session_key: str, provider: Any) -> str:
    """A line for this run's jobs whose engine stopped while they ran (``outcome_unknown``)."""
    session_id = bt.provider_session(provider)[0]
    with _LOCK:
        seen = set(_SEEN.get(session_key, ()))
    lost = [
        t.description or t.id
        for t in (bt.STORE.tasks(session_id) if session_id else [])
        if t.status == bt.STATUS_OUTCOME_UNKNOWN and t.id not in seen
    ]
    if not lost:
        return ""
    return (
        f"The engine that ran {len(lost)} background job(s) stopped while they ran, so how "
        f"they ended is not known: {_named(lost)}."
    )


def _unread(session_key: str, provider: Any, found: str) -> bool:
    """Whether a turn of the run's jobs is pending, or an ended job's turn is still to come."""
    if found == WAKE:
        return True
    session_id = bt.provider_session(provider)[0]
    return bool(session_id) and _unread_end(session_key, session_id)


async def run_next_wake(
    session_key: str,
    provider: Any,
    seconds_left: float,
    margin: float,
    turns: int,
    turn_limit: int,
    ended: Any = None,
    *,
    stop_why: str = "",
) -> tuple[bool, str]:
    """For a run whose own loop reads each prompt (a sub-agent): ``(wake?, stop line)``.

    True when a turn its jobs started is pending and the run has a turn left
    (*turns* of *turn_limit*; the caller counts this one). False with no line once
    nothing is left to read. Past the deadline (*seconds_left* less *margin*, kept
    for the run's report), with no turn left, or when the caller gives *stop_why* (a
    limit of its own the run has reached, worded as the line's reason), the jobs still
    running are stopped, within half the margin, and the line names them. Whenever a
    line comes back, *ended* (the completion the run ends on) is marked
    :data:`WAKE_UNFINISHED`, so the run ends as unfinished work, its text and the line kept.
    """
    wake, note = await _run_next_wake(
        session_key, provider, seconds_left, margin, turns, turn_limit, stop_why
    )
    if note and ended is not None:
        try:
            ended.stop_reason = WAKE_UNFINISHED
        except Exception:  # noqa: BLE001 -- a frozen event keeps its own reason
            logger.debug("background jobs: the run's ending was not marked", exc_info=True)
    return wake, note


async def _run_next_wake(
    session_key: str,
    provider: Any,
    seconds_left: float,
    margin: float,
    turns: int,
    turn_limit: int,
    stop_why: str = "",
) -> tuple[bool, str]:
    if stop_why:
        found = await next_wake(session_key, provider, awake())
        if found == IDLE:
            return False, lost_note(session_key, provider)
        why = stop_why
    elif turns < turn_limit:
        found = await next_wake(session_key, provider, awake() + max(0.0, seconds_left - margin))
        if found == WAKE:
            begin_wake(session_key, provider)
            return True, ""
        if found == IDLE:
            return False, lost_note(session_key, provider)
        why = "the run reached its time limit"
    else:
        found = await next_wake(session_key, provider, awake())
        if found == IDLE:
            return False, lost_note(session_key, provider)
        why = f"the run reached its turn limit, {turn_limit}"
    unread = _unread(session_key, provider, found)
    # Never past the half of the margin kept for the run's own report.
    left = seconds_left - margin / 2
    timeout = max(0.0, min(_CANCEL_TIMEOUT_SECS, margin / 2, left))
    leftovers: dict[str, dict[str, Any]] = {}
    stopped = await stop_running(provider, f"Stopped: {why}.", timeout=timeout, left=leftovers)
    note = stopped_note(stopped, why=why, unread=unread, asked=timeout > 0, left=leftovers)
    return False, " ".join(p for p in (note, lost_note(session_key, provider)) if p)


async def read_wakes(
    session_key: str,
    provider: Any,
    until: float,
    read_one: Callable[[], Awaitable[str]],
    *,
    max_wakes: int,
    stop_secs: float = _CANCEL_TIMEOUT_SECS,
    on_unsettled: Callable[[], None] | None = None,
) -> tuple[list[str], str]:
    """Read every turn the run's jobs start, then end; ``(their texts, a stop line)``.

    *read_one* reads the pending turn through the run's own turn path (its gate,
    approvals and callbacks) and returns its text; each read ends at *until* too. At
    *until*, past *max_wakes* turns, or when a turn cannot be read, the jobs still
    running are stopped within *stop_secs* and the stop line says so; else it is
    empty. Such an error is the line, never raised: the run's own prompt already
    ran, and nothing may send it again. *on_unsettled* is called when the wait ends
    any way but with everything read (a cutoff, the cap, an error), so the caller
    can record the run as unfinished. A session that did not start with jobs on
    returns at once with nothing.
    """
    texts: list[str] = []
    wakes = 0
    error = ""
    cut = False
    while True:
        found = await next_wake(session_key, provider, until)
        if found == IDLE:
            lost = lost_note(session_key, provider)
            if lost and on_unsettled is not None:
                on_unsettled()  # a job's outcome is not known: not a finished run
            return texts, lost
        if found == WAKE and wakes < max_wakes:
            begin_wake(session_key, provider)
            try:
                text = await awake_bounded(read_one(), max(0.0, until - awake()))
            except asyncio.TimeoutError:
                found, cut = DEADLINE, True
            except Exception as exc:  # noqa: BLE001 -- reported in the result
                logger.warning("background jobs: a wake turn could not be read", exc_info=True)
                error = str(exc) or type(exc).__name__
            else:
                wakes += 1
                if text:
                    texts.append(text)
                continue
        if error:
            why = "a turn of its jobs could not be read"
        elif found == DEADLINE:
            why = "the run reached its time limit"
        else:
            why = f"the run read the most turns its jobs may start, {max_wakes}"
        unread = cut or _unread(session_key, provider, found)
        if on_unsettled is not None:
            on_unsettled()
        # Within *stop_secs*, and never into the other half of the reserve that is
        # left after *until* for the run's own report.
        left = until + stop_secs - awake()
        timeout = max(0.0, min(stop_secs, left))
        leftovers: dict[str, dict[str, Any]] = {}
        stopped = await stop_running(provider, f"Stopped: {why}.", timeout=timeout, left=leftovers)
        note = stopped_note(
            stopped, why=why, unread=unread, error=error, asked=timeout > 0, left=leftovers
        )
        return texts, " ".join(p for p in (note, lost_note(session_key, provider)) if p)


__all__ = [
    "awake",
    "awake_bounded",
    "DEADLINE",
    "FAILED_WAKE_PROMPT",
    "FAILED_WAKE_SETTLE_SECS",
    "IDLE",
    "MAX_RUN_WAKES",
    "WAKE",
    "WAKE_GRACE_SECS",
    "WAKE_UNFINISHED",
    "run_key",
    "admit",
    "admitted",
    "begin_wake",
    "has_work",
    "lost_note",
    "next_wake",
    "provider_for_session",
    "read_wakes",
    "run_next_wake",
    "release",
    "run_started",
    "stamp",
    "stop_running",
    "stop_after_run",
    "stopped_note",
    "track",
    "turn_pending",
]
