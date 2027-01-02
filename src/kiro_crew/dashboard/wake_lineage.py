"""Which of the owner's wakes a turn in a Bot's chat works for.

``POST /v1/crew/owner/bots/{slug}/wake`` runs one turn. The Bot hands the work to worker
sessions there, and often hands on more of it later, in a turn that a worker's report
started. The gateway stamps each work item with the wake's ref as it is created, so what
its worker uses can be added up by wake (``member_goals.work_spend``). A model is never
asked for the ref.

- The wake's own turn, and what continues it: its first ref
  (``crew_api_owner_bot_wake.turn_ref``).
- A turn started by worker reports alone (:func:`note_report_turn`): the wake of those
  workers, when it is one and the same.
- A turn of the patrol over the Bot's work board (``conductor_patrol``), which a worker's
  ``work_report`` starts: the wake of the open items, when it is one and the same.

Any other turn is for no wake. An item a worker creates takes its wake from that worker's
binding, in the store (``work_ledger_writes._create_item``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from typing import Any, Final, TypeVar

from kiro_crew import session_ledger, work_ledger
from kiro_crew.dashboard import crew_api_owner_bot_health as bot_health
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard.session_activity import session_activity
from kiro_crew.work_vocab import WORK_MAX_DEPTH_MAX

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: How long :func:`running_wakes` waits for the work ledger's files and the task store, as
#: ``owed_tabs._LINE_WAIT_SECONDS`` for one line of a saved chat.
READ_WAIT_SECONDS = 2.0

#: The sources of work of a chat (``crew_api_owner_bot_health.SOURCES``) that say a worker
#: runs, in the sense of ``running`` in ``rfc-crew-api.md`` (the spend of each wake, item 5).
#: Each of them is in exactly one of these two; a test holds that.
USED_SOURCES: Final = ("task_store", "sub_agents", "workflows", "engine_work", "turns")
#: The others, and the words of item 5 they do not meet.
UNUSED_SOURCES: Final = {
    "queue": '"at work": a pause or a sign-in can hold a message. :func:`_queue_goes_on` tells'
    " of the chat's own; the others in it wait for a turn that runs, for Slack or for the Bot",
    "sub_agent_results": '"a sub-agent ... that still goes on": it ended, and a Stop can keep'
    " its result; ``session_activity`` and :func:`_queue_goes_on` tell of one that starts a turn",
    "holds": '"at work": no work waits for a card whose turn went on. A sub-agent that waits for'
    " one is in sub_agents, a kept result in sub_agent_results, a run in engine_work",
}


@dataclass(eq=False)
class _Turn:
    """A report or patrol turn of one Bot's chat, and the continuations it queued."""

    slot: Any
    generation: int
    #: The workers whose reports started it; empty for a patrol turn.
    workers: tuple[str, ...] = ()
    #: The wake it works for, ``None`` until :func:`turn_wake` read it. Read once: a close
    #: later in the turn must not change what the rest of the turn is for.
    ref: str | None = None
    actor: str = ""
    turns: set[str] = field(default_factory=set)
    queued: set[str] = field(default_factory=set)


def _turns(state: Any) -> dict[str, _Turn]:
    """The one such turn of each Bot's chat, by slot key."""
    held = getattr(state, "_wake_lineage_turns", None)
    if not isinstance(held, dict):
        held = state._wake_lineage_turns = {}
    return held


def _generation(slot: Any) -> int:
    return getattr(slot, "_turn_generation", 0)


def _runs_now(turn: _Turn) -> bool:
    """Whether the turn on the slot now is *turn* or what continues it."""
    if not turn.turns:
        return _generation(turn.slot) == turn.generation
    return bool(turn.queued - owner_wake.own_queued(turn.slot, turn.actor, turn.turns))


def _current(state: Any, slot: Any) -> _Turn | None:
    turn = _turns(state).get(slot.key)
    return turn if turn is not None and turn.slot is slot and _runs_now(turn) else None


def note_report_turn(state: Any, slot: Any, workers: tuple[str, ...]) -> None:
    """The turn just started on *slot* holds the reports of *workers* and nothing else."""
    _turns(state)[slot.key] = _Turn(slot, _generation(slot), workers)


def note_patrol_turn(state: Any, slot: Any) -> None:
    """A turn just started on *slot*. Kept when it is its own work-ledger patrol's."""
    try:
        if _is_patrol(slot) and _current(state, slot) is None:
            _turns(state)[slot.key] = _Turn(slot, _generation(slot))
    except Exception:  # noqa: BLE001 - the turn runs all the same, for no wake
        logger.warning("a patrol turn on %s was not noted", slot.key, exc_info=True)


def note_turn_end(state: Any, slot: Any, *, actor: str, turn_id: str) -> None:
    """The turn *turn_id* of *actor* on *slot* ended, and nothing has started after it yet."""
    turn = _turns(state).get(slot.key)
    if turn is None:
        return
    if turn.slot is slot and _runs_now(turn):
        turn.actor = actor
        turn.turns.add(turn_id)
    if turn.turns:
        turn.queued = owner_wake.own_queued(turn.slot, turn.actor, turn.turns)
    if turn.slot is not slot or not turn.queued:
        del _turns(state)[slot.key]


def _is_patrol(slot: Any) -> bool:
    """Whether the turn on *slot* is its own work-ledger patrol's."""
    from kiro_crew import probes
    from kiro_crew.autonudge import get_instance

    running = getattr(slot, "_running_turn", None)
    if running is None or getattr(running, "_directive_self_wake", False) is not True:
        return False
    service = get_instance()
    loop = service.get_by_id(running._directive_loop_id) if service is not None else None
    return str(getattr(getattr(loop, "monitor", None), "kind", "")) == probes.WORK_LEDGER


def _shared(board: str, workers: tuple[str, ...]) -> str:
    """The one wake of all *workers*, or of every open item on *board*; else ``""``. Blocks."""
    if workers:
        refs = {_wake_of_worker(key, board) for key in workers}
    else:
        items = work_ledger.list_work_items(board)
        refs = {item.wake_ref or "" for item in items if not item.is_terminal}
    return refs.pop() if len(refs) == 1 else ""


async def _noted_wake(turn: _Turn | None, board: str) -> str:
    """The wake of a noted *turn*, kept for the rest of the turn."""
    if turn is None:
        return ""
    if turn.ref is None:
        turn.ref = await asyncio.to_thread(_shared, board, turn.workers)
    return turn.ref


async def turn_wake(state: Any, slot: Any, board: str) -> str:
    """The ref of the wake the turn running on *slot*, the chat of *board*, is for, or ``""``.

    Never raises: a wake that cannot be told costs the item its place in the sum, and
    must not cost the Bot its work item.
    """
    try:
        from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

        if slot is None or not is_crewmate_thread(slot):
            return ""
        if ref := owner_wake.turn_ref(state, slot):
            return ref
        return await _noted_wake(_current(state, slot), board)
    except Exception:  # noqa: BLE001 - see above
        logger.warning("the wake of a turn on %s was not read", board, exc_info=True)
        return ""


def _wake_of_worker(key: str, board: str) -> str:
    """The wake *key*'s session works for, when *board* is above it; else ``""``. Blocks."""
    above, wake = session_ledger.ledger_key(key), None
    for _ in range(WORK_MAX_DEPTH_MAX + 1):
        bound = work_ledger.read_bound_wake(above, strict=True)
        if bound is None:
            return ""
        above = bound[0]
        wake = bound[2] if wake is None else wake
        if above == board:
            return wake
    return ""


def _queue_goes_on(slot: Any) -> bool:
    """Whether a queued message of *slot* starts by itself: no pause and no sign-in holds it.
    While a turn runs, whether the sign-in still holds it is known only as that turn ends."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.chat_utils_injected_rows import signout_hold_active
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry, without_notices

    return (
        holds_sendable_entry(without_notices(getattr(slot, "_queue", ())))
        and not crew_pause.holds_slot(slot)
        and (getattr(slot, "turn_running", False) or not signout_hold_active(slot))
    )


def _at_work(state: Any, slot: Any) -> bool:
    """Whether memory alone shows that *slot*'s session works now or will go on by itself:
    ``session_activity`` (a turn, a loop with a limit), a turn a restart cut that the gateway
    still resumes, or a queued message (:func:`_queue_goes_on`)."""
    from kiro_crew.dashboard.restart_resume import resume_comes_first

    return bool(
        session_activity(state, slot) or resume_comes_first(state, slot.key) or _queue_goes_on(slot)
    )


async def _goes_on(state: Any, key: str, slot: Any) -> bool:
    """Whether a source of :data:`USED_SOURCES` has work of the session of the chat *key*, or
    cannot tell. *slot* is ``None`` when the chat is closed."""
    from kiro_crew.dashboard.chat_handlers import _cancel_target
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    session = session_key_for(key) if slot is None else _cancel_target(slot)
    chat = bot_health._Chat(state, slot, key, session)
    names = list(USED_SOURCES)
    if getattr(state, "workflow_startup_status", "") == "failed":
        # Until the next start of the gateway there is no workflow, and not "cannot tell".
        names.remove("workflows")
    reads = await bot_health.read_work(chat, names)
    return any(read is not bot_health.Read.EMPTY for read in reads.values())


async def _one_read(state: Any, board: str, read: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """*read* in a task, one at a time for *board* however many ask. ``TimeoutError`` when it
    has no turn or no answer after :data:`READ_WAIT_SECONDS`: files or a task store that do
    not answer hold one read of a Bot, and no caller for longer than that."""
    reads = getattr(state, "_wake_lineage_reads", None)
    if not isinstance(reads, dict):
        reads = state._wake_lineage_reads = {}
    loop = asyncio.get_running_loop()
    until = loop.time() + READ_WAIT_SECONDS
    while (before := reads.get(board)) is not None:
        if not (await asyncio.wait({before}, timeout=until - loop.time()))[0]:
            raise TimeoutError("an earlier read of what runs does not answer")
    task = reads[board] = asyncio.create_task(read())

    def ended(done: asyncio.Task[_T]) -> None:
        del reads[board]
        if not done.cancelled():
            done.exception()  # taken here: its caller may have gone on without it

    task.add_done_callback(ended)
    if not (await asyncio.wait({task}, timeout=until - loop.time()))[0]:
        raise TimeoutError("the read of what runs does not answer")
    return task.result()


@dataclass(frozen=True)
class _Moment:
    """What memory alone shows at one moment (:func:`_moment`)."""

    #: The chats at work (:func:`_at_work`).
    keys: set[str]
    #: The wake whose own turn the Bot runs or will continue, or ``""``.
    ref: str = ""
    #: The report or patrol turn that it runs or will continue.
    turn: _Turn | None = None


def _moment(state: Any, board: str) -> _Moment:
    """On the loop, with no wait in it."""
    from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

    keys = {slot.key for slot in list(state._slots.values()) if _at_work(state, slot)}
    slot = state.get_slot(board)
    if slot is None or slot.key not in keys or not is_crewmate_thread(slot):
        return _Moment(keys)
    goes_on = _queue_goes_on(slot)
    turn = _turns(state).get(slot.key)
    if turn is not None and not (
        turn.slot is slot and (_runs_now(turn) or goes_on and turn.queued)
    ):
        turn = None
    return _Moment(keys, owner_wake.turn_ref(state, slot, queued=goes_on), turn)


def _wakes(
    board: str, keys: Iterable[str], turn: _Turn | None
) -> tuple[dict[str, str | Exception], str]:
    """The wake of each of *keys* (:func:`_wake_of_worker`), or why it cannot be read, and
    the one of *turn* when it is not settled yet. Blocks."""
    found: dict[str, str | Exception] = {}
    for key in keys:
        try:
            found[key] = _wake_of_worker(key, board)
        except Exception as exc:  # noqa: BLE001 - raised by :func:`_told` when it matters
            found[key] = exc
    return found, _shared(board, turn.workers) if turn and turn.ref is None else ""


def _told(wake: str | Exception) -> str:
    """The wake of a chat at work. One that cannot be read must not read as "none"."""
    if isinstance(wake, Exception):
        raise wake
    return wake


async def _read_running(state: Any, board: str, workers: Iterable[str]) -> set[str]:
    """:func:`running_wakes`, once the saved chats are back.

    Memory is looked at before the first wait and after the last one. A turn that ends in
    between can have started a worker that the list of chats does not hold; a worker that
    ends in between can have handed on to the Bot or to another worker.
    """
    from kiro_crew.dashboard import owed_tabs

    refs: set[str] = set()

    async def wakes_at(now: _Moment, keys: Iterable[str]) -> dict[str, str | Exception]:
        wakes, shared = await asyncio.to_thread(_wakes, board, tuple(keys), now.turn)
        refs.add(now.ref)
        if now.turn:
            # Not settled here: only the turn's own first change to the board decides, and
            # it may have done so during the read.
            refs.add(shared if now.turn.ref is None else now.turn.ref)
        return wakes

    now, slots = _moment(state, board), list(state._slots.values())
    unread = owed_tabs.unread_keys(state)
    known = {*(slot.key for slot in slots), *unread}
    # A closed chat's worker can have work that goes on. Most have none, and need no file.
    closed = [key for key in {*workers} - known if await _goes_on(state, key, None)]
    wakes = await wakes_at(now, {*known, *closed})
    for key in unread:
        if _told(wakes[key]):
            owed_tabs.read_again_if_due(state, key)
    refs.update(_told(wakes[key]) for key in {*now.keys, *unread, *closed})
    # Of the other chats only this Bot's workers are asked about, and only for a wake that
    # is not known to run.
    for slot in slots:
        wake = wakes[slot.key]
        if wake and wake not in refs and await _goes_on(state, slot.key, slot):
            refs.add(_told(wake))
    now = _moment(state, board)
    refs.update(map(_told, (await wakes_at(now, now.keys)).values()))
    return refs - {""}


async def running_wakes(state: Any, board: str, workers: Iterable[str] = ()) -> set[str]:
    """The refs that a worker under *board*, or the Bot's own turn, works for right now.
    Included: a worker that will go on by itself, or of which that cannot be told
    (:func:`_at_work`, :func:`_goes_on`, or its saved chat could not be read at the start),
    and a turn of the Bot whose continuation waits in its queue. *workers* are the ones to ask
    about also when their chat is closed.

    Raises when the binding of a chat at work or the Bot's own saved chat cannot be read,
    when the read does not end in time (:func:`_one_read`), and while a start of the gateway
    has not brought the saved chats back: "not running" would read as the end of the work. A
    saved chat that matters here and was not read is read again behind this call, when that
    can end otherwise (``owed_tabs.read_again_if_due``).
    Reads one small file for each open chat and each closed one with work, so its reads follow
    what is open or runs now and not what ran before.
    """
    from kiro_crew.dashboard import owed_tabs

    if not owed_tabs.over(state):
        raise owed_tabs.ChatStillLoading
    for key in owed_tabs.unread_keys(state):
        if session_ledger.ledger_key(key) == board:
            owed_tabs.read_again_if_due(state, key)
            raise owed_tabs.ChatStillLoading
    return await _one_read(state, board, lambda: _read_running(state, board, workers))
