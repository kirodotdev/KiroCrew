"""The routing seam: which session of a bot an event goes to, and a queue per session.

A configured chat app binds each bot to one session (``BotSpec.session``). Bot
messaging routes instead: ``route(bot, event) -> session``, with the v1 rule of one
session per channel per Bot, opened by the gateway under that Bot the first time
the channel speaks to it (:class:`Routes`, kept on disk so a restart keeps each
channel's session).

The shim takes an event as soon as it is in the right session's queue
(:class:`Delivery`), so a busy or refusing session holds only its own queue:
the Bot's other channels keep flowing. Each queue is written to disk before the
shim's cursor moves past its event, so a restart loses nothing; an event id
already queued is dropped, so a re-poll doubles nothing. A write that fails takes
nothing: the shim keeps its cursor and offers the event again. A full queue takes
the event without queueing it, so the Bot's other channels never wait on it, and
tells its session how many it missed once it drains; the chat's history has them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

#: ``open_session(crew_bot, channel) -> session key``, or None when it cannot open one.
OpenSession = Callable[[str, str], Awaitable[str | None]]
#: ``deliver(bot, session_key, event) -> taken``: True, False to retry, or ``host.DROPPED``.
DeliverTo = Callable[[str, str, dict[str, Any]], Awaitable["bool | str"]]

RETRY_FIRST_SECS = 0.5
RETRY_CAP_SECS = 30.0
#: Event ids remembered per session to drop a re-poll's copy.
SEEN_MAX = 2_000
#: Events queued per session; past it new events are counted, not queued, so a
#: session that never takes them cannot grow its queue without end.
QUEUE_MAX = 1_000
BUSY_TEXT = "the session did not take the message (busy, closed or not open)"
#: The queue of a channel whose Bot has no session for it yet (none could be opened,
#: such as at its session cap): its drain retries opening one.
PENDING_PREFIX = "route-pending:"


#: The queue file's entry for moves under way: ``{new session: old session}``.
MOVING_KEY = "__moving__"
#: The queue file's entry for events a full queue took without queueing:
#: ``{session: {bot, count, event}}``, so a restart still tells the session.
SKIPPED_KEY = "__skipped__"
MOVING_TEXT = "waiting for the closed session's earlier messages to move here"
#: ``last_error`` while a delivered event's removal from the queue file is not on
#: disk yet: it is written again, not delivered again.
SAVE_TEXT = "a delivered message is still in the queue file; writing it again"


def pending_key(bot: str, channel: str) -> str:
    return f"{PENDING_PREFIX}{bot}:{channel}"


def _read(path: Path) -> dict[str, Any]:
    """The file's object; ``{}`` only when there is no file yet.

    Any other read failure raises: an empty answer would let the next write
    replace a queue or route table that is still on disk.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} does not hold a JSON object")
    return value


class Routes:
    """``{bot: {channel: session key}}``, one owner-only file, read by :meth:`load`."""

    def __init__(self, path: Path, open_session: OpenSession, crew_bot: Callable[[str], str]):
        self.path, self.open_session, self.crew_bot = path, open_session, crew_bot
        self.table: dict[str, dict[str, str]] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        #: One write of the table at a time, so an older one never lands last.
        self._save_lock = asyncio.Lock()
        #: Sessions opened whose route is not on disk yet: a retry reuses the
        #: session instead of opening another.
        self._unsaved: dict[tuple[str, str], str] = {}

    async def load(self) -> None:
        """Read the file off the event loop; call once before the first route."""
        raw = await asyncio.to_thread(_read, self.path)
        self.table = {
            str(b): {str(c): str(s) for c, s in chans.items()}
            for b, chans in raw.items()
            if isinstance(chans, dict)
        }

    def sessions_of(self, bot: str) -> list[str]:
        return list(self.table.get(bot, {}).values())

    def all(self) -> dict[str, dict[str, str]]:
        return {b: dict(c) for b, c in self.table.items()}

    def channel_of(self, session_key: str) -> tuple[str, str] | None:
        for bot, chans in self.table.items():
            for channel, key in chans.items():
                if key == session_key:
                    return bot, channel
        return None

    async def replace(
        self,
        old: str,
        bot: str,
        event: dict[str, Any],
        move: Callable[[str], Awaitable[None]],
        hold: Callable[[str], Awaitable[None]] | None = None,
    ) -> str | None:
        """Give *event*'s channel a new session in place of *old*, a session that is gone.

        Under the channel's lock, the one :meth:`admit` takes, so no event is queued
        meanwhile: open the new session, publish its route, then *move* (``new``)
        the old session's whole queue to it, in order. The route lands first, so
        no queued event ever belongs to a session without one; a move cut short
        (a failed write, a crash) leaves the backlog in the old queue, whose next
        pass finds the new route and moves it then. None when no session could be
        opened. *hold* (``new``) runs before the route is written, so the new
        session hears nothing (on disk, across a restart too) until the move is done.
        """
        channel = str((event.get("data") or {}).get("conversation_id") or "")
        if not channel:
            return None
        lock = self._locks.setdefault((bot, channel), asyncio.Lock())
        async with lock:
            current = self.table.get(bot, {}).get(channel)
            if current and current != old:
                await move(current)  # replaced already: follow it
                return current
            key = self._unsaved.get((bot, channel)) or await self.open_session(
                self.crew_bot(bot), channel
            )
            if not key:
                return None
            self._unsaved[(bot, channel)] = key
            if hold is not None:
                await hold(key)
            await self._publish(bot, channel, key)
            await move(key)
        logger.info("channel host: bot_messaging session %s is gone; %s replaces it", old, key)
        return key

    async def _publish(self, bot: str, channel: str, key: str) -> None:
        """Write *bot*'s route for *channel* to *key*, then keep it; a failed write raises."""
        async with self._save_lock:
            table = {b: dict(c) for b, c in self.table.items()}
            table.setdefault(bot, {})[channel] = key
            await _save(
                self.path,
                json.dumps(table),
                lambda: self.table.setdefault(bot, {}).__setitem__(channel, key),
            )
        self._unsaved.pop((bot, channel), None)

    async def route(self, bot: str, event: dict[str, Any]) -> str | None:
        """The session *event* goes to: its channel's, opened on first use."""
        channel = str((event.get("data") or {}).get("conversation_id") or "")
        if not channel:
            return None
        known = self.table.get(bot, {}).get(channel)
        if known:
            return known
        async with self._locks.setdefault((bot, channel), asyncio.Lock()):
            return await self._route_held(bot, channel)

    async def admit(
        self,
        bot: str,
        event: dict[str, Any],
        put: Callable[[str], Awaitable[bool]],
        backlog: Callable[[str], bool] | None = None,
    ) -> bool:
        """Route *event* and *put* it in its session's queue, as one step.

        Under the channel's lock, the one :meth:`replace` holds, so no event can
        land in a queue while that channel's backlog is moving: channel order holds.
        A channel no session could be opened for yet (a Bot at its session cap)
        queues under :func:`pending_key`, whose drain retries the opening, so the
        Bot's feed, and its other channels, never wait on it; while that pending
        queue holds anything (*backlog*), new events join it rather than a session
        opened since, so they never overtake it. False when the put refused.
        """
        channel = str((event.get("data") or {}).get("conversation_id") or "")
        if not channel:
            return False
        async with self._locks.setdefault((bot, channel), asyncio.Lock()):
            waiting = pending_key(bot, channel)
            if backlog is not None and backlog(waiting):
                return await put(waiting)
            key = await self._route_held(bot, channel) or waiting
            return await put(key)

    async def _route_held(self, bot: str, channel: str) -> str | None:
        """:meth:`route` with the channel's lock held."""
        known = self.table.get(bot, {}).get(channel)
        if known:
            return known
        key = self._unsaved.get((bot, channel)) or await self.open_session(
            self.crew_bot(bot), channel
        )
        if not key:
            return None
        self._unsaved[(bot, channel)] = key
        # Published only once it is on disk: a failed write raises, and the
        # event is tried again with the same session.
        await self._publish(bot, channel, key)
        logger.info("channel host: bot_messaging %s/%s opened its own session", bot, channel)
        return key


async def _save(path: Path, text: str, apply: Callable[[], None]) -> None:
    """Write *text* to *path* off the loop, then make the in-memory change *apply*.

    Called under a save lock. A cancel (a removed Bot's shim, a stop) waits for the
    write thread to end before it is raised, so the lock is never free while an
    older snapshot can still land over a later write; a write that landed is
    applied in memory too. A failed write raises and applies nothing.
    """
    job = asyncio.ensure_future(asyncio.to_thread(atomic_write, path, text, restrict_to_owner=True))
    try:
        await asyncio.shield(job)
    except asyncio.CancelledError:
        while not job.done():
            try:
                await asyncio.wait({job})
            except asyncio.CancelledError:
                continue
        if not job.cancelled() and job.exception() is None:
            apply()
        raise
    apply()


def _dropped() -> str:
    """``host.DROPPED``, imported late: :mod:`host` imports this module."""
    from kiro_crew.channel_host.host import DROPPED

    return DROPPED


def _remove(queue: list[dict[str, Any]], item: dict[str, Any]) -> None:
    """Take *item* itself (not an equal one) out of *queue*."""
    for i, q in enumerate(queue):
        if q is item:
            del queue[i]
            return


def _skipped_note(count: int, first: str) -> str:
    """What a Bot reads for *count* messages it was not given one by one, from
    message *first* on: read_history pages back to it with ``before``."""
    text = f"{count} messages arrived while this session was busy and were not delivered one by one"
    if first.isascii() and first.isdigit():
        return f"{text}, from message {first} on; read_history has them (page back with before)."
    return f"{text}; read_history has them."


class Delivery:
    """A durable queue and one delivering task per session."""

    def __init__(
        self,
        path: Path,
        deliver: DeliverTo,
        turn: Callable[[str], asyncio.Future[Any] | None] | None = None,
    ):
        self.path, self.deliver = path, deliver
        #: ``turn(session_key)``: the turn that session runs now, or None (see ``_drain``).
        self.turn = turn
        #: Read from the file by :meth:`resume`, off the event loop.
        self.queues: dict[str, list[dict[str, Any]]] = {}
        self.seen: dict[str, list[str]] = {}
        #: Per session: ``{last_delivery, latency_ms, last_error, pending}`` for the
        #: status route; ``latency_ms`` is from queued to taken by the session.
        self.status: dict[str, dict[str, Any]] = {}
        self._running: dict[str, asyncio.Task[None]] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._save_lock = asyncio.Lock()
        #: Per session whose queue was full: ``{bot, count, event}``, the events taken
        #: but not queued, told to the session once its queue drains.
        self.skipped: dict[str, dict[str, Any]] = {}
        #: ``(session, event id)`` pairs whose queue write is under way.
        self._writing: set[tuple[str, str]] = set()
        #: ``{new session: old session}`` for a backlog not moved yet: the new
        #: session hears nothing until it has, so nothing overtakes the backlog.
        #: On disk with the queues, so it holds across a restart.
        self.moving: dict[str, str] = {}

    def _file(
        self,
        queues: dict[str, Any],
        moving: dict[str, str] | None = None,
        skipped: dict[str, dict[str, Any]] | None = None,
    ) -> str:
        moving = self.moving if moving is None else moving
        skipped = self.skipped if skipped is None else skipped
        out: dict[str, Any] = dict(queues)
        if moving:
            out[MOVING_KEY] = moving
        if skipped:
            out[SKIPPED_KEY] = skipped
        return json.dumps(out)

    async def _commit(self, add: tuple[str, dict[str, Any]] | None = None) -> None:
        """Write every queue, one write at a time, off the event loop.

        The text is taken under the lock, on the loop, so a later write always
        carries the later state and no thread reads a dict the loop is changing.
        *add* (session key, item) is written with the queues and joins its queue
        only once the write succeeded, so the drain never takes an event that is
        not on disk.
        """
        async with self._save_lock:
            queues = self.queues
            if add is not None:
                queues = {**queues, add[0]: [*queues.get(add[0], []), add[1]]}
            text = self._file(queues)

            def apply() -> None:
                if add is not None:
                    self.queues.setdefault(add[0], []).append(add[1])

            await _save(self.path, text, apply)

    async def put(self, session_key: str, bot: str, event: dict[str, Any]) -> bool:
        """Queue *event* for *session_key*: True once it is on disk.

        False when the queue is full or the write fails; nothing is kept then, so
        the shim keeps its cursor and offers the event again.
        """
        seen = self.seen.setdefault(session_key, [])
        queue = self.queues.setdefault(session_key, [])
        event_id = str(event.get("eventId") or "")
        if event_id and (
            event_id in seen or any(q["event"].get("eventId") == event_id for q in queue)
        ):
            return True
        # Per session: two Bots get one post under one event id, each into its own
        # session; one's write in flight must not hold back the other's.
        writing = (session_key, event_id)
        if event_id and writing in self._writing:
            return False  # its first write has not finished: offered again
        if len(queue) >= QUEUE_MAX:
            # Taken, not queued: refusing would stop the Bot's whole feed, every
            # other channel included. The message stays in the chat's history, and
            # the session is told how many it missed once its queue drains.
            logger.warning("channel host: queue of %r is full; an event is skipped", session_key)
            # On disk before it is taken: the shim moves its cursor past it, and a
            # restart must still tell the session it missed it. Changed under the
            # save lock and kept only once written, so no other write sees it first.
            async with self._save_lock:
                was = self.skipped.get(session_key) or {"bot": bot, "count": 0, "event": event}
                now = {**self.skipped, session_key: {**was, "count": was["count"] + 1}}
                try:
                    text = self._file(self.queues, skipped=now)
                    await _save(self.path, text, lambda: setattr(self, "skipped", now))
                except Exception:  # noqa: BLE001 - refused, so the shim offers it again
                    logger.exception("channel host: queue write for %r failed", session_key)
                    return False
            return True
        item = {"bot": bot, "event": event, "queued_at": time.time()}
        self._writing.add(writing)
        try:
            await self._commit((session_key, item))
        except Exception:  # noqa: BLE001 - refused, so the shim offers it again
            logger.exception("channel host: queue write for %r failed", session_key)
            return False
        finally:
            self._writing.discard(writing)
        if event_id:
            seen.append(event_id)
            del seen[:-SEEN_MAX]
        self._start(session_key)
        return True

    def _start(self, session_key: str) -> None:
        self._wake.setdefault(session_key, asyncio.Event()).set()
        task = self._running.get(session_key)
        if task is None or task.done():
            self._running[session_key] = asyncio.create_task(
                self._drain(session_key), name=f"channel-route-{session_key}"
            )

    async def _drain(self, session_key: str) -> None:
        delay = RETRY_FIRST_SECS
        queue = self.queues.setdefault(session_key, [])
        row = self.status.setdefault(
            session_key, {"last_delivery": None, "last_error": None, "pending": 0}
        )
        if not queue and session_key in self.skipped:
            # Read back from before a restart with nothing else queued: tell it now.
            await self._tell_skipped(session_key, row)
        if not queue:
            # Read back with a hold waiting on this empty queue: lift it now.
            await self._release_waiting_on(session_key)
        while queue:
            item = queue[0]
            row["pending"] = len(queue)
            taken: bool | str
            error: str | None
            try:
                if session_key in self.moving:
                    taken, error = False, MOVING_TEXT
                else:
                    taken = await self.deliver(item["bot"], session_key, item["event"])
                    error = None if taken else BUSY_TEXT
            except Exception as exc:  # noqa: BLE001 - the event stays queued and is tried again
                logger.exception("channel host: delivery to %r failed", session_key)
                taken, error = False, type(exc).__name__
            if taken:
                _remove(queue, item)
                # Nothing is reported, and nothing after it delivered, until the
                # removal is on disk: a restart before then would deliver it again.
                await self._save_until_written(session_key, row, len(queue) + 1)
                row.update(last_error=None, pending=len(queue))
                if taken is not _dropped():
                    # A policy drop leaves the queue too, but reached no Bot: it is
                    # no delivery, so the delivery time and delay stay as they were.
                    now = time.time()
                    queued = float(item.get("queued_at") or now)
                    row.update(last_delivery=now, latency_ms=int((now - queued) * 1000))
                delay = RETRY_FIRST_SECS
                if not queue:
                    await self._tell_skipped(session_key, row)
                    await self._release_waiting_on(session_key)
                continue
            row["last_error"] = error
            wake = self._wake.setdefault(session_key, asyncio.Event())
            wake.clear()
            # Waits on this session alone; a new event for it retries at once, and so
            # does the end of the turn it ran as it refused this one (read before
            # anything is awaited). A hold with no running turn waits *delay* out.
            woken = asyncio.ensure_future(wake.wait())
            waits: set[asyncio.Future[Any]] = {woken}
            turn = self.turn(session_key) if self.turn is not None else None
            if turn is not None:
                waits.add(turn)
            try:
                # Whichever ends first; never cancels the turn: ``asyncio.wait`` only
                # stops waiting.
                await asyncio.wait(waits, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            finally:
                woken.cancel()
            delay = min(delay * 2, RETRY_CAP_SECS)
        row["pending"] = 0

    async def _save_until_written(
        self, session_key: str, row: dict[str, Any], pending: int
    ) -> None:
        """Write the queues until the write succeeds, showing *pending* and the error meanwhile."""
        delay = RETRY_FIRST_SECS
        while True:
            try:
                await self._commit()
                return
            except Exception:  # noqa: BLE001 - written again; the event is not delivered again
                logger.exception("channel host: queue write for %r failed", session_key)
            row.update(last_error=SAVE_TEXT, pending=pending)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_CAP_SECS)

    async def _release_waiting_on(self, session_key: str) -> None:
        """Lift the hold of any session waiting for *session_key*'s backlog, now empty.

        A backlog the policy dropped, or one drained some other way, never moves:
        the held session would otherwise hear nothing from that channel again.
        """
        delay = RETRY_FIRST_SECS
        while not self.queues.get(session_key):
            waiting = [new for new, old in self.moving.items() if old == session_key]
            if not waiting:
                return
            try:
                for new in waiting:
                    await self.move(session_key, new)
            except Exception:  # noqa: BLE001 - tried again; the hold must not stay on disk
                logger.exception("channel host: releasing the hold on %r failed", session_key)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_CAP_SECS)

    async def _tell_skipped(self, session_key: str, row: dict[str, Any]) -> None:
        """Queue the skipped-events note, retrying a failed write with back-off.

        Not left to the next message, which may never come; a new event for the
        session ends the wait, and the note goes once that queue drains.
        """
        delay = RETRY_FIRST_SECS
        await self._queue_skipped_note(session_key)
        queue = self.queues.setdefault(session_key, [])
        while session_key in self.skipped and not queue:
            row["last_error"] = SAVE_TEXT
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_CAP_SECS)
            await self._queue_skipped_note(session_key)

    async def _queue_skipped_note(self, session_key: str) -> None:
        """Queue one note for the events a full queue skipped, if there were any.

        The count leaves and the note arrives in one write under the save lock,
        and both change in memory only once it is on disk: a write waiting on the
        lock never snapshots a state with neither.
        """
        async with self._save_lock:
            skipped = self.skipped.get(session_key)
            if not skipped:
                return
            data = dict(skipped["event"].get("data") or {})
            note = {
                "eventId": "",
                "name": "message.received",
                "data": {
                    "kind": "notice",
                    "conversation_id": data.get("conversation_id", ""),
                    "message_id": "",
                    "user_id": "channel-host",
                    "text": _skipped_note(skipped["count"], str(data.get("message_id") or "")),
                },
            }
            item = {"bot": skipped["bot"], "event": note, "queued_at": time.time()}
            rest = {k: v for k, v in self.skipped.items() if k != session_key}
            queues = {**self.queues, session_key: [*self.queues.get(session_key, []), item]}
            try:
                text = self._file(queues, skipped=rest)

                def apply() -> None:
                    self.queues.setdefault(session_key, []).append(item)
                    self.skipped = rest

                await _save(self.path, text, apply)
            except Exception:  # noqa: BLE001 - kept to tell on the next try
                logger.exception("channel host: queue write for %r failed", session_key)
                return

    async def resume(self) -> None:
        """Read the queues left from before a restart, off the loop, and start each."""
        raw = await asyncio.to_thread(_read, self.path)
        moving = raw.pop(MOVING_KEY, None)
        if isinstance(moving, dict):
            self.moving = {str(k): str(v) for k, v in moving.items()}
        skipped = raw.pop(SKIPPED_KEY, None)
        if isinstance(skipped, dict):
            for k, v in skipped.items():
                if isinstance(v, dict) and isinstance(v.get("event"), dict):
                    self.skipped[str(k)] = v
                    # Its note goes out when the queue drains, even an empty one.
                    self.queues.setdefault(str(k), [])
        for k, v in raw.items():
            if isinstance(v, list):
                self.queues.setdefault(str(k), [])[:0] = [e for e in v if isinstance(e, dict)]
        holding = set(self.moving.values())
        for session_key in holding:
            self.queues.setdefault(session_key, [])
        for session_key, queue in self.queues.items():
            if queue or session_key in self.skipped or session_key in holding:
                self._start(session_key)

    def wake(self, session_key: str) -> None:
        """Start delivering *session_key*'s queue (after :meth:`move` with ``start=False``)."""
        if self.queues.get(session_key):
            self._start(session_key)

    async def begin_move(self, old: str, new: str) -> None:
        """Hold *new* (it hears nothing) until :meth:`move` brings *old*'s backlog; on disk."""
        async with self._save_lock:
            moving = {**self.moving, new: old}
            await _save(
                self.path, self._file(self.queues, moving), lambda: setattr(self, "moving", moving)
            )

    async def move(self, old: str, new: str, *, start: bool = True) -> None:
        """Move *old*'s whole queue to *new*, in order, and lift *new*'s hold; on disk first.

        The backlog goes ahead of what *new* already holds: while held, *new* may
        have queued newer events, and older ones come first. *start* False leaves
        *new*'s delivery to the caller's :meth:`wake`, for a session that must be
        fully set up (its route on disk) before it hears.
        """
        async with self._save_lock:
            moving = list(self.queues.get(old, []))
            joined = [*moving, *self.queues.get(new, [])]
            held = {k: v for k, v in self.moving.items() if k != new}
            queues = {**self.queues, old: [], new: joined}
            # The skipped count moves with the backlog, in the same write: *new*
            # tells it once the backlog is delivered, never ahead of it, and the
            # old key, now empty, has nothing to tell.
            skipped = dict(self.skipped)
            if old in skipped:
                was = skipped.pop(old)
                have = skipped.get(new)
                skipped[new] = {**was, "count": was["count"] + (have["count"] if have else 0)}

            def apply() -> None:
                del self.queues.setdefault(old, [])[: len(moving)]
                self.queues.setdefault(new, [])[:0] = moving
                self.moving = held
                self.skipped = skipped

            await _save(self.path, self._file(queues, held, skipped=skipped), apply)
        if start:
            self.wake(new)

    async def stop(self) -> None:
        tasks = [t for t in self._running.values() if not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
