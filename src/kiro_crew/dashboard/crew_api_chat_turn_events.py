"""``chat.turn.completed`` on the Crew API's instance stream: a turn ended in one of the
user's dashboard chats.

The gateway writes it for exactly the turns that send the App Kit frame of the same
name (``turn_end_event.announce_turn_end``): once for every turn that started, after
its reply is in the chat, and none for a turn the shutdown cut off. It goes to every
instance stream whose reader ``GET /v1/crew/chats`` lists the chat to when the turn
ends, each line numbered in its own stream:

* the machine owner's stream, for a chat :func:`crew_api_chat_rows.listed` lists;
* the stream of each grant that is active now and holds ``chats:list`` on its current
  terms (``LocalAuthorization.chat_list_readers``). A paused grant gets none: its
  chat list is ``403 grant_paused``, so it lists no chat when the turn ends.

The publisher first requires the exact slot to remain in ``state._slots``. The chat
list's filter then decides with the same row the list is built from
(``state.serialize_slot``, one row of the sidebar pass), so the event never names a
chat the list leaves out: no closed or replaced chat, no incognito or temporary chat,
no channel chat, no chat an app owns, no chat a ``POST /v1/responses`` turn runs in
(that turn has its own ``turn.completed`` on its conversation stream), and on Shared
Crew no chat another person made. A turn that ends while a close has its chat out of
``state._slots`` is held; if the close fails and puts the chat back, every restore
point calls ``slot_lifecycle._emit_archived_rows``, which writes the held end
(:func:`announce_restored`), so the chat back in the list has every turn end it had.

The event holds ids only: ``chat``, the chat list's ``chat_`` id; ``turn``, the turn's
crew-log turn number, which a restart does not change; and ``result``, one of
``turn_end_event.RESULTS``. No title, text, tool, model or person.

The line is written off the event loop, in a tracked task (``state._background_tasks``)
that ``_end_turn_tail`` starts before the queue hand-off and does not await, so
nothing here can delay or stop the hand-off. Who receives the line is read as the
task starts, without waiting for any write, so a grant paused or resumed while an
earlier write runs is judged as it was when the turn ended. Only the write itself
waits for the one started before it on the same gateway, so turn N's line is on every
stream before turn N+1's.

A write can hang, on a disk that stops answering, and then holds ``RETENTION_LOCK``.
The read of who receives a line never takes that lock, and one such read runs at a
time, so however many turns end meanwhile they hold at most one thread of the loop's
default executor, for the read, and one of the streams' pool
(``crew_api_stream_pool``), for the write. At most ``QUEUE_MAX`` lines of turns wait
(``crew_api_chat_list_events.turn_lines``: each turn's start, the check that its chat
was opened, and its end). Past that a line is dropped, never the turn, until none
waits, and one mark after them tells every chat-list reader to resync.

A write fails only into the log: the instance stream marks
itself broken (``EventLog._put``) and the turn's end is untouched. The shutdown step
(``crew_api_events.close_event_waits``) waits for queued lines before it closes the
log, for at most ``DRAIN_TIMEOUT_SECS`` and not at all when none is queued. If one is
still pending, it keeps every open marker, so the next gateway tells those streams'
readers to resync; a cancelled wait keeps them the same way. A failed recipient read,
and a row or task that cannot start, mark the owner's stream and every chat-list
grant's lost (``EventLog.lost``); a write that finds the log already closed marks its
recipients lost. While the grant record cannot be read, a turn's line reaches the
owner's stream alone; the next read of the record that succeeds, before a turn's
write or any instance-stream read (:func:`lose_missed_grant_lines`), marks every
chat-list grant's stream lost, so their readers resync once; the shutdown step keeps
the open markers while that is still owed. A clean stop with no
unwritten line leaves cursors whole.

After stream preparation, a gateway that stops without that step (a crash, a kill)
before a turn's line leaves its readers to resync: :func:`open_chat_turn_streams`
schedules a background task to mark the owner's stream and each chat-list grant's
without delaying readiness; the same task then removes the stream of every grant that
is not live. A turn's write marks its streams too, before its line
(:func:`_write_line`), in case the background task has not run. A grant made later
gets its marker as it is made. The next gateway finds those markers and answers
those readers ``410 resync_required``.

A line a turn or a chat list change writes, the open marker before it and a loss
marker reach a grant's stream only while the grant works, judged under
``RETENTION_LOCK`` as each is written (:func:`_working`): a grant revoked since its
readers were read gets nothing, so the revoke's removal of its stream stays done,
and one whose record cannot be read then is marked lost. The startup preparation
is not judged so; the removal of ended grants' streams right after it is its check.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import weakref
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from kiro_crew.dashboard.crew_api_stream_pool import stream_write
from kiro_crew.executors import subprocess_executor, warm_crew_executors

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: Set while a finished turn's line may have missed a chat-list grant because the
#: grant record could not be read; cleared once :func:`lose_missed_grant_lines` has
#: marked every chat-list grant's stream lost. In memory only: a restart meanwhile
#: is covered by the open markers.
_GRANTS_MISSED = threading.Event()
_MISSED_LOCK = threading.Lock()

#: Each gateway's newest write, which the next one waits for: the lines keep the order
#: the turns ended in. Keyed weakly, so a state that is gone keeps nothing here.
_NEWEST: weakref.WeakKeyDictionary[Any, asyncio.Task[None]] = weakref.WeakKeyDictionary()

#: Each gateway's lock around the read of who receives a line: a read that hangs holds
#: one thread, not one for each turn that ends meanwhile.
_READING: weakref.WeakKeyDictionary[Any, asyncio.Lock] = weakref.WeakKeyDictionary()

#: The end of a turn whose chat a close had taken out of the registry, with the state
#: it ended in: written if that close fails and puts the chat back. Keyed weakly, so a
#: chat that never comes back keeps nothing here.
_DETACHED_ENDS: weakref.WeakKeyDictionary[Any, tuple[Any, int, str]] = weakref.WeakKeyDictionary()

#: Keep stream preparation alive until its completion callback releases it.
_OPEN_TASKS: set[asyncio.Task[None]] = set()

#: Every state's unfinished completion writes, drained before the log is closed.
_PENDING_WRITES: set[asyncio.Task[None]] = set()
#: gateway_shutdown_budget.py allows 10 s of cooperative shutdown and already
#: budgets 1 s for socket closes. One chat-turn line to three streams measured
#: 5.8 ms median / 9.9 ms p95 on Linux: 1 s is about 100 times that p95 and a tenth
#: of the cooperative budget.
DRAIN_TIMEOUT_SECS: Final = 1.0


class _Recipients(NamedTuple):
    """Where one turn's line goes."""

    chat: str
    #: Every stream that may see it.
    keys: tuple[str, ...]
    #: Whether the grants were skipped because their record could not be read.
    grants_missed: bool = False


def _recipients(owner_id: str, row: dict[str, Any], slot: Any) -> _Recipients | None:
    """The chat's id and the streams that may see it now, or ``None`` when the chat
    list leaves the chat out. Blocks, but never on a stream's write: it takes neither
    ``RETENTION_LOCK`` nor ``_MISSED_LOCK``, which can be held through a write. Raises
    what the chat list's own reads raise."""
    from kiro_crew.dashboard import crew_api_chat_rows
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard.crew_api_chats import owner_test
    from kiro_crew.dashboard.token_secret import _get_secret
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    is_owner = owner_test(owner_principal_ids(owner_id))
    if not crew_api_chat_rows.listed(row, slot, is_owner, shared=preview_enabled()):
        return None
    chat = crew_api_chat_rows.chat_id(crew_api_chat_rows.id_key(_get_secret()), row["history_key"])
    try:
        grants = local_authorization.gateway_local_authorization().chat_list_readers()
    except Exception as exc:  # noqa: BLE001 - the owner's stream is still written
        # A grant record that cannot be read lists no chat to any grant either.
        logger.warning("Crew API chat turn event: no grant could be read: %s", type(exc).__name__)
        return _Recipients(chat, (instance_events.OWNER_STREAM,), grants_missed=True)
    return _Recipients(chat, (instance_events.OWNER_STREAM, *grants))


def _working(keys: tuple[str, ...]) -> tuple[str, ...]:
    """*keys* without each grant that has ended. A grant whose record cannot be read
    has its stream marked lost and is left out too. Call it with ``RETENTION_LOCK``
    held through the write (``crew_api_bot_wake._grant_stream_open``). Blocks."""
    from kiro_crew.dashboard import crew_api_bot_wake
    from kiro_crew.dashboard import crew_api_instance_events as instance_events

    kept = []
    for key in keys:
        works = crew_api_bot_wake._grant_stream_open(key)
        if works is None:
            instance_events.gateway_instance_log().lost(key)
        elif works:
            kept.append(key)
    return tuple(kept)


def _announce(recipients: _Recipients | None, turn: int, result: str) -> bool:
    """Write one turn's line to *recipients*' streams; whether it was written. Blocks."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    if recipients is None:
        return False
    chat, keys, _grants_missed = recipients
    log = instance_events.gateway_instance_log()
    with RETENTION_LOCK:
        keys = _working(keys)
        # Under the lock ``closed_cleanly`` takes, so the shutdown step either runs
        # after this line or this line sees the log closed.
        if log.closed:
            for key in keys:
                log.lost(key)
            return False
        log.announce(
            instance_events.CHAT_TURN_COMPLETED,
            None,
            keys=keys,
            chat=chat,
            turn=turn,
            result=result,
        )
    return True


def _write_line(recipients: _Recipients | None, turn: int, result: str) -> bool:
    """In the line's place in the order: settle what the grants are owed, put the open
    marker beside its streams, then :func:`_announce`. Blocks."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    if recipients is None:
        return False
    if recipients.grants_missed:
        _missed()
    else:
        lose_missed_grant_lines()
    # shortcut: a crash before the startup task or this line marks a stream is not
    # detected; prepare before the turn starts if that window must also be covered.
    with RETENTION_LOCK:
        instance_events.gateway_instance_log().prepare_if_open(_working(recipients.keys))
    return _announce(recipients, turn, result)


def _write(owner_id: str, row: dict[str, Any], slot: Any, turn: int, result: str) -> bool:
    """:func:`_recipients` then :func:`_write_line`, with no wait between. Blocks."""
    return _write_line(_recipients(owner_id, row, slot), turn, result)


async def _after(
    before: asyncio.Task[None] | None,
    reading: asyncio.Lock,
    owner_id: str,
    row: dict[str, Any],
    slot: Any,
    turn: int,
    result: str,
) -> None:
    """Read who receives one event now, then write it once the write started before
    it has ended. Never raises but a cancel.

    Who receives it is read in the first step the task runs, as the turn's tail
    starts it, or once the reads of the turns that ended just before are done
    (*reading*): a grant paused or resumed before that read counts as changed before
    the turn ended. This task ends only after the one before it, even when its own
    read fails, so the next task's line never passes an earlier one."""
    recipients: _Recipients | None = None
    read_failed = False
    try:
        async with reading:
            recipients = await asyncio.to_thread(_recipients, owner_id, row, slot)
    except Exception as exc:  # noqa: BLE001 - the turn's end never fails for it
        read_failed = True
        # The class name only: a message could carry a chat key.
        logger.warning("Crew API chat turn event: no reader was read: %s", type(exc).__name__)
    if before is not None:
        # Waits without taking on the earlier task's own end: it never raises.
        await asyncio.wait({before})
    try:
        if read_failed:
            await stream_write(_lose_unwritten)
        else:
            await stream_write(_write_line, recipients, turn, result)
    except Exception as exc:  # noqa: BLE001 - the turn's end never fails for it
        logger.warning("Crew API chat turn event not written: %s", type(exc).__name__)


def publish_chat_turn_end(
    state: DashboardState, slot: _ChatSlot, turn: int, result: str
) -> asyncio.Task[None] | None:
    """Start the write of the Crew API event of a turn that just sent its App Kit
    frame, and return its write or loss-recording task without waiting; ``None`` for a
    chat that is not there now and for a line dropped because too many wait. Never raises."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events

    coro = None
    try:
        # On the loop, where the slot changes: the row the chat list would build.
        # Closing removes the slot before cancelling its turn; no reader lists it. If
        # the close fails, the chat comes back and the end is written then.
        if state._slots.get(slot.key) is not slot:
            with contextlib.suppress(TypeError):  # a slot with no weak reference holds nothing
                _DETACHED_ENDS[slot] = (state, turn, result)
            return None
        # A chat the list events have not opened (new, held by a partial list, or
        # closed by a list taken while a failed close had it out) is opened first, on
        # the same chain, so its chat.created is queued before this end.
        list_events.ensure_opened(state, slot)
        lines = list_events.turn_lines(state)
        if lines.full(state):
            return None
        row = state.serialize_slot(slot)
        owner_id = str(getattr(state, "owner_id", "") or "")
        loop = asyncio.get_running_loop()
        reading = _READING.setdefault(state, asyncio.Lock())
        coro = _after(_NEWEST.get(state), reading, owner_id, row, slot, turn, result)
        task = loop.create_task(coro)
        _NEWEST[state] = task
        lines.hold(task)
    except Exception as exc:  # noqa: BLE001 - the turn's end never fails for it
        if coro is not None:
            coro.close()
        logger.warning("Crew API chat turn event not started: %s", type(exc).__name__)
        try:
            # In the line's place, so it holds no thread while an earlier write runs.
            return list_events.turn_lines(state).put(state, _lose_unwritten)
        except Exception as loss_exc:  # noqa: BLE001 - the turn's end never fails for it
            logger.warning("Crew API chat turn loss not started: %s", type(loss_exc).__name__)
            return None
    _PENDING_WRITES.add(task)
    task.add_done_callback(_PENDING_WRITES.discard)
    tracked = getattr(state, "_background_tasks", None)
    if isinstance(tracked, set):
        tracked.add(task)
        task.add_done_callback(tracked.discard)
    return task


def announce_restored(slot: _ChatSlot) -> None:
    """Write the turn end a chat missed while a close that failed had it out of the
    registry, now that the chat is back under its key, and tell the readers of its own
    stream of a question that ended meanwhile. Never raises."""
    from kiro_crew.dashboard import crew_api_chat_events

    crew_api_chat_events.chat_restored(slot)
    held = _DETACHED_ENDS.pop(slot, None)
    if held is not None:
        state, turn, result = held
        publish_chat_turn_end(state, slot, turn, result)


def _lose_unwritten() -> None:
    """A running gateway could not start or route a finished turn's line: mark every
    possible reader lost. Blocks.

    When the grant record cannot be read either, only the owner's stream is marked
    now; a grant cannot be verified then (its credential reads the same record), so
    it reads nothing meanwhile, and :func:`lose_missed_grant_lines` marks the grants'
    streams once the record reads again.
    """
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    # Recipient reads may still be pending, so include paused chat-list grants too.
    try:
        grants = local_authorization.gateway_local_authorization().chat_list_grants()
    except Exception as exc:  # noqa: BLE001 - still record the owner's loss
        logger.warning("Crew API chat turn loss: no grant could be read: %s", type(exc).__name__)
        _missed()
        grants = []
    log = instance_events.gateway_instance_log()
    with RETENTION_LOCK:
        for key in _working((instance_events.OWNER_STREAM, *grants)):
            log.lost(key)


def lose_missed_grant_lines() -> bool:
    """After a turn's line skipped the grants because the grant record could not be
    read, mark every chat-list grant's stream lost once the record reads again, so
    each of their readers is told ``410 resync_required`` once. Free while nothing
    was missed. Whether no grant is owed a resync any more. Never raises; a record
    still unreadable keeps the debt. Blocks.

    Run before each turn's write and before every instance-stream read, so a grant's
    reader with an old cursor resyncs on its first read after the record recovers,
    and by the shutdown step, which keeps the open markers while a debt is left.
    """
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    if not _GRANTS_MISSED.is_set():
        return True
    # Held until the streams are marked, so a concurrent reader waits for them and a
    # miss recorded meanwhile (_missed) is not cleared with this one. RETENTION_LOCK
    # first: a read (stream_ask) already holds it here, and a write that took the two
    # the other way round would wait for that read while the read waits for it.
    with RETENTION_LOCK, _MISSED_LOCK:
        if not _GRANTS_MISSED.is_set():
            return True
        try:
            # Paused grants too: which were active while the record was unreadable is unknown.
            grants = local_authorization.gateway_local_authorization().chat_list_grants()
        except Exception as exc:  # noqa: BLE001 - kept for the next read
            logger.warning(
                "Crew API missed grant lines: no grant could be read: %s", type(exc).__name__
            )
            return False
        log = instance_events.gateway_instance_log()
        for key in _working(tuple(grants)):
            log.lost(key)
        _GRANTS_MISSED.clear()
    return True


def _missed() -> None:
    """Record that a turn's line skipped the grants: the grant record could not be read."""
    with _MISSED_LOCK:
        _GRANTS_MISSED.set()


async def drain_chat_turn_writes() -> bool:
    """The shutdown step's wait for queued lines: whether every line queued so far
    was written or settled. Free when nothing is queued; at most
    :data:`DRAIN_TIMEOUT_SECS` otherwise.

    A line still pending is not cancelled (its thread may be writing). The caller
    then keeps the instance streams' open markers, so the next gateway answers their
    readers ``410 resync_required``: no disk work is added here, and no lock is
    taken, so a wedged write cannot hold the shutdown past the bound. A shutdown
    cancellation propagates, which keeps the markers the same way.
    """
    if not _PENDING_WRITES:
        return True
    await asyncio.wait(tuple(_PENDING_WRITES), timeout=DRAIN_TIMEOUT_SECS)
    return not _PENDING_WRITES


def _open_streams() -> None:
    """Put the open marker beside the owner's instance stream and each chat-list
    grant's, unless shutdown closed the log, then remove the streams of grants that
    are not live (``InstanceLog.remove_ended``); none when the grant record
    cannot be read. Blocks."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard import local_authorization

    try:
        grants = local_authorization.gateway_local_authorization().chat_list_grants()
    except Exception as exc:  # noqa: BLE001 - the owner's stream is still opened
        logger.warning("Crew API chat turn streams: no grant could be read: %s", type(exc).__name__)
        grants = []
    log = instance_events.gateway_instance_log()
    log.prepare_if_open((instance_events.OWNER_STREAM, *grants))
    try:
        log.remove_ended(local_authorization.gateway_local_authorization().live_grants)
    except Exception as exc:  # noqa: BLE001 - a sweep that cannot read removes nothing
        logger.warning("Crew API ended grant streams not removed: %s", type(exc).__name__)


def _opened(task: asyncio.Task[None]) -> None:
    """Release a finished preparation task and log only its exception's class."""
    _OPEN_TASKS.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.warning("Crew API chat turn streams not opened: %s", type(exc).__name__)


async def _build_pools() -> None:
    """Build the pools of the Crew API off the loop: that starts threads. The start waits
    until the build ends. A pool that cannot be built is built off the loop at its first use."""
    try:
        await asyncio.wrap_future(subprocess_executor().submit(warm_crew_executors))
    except Exception as exc:  # noqa: BLE001 - the gateway starts without them
        logger.warning("Crew API thread pools not built at start: %s", type(exc).__name__)


async def open_chat_turn_streams(_app: Any) -> None:
    """Schedule stream preparation without awaiting disk work before readiness.

    ``_write_line`` also prepares each turn's streams before its line, so a turn
    does not depend on this task having run. All preparation skips a closed log.
    """
    # First: a disk that hangs from here on must not keep the owner's revoke from a thread.
    await _build_pools()
    task = asyncio.create_task(stream_write(_open_streams))
    _OPEN_TASKS.add(task)
    task.add_done_callback(_opened)
    from kiro_crew.dashboard import crew_api_chat_list_events

    # The chat list's events start with the streams they are written to.
    state = _app.get("state") if hasattr(_app, "get") else None
    if state is not None:
        crew_api_chat_list_events.serve(state)


__all__ = [
    "announce_restored",
    "drain_chat_turn_writes",
    "lose_missed_grant_lines",
    "open_chat_turn_streams",
    "publish_chat_turn_end",
]
