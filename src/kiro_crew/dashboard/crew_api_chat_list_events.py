"""The chat list's events on the Crew API's instance stream: a chat the list shows
opened (``chat.created``), changed (``chat.updated``) or left it (``chat.closed``), and
a turn started in it (``chat.turn.started``).

They go to the readers ``chat.turn.completed`` goes to, under its filter and its
check that each grant still works as a line is written
(``crew_api_chat_turn_events``): the machine owner's stream, and the stream of each
grant that is active and holds ``chats:list`` on its current terms. A chat
:func:`crew_api_chat_rows.listed` leaves out sends none of them, so a grant's stream
never names a chat its list would not show it, and its numbers count only lines
written to it.

What they report is the row ``GET /v1/crew/chats`` would serve, built by
:func:`crew_api_chat_rows.build` from the rows the sidebar is sent. The gateway keeps
the last row it reported for each chat (the book) and compares each new list with it:

* a chat id that is new to the book is ``chat.created``, with its ``status``; one
  missing from the new list is ``chat.closed``. A chat made temporary or incognito, or closed, leaves the list,
  and one whose history key changes (a reset) closes under its old id and opens under
  its new one;
* a chat whose row differs in a field is ``chat.updated``, with ``changed``, those
  fields' names in the row's order, and ``status``, the row's status now. A grant whose
  rows carry no titles is not told of a change of ``title`` alone, and its ``changed``
  never names ``title``;
* while a chat's status is ``running``, a change of ``last_activity_at`` alone sends
  nothing: a busy turn moves it with each row it writes. The chat's next line names it
  in ``changed``, and the turn's end brings one, since its status changes then.

Each list is taken where the WebSocket is sent it: after a slots broadcast
(``_do_slots_broadcast``), and for the edits that reach patch sockets without one (a
rename, a lineage move, a close), on the next loop step after the frame. It is compared
``SETTLE_SECS`` later, with every list taken meanwhile: a person's message changes the
list and then starts a turn, and the comparison would slow that start. The wait ends at
once when a chat asks the person for something new (an approval, an answer, a choice), in
the shutdown step, and before a line of a turn or of a question, which follow the waiting
lists.

Up to 64 lists per state wait for comparison in observation order. On overflow, all
waiting lists are dropped and only the newest is kept until the queue drains. One warning
per overflow episode names the count dropped at overflow. On the shared write
chain, after earlier queued lines and before comparing the newest list, every
chat-list reader is marked lost and told ``410 resync_required``. After the final
comparison, when the queue drains, every reader is marked lost again, so a reader
that refetched during the episode refetches after the last dropped list too.
The newest list is compared with the last written book; readers refetch the list
because changes between dropped lists are lost.
Below the cap, every comparison updates the book, so intermediate changes are
reported too. A chat one list opens and a later complete list lacks is reported
created and then closed.

``chat.turn.started`` is written where a turn opens in the chat's crew log
(``turn/started``), with ``turn``, the crew-log turn number ``chat.turn.completed``
carries for the same turn. No WebSocket frame is sent at that point; the sidebar learns
it from the row's ``running``. A chat the book does not hold yet is first reported as
created, so no turn event names a chat the stream has not opened.

Every line is written off the event loop in the order the gateway observed it, after
the line queued before it, on the chain ``chat.turn.completed`` uses, so the lines of
one chat read in the order its frames were sent. The lines of turns and those of the
questions (``crew_api_question_index``) are bounded by :class:`Lines`: 64 of each kind
wait at most.

The book holds each chat's row with its title as a digest, never the text. The
gateway's shutdown step writes it to ``chat-list-book.json`` beside the instance
streams (:func:`save_book`), after the queued lines were written, and the next gateway
holds every saved chat until its next list or turn writes ``chat.created`` again.
Apps treat ``chat.created`` as create-or-replace by chat id, even for a chat they
already know. This also reaches readers that saw a partial restore whose list was
never compared. A list taken while the gateway still restores its chats
(``slot_list_rebuilding``) closes nothing. The first complete list after the restore
closes every saved chat that never returned, without first reporting it created. A
restore that never completes (a tab whose rehydrate failed) holds that label until
``slot_list_hold``'s deadline (``_SLOT_LIST_PARTIAL_DEADLINE_S``) clears it and pushes
a list; the comparison of that list closes the tab, which the chat list does not
show either. A stop without that step leaves the instance streams' open
markers, so their readers are told ``410 resync_required`` and read the list again; a
book that cannot be written keeps the markers the same way. With no book (the first
start of this build), the first list reports every listed chat as ``chat.created``,
one line of about 234 bytes each, which a stream's 8 MiB bound
(``crew_api_event_records.MAX_FILE_BYTES``) holds many times over;
a book that cannot be believed, and a line that fails to be written, tell every
reader to resync.
The shutdown step stops publishing first (:func:`stop`), so a change after it is left
to the next gateway's comparison.

Lines carry ids and state words only: no title, text, tool, model or person.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.dashboard.crew_api_instance_events import (
    CHAT_CLOSED,
    CHAT_CREATED,
    CHAT_TURN_STARTED,
    CHAT_UPDATED,
)
from kiro_crew.dashboard.crew_api_stream_pool import stream_write

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)


#: The fields of a row whose change is a ``chat.updated``: every field but the three
#: that never change for one id.
WATCHED: Final = ("title", "model", "parent_id", "conductor", "created_at") + (
    "last_turn_at",
    "last_activity_at",
    "status",
    "last_speaker",
)
#: The fields a change of which alone sends nothing while the chat runs.
_QUIET_WHILE_RUNNING: Final = frozenset({"last_activity_at"})
_TITLE: Final = "title"
#: A row's flags that say its chat asks the person: for an approval, an answer, a choice.
_ASKS: Final = ("pending_approval", "needs_input", "has_options")
#: The file the shutdown step keeps the book in, beside ``instance/``.
BOOK_FILE: Final = "chat-list-book.json"
#: Chats one list opens that are written together. The write lock is held for each group,
#: so it is some tens of milliseconds on a slow disk, not the whole first list.
_OPENED_TOGETHER: Final = 100
#: Maximum lists waiting for comparison per state, excluding a comparison already running,
#: and maximum lines of one kind waiting on the chain (:class:`Lines`).
QUEUE_MAX: Final = 64
#: Seconds from the first list that waits to the comparison of all that wait then, and
#: for how long one read of the model ids serves.
SETTLE_SECS: Final = 0.25


@dataclass
class _Waiting:
    """Lists waiting on the loop, grouped by their place on the shared turn chain."""

    items: deque[tuple[object, Callable[[], None]]] = field(default_factory=deque)
    batch: object = field(default_factory=object)
    #: Ends the newest batch's wait; ``None`` once the batch is on the chain.
    timer: asyncio.TimerHandle | None = None
    #: The chats that ask the person in the newest list, each with the flag that says so and
    #: its last activity: that moves when a chat asks again and no list came in between.
    asking: frozenset[tuple[Any, ...]] = frozenset()
    task: asyncio.Task[None] | None = None
    overflow: bool = False


_WAITING: weakref.WeakKeyDictionary[Any, _Waiting] = weakref.WeakKeyDictionary()


@dataclass
class _Book:
    """What one gateway last reported: each chat's row by id. ``rows`` is ``None``
    until the first list after start fills it. Touched only by the chain's tasks, one
    at a time."""

    rows: dict[str, dict[str, Any]] | None = None
    #: Saved chats and chats missing from a partial list, reopened once when seen again.
    held: set[str] = field(default_factory=set)
    #: When the owner's model ids were last read, and the ids (:func:`_context`).
    models: tuple[float, frozenset[str]] | None = None


_BOOKS: weakref.WeakKeyDictionary[Any, _Book] = weakref.WeakKeyDictionary()
#: The states whose instance streams the gateway's startup step prepared: only they
#: publish, so a state no gateway serves writes nothing.
_SERVED: weakref.WeakSet[Any] = weakref.WeakSet()
#: The states whose list is already asked for on the next loop step.
_SOON: weakref.WeakSet[Any] = weakref.WeakSet()
#: The last turn number a slot's ``chat.turn.started`` was queued for.
_STARTED: weakref.WeakKeyDictionary[Any, tuple[Any, int]] = weakref.WeakKeyDictionary()


def serve(state: Any) -> None:
    """The gateway prepared *state*'s instance streams: start publishing for it."""
    with contextlib.suppress(TypeError):
        _SERVED.add(state)


def stop(state: Any) -> None:
    """The shutdown step began: publish nothing more for *state* but the lists that
    wait, which are compared now. A change after it is left to the next gateway's
    comparison with the book this step keeps."""
    with contextlib.suppress(TypeError):
        _SERVED.discard(state)
        _compare_waiting(state)


def _book(state: Any) -> _Book:
    book = _BOOKS.get(state)
    if book is None:
        book = _Book()
        _BOOKS[state] = book
    return book


def _loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _chain(state: Any, make: Any, *, on_loop: bool = False) -> asyncio.Task[None] | None:
    """Queue ``make()``'s coroutine after the last line queued for *state*, on the
    chain ``chat.turn.completed`` uses, and track it for the shutdown drain."""
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    loop = _loop()
    if loop is None:
        return None
    before = turn_events._NEWEST.get(state)
    task = loop.create_task(_after(before, make, on_loop=on_loop))
    turn_events._NEWEST[state] = task
    turn_events._PENDING_WRITES.add(task)
    task.add_done_callback(turn_events._PENDING_WRITES.discard)
    tracked = getattr(state, "_background_tasks", None)
    if isinstance(tracked, set):
        tracked.add(task)
        task.add_done_callback(tracked.discard)
    return task


async def _after(before: asyncio.Task[None] | None, make: Any, *, on_loop: bool = False) -> None:
    """Run ``make()`` after *before*, in a thread unless it is a loop drain. Never
    raises but a cancel."""
    if before is not None:
        await asyncio.wait({before})
    try:
        if on_loop:
            await make()
        else:
            await stream_write(make)
    except Exception as exc:  # noqa: BLE001 - a list event never fails its caller
        logger.warning("Crew API chat list event not written: %s", type(exc).__name__)
        # A line that may be missing: every reader resyncs, as for a turn's end.
        from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

        try:
            await stream_write(turn_events._lose_unwritten)
        except Exception as loss_exc:  # noqa: BLE001
            logger.warning("Crew API chat list loss not recorded: %s", type(loss_exc).__name__)


@dataclass
class Lines:
    """The lines of one kind waiting on a state's chain, ``QUEUE_MAX`` at most. Past that
    lines are dropped until none waits. The mark that makes the readers resync comes after
    every waiting line, so after the last drop too. Touched only on the loop."""

    #: What the lines are, for the log.
    what: str
    #: Marks lost the streams a dropped line belongs to. Blocks.
    lose: Callable[[], None]
    queued: int = 0
    #: How many were dropped since *queued* was last zero.
    dropped: int = 0

    def full(self, state: Any) -> bool:
        """Whether the next line has no place. It is then counted as dropped, and the
        first one dropped queues the mark."""
        if not self.dropped and self.queued < QUEUE_MAX:
            return False
        if not self.dropped:
            logger.warning("Crew API %s queue overflow: events are dropped", self.what)
            _chain(state, self.lose)
        self.dropped += 1
        return True

    def hold(self, task: asyncio.Task[None]) -> None:
        """Count *task*, a line on the chain, until it is done."""
        self.queued += 1
        task.add_done_callback(self._done)

    def _done(self, _task: asyncio.Task[None]) -> None:
        self.queued -= 1
        if self.queued == 0 and self.dropped:
            logger.warning("Crew API %ss dropped: %d", self.what, self.dropped)
            self.dropped = 0

    def put(self, state: Any, make: Any, *, on_loop: bool = False) -> asyncio.Task[None] | None:
        """Queue one line as :func:`_chain` does, or drop it when there is no place. The lists
        that wait were taken before it, so they come before it."""
        _compare_waiting(state)
        if self.full(state):
            return None
        task = _chain(state, make, on_loop=on_loop)
        if task is not None:
            self.hold(task)
        return task


_TURN_LINES: weakref.WeakKeyDictionary[Any, Lines] = weakref.WeakKeyDictionary()


def turn_lines(state: Any) -> Lines:
    """The waiting lines of *state*'s turns: each one's start, the check that its chat was
    opened, and its end."""
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    # Looked up as it runs: a test replaces it.
    lines = Lines("chat turn event", lambda: turn_events._lose_unwritten())
    return _TURN_LINES.setdefault(state, lines)


def observe(state: Any, rows: list[dict[str, Any]]) -> None:
    """Have the list *rows* (the sidebar's bare rows of one slots pass) compared with the
    book in ``SETTLE_SECS``, at once when a chat in it asks the person for something new,
    and what changed written. On the loop; never raises."""
    try:
        loop = _loop()
        if state not in _SERVED or loop is None:
            return
        slots = dict(state._slots)
        partial = getattr(state, "slot_list_rebuilding", False) is True
        owner_id = str(getattr(state, "owner_id", "") or "")
        book = _book(state)
        waiting = _WAITING.setdefault(state, _Waiting())
        from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

        if waiting.overflow or len(waiting.items) >= QUEUE_MAX:
            dropped = len(waiting.items)
            waiting.items.clear()
            if not waiting.overflow:
                logger.warning("Crew API chat list queue overflow: dropped %d lists", dropped)
                waiting.overflow = True
                # Dropped lists may hide a chat's whole lifetime from the book.
                # Mark readers after prior writes and before the newest comparison.
                _chain(state, turn_events._lose_unwritten)

        # A turn queued since the last list separates the drains, so a later list
        # can never be compared ahead of that turn on the shared chain.
        new_drain = waiting.timer is None and (
            waiting.task is None
            or waiting.task.done()
            or (turn_events._NEWEST.get(state) is not waiting.task)
        )
        if new_drain:
            waiting.batch = object()
            waiting.timer = loop.call_later(SETTLE_SECS, _compare_waiting, state)
        waiting.items.append(
            (waiting.batch, lambda: _compare(book, owner_id, rows, slots, partial=partial))
        )
        asking = frozenset(
            (row.get("key"), flag, row.get("last_activity_ts"))
            for flag in _ASKS
            for row in rows
            if row.get(flag)
        )
        if asking - waiting.asking:
            _compare_waiting(state)
        waiting.asking = asking
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat list not compared: %s", type(exc).__name__)


def _compare_waiting(state: Any) -> None:
    """End the wait of *state*'s lists, if one has begun: their comparison takes its place
    on the chain now, before any line queued after this. On the loop."""
    waiting = _WAITING.get(state)
    if waiting is None or waiting.timer is None:
        return
    waiting.timer.cancel()
    waiting.timer = None
    batch = waiting.batch
    waiting.task = _chain(state, lambda: _drain(state, waiting, batch), on_loop=True)


async def _drain(state: Any, waiting: _Waiting, batch: object) -> None:
    """Compare this chain segment's lists; all queue operations stay on the loop.

    During a start it is held (``tab_restore.until_jobs_may_start``): the first comparison
    reads every agent spec.

    An overflow episode ends before its end marker is written, so a list observed
    while the marker is written joins this batch, is not dropped, and is compared
    after the marker."""
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
    from kiro_crew.dashboard import tab_restore

    await tab_restore.until_jobs_may_start(state)
    while True:
        while waiting.items and waiting.items[0][0] is batch:
            _batch, compare = waiting.items.popleft()
            await _after(None, compare)
        if waiting.items or not waiting.overflow:
            return
        waiting.overflow = False
        # A reader may have refetched during overflow, before a later dropped list.
        await _after(None, turn_events._lose_unwritten)


def observe_soon(state: Any) -> None:
    """Take the list on the next loop step, once however often asked before it: for an
    edit that reached patch sockets without a slots pass. Never raises."""
    try:
        loop = _loop()
        if state not in _SERVED or loop is None or state in _SOON:
            return
        _SOON.add(state)

        def run() -> None:
            _SOON.discard(state)
            try:
                rows = state.serialize_slots()
            except Exception as exc:  # noqa: BLE001 - a list event never fails its caller
                logger.warning("Crew API chat list not read: %s", type(exc).__name__)
                return
            observe(state, rows)

        loop.call_soon(run)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API chat list compare not asked: %s", type(exc).__name__)


def ensure_opened(state: DashboardState, slot: _ChatSlot) -> None:
    """Before a turn line of *slot*'s chat is queued: report the chat created if the
    book does not hold it yet or a restart or partial list held it. On the loop; never raises."""
    _queue_turn(state, slot, None)


def publish_turn_started(state: DashboardState, slot: _ChatSlot, turn: int) -> None:
    """Queue ``chat.turn.started`` for crew-log turn *turn* of *slot*'s chat, once per
    turn of each of the slot's turn tasks. On the loop; never raises."""
    # A regenerated reply reruns its turn number in a new task (a new generation).
    started = (getattr(slot, "_turn_generation", None), turn)
    try:
        if _STARTED.get(slot) == started:
            return
        _STARTED[slot] = started
    except TypeError:  # a slot with no weak reference is not remembered
        pass
    _queue_turn(state, slot, turn)


def _queue_turn(state: Any, slot: Any, turn: int | None) -> None:
    try:
        if state not in _SERVED or _loop() is None or state._slots.get(slot.key) is not slot:
            return
        row = state.serialize_slot(slot)
        owner_id = str(getattr(state, "owner_id", "") or "")
        book = _book(state)
        turn_lines(state).put(state, lambda: _turn(book, owner_id, row, slot, turn))
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat turn start not queued: %s", type(exc).__name__)


# ---------------------------------------------------------------- off the loop


@dataclass
class _Readers:
    """Who reads a line now: every stream key, and the grants whose rows carry no title."""

    keys: tuple[str, ...]
    untitled: frozenset[str]


def _readers() -> _Readers:
    """The owner's stream and each active chat-list grant's, prepared. Blocks."""
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    untitled: set[str] = set()
    try:
        auth = local_authorization.gateway_local_authorization()
        grants = auth.chat_list_readers()
        for grant in grants:
            if auth.chat_list_access(grant)[1] is not True:
                untitled.add(grant)
    except Exception as exc:  # noqa: BLE001 - the owner's stream is still written
        logger.warning("Crew API chat list event: no grant could be read: %s", type(exc).__name__)
        turn_events._missed()
        grants, untitled = [], set()
    else:
        turn_events.lose_missed_grant_lines()
    keys = (instance_events.OWNER_STREAM, *grants)
    with RETENTION_LOCK:
        instance_events.gateway_instance_log().prepare_if_open(turn_events._working(keys))
    return _Readers(keys=keys, untitled=frozenset(untitled))


def _write(kind: str, keys: tuple[str, ...], /, **data: Any) -> None:
    """One line to each stream in *keys* whose grant still works, unless shutdown
    closed the log. Blocks."""
    _write_all([(kind, data)], keys)


def _write_all(lines: list[tuple[str, dict[str, Any]]], keys: tuple[str, ...]) -> None:
    """:func:`_write` for several lines, ``(kind, data)`` each: the grants are judged once
    and the lines go in with one sync, all under one hold of the lock. Blocks."""
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    log = instance_events.gateway_instance_log()
    with RETENTION_LOCK:
        keys = turn_events._working(keys)
        if not keys:
            return
        if log.closed:
            for key in keys:
                log.lost(key)
            return
        log.announce_all(lines, None, keys)


def _context(book: _Book, owner_id: str) -> tuple[bytes, frozenset[str], Any, bool, str]:
    """The id key, the owner's model ids, the owner test, the Shared Crew flag and this
    Kiro Crew's id: what :func:`crew_api_chat_rows.build` takes. The model ids, whose read
    opens every agent file, serve for ``SETTLE_SECS``; the rest is read anew. Blocks."""
    from kiro_crew.dashboard import crew_api_chat_rows
    from kiro_crew.dashboard.crew_api_chats import owner_test
    from kiro_crew.dashboard.crew_api_instance import _instance_id
    from kiro_crew.dashboard.crew_api_models import usable_models
    from kiro_crew.dashboard.token_secret import _get_secret
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    if book.models is None or time.monotonic() - book.models[0] >= SETTLE_SECS:
        ids = frozenset(row["id"] for row in usable_models())
        book.models = time.monotonic(), ids
    return (
        crew_api_chat_rows.id_key(_get_secret()),
        book.models[1],
        owner_test(owner_principal_ids(owner_id)),
        preview_enabled(),
        _instance_id(),
    )


def _kept(row: Mapping[str, Any]) -> dict[str, Any]:
    """The watched fields of *row*, its title as a digest."""
    kept = {name: row.get(name) for name in WATCHED}
    title = kept.get(_TITLE)
    if isinstance(title, str):
        kept[_TITLE] = hashlib.sha256(title.encode("utf-8", "surrogatepass")).hexdigest()
    return kept


def _build(
    book: _Book, owner_id: str, rows: list[dict[str, Any]], slots: Mapping[str, Any]
) -> dict[str, Any]:
    from kiro_crew.dashboard import crew_api_chat_rows

    key, models, is_owner, shared, instance = _context(book, owner_id)
    built = crew_api_chat_rows.build(
        rows,
        slots,
        id_key_bytes=key,
        instance=instance,
        titles=True,
        models=models,
        is_owner=is_owner,
        shared=shared,
    )
    return {row["id"]: _kept(row) for row in built}


def changed_fields(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """The watched fields whose value differs, in the row's order; empty when a change
    of ``last_activity_at`` alone happens while the chat runs."""
    changed = [name for name in WATCHED if before.get(name) != after.get(name)]
    if after.get("status") == "running" and set(changed) <= _QUIET_WHILE_RUNNING:
        return []
    return changed


def _compare(
    book: _Book,
    owner_id: str,
    rows: list[dict[str, Any]],
    slots: Mapping[str, Any],
    *,
    partial: bool = False,
) -> None:
    """Compare each queued list in order, write its lines, update the book. Blocks.

    Loading a believed saved book holds every chat in it. Its next list or turn
    writes chat.created once as create-or-replace by chat id, even if unchanged.
    A *partial* list closes nothing and holds chats it lacks. The first complete
    list after the restore closes saved chats that never returned, without a
    preceding chat.created, and clears the held set."""
    built = _build(book, owner_id, rows, slots)
    if book.rows is None:
        book.rows = _load_book()
        if book.rows is None:
            # No saved book: report every listed chat, including restored chats.
            book.rows = {}
        if book.rows is _UNBELIEVED:
            # A book was kept but cannot be read: what changed while the gateway was
            # down is unknown, so every reader resyncs from the list.
            from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

            turn_events._lose_unwritten()
            book.rows = built
            return
        book.held = set(book.rows)
    readers: _Readers | None = None
    before = book.rows
    if partial:
        book.held.update(chat for chat in before if chat not in built)
    missing = [chat for chat in before if chat not in built]
    for chat in [] if partial else missing:
        readers = readers or _readers()
        _write(CHAT_CLOSED, readers.keys, chat=chat)
        before.pop(chat, None)
        # The chat's own stream goes with it (``crew_api_chat_events``).
        from kiro_crew.dashboard import crew_api_chat_events

        crew_api_chat_events.closed(chat)
    opened: dict[str, dict[str, Any]] = {}
    for chat, row in built.items():
        old = before.get(chat)
        if old is None or chat in book.held:
            opened[chat] = row
            if len(opened) >= _OPENED_TOGETHER:
                readers = readers or _readers()
                _write_opened(book, readers, opened)
            continue
        changed = changed_fields(old, row)
        if not changed:
            continue
        readers = readers or _readers()
        _write_opened(book, readers, opened)
        _write_updated(readers, chat, changed, row["status"])
        before[chat] = row
    if opened:
        _write_opened(book, readers or _readers(), opened)
    if not partial:
        book.held.clear()


def _write_opened(book: _Book, readers: _Readers, opened: dict[str, dict[str, Any]]) -> None:
    """Report the *opened* chats created, in this order and with one sync, put them in
    the book and empty *opened*. The first list after a start opens every open chat."""
    if not opened or book.rows is None:
        return
    lines = [
        (CHAT_CREATED, {"chat": chat, "status": row["status"]}) for chat, row in opened.items()
    ]
    _write_all(lines, readers.keys)
    book.rows.update(opened)
    book.held.difference_update(opened)
    opened.clear()


def _write_updated(readers: _Readers, chat: str, changed: list[str], status: str) -> None:
    titled = tuple(key for key in readers.keys if key not in readers.untitled)
    _write(CHAT_UPDATED, titled, chat=chat, changed=changed, status=status)
    untitled_changed = [name for name in changed if name != _TITLE]
    quiet = status == "running" and set(untitled_changed) <= _QUIET_WHILE_RUNNING
    if untitled_changed and not quiet:
        untitled = tuple(key for key in readers.keys if key in readers.untitled)
        _write(CHAT_UPDATED, untitled, chat=chat, changed=untitled_changed, status=status)


def _book_path() -> Path:
    from kiro_crew import member_records
    from kiro_crew.dashboard.crew_api_event_records import EVENTS_KIND

    return member_records.records_dir(EVENTS_KIND) / BOOK_FILE


#: What :func:`_load_book` answers for a book that was kept but cannot be believed.
_UNBELIEVED: Final[dict[str, dict[str, Any]]] = {}


def _load_book() -> dict[str, dict[str, Any]] | None:
    """The book the last gateway's shutdown step kept, removed once read; ``None``
    when there is none, and :data:`_UNBELIEVED` when one cannot be believed. Blocks."""
    path = _book_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("Crew API chat list book not read: %s", type(exc).__name__)
        raw = _UNBELIEVED
    with contextlib.suppress(OSError):
        path.unlink()
    if not isinstance(raw, dict) or not all(
        isinstance(chat, str)
        and chat.startswith("chat_")
        and isinstance(row, dict)
        and set(row) == set(WATCHED)
        for chat, row in raw.items()
    ):
        return _UNBELIEVED
    return raw


def save_book(state: Any) -> bool:
    """Keep *state*'s book for the next gateway; whether that is done (``True`` too
    when there is nothing to keep). Blocks; never raises."""
    from kiro_crew.atomic_write import atomic_write

    try:
        book = _BOOKS.get(state) if state is not None else None
    except TypeError:  # a state with no weak reference never published, so has no book
        book = None
    if book is None or book.rows is None:
        return True
    try:
        path = _book_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(
            path,
            json.dumps(book.rows, sort_keys=True),
            fsync=True,
            restrict_to_owner=True,
            newline="\n",
        )
    except Exception as exc:  # noqa: BLE001 - the caller keeps the markers instead
        logger.warning("Crew API chat list book not kept: %s", type(exc).__name__)
        return False
    return True


def _turn(book: _Book, owner_id: str, row: dict[str, Any], slot: Any, turn: int | None) -> None:
    """Hold every chat when loading a believed saved book. Open this chat once if
    new or held, then write ``chat.turn.started`` when *turn* is given. Blocks."""
    if book.rows is None:
        # Before the first list: the last gateway's book, if it kept one.
        book.rows = _load_book()
        if book.rows is None:
            # No saved book: open this chat now, so its turn never precedes its
            # chat.created; the first list reports every other listed chat.
            book.rows = {}
        if book.rows is _UNBELIEVED:
            # The file is gone once read: tell every reader to resync now, and let the
            # first list fill the book.
            from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

            turn_events._lose_unwritten()
            book.rows = None
            return
        book.held = set(book.rows)
    built = (
        _build(book, owner_id, [row], {row["key"]: slot}) if isinstance(row.get("key"), str) else {}
    )
    if not built:
        return
    chat, built_row = next(iter(built.items()))
    opens = book.rows is not None and (chat not in book.rows or chat in book.held)
    if not opens and turn is None:
        return
    readers = _readers()
    if opens and book.rows is not None:
        _write(CHAT_CREATED, readers.keys, chat=chat, status=built_row["status"])
        # Kept without its parent: the next list's row brings it as a change.
        book.rows[chat] = built_row
        book.held.discard(chat)
    if turn is not None:
        _write(CHAT_TURN_STARTED, readers.keys, chat=chat, turn=turn)


__all__ = [
    "CHAT_CLOSED",
    "CHAT_CREATED",
    "CHAT_TURN_STARTED",
    "CHAT_UPDATED",
    "WATCHED",
    "changed_fields",
    "ensure_opened",
    "observe",
    "observe_soon",
    "publish_turn_started",
    "save_book",
    "serve",
]
