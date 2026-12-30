"""Hot-reload a crewmate's own sessions when what they may mount changes.

A live agent process mounts its MCP servers and skills once, at session start.
A worker mounts every capability its crewmate's file approves
(option A: nothing is picked per hand-off), so a capability approved mid-task --
a ``request_capabilities`` card applied, or the user adding it in the crewmate's
advanced settings -- lands in the file while the RUNNING worker still lacks it.
Here the gateway reloads that same worker: the same teardown the tab menu's
Reload session runs (``chat_api.session_relaunch.reload_slot_session``), so the
process is relaunched, re-reads its spec (``mate_worker.worker_session_spec``
merges the updated file) and resumes the SAME conversation. No new worker is
opened.

Only an idle session is reloaded. A worker that reported a gap has ended its
turn, so it is idle by then. A busy one (a turn in flight, a queued message,
attached sub-agents) is marked, and reloaded the next time one of its turns
ends (:func:`note_turn_end`, from ``chat_turn.queue_cycle._end_turn_tail``): a
few short tries, each re-checking that it is idle, since the turn end itself
runs while the turn still holds the slot, and that the reload is still owed, so
one owed reload runs once however many turn ends start a try. A queued notice is no
queued message: it starts no turn, so no turn end would come.

A background job that runs does not make a session busy: a setting its owner changed
applies now, and the teardown stops the job. The chat then gets a turn that names what
was stopped (``interrupted_job_turns.wake_after_reload``), since the end it waits for
never comes. A job that has just ended does, until the turn its end starts has read the
result, which the teardown would lose.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

logger = logging.getLogger(__name__)

#: The state attribute holding the slot keys owed a reload once they are idle.
#: Kept on the state, not the slot: ``_ChatSlot`` declares ``__slots__``.
OWED_ATTR = "_crewmate_reload_owed"
#: The slot keys whose owed reload a timer tries again (:func:`_retry_after_result`).
RESULT_TIMERS_ATTR = "_crewmate_reload_result_timers"
#: Tries after a turn end before giving up until the next one, and their spacing.
RETRIES = 6
RETRY_SECS = 0.5

#: Reload outcomes.
RELOADED = "reloaded"
BUSY = "busy"
NOT_RUNNING = "not_running"
GONE = "gone"

_NOTICE = (
    "Session reloaded so it picks up capabilities added to this Bot's worker. "
    "The conversation is kept."
)


#: Called with no arguments once the reload it was passed with has happened.
OnReloaded = Callable[[], None]


def _owed(state: Any) -> dict[str, tuple[str, OnReloaded | None]]:
    """``{slot key: (notice, on_reloaded)}`` for the slots owed a reload, each with
    what its reload was asked with, so a reload deferred to a turn end says the same
    thing and runs the same callback, once, when it happens."""
    owed = getattr(state, OWED_ATTR, None)
    if not isinstance(owed, dict):
        owed = {}
        setattr(state, OWED_ATTR, owed)
    return owed


def is_owed(state: Any, slot: Any) -> bool:
    """Whether *slot* still owes a reload onto its updated spec."""
    return getattr(slot, "key", "") in _owed(state)


def _mark(
    state: Any,
    slot: Any,
    owed: bool,
    notice: str = _NOTICE,
    on_reloaded: OnReloaded | None = None,
) -> None:
    key = getattr(slot, "key", "")
    if owed:
        _owed(state)[key] = (notice, on_reloaded)
    else:
        _owed(state).pop(key, None)


def _with_owed(state: Any, key: str, on_reloaded: OnReloaded | None) -> OnReloaded | None:
    """*on_reloaded* after the callback *key*'s owed reload was asked with, which this
    reload does the work of (runtime fabric on: a grant's notice is only told by it)."""
    before = _owed(state).get(key, ("", None))[1]
    if before is None or on_reloaded is None or before is on_reloaded:
        return on_reloaded or before

    def both() -> None:
        _run_on_reloaded(before, key)
        _run_on_reloaded(on_reloaded, key)

    return both


def _is_busy(state: Any, slot: Any, session_key: str) -> bool:
    from kiro_crew.dashboard.chat_handlers import _switch_target_busy
    from kiro_crew.dashboard.slot_queue_repository import without_notices

    provider = state.sessions.get_provider(session_key)
    if provider is not None and provider.has_active_turn():
        return True
    return bool(without_notices(getattr(slot, "_queue", None))) or bool(
        _switch_target_busy(state, slot, session_key, provider)
    )


def _result_due(state: Any, session_key: str) -> bool:
    """Whether a job of the session has ended and its result is still to be read: the turn
    its end starts is to come, at most ``WAKE_GRACE_SECS`` long, or waits unread."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard.background_tasks import agent_turn_pending

    provider = state.sessions.get_provider(session_key)
    session_id, backend = bt.provider_session(provider)
    if not session_id:
        return False
    # The only turn a KAS session starts itself is a job's.
    waits_unread = backend == bt.BACKEND_KAS and agent_turn_pending(provider)
    return waits_unread or bt.STORE.wake_may_follow(session_id)


def _retry_after_result(state: Any, slot: Any) -> None:
    """Try the reload *slot* owes when the wait for a due result's turn is over: without
    such a turn, no turn end would start the try. One timer per slot at a time."""
    from kiro_crew.agent_sdk.background_tasks import WAKE_GRACE_SECS

    timers = getattr(state, RESULT_TIMERS_ATTR, None)
    if not isinstance(timers, set):
        timers = set()
        setattr(state, RESULT_TIMERS_ATTR, timers)
    key = getattr(slot, "key", "")
    if key in timers:
        return
    timers.add(key)

    def try_again() -> None:
        timers.discard(key)
        note_turn_end(state, slot)

    asyncio.get_running_loop().call_later(WAKE_GRACE_SECS, try_again)


async def reload_if_idle(
    state: Any,
    slot: Any,
    *,
    notice: str = _NOTICE,
    on_reloaded: OnReloaded | None = None,
) -> str:
    """Reload *slot*'s agent process now when it is idle; mark it pending when busy.

    Returns :data:`RELOADED`, :data:`BUSY` (marked, reloaded at its next turn
    end), :data:`NOT_RUNNING` (no live process: its next spawn reads the new
    spec anyway) or :data:`GONE`. Never raises. *on_reloaded* runs once the
    process actually runs on the new spec: here on :data:`RELOADED` or
    :data:`NOT_RUNNING`, or later, when the reload a :data:`BUSY` answer left owed
    succeeds at a turn end. A reload that ends :data:`GONE` never runs it.
    """
    from kiro_crew.dashboard.chat_handlers import reload_slot_session
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.interrupted_job_turns import running_jobs, wake_after_reload
    from kiro_crew.edition_locks import runtime_fabric_on

    key = getattr(slot, "key", "")
    if runtime_fabric_on():
        on_reloaded = _with_owed(state, key, on_reloaded)
    jobs: list[tuple[str, str]] = []

    def result_due(session_key: str) -> bool:
        jobs[:] = running_jobs(state, key)  # the last read before the teardown stops them
        return _result_due(state, session_key)

    try:
        if state._slots.get(key) is not slot:
            return GONE
        session_key = effective_session_key(slot)
        # Busy first: a worker still cold-starting has no provider yet, but its
        # turn is in flight (``slot.running``) and spawns on the kit it already
        # projected, so it keeps the reload owed for its turn end.
        if _is_busy(state, slot, session_key) or _result_due(state, session_key):
            _mark(state, slot, True, notice, on_reloaded)
            if _result_due(state, session_key):
                _retry_after_result(state, slot)
            return BUSY
        if state.sessions.get_provider(session_key) is None:
            _mark(state, slot, False)
            _run_on_reloaded(on_reloaded, key)
            return NOT_RUNNING
        response = await reload_slot_session(
            state,
            slot,
            key,
            still_ours=lambda _after: state._slots.get(key) is slot,
            denied=lambda _session_key: None,
            busy=lambda sk: _is_busy(state, slot, sk) or _result_due(state, sk),
            refuse_if=result_due,  # a job can end while the reset waits for its lock
            notice=notice,
        )
    except Exception:  # noqa: BLE001 - a missed reload leaves the next spawn to read it
        logger.warning("Bot reload of %s failed", key, exc_info=True)
        return GONE
    if response.status == 409:
        _mark(state, slot, True, notice, on_reloaded)
        if _result_due(state, session_key):
            _retry_after_result(state, slot)
        return BUSY
    if response.status >= 400:
        return GONE
    _mark(state, slot, False)
    logger.info("Bot session %s reloaded onto its updated spec", key)
    _run_on_reloaded(on_reloaded, key)
    _run_on_reloaded(lambda: wake_after_reload(state, slot, jobs), key)
    return RELOADED


async def reload_unless_held(state: Any, slot: Any, *, notice: str) -> str:
    """:func:`reload_if_idle` for a reload nobody asked for now, by a caller that
    keeps its own account of what it owes: a chat a background job holds (a running
    job, or its wake still to come) is :data:`BUSY` too, read again in the reload's
    two locks and in the lock hold of the session pop itself, as is one whose reload
    or switch is under way. Nothing is marked owed here, so no turn end runs this
    reload over a job. A reload the chat owes another caller is claimed once the
    chat is free, as a turn-end try claims it: the one reload then runs with that
    reload's notice and callback, and stays owed when it is refused. Never raises.
    """
    from kiro_crew.dashboard.background_tasks import jobs_held
    from kiro_crew.dashboard.chat_handlers import reload_slot_session
    from kiro_crew.dashboard.chat_utils import effective_session_key

    key = getattr(slot, "key", "")
    claimed, on_reloaded, outcome = None, None, GONE

    def held(session_key: str) -> bool:
        return jobs_held(state.sessions.get_provider(session_key))

    try:
        if state._slots.get(key) is not slot:
            return GONE
        session_key = effective_session_key(slot)
        if slot._lock.locked() or held(session_key) or _is_busy(state, slot, session_key):
            return BUSY
        claimed = _owed(state).pop(key, None)
        notice, on_reloaded = claimed or (notice, None)
        if state.sessions.get_provider(session_key) is None:
            outcome = NOT_RUNNING
        else:
            response = await reload_slot_session(
                state,
                slot,
                key,
                still_ours=lambda _after: state._slots.get(key) is slot,
                denied=lambda _session_key: None,
                busy=lambda sk: held(sk) or _is_busy(state, slot, sk),
                refuse_if=held,
                notice=notice,
            )
            status = response.status
            outcome = BUSY if status == 409 else GONE if status >= 400 else RELOADED
    except Exception:  # noqa: BLE001 - a missed reload leaves the next spawn to read it
        logger.warning("Bot reload of %s failed", key, exc_info=True)
    if outcome in (RELOADED, NOT_RUNNING):
        _run_on_reloaded(on_reloaded, key)
    elif claimed is not None and outcome == BUSY:
        _owed(state)[key] = claimed  # owed again, as after a turn-end try that finds it busy
    elif claimed is not None:
        _owed(state).setdefault(key, claimed)  # failed: still owed, as after such a try
    return outcome


def also_on_reloaded(state: Any, slot: Any, on_reloaded: OnReloaded) -> None:
    """Run *on_reloaded* too once the reload *slot* owes has happened. That reload
    keeps the notice and the callback it was asked with, which runs first. Adding
    the same *on_reloaded* again changes nothing."""
    key = getattr(slot, "key", "")
    if key not in _owed(state):
        return
    notice, first = _owed(state)[key]
    if getattr(first, "also", None) is on_reloaded:
        return

    def both() -> None:
        _run_on_reloaded(first, key)
        on_reloaded()

    setattr(both, "also", on_reloaded)  # noqa: B010 - a function has no such field
    _owed(state)[key] = (notice, both)


def _run_on_reloaded(on_reloaded: OnReloaded | None, key: str) -> None:
    if on_reloaded is None:
        return
    try:
        on_reloaded()
    except Exception:  # noqa: BLE001 - the reload itself has happened
        logger.warning("Bot reload of %s: its follow-up failed", key, exc_info=True)


def _member_id_of(member: str) -> str:
    """The id crewmate *member*'s workers are known by; ``""`` when it has none. Blocking."""
    from kiro_crew.config.loader import KiroCrewConfig

    record = KiroCrewConfig.load().agents.get(member)
    return str(getattr(record, "member_id", "") or "") if record is not None else ""


def _workers_of(state: Any, member: str) -> list[Any]:
    """The live slots that are crewmate *member*'s own workers. Blocking (record reads)."""
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    member_id = _member_id_of(member)
    if not member_id:
        return []
    out = []
    for slot in list(state._slots.values()):
        try:
            rec = read_session_execution(slot_history_key(slot))
        except Exception:  # noqa: BLE001 - an unreadable record is not a worker
            continue
        if (
            rec is not None
            and getattr(rec, "template_id", "") == MATE_WORKER_AGENT
            and str(getattr(rec, "member_id", "")) == member_id
        ):
            out.append(slot)
    return out


async def reload_workers(state: Any, member: str, *, notice: str = _NOTICE) -> dict[str, str]:
    """Reload every live worker of crewmate *member* (idle now, busy at turn end).

    Each reloaded chat gets *notice*. Returns ``{slot key: outcome}``. Never raises.
    A worker with no chat (a hidden scheduled job that keeps its session between runs)
    is ended the same way (``crewmate_worker_running.end_chatless``) and is not in the
    answer.
    """
    try:
        workers = await asyncio.to_thread(_workers_of, state, member)
    except Exception:  # noqa: BLE001 - no roster names no worker
        logger.debug("Bot reload: workers of %s unreadable", member, exc_info=True)
        return {}
    outcomes = {slot.key: await reload_if_idle(state, slot, notice=notice) for slot in workers}
    from kiro_crew.dashboard.crewmate_worker_running import end_chatless

    try:
        await end_chatless(state, await asyncio.to_thread(_member_id_of, member))
    except Exception:  # noqa: BLE001 - its next start reads the file anyway
        logger.warning("Bot reload: a worker of %s with no chat was not ended", member)
    return outcomes


def schedule_reload_workers(
    state: Any, member: str, *, notice: str = _NOTICE
) -> "asyncio.Task[dict[str, str]] | None":
    """:func:`reload_workers` as a task, so the route that changed the file answers first."""
    if state is None or not member:
        return None
    return _spawn(state, reload_workers(state, member, notice=notice))


def schedule_reload(state: Any, slot: Any, *, notice: str) -> "asyncio.Task[str] | None":
    """:func:`reload_if_idle` as a task, for a caller on the loop that does not wait."""
    return _spawn(state, reload_if_idle(state, slot, notice=notice))


def _spawn(state: Any, reload: Coroutine[Any, Any, Any]) -> "asyncio.Task[Any] | None":
    """*reload* as a task the state holds until it ends; None with no running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        reload.close()
        return None
    task = loop.create_task(reload)
    tasks = getattr(state, "_crewmate_reload_tasks", None)
    if not isinstance(tasks, set):
        tasks = set()
        state._crewmate_reload_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


async def _retry(state: Any, slot: Any) -> None:
    key = getattr(slot, "key", "")
    for attempt in range(RETRIES):
        await asyncio.sleep(RETRY_SECS * (attempt + 1))
        # Claim what is owed: another turn end's retry, or a direct reload, may
        # already have run it, and one owed reload tears the chat down once.
        owed = _owed(state).pop(key, None)
        if owed is None:
            return
        notice, on_reloaded = owed
        outcome = await reload_if_idle(state, slot, notice=notice, on_reloaded=on_reloaded)
        if outcome == GONE:
            # A failed reload stays owed for the next turn end.
            _owed(state).setdefault(key, owed)
        if outcome != BUSY:
            return


def note_turn_end(state: Any, slot: Any) -> None:
    """At a top-level turn end: run a reload this slot owes once it is idle. Never raises."""
    if is_owed(state, slot):
        _spawn(state, _retry(state, slot))
