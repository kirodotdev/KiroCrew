"""MCP resource updates as a source of the Event service, with today's timing.

The holder service (:mod:`kiro_crew.mcp_gateway.resource_subscriptions`) reports what it
sees as ``ResourceEvent``; :meth:`ResourceSource.handle` is its sink. Each held URI is
one row, keyed by the subscription id the session knows it by. The timing is today's
(``dashboard/resource_wakes.py``, ``rfc-mcp-resource-subscriptions.md`` §4.6):

* the first update wakes at once; later ones inside the 60 s window fold into one wake
  when the window closes;
* 48 wakes per subscription per UTC day, counted in the holder's own record; the 49th
  pauses the row until the next UTC day, whose first wake says it may have changed;
* a holder pause folds the owed wake away, and the next one says it may have changed.

What differs is where a wake goes and what survives. A wake is one inbox event sent to
the row's address, never a turn; what it owes is in the row, on disk. A restart re-arms
every owed window and sends again every event written ahead, so nothing is lost.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional, Protocol

from kiro_crew.events.api import HEALTH_PAUSED, HEALTH_RETRYING, SOURCE_RESOURCE, Refused
from kiro_crew.events.local import LocalEvents, match_event, source_key

logger = logging.getLogger(__name__)

#: The coalescing window per subscription, as today (``resource_wakes.COALESCE_WINDOW_SECS``).
WINDOW_SECS = 60.0
#: Wakes per subscription per UTC day, as today (``resource_wakes.WAKES_PER_DAY``).
WAKES_PER_DAY = 48
#: The longest single sleep: a host suspend outlives a wait by one stretch at most.
WALL_CHECK_SECS = 60.0
#: How long a row whose send failed waits before the next try.
RETRY_SECS = 60.0
#: The ``ResourceEvent.kind`` values this source reads.
_UPDATED, _MAY_HAVE_CHANGED, _PAUSED, _REMOVED = "updated", "may_have_changed", "paused", "removed"


class Holders(Protocol):
    """The part of ``ResourceSubscriptionService`` this source asks."""

    def subscription(self, session_key: str, server: str, uri: str) -> Any: ...

    def paused(self, session_key: str, server: str, uri: str) -> bool: ...

    async def charge_wake(
        self, session_key: str, server: str, uri: str, subscription_id: str, *, day: str, limit: int
    ) -> Optional[int]: ...


#: Send one event to an address without holding a worker thread: the inbox's answer.
AsyncSend = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
#: The address a subscribed session's events go to, or None when it has none yet.
AddressOf = Callable[[str], Awaitable[Optional[str]]]
#: The inbox event one wake sends: (row, occurrence, text, payload, due, instruction). A pure
#: function of its arguments, so a resend is the same delivery. Called off the loop.
BuildEvent = Callable[[dict[str, Any], str, str, dict[str, Any], float, str], dict[str, Any]]


def unsigned_event(
    row: dict[str, Any],
    occurrence: str,
    text: str,
    payload: dict[str, Any],
    due: float,
    instruction: str,
) -> dict[str, Any]:
    """A wake with no rights of its own: :func:`match_event` as it is."""
    return match_event(row, occurrence, text=text, payload=payload, due=due)


#: Tell the maker its subscription *id* on *server* for *uri* spent the UTC *day*'s wakes.
BudgetPaused = Callable[[str, str, str, str, str], Awaitable[None]]
#: Tell the maker a holder paused (the ``ResourceEvent`` itself).
HolderPaused = Callable[[Any], None]
#: The text a wake carries: (server, id, uri, instruction, texts, dropped, may_have_changed).
WakeText = Callable[[str, str, str, str, list[str], int, bool], str]


def utc_day(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).date().isoformat()


def _next_day_starts(day: str) -> float:
    return datetime.combine(
        date.fromisoformat(day) + timedelta(days=1), datetime.min.time(), timezone.utc
    ).timestamp()


def default_wake_text(
    server: str,
    sub_id: str,
    uri: str,
    instruction: str,
    texts: list[str],
    dropped: int,
    may_have_changed: bool,
) -> str:
    """Today's wake text: the ``[Webhook wake]`` frame, or the server's own text framed."""
    from kiro_crew.dashboard.resource_wakes import build_delta_text, build_wake_text

    if texts or dropped:
        return build_delta_text(
            server,
            sub_id,
            texts,
            instruction,
            may_have_changed=may_have_changed,
            dropped=dropped,
            uri=uri,
        )
    return build_wake_text(server, sub_id, uri, instruction, may_have_changed=may_have_changed)


#: The longest server text one owed wake keeps, as today (``resource_wakes.DELTA_MAX_CHARS``).
TEXT_MAX_CHARS = 16_000
#: The longest whole wake text one event carries, and its largest JSON body: the reader
#: shows at most so much (``channel_host.deliver._TEXT_MAX``), and the inbox stores at most
#: ``portable_events.api.EVENT_MAX_BYTES``, of which the rest of the event takes a little.
WAKE_CHARS_MAX = 8_000
WAKE_BYTES_MAX = 28 * 1024
#: Updates one subscription may have waiting to be stored; past it they fold into one
#: "may have changed" and one dropped text.
INTAKE_MAX = 256
#: How long a stop waits for the updates already taken to be stored: past the store's own
#: 10 s lock wait, so a busy store does not cut the drain short.
CLOSE_DRAIN_SECS = 15.0
#: Between two tries to store an update the store refused, or that came before its chat
#: had an inbox; and how many such tries before the update is given up.
INTAKE_RETRY_SECS = 1.0
INTAKE_TRIES = 30
#: Updates that change what a row is, never folded away past ``INTAKE_MAX``.
_LIFECYCLE = ("removed", "paused")


class _NoRow(Exception):
    """A held URI whose row cannot be made now (a store error, the row limit): the
    update is folded into one "may have changed" mark, tried again with backoff."""


@dataclass
class Binding:
    """Where one subscribe's updates go, made before the subscribe is awaited.

    *to* is the subscribing tab's chat address ("" when it has none: then no row is made).
    *generation* is new for each binding, so a later write applies only while it is the
    current one: a re-subscribe or an unsubscribe replaces or ends it."""

    to: str
    generation: int
    tab: Any = None
    task: Any = None


class _NotYet(Exception):
    """An update for a held URI whose chat has no inbox yet: kept and tried again."""


class _Lost:
    """An update standing for those dropped past ``INTAKE_MAX``: it says one may be lost."""

    def __init__(self, like: Any, fields: dict[str, Any]) -> None:
        self.session_key, self.server, self.uri = like.session_key, like.server, like.uri
        self.reason, self.notify, self.text = "", False, ""
        for name, value in fields.items():
            setattr(self, name, value)


class ResourceSource:
    """The rows of resource subscriptions, and the windows they owe."""

    def __init__(
        self,
        events: LocalEvents,
        holders: Holders,
        address_of: AddressOf,
        *,
        budget_paused: BudgetPaused | None = None,
        holder_paused: HolderPaused | None = None,
        wake_text: WakeText = default_wake_text,
        build_event: BuildEvent = unsigned_event,
        window_secs: float = WINDOW_SECS,
        wakes_per_day: int = WAKES_PER_DAY,
        text_max_chars: int = TEXT_MAX_CHARS,
        wake_chars_max: int = WAKE_CHARS_MAX,
        wake_bytes_max: int = WAKE_BYTES_MAX,
        redact: Callable[[str], str] = lambda text: text,
        async_send: AsyncSend | None = None,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        intake_sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._events = events
        self._holders = holders
        self._address_of = address_of
        self._budget_paused = budget_paused
        self._holder_paused = holder_paused
        self._wake_text = wake_text
        self._build_event = build_event
        self._window = window_secs
        self._limit = wakes_per_day
        self._text_max = text_max_chars
        self._wake_chars_max = wake_chars_max
        self._wake_bytes_max = wake_bytes_max
        self._redact = redact
        self._async_send = async_send
        #: Updates taken and not stored yet, per subscribed URI, and the one task that
        #: stores them; a URI past ``INTAKE_MAX`` is marked to say it lost some.
        self._intake: dict[tuple[str, str, str], list[Any]] = {}
        self._overflow: set[tuple[str, str, str]] = set()
        self._drainers: dict[tuple[str, str, str], asyncio.Task[None]] = {}
        self._now = now
        self._sleep = sleep
        #: The wait between two tries of one update: the windows' own sleep by default.
        self._intake_sleep = intake_sleep or sleep
        #: One task per row with an owed window, and one lock per row.
        self._timers: dict[str, asyncio.Task[None]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        #: Rows whose owed window is charged and not yet written ahead (a store failure came
        #: between): the next try sends it without a second charge. Cleared when that
        #: window is written ahead, dropped by a pause, or its row ends.
        self._charged: set[str] = set()
        #: The binding of each subscribed URI whose subscribe came through the route.
        self._bindings: dict[tuple[str, str, str], Binding] = {}
        self._generation = 0
        #: Held URIs whose row could not be made: the subscription id, and one retry task.
        self._unrowed: dict[tuple[str, str, str], str] = {}
        #: Characters of server text waiting per URI, kept under ``text_max_chars``.
        self._intake_chars: dict[tuple[str, str, str], int] = {}
        #: Set once the rows the loaded holders do not hold are ended: a row's limit is
        #: counted only after that, so a row removed while Event was off counts for none.
        self._reconciled = asyncio.Event()

    # -- life -------------------------------------------------------------

    async def start(self) -> None:
        """After a restart, once the holders are loaded: end the rows they do not hold,
        then send what was written ahead and re-arm every owed window."""
        self._spawn(self._after_start(), "events-resource-flush")

    async def _after_start(self) -> None:
        while not self._closed and not self._holders_ready():
            await self._sleep(INTAKE_RETRY_SECS)
        # A store busy past its own lock wait is tried again; recovery never ends early.
        while not self._closed:
            try:
                await self._reconcile()
                owing = await asyncio.to_thread(self._events.owing)
                break
            except Exception:  # noqa: BLE001 - tried again
                logger.warning("events: recovery could not read the store yet", exc_info=True)
                await self._sleep(RETRY_SECS)
        else:
            return
        self._reconciled.set()
        for row in owing:
            if row["source"].get("kind") == SOURCE_RESOURCE and row["state"].get("owed"):
                self._arm(row["id"], float(row["state"].get("due") or 0.0))
        await self._flush_until_clear()

    async def addresses(self) -> set[str]:
        """Every address a row sends to: an inbox the chat wakes must keep."""
        rows = await asyncio.to_thread(self._events.all_rows)
        return {row["to"] for row in rows} | {
            str(row["state"]["to"]) for row in rows if row["state"].get("to")
        }

    async def _limits_counted(self) -> None:
        """Wait for :meth:`_reconcile` before a row is made, within one bound."""
        try:
            await asyncio.wait_for(self._reconciled.wait(), CLOSE_DRAIN_SECS)
        except asyncio.TimeoutError:
            logger.warning("events: a row is made before the stale rows were ended")

    async def _reconcile(self) -> None:
        """End each row whose subscription the loaded holders do not hold, as one
        removed while the Event service was off, so it counts toward no limit."""
        held = getattr(self._holders, "subscription", None)
        for row in await asyncio.to_thread(self._events.all_rows):
            source = row["source"]
            if source.get("kind") != SOURCE_RESOURCE or held is None:
                continue
            meta = held(row["made_by"], source["server"], source["uri"])
            if meta is None or meta.id != row["id"]:
                await self._end(row["id"])

    async def _flush_until_clear(self) -> None:
        """Send again what was written ahead, until no row owes a send. Each send is read
        again under its row's lock just before it goes, so a row ended meanwhile sends
        nothing."""
        while not self._closed:
            try:
                ids = await asyncio.to_thread(self._events.pending_ids)
            except Exception:  # noqa: BLE001 - tried again
                logger.warning("events: the store could not list owed sends", exc_info=True)
                ids = None
            if ids == []:
                return
            for row_id in ids or ():
                await self._resend(row_id)
            await self._sleep(RETRY_SECS)

    async def _resend(self, row_id: str, *, locked: bool = False) -> None:
        """Send again the written-ahead send of *row_id*, if it still owes one."""

        async def once() -> None:
            try:
                pending = await asyncio.to_thread(self._events.pending_of, row_id)
                if pending is None:
                    return
                await self._deliver(row_id, pending)
            except Exception:  # noqa: BLE001 - one row's inbox must not hold the others
                logger.warning("events: %s still owes a send", row_id, exc_info=True)

        if locked:
            await once()
            return
        async with self._lock(row_id):
            await once()

    async def _deliver(self, row_id: str, pending: str) -> str:
        """Send one written-ahead event, holding no worker thread while the inbox answers,
        and settle it by that answer. Raises when it stays owed."""
        if self._async_send is None:
            return await asyncio.to_thread(self._events._deliver, row_id, pending)
        owed = json.loads(pending)
        try:
            answer = await self._async_send(owed["to"], owed["event"])
        except Exception as exc:  # noqa: BLE001 - settled, and raised again there
            return await asyncio.to_thread(
                functools.partial(self._events.settle, row_id, pending, error=exc)
            )
        return await asyncio.to_thread(
            functools.partial(self._events.settle, row_id, pending, answer=answer)
        )

    async def close(self) -> None:
        """Stop taking updates, store the ones already taken, then stop."""
        self._closed = True
        drainers = list(self._drainers.values())
        if drainers:
            await asyncio.wait(drainers, timeout=CLOSE_DRAIN_SECS)
        # What a drainer still holds is kept as one owed "may have changed" wake per row,
        # in one write, so a restart sends it instead of losing it.
        left = {sub_id for queue in self._intake.values() for _event, sub_id in queue if sub_id}
        if left:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._events.mark_owed, sorted(left), self._now()),
                    CLOSE_DRAIN_SECS,
                )
            except Exception:  # noqa: BLE001 - the restore's own "may have changed" remains
                logger.warning("events: %d updates could not be kept at the stop", len(left))
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn(self, coro: Awaitable[None], name: str) -> asyncio.Task[None]:
        task = asyncio.ensure_future(coro)
        task.set_name(name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _lock(self, row_id: str) -> asyncio.Lock:
        return self._locks.setdefault(row_id, asyncio.Lock())

    # -- rows -------------------------------------------------------------

    async def put(
        self,
        session_key: str,
        server: str,
        uri: str,
        sub_id: str,
        *,
        grant: str = "",
        to: str | None = None,
    ) -> dict[str, Any]:
        """Make (or remake) the row of one held URI, with the setter's *grant* when the
        turn that subscribed gave one. Refused while the chat has no address."""
        await self._limits_counted()
        to = to or await self._address_of(session_key)
        if not to:
            raise Refused("no_address", "this chat has no inbox yet")
        return await asyncio.to_thread(
            self._events.put,
            subscription={
                "id": sub_id,
                "made_by": session_key,
                "to": to,
                "source": {"kind": SOURCE_RESOURCE, "server": server, "uri": uri},
                "grant": grant,
            },
        )

    def _holders_ready(self) -> bool:
        """Whether the holder service has its subscriptions loaded: before that, a URI it
        does not name yet may still be held."""
        return (
            getattr(self._holders, "started", True) is True
            and getattr(self._holders, "store_unreadable", False) is not True
        )

    def bind(
        self, session_key: str, server: str, uri: str, to: str, *, tab: Any = None, task: Any = None
    ) -> Binding:
        """Record where a subscribe's updates go, before the subscribe is awaited, so its
        first update finds it. Replaces an earlier binding of the same URI."""
        self._generation += 1
        binding = Binding(to, self._generation, tab, task)
        self._bindings[(session_key, server, uri)] = binding
        return binding

    def current(self, session_key: str, server: str, uri: str, binding: Binding) -> bool:
        """Whether *binding* is still the one of that URI."""
        return self._bindings.get((session_key, server, uri)) is binding

    def unbind(self, session_key: str, server: str, uri: str, binding: Binding) -> None:
        """End *binding* (its subscribe was refused), while it is the current one."""
        if self.current(session_key, server, uri, binding):
            del self._bindings[(session_key, server, uri)]

    async def adopt(
        self, binding: Binding, session_key: str, server: str, uri: str, sub_id: str, grant: str
    ) -> bool:
        """Write the row of a subscribe that returned, with its *grant*: only while
        *binding* is current and the holder still holds *sub_id*, so a re-subscribe or an
        unsubscribe meanwhile wins. Whether it was written."""
        async with self._lock(sub_id):
            meta = self._holders.subscription(session_key, server, uri)
            if not binding.to or meta is None or meta.id != sub_id:
                return False
            if not self.current(session_key, server, uri, binding):
                return False
            await self.put(session_key, server, uri, sub_id, grant=grant, to=binding.to)
        return True

    async def _row_for(self, session_key: str, server: str, uri: str) -> dict[str, Any] | None:
        meta = self._holders.subscription(session_key, server, uri)
        if meta is None:
            return None
        row = await asyncio.to_thread(self._events.get, meta.id)
        if row is not None:
            return row
        binding = self._bindings.get((session_key, server, uri))
        if binding is not None and not binding.to:
            return None  # Its subscribing tab had no chat: no row, and no other chat's.
        # A new subscription's row comes from its binding alone. Only one held before the
        # Event service was on, which has none, is looked up by its session's tab. Made
        # only when absent: a row its subscribing turn wrote meanwhile, with its grant, stays.
        try:
            await self._limits_counted()
            to = binding.to if binding is not None else await self._address_of(session_key)
            if not to:
                raise LookupError("this chat has no inbox yet")
            return await asyncio.to_thread(
                self._events.put,
                subscription={
                    "id": meta.id,
                    "made_by": session_key,
                    "to": to,
                    "source": {"kind": SOURCE_RESOURCE, "server": server, "uri": uri},
                },
                replace=False,
            )
        except LookupError:
            # Held, and its chat not saved yet: the update is tried again shortly.
            raise _NotYet from None
        except Refused as exc:
            if exc.code != "limit":
                logger.warning("events: no row for a held resource: %s", exc.code)
                return None
            raise _NoRow(exc.code) from None
        except Exception as exc:  # noqa: BLE001 - a store error: retried with backoff
            raise _NoRow(type(exc).__name__) from exc

    async def _retry_row(self, key: tuple[str, str, str]) -> None:
        """Make the row of a held URI that had none, with backoff, while the same
        subscription is held; then its one owed wake says the resource may have changed."""
        delay = INTAKE_RETRY_SECS
        while not self._closed:
            sub_id = self._unrowed.get(key)
            meta = self._holders.subscription(*key)
            if sub_id is None or meta is None or meta.id != sub_id:
                self._unrowed.pop(key, None)
                return
            await self._intake_sleep(delay)
            try:
                if await self._row_for(*key) is None:
                    self._unrowed.pop(key, None)
                    return
            except (_NoRow, _NotYet):
                delay = min(delay * 2, RETRY_SECS)
                continue
            if self._unrowed.pop(key, None) is not None:
                like = SimpleNamespace(session_key=key[0], server=key[1], uri=key[2])
                await self._take(_Lost(like, {"kind": _MAY_HAVE_CHANGED, "lost": True}), sub_id)
            return

    # -- intake -----------------------------------------------------------

    def handle(self, event: Any) -> None:
        """The holder service's sink: never blocks and never awaits. Updates wait in a
        bounded list per URI, which one task per URI stores in order."""
        if self._closed:
            return
        key = (event.session_key, event.server, event.uri)
        waiting = self._intake.setdefault(key, [])
        text = getattr(event, "text", "") or ""
        held = self._intake_chars.get(key, 0)
        if text and held + len(text) > self._text_max:
            # More server text than one wake can carry: held as one lost text, not kept.
            event = _Lost(event, {"kind": event.kind, "lost": True})
            text = ""
        if len(waiting) >= INTAKE_MAX and event.kind not in _LIFECYCLE:
            self._overflow.add(key)
        else:
            self._intake_chars[key] = held + len(text)
            # The subscription it is for, as held now: a retry must not hand it to one
            # that replaced it meanwhile.
            meta = self._holders.subscription(*key)
            waiting.append((event, meta.id if meta is not None else ""))
        if key not in self._drainers:
            self._drainers[key] = self._spawn(self._drain(key), "events-resource-take")

    async def _drain(self, key: tuple[str, str, str]) -> None:
        """Store the waiting updates of *key* in order. An update leaves the list only once
        it is stored, so a store that fails for a while delays it and loses nothing."""
        tries = 0
        try:
            while self._intake.get(key):
                event, sub_id = self._intake[key][0]
                try:
                    await self._take(event, sub_id)
                except asyncio.CancelledError:
                    raise
                except _NoRow:
                    # One bounded mark per URI, kept while its subscription is held.
                    if sub_id and key not in self._unrowed:
                        self._unrowed[key] = sub_id
                        self._spawn(self._retry_row(key), "events-resource-row")
                except Exception as exc:  # noqa: BLE001 - kept, and tried again
                    tries += 1
                    meta = self._holders.subscription(*key)
                    still_held = meta is not None and meta.id == sub_id
                    if isinstance(exc, _NotYet) and still_held:
                        # Kept for as long as its subscription is held: the chat is saved
                        # by the turn that subscribed, which may take a while.
                        tries = 0
                        await self._intake_sleep(INTAKE_RETRY_SECS)
                        continue
                    if tries < INTAKE_TRIES and (still_held or event.kind in _LIFECYCLE):
                        if not isinstance(exc, _NotYet):
                            logger.warning(
                                "events: an update could not be stored yet", exc_info=True
                            )
                        await self._intake_sleep(INTAKE_RETRY_SECS)
                        continue
                    logger.warning("events: an update for %s was given up", key[1])
                tries = 0
                self._intake[key].pop(0)
                self._intake_chars[key] = max(
                    0, self._intake_chars.get(key, 0) - len(getattr(event, "text", "") or "")
                )
                if not self._intake.get(key) and key in self._overflow:
                    self._overflow.discard(key)
                    await self._take(
                        _Lost(event, {"kind": _MAY_HAVE_CHANGED, "lost": True}), sub_id
                    )
        finally:
            self._intake.pop(key, None)
            self._intake_chars.pop(key, None)
            self._drainers.pop(key, None)

    async def _take(self, event: Any, sub_id: str = "") -> None:
        kind = event.kind
        if kind == _REMOVED:
            meta_gone = self._holders.subscription(event.session_key, event.server, event.uri)
            if meta_gone is None:
                key = (event.session_key, event.server, event.uri)
                self._bindings.pop(key, None)
                self._unrowed.pop(key, None)
            # Removed: the holder holds its id no more, so the row is found by its source.
            for held in await asyncio.to_thread(
                self._events.rows, source_key(SOURCE_RESOURCE, event.server)
            ):
                if held["made_by"] == event.session_key and held["source"].get("uri") == event.uri:
                    if meta_gone is None or meta_gone.id != held["id"]:
                        await self._end(held["id"])
            return
        if kind not in (_UPDATED, _MAY_HAVE_CHANGED, _PAUSED):
            return
        if sub_id:
            meta = self._holders.subscription(event.session_key, event.server, event.uri)
            if meta is None or meta.id != sub_id:
                return  # Its subscription ended, or another replaced it.
        row = await self._row_for(event.session_key, event.server, event.uri)
        if row is None:
            return
        async with self._lock(row["id"]):
            state = dict((await asyncio.to_thread(self._events.get, row["id"]) or row)["state"])
            if kind == _PAUSED:
                # Today's rule: the owed wake is folded away, the next says it may have changed.
                state = {"missed": True, "last_fired": state.get("last_fired"), "held": True}
                self._charged.discard(row["id"])  # the window is dropped
                await asyncio.to_thread(
                    self._events.set_state,
                    row["id"],
                    state,
                    health=HEALTH_RETRYING,
                    reason=str(getattr(event, "reason", "") or "the holder paused"),
                )
                self._cancel_timer(row["id"])
                if await asyncio.to_thread(self._events.pending_of, row["id"]) is not None:
                    # A send written ahead is not the paused update's: it still goes out.
                    self._arm(row["id"], self._now())
                if getattr(event, "notify", True) and self._holder_paused is not None:
                    self._holder_paused(event)
                return
            # An update: the holder is not paused any more.
            state.pop("held", None)
            if not state.get("owed"):
                # A window goes where the subscription pointed when it opened, with that
                # chat's grant and instruction; a re-subscribe from another tab opens the
                # next one.
                state["to"] = row["to"]
                meta = self._holders.subscription(event.session_key, event.server, event.uri)
                state["instruction"] = getattr(meta, "instruction", "") or ""
            self._fold(state, event)
            if self._timers.get(row["id"]) is None:
                state["due"] = self._now() + self._leading_delay(state)
            await asyncio.to_thread(self._events.set_state, row["id"], state)
        if self._timers.get(row["id"]) is None:
            self._arm(row["id"], float(state["due"]))

    def _fold(self, state: dict[str, Any], event: Any) -> None:
        state["owed"] = True
        if event.kind == _MAY_HAVE_CHANGED:
            state["may_have_changed"] = True
        if getattr(event, "lost", False):
            state["dropped"] = int(state.get("dropped") or 0) + 1
            return
        # Redacted before it is stored: the window is on disk. A lone surrogate a server
        # sent cannot be stored or sent as UTF-8, so it is replaced here, once.
        raw = getattr(event, "text", "") or ""
        text = self._redact(raw.encode("utf-8", "replace").decode("utf-8"))
        if not text:
            state["bare"] = True
            return
        texts = list(state.get("texts") or [])
        if sum(len(t) for t in texts) + len(text) > self._text_max:
            state["dropped"] = int(state.get("dropped") or 0) + 1
        else:
            texts.append(text)
            state["texts"] = texts

    def _leading_delay(self, state: dict[str, Any]) -> float:
        last = state.get("last_fired")
        if last is None:
            return 0.0
        elapsed = self._now() - float(last)
        if elapsed >= self._window:
            return 0.0
        # A wall clock stepped back waits one window at most, never longer.
        return self._window - max(0.0, elapsed)

    # -- windows ----------------------------------------------------------

    def _cancel_timer(self, row_id: str) -> None:
        task = self._timers.pop(row_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _arm(self, row_id: str, due: float) -> None:
        if self._closed:
            return
        self._cancel_timer(row_id)
        self._timers[row_id] = self._spawn(
            self._wait_then_fire(row_id, due), "events-resource-wake"
        )

    async def _wait_then_fire(self, row_id: str, due: float) -> None:
        while True:
            left = due - self._now()
            if left <= 0:
                break
            await self._sleep(min(left, WALL_CHECK_SECS))
        try:
            again = await self._fire(row_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the row keeps what it owes
            logger.warning("events: a resource wake failed; it stays owed", exc_info=True)
            again = self._now() + RETRY_SECS
        finally:
            if self._timers.get(row_id) is asyncio.current_task():
                del self._timers[row_id]
        if again is None:
            # An update that came while this one was sent folded into the row, not a timer.
            row = await asyncio.to_thread(self._events.get, row_id)
            if row is not None and row["state"].get("owed") and row_id not in self._timers:
                again = self._now() + self._leading_delay(row["state"])
        if again is not None:
            self._arm(row_id, again)

    async def _fire(self, row_id: str) -> float | None:
        """Send the owed wake of *row_id*; when to try again, or None when nothing is owed."""
        async with self._lock(row_id):
            row = await asyncio.to_thread(self._events.get, row_id)
            if row is None:
                return None
            if row["pending"]:
                # The last send was written ahead and never answered: it goes first.
                await self._resend(row_id, locked=True)
                row = await asyncio.to_thread(self._events.get, row_id)
                if row is None or row["pending"]:
                    return self._now() + RETRY_SECS
            state = dict(row["state"])
            if not state.get("owed"):
                return None
            if not self._holders_ready():
                return self._now() + RETRY_SECS
            session_key, server, uri = row["made_by"], row["source"]["server"], row["source"]["uri"]
            meta = self._holders.subscription(session_key, server, uri)
            if meta is None or meta.id != row_id:
                await self._end(row_id, locked=True)
                return None
            if self._holders.paused(session_key, server, uri):
                self._charged.discard(row_id)  # the window is dropped
                await asyncio.to_thread(
                    self._events.set_state,
                    row_id,
                    {"missed": True, "last_fired": state.get("last_fired"), "held": True},
                )
                return None
            now = self._now()
            day = utc_day(now)
            if row_id in self._charged:
                charged: int | None = 1  # Charged already, before a store failure.
            else:
                charged = await self._holders.charge_wake(
                    session_key, server, uri, row_id, day=day, limit=self._limit or sys.maxsize
                )
                if charged:
                    # The charge is this owed window's, whatever the date of a retry.
                    self._charged.add(row_id)
            if charged is None:
                await self._end(row_id, locked=True)
                return None
            if charged == 0:
                state["may_have_changed"] = True
                state["due"] = _next_day_starts(day)
                await asyncio.to_thread(
                    self._events.set_state,
                    row_id,
                    state,
                    health=HEALTH_PAUSED,
                    reason=f"{self._limit} wakes today; resumes at the next UTC day",
                )
                if self._budget_paused is not None:
                    await self._budget_paused(session_key, server, uri, row_id, day)
                return float(state["due"])
            may_have_changed = bool(state.get("may_have_changed") or state.get("missed"))
            texts = list(state.get("texts") or [])
            dropped = int(state.get("dropped") or 0)
            if "instruction" in state:
                instruction = str(state["instruction"])
            else:
                instruction = getattr(meta, "instruction", "") or ""
            # UTF-8-safe whatever wrote the window, so it can always be sized and signed.
            texts = [t.encode("utf-8", "replace").decode("utf-8") for t in texts]
            text = self._fitted_text(
                server, row_id, uri, instruction, texts, dropped, may_have_changed, state
            )
            payload = {
                "uri": uri,
                "kind": _MAY_HAVE_CHANGED if may_have_changed else _UPDATED,
                "server_text": bool(texts or dropped),
            }

            dest = str(state.get("to") or row["to"])

            def build(r: dict[str, Any], n: int) -> dict[str, Any]:
                # The grant is the row's chat's; a window bound to another chat carries none.
                bound = dict(r, to=dest, grant=r["grant"] if dest == r["to"] else "")
                return self._build_event(bound, str(n), text, payload, now, instruction)

            # The owed window is cleared in the same step the send is written ahead.
            done = {"last_fired": now}
            try:
                written = await asyncio.to_thread(
                    functools.partial(self._events.prepare, row_id, build, state=done, to=dest)
                )
                # Written ahead: the charge goes with that send from here on.
                self._charged.discard(row_id)
                if written is not None:
                    await self._deliver(row_id, written)
            except Exception:  # noqa: BLE001 - written ahead: the next try sends these bytes
                logger.warning("events: %s could not reach its inbox", row_id, exc_info=True)
                return self._now() + RETRY_SECS
            # A sent wake set the row healthy; a dropped one left it saying why.
            return None

    def _fitted_text(
        self,
        server: str,
        row_id: str,
        uri: str,
        instruction: str,
        texts: list[str],
        dropped: int,
        may_have_changed: bool,
        state: dict[str, Any],
    ) -> str:
        """The wake text, with the newest server texts dropped (and counted) until the whole
        text fits what the reader shows and what the inbox stores. *texts* is cut in place."""
        # First without rendering: texts that alone pass the reader's bound go.
        # Each text takes its own length and the blank line the frame puts between texts;
        # the kept prefix is found in one pass.
        total, keep = 0, 0
        for t in texts:
            if total + len(t) + 2 > self._wake_chars_max:
                break
            total += len(t) + 2
            keep += 1
        dropped += len(texts) - keep
        del texts[keep:]
        while True:
            text = self._wake_text(
                server,
                row_id,
                uri,
                instruction,
                texts,
                dropped,
                may_have_changed or (bool(texts) and bool(state.get("bare"))) or bool(dropped),
            )
            # The inbox stores compact UTF-8, so a CJK text is measured as it is stored.
            size = len(json.dumps(text, ensure_ascii=False).encode("utf-8", "replace"))
            if (len(text) <= self._wake_chars_max and size <= self._wake_bytes_max) or not texts:
                return text
            texts.pop()
            dropped += 1

    async def _end(self, row_id: str, *, locked: bool = False) -> None:
        self._cancel_timer(row_id)
        self._charged.discard(row_id)
        await asyncio.to_thread(self._events.delete, id=row_id)
        if not locked:
            self._locks.pop(row_id, None)
