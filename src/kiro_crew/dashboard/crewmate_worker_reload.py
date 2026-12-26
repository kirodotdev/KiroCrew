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
one owed reload runs once however many turn ends start a try.

A chat that runs a Bot outside its own thread starts the servers added to the Bot
behind a preview (``bot_chat_own_servers``). :func:`reload_own_server_chats` reloads
those chats the same way when their servers change or the preview is switched.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The state attribute holding the slot keys owed a reload once they are idle.
#: Kept on the state, not the slot: ``_ChatSlot`` declares ``__slots__``.
OWED_ATTR = "_crewmate_reload_owed"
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


def _is_busy(state: Any, slot: Any, session_key: str) -> bool:
    from kiro_crew.dashboard.chat_handlers import _switch_target_busy

    provider = state.sessions.get_provider(session_key)
    if provider is not None and provider.has_active_turn():
        return True
    return bool(getattr(slot, "_queue", None)) or bool(
        _switch_target_busy(state, slot, session_key, provider)
    )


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

    key = getattr(slot, "key", "")
    try:
        if state._slots.get(key) is not slot:
            return GONE
        session_key = effective_session_key(slot)
        # Busy first: a worker still cold-starting has no provider yet, but its
        # turn is in flight (``slot.running``) and spawns on the kit it already
        # projected, so it keeps the reload owed for its turn end.
        if _is_busy(state, slot, session_key):
            _mark(state, slot, True, notice, on_reloaded)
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
            busy=lambda sk: _is_busy(state, slot, sk),
            notice=notice,
        )
    except Exception:  # noqa: BLE001 - a missed reload leaves the next spawn to read it
        logger.warning("Bot reload of %s failed", key, exc_info=True)
        return GONE
    if response.status == 409:
        _mark(state, slot, True, notice, on_reloaded)
        return BUSY
    if response.status >= 400:
        return GONE
    _mark(state, slot, False)
    logger.info("Bot session %s reloaded onto its updated spec", key)
    _run_on_reloaded(on_reloaded, key)
    return RELOADED


def _run_on_reloaded(on_reloaded: OnReloaded | None, key: str) -> None:
    if on_reloaded is None:
        return
    try:
        on_reloaded()
    except Exception:  # noqa: BLE001 - the reload itself has happened
        logger.warning("Bot reload of %s: its follow-up failed", key, exc_info=True)


def _workers_of(state: Any, member: str) -> list[Any]:
    """The live slots that are crewmate *member*'s own workers. Blocking (record reads)."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    record = KiroCrewConfig.load().agents.get(member)
    member_id = str(getattr(record, "member_id", "") or "") if record is not None else ""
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
    """
    try:
        workers = await asyncio.to_thread(_workers_of, state, member)
    except Exception:  # noqa: BLE001 - no roster names no worker
        logger.debug("Bot reload: workers of %s unreadable", member, exc_info=True)
        return {}
    return {slot.key: await reload_if_idle(state, slot, notice=notice) for slot in workers}


def schedule_reload_workers(
    state: Any, member: str, *, notice: str = _NOTICE
) -> "asyncio.Task[dict[str, str]] | None":
    """:func:`reload_workers` as a task, so the route that changed the file answers first."""
    if state is None or not member:
        return None
    return _spawn(state, reload_workers(state, member, notice=notice))


def _spawn(state: Any, work: Coroutine[Any, Any, _T]) -> "asyncio.Task[_T] | None":
    """Run *work* as a task *state* holds until it is done; ``None`` with no running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        work.close()
        return None
    task = loop.create_task(work)
    tasks = getattr(state, "_crewmate_reload_tasks", None)
    if not isinstance(tasks, set):
        tasks = set()
        state._crewmate_reload_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


_CHAT_NOTICE = (
    "Session reloaded because the MCP servers this chat gets from its Bot changed. "
    "The conversation is kept."
)


async def reload_own_server_chats(state: Any) -> dict[str, str]:
    """Reload each live chat whose servers from its Bot are not the ones it runs with.

    Only chats that run a Bot outside its own thread, on a harness that starts those
    servers; one whose servers are unchanged keeps its process. Returns
    ``{slot key: outcome}``. Never raises.
    """
    from kiro_crew import bot_chat_own_servers as own
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.dashboard.chat_utils import effective_session_key

    out: dict[str, str] = {}
    for slot in list(getattr(state, "_slots", {}).values()):
        try:
            key = effective_session_key(slot)
            if not own.is_own_chat_key(key):
                continue
            provider = state.sessions.get_provider(key)
            if provider is not None and not own.carries_limits(capabilities_of(provider).backend):
                continue
            if not await asyncio.to_thread(own.changed, key):
                continue
        except Exception:  # noqa: BLE001 - one unreadable chat must not stop the others
            logger.debug("Bot reload: %r unreadable", getattr(slot, "key", ""), exc_info=True)
            continue
        out[slot.key] = await reload_if_idle(state, slot, notice=_CHAT_NOTICE)
    return out


def schedule_reload_own_server_chats(state: Any) -> "asyncio.Task[dict[str, str]] | None":
    """:func:`reload_own_server_chats` as a task, so the route or applier that saw the
    change goes on first."""
    return None if state is None else _spawn(state, reload_own_server_chats(state))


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
