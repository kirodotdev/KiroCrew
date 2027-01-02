"""``GET /v1/crew/owner/bots/{slug}/health``: whether one Bot's own chat is moving.

The answer says whether a turn runs in the Bot's chat, the state of its engine process
and how many messages wait. For a running turn it also says when the turn started, when
something last happened in it, what it waits for and whether it is stalled.

``idle`` is said only when every source of work in :data:`SOURCES` was read and is empty.
Each source answers a :class:`Read`, and only an exact "empty" counts: one that cannot be
read, is not there yet or raises makes ``status`` ``unknown``, as work that is there does.
The engine's own background sub-agents count when the gateway knows of them (a background
task of kind ``subagent``); it does not know of all of them.

The verdict is the dashboard's own: ``session_health.SessionHealthMonitor`` classifies the
same snapshot ``GET /api/sessions/health`` is made from, with its threshold
(``STALL_AFTER_SECS``). Nothing here decides on its own that a turn is stuck. The log scan
that route adds as a second source is left out: it names log lines, not states.

"When something last happened" needs a look at the turn from time to time, because the
monitor remembers when a turn's progress marks last moved only from one look to the next.
A gateway with no dashboard open has no timer that looks, so :func:`watch` starts one with
each turn of a Bot's chat, and it ends with the turn. No timer runs while no Bot turn does.

No event tells a change: a client reads this route when it wants to know.

Who may call: the machine owner, and the owner's ``owner_remote`` credential with
``bots:restart`` for the Bots it made.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import sys
import time
import weakref
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from aiohttp import web

from kiro_crew.dashboard import session_health
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.crew_api_owner_bot_config import (
    _resolve_bot,
    audit_gated,
    remote_refusal,
)
from kiro_crew.messaging.link import canonical_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

OPERATION: Final = "crew_api.owner_bots.health"

#: How often a running Bot turn is looked at.
SAMPLE_SECS: Final = 5.0

IDLE: Final = "idle"
RUNNING: Final = "running"
UNKNOWN: Final = "unknown"
NONE: Final = "none"

APPROVAL: Final = "approval"
QUESTION: Final = "question"
WORKERS: Final = "workers"
TIMER: Final = "timer"
RATE_LIMIT: Final = "rate_limit"
RETRY: Final = "retry"
ENGINE: Final = "engine"
#: Everything ``waiting_for`` can say.
WAITS: Final = (NONE, APPROVAL, QUESTION, WORKERS, TIMER, RATE_LIMIT, RETRY, ENGINE)

_WAIT_OF: Final = {
    session_health.HEALTH_WAITING_PERMISSION: APPROVAL,
    session_health.HEALTH_WAITING_INPUT: QUESTION,
    session_health.HEALTH_WAITING_CHILDREN: WORKERS,
    session_health.HEALTH_WAITING_DEPENDENCY: TIMER,
}

#: The verdicts' memory of when each Bot chat last moved. Its own monitor: the
#: dashboard's forgets a chat its own snapshot leaves out.
_MONITOR = session_health.SessionHealthMonitor(include_log_scan=False)
_WATCHES: weakref.WeakKeyDictionary[Any, asyncio.Task[None]] = weakref.WeakKeyDictionary()


async def _engine_state(state: DashboardState, key: str) -> str:
    """``running``, ``stopped`` (the process is dead), ``starting``, ``not_started``, or
    ``unknown`` when the engine cannot be asked."""
    try:
        alive = await state.sessions.is_provider_alive(key)
    except Exception:  # noqa: BLE001 - what cannot be read is not said to have stopped
        logger.warning("Bot health: the engine of %s cannot be asked", key, exc_info=True)
        return UNKNOWN
    if alive is None:
        return "starting" if state.sessions.start_in_flight(key) else "not_started"
    return "running" if alive else "stopped"


#: Per chat, the retry notice last seen newest and the engine's event count then.
_NOTICE_SEEN: weakref.WeakKeyDictionary[Any, tuple[int, int | None]] = weakref.WeakKeyDictionary()


def _engine_events(slot: _ChatSlot) -> int | None:
    """How many events the engine has sent for this prompt, thinking included."""
    client = getattr(slot, "_acp_client", None)
    handle = getattr(client, "_handle", None) or client
    count = getattr(getattr(handle, "last_prompt_stats", None), "event_count", None)
    return count if isinstance(count, int) else None


def _quiet_since(slot: _ChatSlot, row: dict[str, Any]) -> bool:
    """Whether the engine has sent nothing since *row*, the newest, was first seen.
    Thinking writes no row, so the engine's own event count tells."""
    count = _engine_events(slot)
    seen = _NOTICE_SEEN.get(slot)
    if seen is None or seen[0] != id(row):
        _NOTICE_SEEN[slot] = (id(row), count)
        return True
    return seen[1] == count


def _gateway_retry(slot: _ChatSlot, recovering: bool) -> str | None:
    """``rate_limit`` or ``retry`` while the gateway's own retry of a failed request is
    pending: its notice, sent before the turn's first output or after it, is still the
    newest row (the replay's own rows aside) and the engine has sent nothing since; or,
    while the monitor calls the turn *recovering*, the engine has not answered the
    re-send."""
    from kiro_crew.dashboard import chat_utils as cu
    from kiro_crew.dashboard.state import _TURN_CONTINUING_INJECT_KINDS

    throttled = {cu.TRANSIENT_NOTICE_THROTTLE_RETRYING, cu.TRANSIENT_NOTICE_THROTTLE_RESUMING}
    pending = throttled | {cu.TRANSIENT_NOTICE_RETRYING, cu.TRANSIENT_NOTICE_RESUMING}
    newest: dict[str, Any] | None = None
    notice = None
    for row in reversed(slot.messages[-20:]):
        meta = row.get("meta") or {}
        if row.get("role") == "inject" and meta.get("injectKind") in _TURN_CONTINUING_INJECT_KINDS:
            continue
        newest = row if newest is None else newest
        notice = meta.get(cu.TRANSIENT_NOTICE_META_KEY) if row.get("role") == "error" else None
        if notice is not None:
            break
    waits = notice in pending and newest is row and _quiet_since(slot, row)
    if not waits and not (recovering and _engine_silent(slot)):
        return None
    # A notice that is not the newest row tells the cause of its own ladder only: a
    # retry of another one (gateway capacity, a lost pipe) has no notice in this scan.
    raised = {attr for attr, _label in session_health._RECOVERY_COUNTERS if getattr(slot, attr, 0)}
    own = waits or raised == {"_transient_5xx_retries"}
    return RATE_LIMIT if own and notice in throttled else RETRY


def _engine_retry(slot: _ChatSlot) -> str | None:
    """``rate_limit`` or ``retry`` while the engine itself retries a failed request, else
    None: the engine's retry notice is the chat's last row and the engine has sent
    nothing since, thinking included."""
    from kiro_crew.dashboard import gateway_notice as gn

    rows = slot.messages[-1:]
    meta = (rows[0].get("meta") or {}) if rows and rows[0].get("role") == "notice" else {}
    if meta.get(gn.GATEWAY_NOTICE_META_KEY) != gn.GATEWAY_NOTICE_HARNESS_API_RETRY:
        return None
    if not _quiet_since(slot, rows[0]):
        return None
    args = meta.get(gn.GATEWAY_NOTICE_ARGS_KEY) or {}
    throttled = args.get("reason") == "rate_limit" or args.get("status") == 429
    return RATE_LIMIT if throttled else RETRY


def _engine_silent(slot: _ChatSlot) -> bool:
    """Whether the turn has no word from its engine yet: it is starting, or was asked
    and has sent nothing back."""
    client = getattr(slot, "_acp_client", None)
    if client is None:
        return True
    handle = getattr(client, "_handle", None) or client
    if hasattr(handle, "first_event_due_since"):  # a session handle (kiro-cli, KAS, codex)
        return isinstance(handle.first_event_due_since, (int, float))
    # A per-session AcpClient (Claude Code by default): its engine is not up yet, or
    # nothing came back since this prompt's stats were reset.
    # shortcut: the count of the turn before is read until this prompt is written,
    # a moment once the engine is up; upgrade to a marker on AcpClient if that shows.
    if not getattr(client, "_spawned", False):
        return True
    count = getattr(getattr(client, "last_prompt_stats", None), "event_count", None)
    return isinstance(count, int) and count == 0


def _turn(state: DashboardState, slot: _ChatSlot) -> dict[str, Any] | None:
    """The running turn's fields, or ``None`` when no turn runs. On the loop."""
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    children = session_health._children_by_parent(state.subagents) if state.subagents else {}
    session_key = session_key_for(slot.key, getattr(slot, "linked_session_key", "") or "")
    mono_now = time.monotonic()
    snap = session_health.snapshot_slot(
        slot, children_running=children.get(session_key, 0), mono_now=mono_now
    )
    # An idle chat is classified too: that is how the monitor forgets the ended turn.
    health = _MONITOR.classify_slot(snap, mono_now=mono_now)
    if health is None or not slot.turn_running:
        return None
    kind = health.classification
    if kind in _WAIT_OF:
        waiting_for = _WAIT_OF[kind]
    elif gateway_retry := _gateway_retry(slot, kind == session_health.HEALTH_RECOVERING):
        waiting_for = gateway_retry
    elif engine_retry := _engine_retry(slot):
        waiting_for = engine_retry
    elif _engine_silent(slot):
        waiting_for = ENGINE
    else:
        waiting_for = NONE
    wall_now = time.time()
    # Not ``health.age_secs``: that reads 0 through a scheduled retry wait.
    quiet = _MONITOR.progress_age(health.key, mono_now)
    started = slot.turn_started_wall() or wall_now
    return {
        "started_at": int(started),
        "last_activity_at": int(
            max(started, wall_now - (health.age_secs if quiet is None else quiet))
        ),
        "waiting_for": waiting_for,
        "stalled": kind == session_health.HEALTH_STALLED,
    }


class Read(enum.Enum):
    """What one look at one source of work found."""

    EMPTY = "empty"
    WORK = "work"
    UNKNOWN = "unknown"

    @classmethod
    def of(cls, *found: object) -> Read:
        """WORK when any of *found* is True, EMPTY when every one is an exact False.
        Anything else, ``None`` and an empty list included, was not read."""
        if any(answer is True for answer in found):
            return cls.WORK
        return cls.EMPTY if all(answer is False for answer in found) else cls.UNKNOWN


class _Chat(NamedTuple):
    """The Bot's own chat to look at. *slot* is None when it is not open."""

    state: DashboardState
    slot: _ChatSlot | None
    key: str
    session: str


async def _task_store(chat: _Chat) -> Read:
    """Sub-agents that wait to start: their rows may be on disk alone."""
    subs: Any = chat.state.subagents
    # A store that should be open and is not counts as no rows below.
    if subs._admission.taskq_required_but_unavailable() is not None:
        return Read.UNKNOWN
    count = await subs.queued_count_or_none_async(chat.session)
    return Read.of(count > 0 if isinstance(count, int) else None)


async def _queue(chat: _Chat) -> Read:
    """Messages that wait: the chat's own, a channel's, and a wake or a report for it. A
    chat that is not open keeps its own in its transcript's first line."""
    from kiro_crew.dashboard import mate_thread_wakes
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry

    if chat.slot is not None:
        own: bool | None = holds_sendable_entry(chat.slot._queue)
    else:
        log: Any = chat.state.conversation_log
        meta, readable = await asyncio.to_thread(log.get_metadata_status, chat.session)
        rows = meta.get("queued_prompts", [])
        own = bool(rows) if readable is True and isinstance(rows, list) else None
    slack = sys.modules.get("kiro_crew.slack.events_queue")  # not loaded: it holds nothing
    return Read.of(
        own,
        chat.state.sessions.has_queued(chat.session),
        slack is not None and slack.held_while_slack_down(chat.session),
        mate_thread_wakes.has_pending(chat.state, chat.key),
        mate_thread_wakes.flush_reads(chat.state, chat.key),
    )


async def _sub_agents(chat: _Chat) -> Read:
    """Sub-agents that run or end, as ``background_wake_absent`` counts them."""
    subs: Any = chat.state.subagents
    running = subs.running_agents_for(chat.session)
    return Read.of(
        bool(running) if isinstance(running, list) else None,
        subs.has_in_memory_pending_work_for(chat.session),
        subs.has_current_execution_for(chat.session),
    )


async def _sub_agent_results(chat: _Chat) -> Read:
    """Results of ended sub-agents that the chat has not read: on their way, queued, kept by
    a person's Stop, or waiting to be summed up."""
    from kiro_crew.dashboard.chat_utils_completion import _slot_holds_delivery

    slot = chat.slot
    return Read.of(
        slot is not None
        and (_slot_holds_delivery(slot) or bool(slot._held_reports or slot._pending_synthesis)),
    )


async def _workflows(chat: _Chat) -> Read:
    """Kiro Crew workflows, until the result is in the chat. There is no service until its
    runs are read back."""
    from kiro_crew.dashboard.workflow_inject import DELIVERY_TASK

    name = f"{DELIVERY_TASK}{chat.session}"
    return Read.of(
        chat.state.workflow_service.registry.has_pending_work_for(chat.session),
        any(t.get_name() == name and not t.done() for t in chat.state._background_tasks),
    )


async def _engine_work(chat: _Chat) -> Read:
    """Kiro Workflows runs and background tasks inside the engine."""
    from kiro_crew.agent_sdk.background_tasks import STORE
    from kiro_crew.dashboard import kas_workflow_triggers, slot_retention
    from kiro_crew.dashboard.handlers import kas_workflows

    return Read.of(
        # Rows that cannot be read answer True there.
        slot_retention.session_run_held(chat.state, chat.session, chat.key),
        # A shell Claude Code started and may never tell the end of; a job's wake too.
        chat.session in STORE.live_session_keys(),
        kas_workflow_triggers.reconnect_due(chat.key),
        # The reconnects of this start are not done: any chat may still get one.
        any(not task.done() for task in kas_workflows._BOOT_RECOVERY),
    )


async def _holds(chat: _Chat) -> Read:
    """What the idle sweep keeps a chat for, so a new kind of it counts here too."""
    from kiro_crew.dashboard import slot_retention

    if chat.slot is not None:
        return Read.of(slot_retention.work_holds_slot(chat.state, chat.slot))
    return Read.of(bool(chat.state.pending_coordinator_approvals(chat.key)))


async def _turns(chat: _Chat) -> Read:
    """A turn the chat does not show, or a compaction."""
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    if chat.state._slots.get(chat.key) is not chat.slot:
        return Read.UNKNOWN  # opened, closed or replaced since: another chat was read
    return Read.of(
        chat.state.sessions.is_compacting(chat.session),
        _held(chat.state, {chat.session, session_key_for(chat.key, "")}),
    )


#: Every source of work of a Bot's chat. The ones that leave the loop come first, so the
#: rest, the turn and the queue of an open chat are of one moment. ``wake_lineage`` reads the
#: same ones of a worker's chat and names there which it does not use, and why.
SOURCES: Final[dict[str, Callable[[_Chat], Awaitable[Read]]]] = {
    "task_store": _task_store,
    "queue": _queue,
    "sub_agents": _sub_agents,
    "sub_agent_results": _sub_agent_results,
    "workflows": _workflows,
    "engine_work": _engine_work,
    "holds": _holds,
    "turns": _turns,
}


async def read_work(chat: _Chat, names: Iterable[str] = tuple(SOURCES)) -> dict[str, Read]:
    """What each of :data:`SOURCES` in *names* says of *chat*. One that raises is ``UNKNOWN``."""
    reads: dict[str, Read] = {}
    for name in names:
        try:
            reads[name] = await SOURCES[name](chat)
        except Exception:  # noqa: BLE001 - what cannot be read may be there
            logger.warning("Bot health: %s of %s not read", name, chat.session, exc_info=True)
            reads[name] = Read.UNKNOWN
    return reads


# ── the timer ────────────────────────────────────────────────────────


def watch(state: DashboardState, slot: _ChatSlot) -> None:
    """Look at *slot*'s turn until it ends, when *slot* is a Bot's own chat. Called as a
    turn starts, before its engine does. On the loop; never raises."""
    try:
        from kiro_crew.members import DM_SLOT_MODE

        if slot.mode != DM_SLOT_MODE or not slot.agent:
            return
        running = _WATCHES.get(slot)
        if running is not None and not running.done():
            return
        task = asyncio.get_running_loop().create_task(_watch(state, slot, slot.agent))
        _WATCHES[slot] = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Bot health watch not started: %s", type(exc).__name__)


async def _watch(state: DashboardState, slot: _ChatSlot, bot: str) -> None:
    """Look at the turn every :data:`SAMPLE_SECS` until it ends, so the monitor sees when
    it last moved."""
    while True:
        try:
            turn = _turn(state, slot)
        except Exception as exc:  # noqa: BLE001 - a look that fails is tried again
            logger.warning("Bot health of %s not read: %s", bot, type(exc).__name__)
            turn = None
        if turn is None and not slot.turn_running:
            return
        await asyncio.sleep(SAMPLE_SECS)


# ── the route ────────────────────────────────────────────────────────────────


async def _health(request: web.Request) -> web.StreamResponse:
    from kiro_crew import members
    from kiro_crew.dashboard.chat_handlers import _cancel_target
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    denied = await _host_owner_refusal(request, OPERATION)
    if denied is not None:
        return denied
    resolved = await _resolve_bot(request)
    if isinstance(resolved, web.Response):
        return resolved
    name, cfg = resolved
    if (refused := await remote_refusal(request, name, cfg, OPERATION)) is not None:
        return refused
    state: DashboardState = request.app["state"]
    key = await asyncio.to_thread(_bot_thread, members.member_slug(name, cfg), name)
    slot = state._slots.get(key) if key else None
    # Known to be open but not built yet (the restore after a restart has not reached
    # it, or deferred it): what it holds cannot be read.
    # Before startup has found every chat, a bound chat with no slot may still be on
    # its way back: the restore that ``slot_exists`` reports may not have begun yet.
    unread = key is None or (
        slot is None
        and bool(key)
        and (state.slot_exists(key) or bool(getattr(state, "slot_list_rebuilding", False)))
    )
    # A chat that is not open can still have sub-agents and a live engine.
    if slot is not None:
        session = _cancel_target(slot)
    else:
        session = session_key_for(key, "") if key else ""
    if unread:
        engine = UNKNOWN
    else:
        engine = await _engine_state(state, session) if session else "not_started"
    # ``{}`` for a Bot that never had a chat: the binding was read and names none.
    chat = _Chat(state, slot, key or "", session)
    reads = await read_work(chat) if session and not unread else {}
    # No await from here to the answer: the turn and the queue are of one moment.
    try:
        turn = _turn(state, slot) if slot is not None else None
    except Exception:  # noqa: BLE001 - a turn that cannot be read may run
        logger.warning("Bot health: the turn of %s not read", session, exc_info=True)
        turn, unread = None, True
    if turn is not None:
        status: str = RUNNING
    elif not unread and all(read is Read.EMPTY for read in reads.values()):
        status = IDLE
    else:
        status = UNKNOWN
        if slot is None and reads.get("turns") is not Read.EMPTY:
            engine = UNKNOWN
    return web.json_response(
        {
            "object": "bot.health",
            "bot": name,
            "status": status,
            "engine": engine,
            # A chat that is not open keeps its waiting messages in its file, not read here.
            "queued": len(slot._queue) if slot is not None else (None if unread or key else 0),
            "stall_after_seconds": int(_MONITOR.stall_after_secs),
            "turn": turn,
        }
    )


def _held(state: DashboardState, sessions: set[str]) -> bool:
    """Whether a turn may be running on one of *sessions* that the chat does not show.
    Every turn, whatever starts it, is seen by at least one of these: a chat that has one
    running or admitted on the session, the session's lease, its engine starting, its
    engine reset to be started again, or the engine's own word."""
    from kiro_crew.dashboard.chat_handlers import _cancel_target

    held = {canonical_key(session) for session in sessions if session}
    if any(
        o.running and canonical_key(_cancel_target(o)) in held for o in list(state._slots.values())
    ):
        return True
    # On the provider and the client it wraps: a turn followed, one given up, one the engine began.
    turns = ("has_active_turn", "native_turn_running", "prompt_owed", "agent_turn_pending")
    for session in held:
        it = state.sessions.get_provider(session)
        probes = [getattr(p, n, None) for p in (it, getattr(it, "client", None)) for n in turns]
        if (
            state.sessions.is_busy(session)
            or state.sessions.start_in_flight(session)
            or state.sessions.has_open_replay_gap(session)
            or any(callable(probe) and probe() is True for probe in probes)
        ):
            return True
    return False


def _bot_thread(slug: str, name: str) -> str | None:
    """*name*'s DM thread key, ``""`` when it has none, None when that cannot be read.

    Blocks. A binding file that is there but does not read as a binding is a thread
    this read cannot see, not proof the Bot has none.
    """
    from kiro_crew import members

    try:
        path = members.dm_binding_path(slug)
        try:
            path.stat()
        except FileNotFoundError:
            return ""
        binding = members.read_dm_binding(slug)
    except Exception:  # noqa: BLE001 - what cannot be read may be there
        logger.warning("Bot health: the thread of %s cannot be read", name, exc_info=True)
        return None
    if not binding:
        return None
    # One read decides. Bound to another name: the Bot has no thread of its own.
    if binding.get("member") != name:
        return ""
    return str(binding.get("slot_key", "") or "")


def health_route() -> Handler:
    """``GET /v1/crew/owner/bots/{slug}/health``, for the machine owner alone."""
    return audit_gated(owner_route(_health, OPERATION), _health)
