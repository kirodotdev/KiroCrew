"""The events of a dashboard chat's own stream, ``GET /v1/crew/events?chat=``.

A chat's stream holds what happens in its turns, as ids and state words
(``crew_api_chat_event_records``). Each event is written where the dashboard is sent
the frame for the same fact, so the two have one order:

* ``turn.started``: beside the instance stream's ``chat.turn.started``, where the turn
  opens its crew-log turn (``chat_turn/turn_dispatch_gates.py``). Every turn passes
  there: a send, a queued send, a merged batch, an injected message on an idle chat,
  a nudge, a sub-agent synthesis, a regenerate. A steer joins the turn that runs and
  opens none; a turn the gates refuse opens none either.
* ``tool.called``, ``tool.completed``, ``plan.updated``: the ``tool_call``,
  ``tool_result`` (``final`` only) and ``todo_update`` frames of the chat's slot, read
  at ``state.broadcast_ws`` (:func:`on_frame`), the one place every sender of them goes
  through. ``tool.called`` and ``tool.completed`` are sent once per tool call id.
* ``approval.requested``: after the chat's native approval card registers its request
  (``chat_turn/permission_prompt.py``), with the ``apr_`` id the Owner approval routes
  give it (:func:`approval_raised`); ``approval.decided`` once the approval index has
  stored how it ended.
* ``question.requested`` and ``question.resolved``: where the question's wait begins
  and ends (``crew_api_question_index``), with its ``que_`` id. One that ends while a
  close has its chat out of the registry has no end here; if that close fails and puts
  the chat back, the chat's stream is marked lost (:func:`chat_restored`).
* ``message.created`` and ``turn.completed``: beside the instance stream's
  ``chat.turn.completed`` (``chat_turn/queue_cycle.py``), ``message.created`` first
  when the turn wrote a reply.

Every event carries ``turn``, the crew-log turn number the instance stream's chat
turn events carry, but ``approval.decided`` and a ``plan.updated`` or a question event
sent while no turn runs.

Nothing is written for a chat whose stream nobody opened: before any other work each
event asks whether the chat is in :class:`_Chats`'s ``opened``, which holds the chats
with a stream file. The chat must also be one ``GET /v1/crew/chats`` lists to the
machine owner when the event is written (``crew_api_chat_rows.listed``).

The writes run off the loop, in order, on the chain the instance stream's chat events
use (``crew_api_chat_list_events._chain``). At most ``QUEUE_MAX`` of them wait at once;
past that the event is dropped, one warning is logged, and every chat stream is marked
lost (its readers are told ``410 resync_required``) at the start of the overflow and
again when the queue has drained. Nothing here awaits on the caller's path or raises
into it.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import threading
import weakref
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew.dashboard.crew_api_chat_event_records import (
    PLAN_UPDATED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    gateway_chat_log,
)
from kiro_crew.dashboard.crew_api_event_records import (
    APPROVAL_DECIDED,
    APPROVAL_REQUESTED,
    MESSAGE_CREATED,
    QUESTION_REQUESTED,
    TURN_COMPLETED,
    TURN_STARTED,
)
from kiro_crew.dashboard.crew_api_stream_pool import stream_write

logger = logging.getLogger(__name__)

#: The frames :func:`on_frame` reads; every other frame returns at once.
FRAMES: Final = frozenset({"tool_call", "tool_result", "todo_update"})


@dataclass
class _Chats:
    """What one gateway knows of its chat streams. Touched on the loop, but
    ``opened``, which the route's thread adds to under ``lock``."""

    loaded: bool = False
    #: A frame came for a chat while the streams were being found: they may miss it.
    missed: bool = False
    #: The startup scan could not read the directory, so a stream kept from before is not known.
    scan_failed: bool = False
    #: An event of an open stream was dropped because shutdown began: every stream keeps its marker.
    dropped: bool = False
    opened: set[str] = field(default_factory=set)
    #: The chat whose stream owes its readers the end of each question, by the question's
    #: id. The stream was open when the question began. One whose announcement was dropped
    #: is here too: its readers read again and find the question waiting. Under ``lock``.
    asked: dict[str, str] = field(default_factory=dict)
    #: The slot of each question that began before the streams were known, by its id.
    #: On the loop.
    early: dict[str, Any] = field(default_factory=dict)
    key: bytes | None = None
    pending: int = 0
    overflow: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


_CHATS: weakref.WeakKeyDictionary[Any, _Chats] = weakref.WeakKeyDictionary()
#: The crew-log turn number of each slot's running turn.
_TURNS: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()
#: The tool call ids each slot's turn has sent ``tool.called`` and ``tool.completed`` for.
_SEEN: weakref.WeakKeyDictionary[Any, tuple[set[str], set[str]]] = weakref.WeakKeyDictionary()
#: The chat id of each slot whose running turn queued an event for an open stream.
_TURN_CHATS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
#: The state, chat id and ended questions of each slot whose questions ended while a close
#: had it out of the registry. A chat that never comes back keeps nothing here.
_ENDED_AWAY: weakref.WeakKeyDictionary[Any, tuple[Any, str, list[str]]] = (
    weakref.WeakKeyDictionary()
)


def _chats(state: Any) -> _Chats:
    chats = _CHATS.get(state)
    if chats is None:
        chats = _Chats()
        _CHATS[state] = chats
    return chats


def _id_key() -> bytes:
    from kiro_crew.dashboard import crew_api_chat_rows
    from kiro_crew.dashboard.token_secret import _get_secret

    return crew_api_chat_rows.id_key(_get_secret())


def _load(chats: _Chats) -> None:
    """Find the chats with a stream file and the id key. Blocks."""
    __import__("time").sleep(2)  # verify-only: force the slow scan
    key = _id_key()
    early: set[str] = set()
    try:
        found = gateway_chat_log().chats()
    except OSError as exc:
        logger.warning("Crew API chat streams not scanned: %s", type(exc).__name__)
        found = set()
        with chats.lock:
            chats.scan_failed = True
            # Opened before the scan failed, so ``opened`` did not mark them: they
            # may hold a stream from before that missed what passed meanwhile.
            early = set(chats.opened)
    for chat in found:
        gateway_chat_log().prepare(chat)
    for chat in early:
        gateway_chat_log().lost(chat)
    with chats.lock:
        chats.key = key
        chats.opened |= found
        missed, chats.missed = chats.missed, False
        chats.loaded = True
    if missed:
        # A frame passed before the streams were known: their readers resync.
        for chat in found:
            gateway_chat_log().lost(chat)


async def _find(state: Any, chats: _Chats) -> None:
    """Find the streams, then those of them that owe the end of an early question."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events

    await stream_write(_load, chats)
    if state not in list_events._SERVED:
        return
    while chats.early:
        question_id, slot = chats.early.popitem()
        _owe(state, slot, chats, question_id)


async def open_chat_event_streams(app: Any) -> None:
    """An ``on_startup`` step: find the chat streams a gateway before left, without
    waiting for it."""
    state = app.get("state") if hasattr(app, "get") else None
    if state is None:
        return
    try:
        chats = _chats(state)
    except TypeError:  # a state with no weak reference keeps no chat streams
        return
    task = asyncio.create_task(_find(state, chats))
    tracked = getattr(state, "_background_tasks", None)
    if isinstance(tracked, set):
        tracked.add(task)
        task.add_done_callback(tracked.discard)


def opened(state: Any, chat: str) -> None:
    """The route started *chat*'s stream: write its events from now on. Thread-safe."""
    chats = _chats(state)
    with chats.lock:
        lost = chats.scan_failed and chat not in chats.opened
        chats.opened.add(chat)
        if chats.key is None:
            chats.key = _id_key()
    if lost:
        gateway_chat_log().lost(chat)


def closed(chat: str, state: Any = None) -> None:
    """*chat* left the chat list: remove its stream. Blocks; never raises."""
    for chats in list(_CHATS.values()) if state is None else [_chats(state)]:
        with chats.lock:
            chats.opened.discard(chat)
            chats.asked = {key: held for key, held in chats.asked.items() if held != chat}
    try:
        log = gateway_chat_log()
        if chat in log.chats():
            log.remove(chat)
    except (OSError, ValueError) as exc:
        logger.warning("Crew API chat stream not removed: %s", type(exc).__name__)


def _chat_of(state: Any, slot: Any, chats: _Chats) -> tuple[str, dict[str, Any]] | None:
    """*slot*'s chat id and row when its stream is open, else ``None``. On the loop.

    A found chat is remembered for *slot*'s running turn, so a turn whose end comes
    after a close took the chat out marks that stream lost, however late it opened."""
    if state._slots.get(slot.key) is not slot:
        return None
    found = _open_stream(state, slot, chats)
    if found is not None:
        with contextlib.suppress(TypeError):  # a slot with no weak reference is not remembered
            if slot in _TURNS:
                _TURN_CHATS[slot] = found[0]
    return found


def _open_stream(state: Any, slot: Any, chats: _Chats) -> tuple[str, dict[str, Any]] | None:
    """*slot*'s chat id and row when its stream is open, also while a close has the slot
    out of the registry. On the loop."""
    from kiro_crew.dashboard import crew_api_chat_rows

    if chats.key is None:
        return None
    row = state.serialize_slot(slot)
    history = row.get("history_key")
    if not isinstance(history, str) or not history:
        return None
    chat = crew_api_chat_rows.chat_id(chats.key, history)
    with chats.lock:
        if chat not in chats.opened:
            return None
    return chat, row


def _listed(owner_id: str, row: dict[str, Any], slot: Any) -> bool:
    """Whether the chat list lists the chat of *slot* to the owner. Blocks."""
    from kiro_crew.dashboard import crew_api_chat_rows
    from kiro_crew.dashboard.crew_api_chats import owner_test
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    is_owner = owner_test(owner_principal_ids(owner_id))
    return crew_api_chat_rows.listed(row, slot, is_owner, shared=preview_enabled())


def _write(owner_id: str, row: dict[str, Any], slot: Any, chat: str, kind: str, data: Any) -> None:
    """Write one event when the chat list still lists the chat to the owner. Blocks."""
    if _listed(owner_id, row, slot):
        gateway_chat_log().put(chat, kind, **data)


def _lose_all(chats: _Chats) -> None:
    """Mark every chat stream lost. Blocks."""
    with chats.lock:
        keys = list(chats.opened)
    log = gateway_chat_log()
    for chat in keys:
        log.lost(chat)


def _queue(state: Any, chats: _Chats, make: Any, *, on_loop: bool = False) -> None:
    """Queue *make* on the shared chain, counted against ``QUEUE_MAX``. On the loop."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events

    if chats.overflow or chats.pending >= list_events.QUEUE_MAX:
        if not chats.overflow:
            chats.overflow = True
            logger.warning("Crew API chat event queue overflow: events are dropped")
            list_events._chain(state, functools.partial(_lose_all, chats))
        return
    task = list_events._chain(state, make, on_loop=on_loop)
    if task is None:
        return
    chats.pending += 1

    def done(_task: asyncio.Task[None]) -> None:
        chats.pending -= 1
        if chats.pending == 0 and chats.overflow:
            chats.overflow = False
            # A reader may have refetched during the overflow, before a dropped event.
            list_events._chain(state, functools.partial(_lose_all, chats))

    task.add_done_callback(done)


def _publish(state: Any, slot: Any, kind: str, /, **data: Any) -> None:
    """Queue one event of *slot*'s chat, or drop it when too many wait. On the loop;
    never raises."""
    try:
        from kiro_crew.dashboard import crew_api_chat_list_events as list_events

        if state not in list_events._SERVED:
            stopped = _CHATS.get(state)
            if stopped is not None and stopped.opened:
                # Shutdown began (``crew_api_chat_list_events.stop``): the event is
                # not written, so no marker may be retired on the way out.
                stopped.dropped = True
            return
        chats = _chats(state)
        if not chats.loaded:
            with chats.lock:
                chats.missed = True
        if not chats.opened:
            return
        found = _chat_of(state, slot, chats)
        if found is None:
            return
        chat, row = found
        owner_id = str(getattr(state, "owner_id", "") or "")
        _queue(state, chats, functools.partial(_write, owner_id, row, slot, chat, kind, data))
    except Exception as exc:  # noqa: BLE001 - an event never fails what it reports
        logger.warning("Crew API chat event %s not queued: %s", kind, type(exc).__name__)


def turn_started(state: Any, slot: Any, turn: int) -> None:
    """A turn opened crew-log turn *turn* in *slot*'s chat. On the loop; never raises."""
    try:
        if _TURNS.get(slot) == turn:
            return
        _TURNS[slot] = turn
        _SEEN[slot] = (set(), set())
    except TypeError:  # a slot with no weak reference is not remembered
        pass
    _publish(state, slot, TURN_STARTED, turn=turn)


def turn_ended(state: Any, slot: Any, turn: int, result: str, *, replied: bool) -> None:
    """Turn *turn* of *slot*'s chat ended as *result*; *replied* when it wrote a reply.
    On the loop; never raises."""
    with contextlib.suppress(TypeError):
        if _TURNS.get(slot) == turn:
            _TURNS.pop(slot, None)
    chat = None
    with contextlib.suppress(TypeError):
        chat = _TURN_CHATS.pop(slot, None)
    if chat is not None and state._slots.get(slot.key) is not slot:
        # A close took the chat out while its turn ended: its stream holds events of
        # the turn and gets no end, so its readers are told to resync.
        _lose(state, chat)
        return
    if replied:
        _publish(state, slot, MESSAGE_CREATED, turn=turn, role="assistant")
    _publish(state, slot, TURN_COMPLETED, turn=turn, result=result)


def on_frame(state: Any, msg_type: str, data: Any) -> None:
    """Read one broadcast frame for the chat events it reports, and hand a tool frame
    to the running turn's live stream record whether or not a chat stream is open.
    Called by ``state.broadcast_ws`` for every frame; never awaits and never raises."""
    if msg_type not in FRAMES:
        return
    if msg_type != "todo_update":
        _feed_stream(state, msg_type, data)
    try:
        chats = _CHATS.get(state)
        if chats is not None and not chats.loaded:
            # The streams kept from before are not known yet: one may miss this frame.
            with chats.lock:
                chats.missed = True
        if chats is None or not chats.opened or not isinstance(data, dict):
            return
        slot = state._slots.get(data.get("slot"))
        if slot is None:
            return
        turn = _TURNS.get(slot)
        if msg_type == "todo_update":
            todo = data.get("todo")
            counts = {
                "completed": int(todo.get("completed") or 0) if isinstance(todo, dict) else 0,
                "total": int(todo.get("total") or 0) if isinstance(todo, dict) else 0,
            }
            _publish(
                state, slot, PLAN_UPDATED, **counts, **({} if turn is None else {"turn": turn})
            )
            return
        tool_call_id = data.get("tool_call_id")
        if turn is None or not isinstance(tool_call_id, str) or not tool_call_id:
            return
        called, completed = _SEEN.setdefault(slot, (set(), set()))
        if msg_type == "tool_call":
            if tool_call_id in called:
                return
            called.add(tool_call_id)
            _publish(state, slot, TOOL_CALLED, turn=turn, tool_call_id=tool_call_id)
        elif data.get("final") is True and tool_call_id not in completed:
            completed.add(tool_call_id)
            _publish(state, slot, TOOL_COMPLETED, turn=turn, tool_call_id=tool_call_id)
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat frame not read: %s", type(exc).__name__)


def _owe(state: Any, slot: Any, chats: _Chats, question_id: str) -> str | None:
    """Note that the open stream of *slot*'s chat owes its readers the end of
    *question_id*, and return the chat; ``None`` when no stream of it is open. On the
    loop."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events

    found = _open_stream(state, slot, chats)
    if found is None:
        return None
    chat, row = found
    with chats.lock:
        chats.asked[question_id] = chat
    owner_id = str(getattr(state, "owner_id", "") or "")
    if not chats.overflow and chats.pending < list_events.QUEUE_MAX:
        # With no place left the note stays: at worst a reader reads once more.
        _queue(
            state, chats, functools.partial(_forget_hidden, chats, question_id, owner_id, row, slot)
        )
    return chat


def _forget_hidden(
    chats: _Chats, question_id: str, owner_id: str, row: dict[str, Any], slot: Any
) -> None:
    """A question asked in a tab the chat list leaves out is on no stream: the tab can
    share the stream of a listed chat, whose readers never knew it. Blocks."""
    if not _listed(owner_id, row, slot):
        with chats.lock:
            chats.asked.pop(question_id, None)


def question_event(state: Any, slot: Any, event: str, /, *, question_id: str, **data: Any) -> None:
    """A question *slot*'s chat waits on began or ended (``crew_api_question_index``).
    An MCP App view's question can come while no turn runs, and carries no ``turn``.
    On the loop; never raises."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events

    if state not in list_events._SERVED:
        # Shutdown began: what ``asked`` holds says which streams owe an end.
        return
    turn = None
    with contextlib.suppress(TypeError):
        turn = _TURNS.get(slot)
    named = {} if turn is None else {"turn": turn}
    _publish(state, slot, event, question_id=question_id, **data, **named)
    try:
        chats = _chats(state)
        if event == QUESTION_REQUESTED:
            # Read after the publish: once the streams are known they are all in ``opened``.
            if chats.loaded:
                _owe(state, slot, chats, question_id)
            else:
                chats.early[question_id] = slot
            return
        chats.early.pop(question_id, None)
        with chats.lock:
            chats.asked.pop(question_id, None)
        if state._slots.get(slot.key) is slot:
            return
        # Owed until the chat is back, or until its stream goes (:func:`closed`).
        chat = _owe(state, slot, chats, question_id)
        if chat is not None:
            _ENDED_AWAY.setdefault(slot, (state, chat, []))[2].append(question_id)
    except Exception as exc:  # noqa: BLE001 - a question never fails for its record
        logger.warning("Crew API chat question not noted: %s", type(exc).__name__)


def chat_restored(slot: Any) -> None:
    """A close that failed put *slot*'s chat back: when a question of it ended meanwhile,
    mark the chat's stream lost, so its readers read again. On the loop; never raises."""
    try:
        held = _ENDED_AWAY.pop(slot, None)
    except TypeError:  # a slot with no weak reference holds nothing
        return
    if held is None:
        return
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events

    state, chat, ended = held
    if state not in list_events._SERVED:
        return  # The stream keeps its marker, so the next gateway tells its readers.
    try:
        # On the chain, so :func:`_forget_hidden` has run for each of them.
        list_events._chain(state, functools.partial(_lose_owed, _chats(state), chat, ended))
    except Exception as exc:  # noqa: BLE001 - the close reports its own failure
        logger.warning("Crew API chat stream loss not queued: %s", type(exc).__name__)


def _lose_owed(chats: _Chats, chat: str, ended: list[str]) -> None:
    """Mark *chat*'s stream lost when it still owes the end of one of *ended*. Blocks."""
    with chats.lock:
        owed = [chats.asked.pop(question_id, None) for question_id in ended]
    if chat in owed:
        gateway_chat_log().lost(chat)


def _feed_stream(state: Any, msg_type: str, data: Any) -> None:
    """Hand a ``tool_call`` or ``tool_result`` frame to the running turn's live
    stream record (``crew_api_chat_stream``). Never raises."""
    try:
        from kiro_crew.dashboard import crew_api_chat_stream

        key = data.get("slot") if isinstance(data, dict) else None
        if not isinstance(key, str) or not key:
            return
        if msg_type == "tool_call":
            crew_api_chat_stream.note_tool_call(state, key, data)
        else:
            crew_api_chat_stream.note_tool_result(state, key, data)
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat stream frame not read: %s", type(exc).__name__)


def _lose(state: Any, chat: str) -> None:
    """Mark *chat*'s stream lost, in its place on the chain. On the loop; never raises."""
    try:
        from kiro_crew.dashboard import crew_api_chat_list_events as list_events

        list_events._chain(state, functools.partial(gateway_chat_log().lost, chat))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API chat stream loss not queued: %s", type(exc).__name__)


@dataclass
class _Asked:
    """One native approval request of an open chat stream, from its card's registration."""

    chat: str
    row: dict[str, Any]
    owner_id: str
    record: dict[str, Any] | None = None


def approval_raised(state: Any, slot: Any, request_id: str, future: Any) -> None:
    """The chat's native approval card registered *request_id*, answered by *future*.

    ``approval.requested`` takes its place on the chain now, and ``approval.decided``
    takes its place when *future* ends, so both keep the order the dashboard sees.
    Each is written in its place once the approval record holds what it names. The
    running turn's live stream record takes the approval too, sharing the record read
    when this stream makes one. On the loop; never raises."""
    lookup = None
    try:
        chats = _CHATS.get(state)
        found = None if chats is None or not chats.opened else _chat_of(state, slot, chats)
        turn = _TURNS.get(slot)
        if chats is not None and found is not None and turn is not None:
            chat, row = found
            asked = _Asked(chat, row, str(getattr(state, "owner_id", "") or ""))
            # The record is read now, while the request still waits: a quick answer
            # ends it before the chain reaches its place, and an ended request is not
            # listed.
            lookup = asyncio.ensure_future(_raised_now(state, slot.key))
            make = functools.partial(_announce_raised, slot, turn, str(request_id), asked, lookup)
            _queue(state, chats, make, on_loop=True)
            future.add_done_callback(functools.partial(_decided, state, chats, slot, asked))
    except Exception as exc:  # noqa: BLE001 - the prompt never fails for it
        logger.warning("Crew API chat approval not queued: %s", type(exc).__name__)
    _stream_approval(state, slot, str(request_id), lookup)


def _stream_approval(state: Any, slot: Any, request_id: str, lookup: Any) -> None:
    """Hand the approval to the running turn's live stream record: its id is read
    with *lookup* when there is one, else by a fresh record read once a reader needs
    it. Never raises."""
    try:
        from kiro_crew.dashboard import crew_api_chat_stream

        if crew_api_chat_stream.running(state, slot.key) is None:
            return
        read = (
            functools.partial(_shared, lookup)
            if lookup is not None
            else functools.partial(_raised_now, state, slot.key)
        )
        crew_api_chat_stream.note_approval(state, slot, request_id, read, now=lookup is not None)
    except Exception as exc:  # noqa: BLE001 - the prompt never fails for it
        logger.warning("Crew API chat stream approval not fed: %s", type(exc).__name__)


async def _shared(lookup: Any) -> list[tuple[dict[str, Any], Any]]:
    """The result of the record read this stream already made."""
    return list(await lookup)


async def _raised_now(state: Any, slot_key: str) -> list[tuple[dict[str, Any], Any]]:
    """The records of the requests waiting on *slot_key*; none when they cannot be
    written. Never raises, so a dropped announcement leaves no unread error."""
    from kiro_crew.dashboard.crew_api_approvals import record_raised

    try:
        return await record_raised(state, slot_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API chat approval not recorded: %s", type(exc).__name__)
        return []


async def _announce_raised(
    slot: Any, turn: int, request_id: str, asked: _Asked, lookup: Any
) -> None:
    """Write ``approval.requested`` with the request's ``apr_`` id, in its place. A
    request the record does not hold (it cannot be written, or it ended before it was
    read) is not announced: the chat's stream is marked lost in its place."""
    raised = await lookup
    record = next(
        (rec for rec, _future in raised if str(rec.get("request_id", "")) == request_id), None
    )
    if record is None:
        await stream_write(gateway_chat_log().lost, asked.chat)
        return
    asked.record = record
    data = {"turn": turn, "approval_id": record["id"]}
    await stream_write(
        _write, asked.owner_id, asked.row, slot, asked.chat, APPROVAL_REQUESTED, data
    )


def _decided(state: Any, chats: _Chats, slot: Any, asked: _Asked, _future: Any) -> None:
    """The request ended: take ``approval.decided``'s place on the chain now, so the
    events after the answer stay after it. A done callback; never raises."""
    try:
        index = None
        from kiro_crew.dashboard.crew_api_approvals import gateway_approval_index

        index = gateway_approval_index(state)
        _queue(
            state, chats, functools.partial(_decided_once_stored, slot, index, asked), on_loop=True
        )
    except Exception as exc:  # noqa: BLE001 - the answer never fails for it
        logger.warning("Crew API chat approval end not queued: %s", type(exc).__name__)


async def _decided_once_stored(slot: Any, index: Any, asked: _Asked) -> None:
    """Write ``approval.decided`` once *index* stored the ending. An ending that cannot
    be stored is not announced: the stream is marked lost in its place. A request that
    was never announced writes nothing here: its announcement marked the stream lost."""
    record = asked.record
    if record is None:
        return
    try:
        await index.store()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API chat approval end not stored: %s", type(exc).__name__)
        await stream_write(gateway_chat_log().lost, asked.chat)
        return
    if record["state"] == "pending":
        # The gateway's stop cut it; the next process reads it as ended by the restart.
        return
    data = {"approval_id": record["id"], "state": record["state"]}
    if record.get("expired_reason") is not None:
        data["expired_reason"] = record["expired_reason"]
    await stream_write(_write, asked.owner_id, asked.row, slot, asked.chat, APPROVAL_DECIDED, data)


def unfinished_chats(state: Any = None) -> frozenset[str]:
    """The chats whose stream must keep its marker through a clean shutdown: every
    open stream of *state* while any of its turns still runs, or once shutdown dropped
    one of its events, since a turn's end (and an approval it waits on) is then never
    written. So does every one while a question that began before the streams were known
    waits for them to be found. Otherwise the chats whose turn wrote an event and has not
    ended, and those whose stream owes the end of a question. On the loop."""
    chats = None if state is None else _CHATS.get(state)
    running = frozenset(_TURN_CHATS.values())
    if chats is None:
        return running
    slots = getattr(state, "_slots", None) or {}
    busy = chats.dropped or bool(chats.early)
    with contextlib.suppress(TypeError):
        busy = busy or any(slot in _TURNS for slot in list(slots.values()))
    with chats.lock:
        # A question can wait with no turn (an MCP App view's).
        return running | frozenset(chats.opened if busy else chats.asked.values())


def close_streams() -> None:
    """The gateway is stopping: end every wait on a chat stream and every open chat
    SSE stream. No disk work and no lock."""
    from kiro_crew.dashboard import crew_api_chat_event_records as records

    log = records._gateway
    if log is not None:
        log.close()


__all__ = [
    "FRAMES",
    "approval_raised",
    "chat_restored",
    "close_streams",
    "unfinished_chats",
    "closed",
    "on_frame",
    "open_chat_event_streams",
    "opened",
    "question_event",
    "turn_ended",
    "turn_started",
]
