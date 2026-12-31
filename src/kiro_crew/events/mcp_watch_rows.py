"""The pull request watch rows of :class:`~kiro_crew.events.mcp_source.McpSource`.

A watch row (``SOURCE_WATCH``) is polled, resumed and cancelled as an event row is; what
its pages, errors and wake turns do is here, beside the source, and the state change is
``events.pr_watch`` on ``monitoring.transitions``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE, HEALTH_OK, HEALTH_PAUSED, SOURCE_WATCH

if TYPE_CHECKING:
    from kiro_crew.events.local import LocalEvents
    from kiro_crew.events.mcp_source import Holders, WatchStopped

logger = logging.getLogger("kiro_crew.events.mcp_source")


def _src() -> ModuleType:
    """``events.mcp_source``, which imports this module: read when called."""
    from kiro_crew.events import mcp_source

    return mcp_source


class WatchRows:
    """The watch-row half of the MCP source; mixed into ``McpSource``."""

    _events: "LocalEvents"
    holders: "Optional[Holders]"
    _on_watch_stop: "Optional[WatchStopped]"
    _closed: bool
    _checked: dict[str, Any]
    _now: Callable[[], float]
    _fetch_reading: Callable[[str], Awaitable[Any]]
    _compose_wake: Optional[Callable[[str, str], Awaitable[str]]]
    _turn_running: Optional[Callable[[str, str], bool]]
    _sleep: Callable[[float], Awaitable[None]]
    _on_watch_notice: Optional[Callable[[dict[str, Any], str], Awaitable[None]]]
    _on_watch_ended: Optional[Callable[[dict[str, Any]], Awaitable[None]]]

    if TYPE_CHECKING:

        def _lock(self, row_id: str) -> Any: ...

        def _send_soon(self, row_id: str) -> None: ...

        def _release_later(self, row: dict[str, Any]) -> None: ...

        def _spawn(self, coro: Awaitable[None], name: str) -> None: ...

        async def _may(self, row_id: str, *, fresh: bool, room: bool) -> bool: ...

    async def _watch_page(
        self, row: dict[str, Any], events: list[dict[str, Any]], cursor: Optional[str]
    ) -> str:
        """One page of a watch row, under its lock: every page is a tick."""
        from kiro_crew.events import pr_watch

        stored, again = _src().holder_answers()

        state = dict(row["state"])
        seen = list(state.get("seen") or [])
        fresh = [e for e in events if e["eventId"] not in set(seen)]
        seen += [e["eventId"] for e in fresh]
        target = str((row["source"].get("arguments") or {}).get("url") or "")
        if pr_watch_gated.is_gated(state):
            step = await pr_watch_gated.on_page(
                state,
                fresh,
                target=target,
                now=self._now(),
                fetch=self._fetch_reading,
                compose=self._compose_wake,
                turn_running=self._turn_running_of(row["id"]),
            )
        else:
            step = pr_watch.on_page(state, fresh, target=target, now=self._now())
        step.state.update(cursor=cursor, seen=seen[-_src().SEEN_MAX :], accepted=True)
        try:
            # A stored page is a good read: a row marked retrying reads as live again,
            # as an event row's page does; a paused one keeps its pause.
            health = None if row["health"] == HEALTH_PAUSED else HEALTH_OK
            await self._apply_watch(row, step, health=health)
        except Exception:  # noqa: BLE001 - nothing was written: the page is read again
            logger.warning("events: watch %s could not store its page", row["id"], exc_info=True)
            return again
        # STORED even when this page stopped the watch: the holder then answers a
        # first-page waiter, and its next check finds the row ended.
        return stored

    async def _apply_watch(
        self, row: dict[str, Any], step: Any, *, health: Optional[str] = None
    ) -> bool:
        """Store one watch step: its state, and its wake in the outbox, in one write; a
        stopped watch ends the row and tells its owner. True when the row ended."""
        entries = [("w:" + step.wake["occurrence"], {"wake": step.wake})] if step.wake else []
        if step.stopped is None:
            await asyncio.to_thread(
                functools.partial(
                    self._events.take, row["id"], state=step.state, entries=entries, health=health
                )
            )
            self._note_flight(row, step.state)
            if entries:
                self._send_soon(row["id"])
            await self._told(row, step)
            return False
        reason = _src()._cut(str(step.stopped.stopped_reason or "stopped"), _src().REASON_MAX_CHARS)
        await asyncio.to_thread(
            functools.partial(
                self._events.take,
                row["id"],
                state={**step.state, "ended": HEALTH_GONE, "reason": reason},
                health=HEALTH_GONE,
                reason=reason,
            )
        )
        self._checked.pop(row["id"], None)
        from kiro_crew.events import pr_watch

        pr_watch.release(step.state)
        pr_watch_gated.release(step.state)
        await self._told(row, step)
        await self._watch_ended(row)
        if self.holders is not None:
            self.holders.remove(row["id"])
        self._release_later(row)
        if self._on_watch_stop is not None:
            try:
                await self._on_watch_stop(row, step.stopped)
            except Exception:  # noqa: BLE001 - the stop is stored; only its notice is lost
                logger.warning("events: the stop notice of %s failed", row["id"], exc_info=True)
        return True

    @property
    def _flights(self) -> dict[str, tuple[str, str, bool]]:
        """Each live watch row's wake in flight ("" for none), chat and failure streak, by
        row id, as this source last stored it; ``seeded`` once :meth:`_seed_flights` read
        every row at start."""
        found: dict[str, tuple[str, str, bool]] = self.__dict__.setdefault("_flights_map", {})
        return found

    def _seed_flights(self, rows: list[dict[str, Any]]) -> None:
        """Note every live watch row of the store at start, then answer
        :meth:`wake_live` for rows not listed: they are gone."""
        for row in rows:
            if _src().source_kind(row) == SOURCE_WATCH:
                self._note_flight(row, row["state"], live=not _src()._terminal(row))
        self.__dict__["_flights_seeded"] = True

    def _note_flight(
        self, row: dict[str, Any], state: dict[str, Any], *, live: bool = True
    ) -> None:
        """Keep :attr:`_flights` as watch row *row*'s stored *state* says, while it is
        live: its wake in flight ("" for none), the conversation it wakes (its inbox
        address), and whether a gated row has a failure streak a landed turn there clears
        (:meth:`clear_streaks`)."""
        from kiro_crew.events import pr_watch

        if not live:
            self._flights.pop(row["id"], None)
            return
        flight = pr_watch.flight_of(state)
        occurrence = str((flight or {}).get("occurrence") or "")
        self._flights[row["id"]] = (
            occurrence,
            str(row.get("to") or ""),
            pr_watch_gated.streak_of(state),
        )

    def wake_live(self, row_id: str, occurrence: str) -> Optional[bool]:
        """Whether the wake *occurrence* of watch row *row_id* is still the row's wake in
        flight, as this source last stored it: a wake an ended or deleted row, a spent
        budget or a newer wake left behind is not, so the chat drops it at delivery with no
        turn (``dashboard.mcp_wake_held``). None until :meth:`start` has read every row:
        the wake then waits, as it does while the source is away."""
        found = self._flights.get(row_id)
        if found is None and not self.__dict__.get("_flights_seeded"):
            return None
        return bool(occurrence) and found is not None and found[0] == occurrence

    def streaked(self, chat: str) -> bool:
        """Whether a live gated row that wakes the conversation whose inbox is *chat* has
        a failure streak."""
        return any(to == chat and streak for _, to, streak in self._flights.values())

    async def clear_streaks(self, chat: str) -> None:
        """A turn landed in the conversation whose inbox is *chat*: every live gated row
        that wakes it starts its failure streaks again, as any landed turn on a loop's slot
        clears them (``timers.notify_cycle_landed``). Matched by the conversation, not the
        tab, so a tab that shows another conversation now clears none of the first's."""
        for row_id, (_, to, streak) in list(self._flights.items()):
            if to != chat or not streak:
                continue
            async with self._lock(row_id):
                current = await asyncio.to_thread(self._events.get, row_id)
                if current is None or _src()._terminal(current) or current["to"] != chat:
                    continue
                step = pr_watch_gated.streak_cleared(current["state"])
                if step is not None:
                    await self._apply_watch(current, step)

    async def _wake_refused(
        self, row: dict[str, Any], body: dict[str, Any], reason: str
    ) -> dict[str, Any]:
        """After the outbox entry *body* of *row* was sent, under the sender's row lock:
        when the inbox refused its wake for good (*reason*, ``_send_one``), the flight
        goes now, not at the completion deadline. A typed watch stops as a structured
        monitor whose wake could not be dispatched does; a gated one retries at its next
        tick and counts a start failure, as the loop does (``pr_watch.wake_refused``,
        ``pr_watch_gated.wake_refused``). The row as it is now, so the sender does not
        mark an ended row as retrying."""
        from kiro_crew.events import pr_watch

        wake = body.get("wake")
        if not reason or not isinstance(wake, dict):
            return row  # Stored, or not a wake: nothing to undo.
        if _src().source_kind(row) != SOURCE_WATCH or _src()._terminal(row):
            return row
        occurrence = str(wake.get("occurrence") or "")
        refused = (
            pr_watch_gated.wake_refused
            if pr_watch_gated.is_gated(row["state"])
            else pr_watch.wake_refused
        )
        step = refused(row["state"], occurrence, now=self._now())
        if step is None:
            return row
        logger.info("events: watch %s lost its wake: %s", row["id"], reason)
        if await self._apply_watch(row, step):
            return {**row, "health": HEALTH_GONE, "state": {**step.state, "ended": HEALTH_GONE}}
        return {**row, "state": step.state}

    async def _watch_ended(self, row: dict[str, Any]) -> None:
        """Tell the gateway that the gated watch *row* (as it was while live) ended, so a
        note waiting on its hold can go. A failure is logged: the end is stored."""
        self._flights.pop(row["id"], None)
        if self._on_watch_ended is None or not pr_watch_gated.is_gated(row.get("state") or {}):
            return
        try:
            await self._on_watch_ended(row)
        except Exception:  # noqa: BLE001 - the end is stored; only the note may stay
            logger.warning("events: the end of %s was not told", row["id"], exc_info=True)

    def _turn_running_of(self, row_id: str) -> Optional[Callable[[str], bool]]:
        """Whether the turn that took one of *row_id*'s wakes still runs here, or None
        when the gateway passed no way to tell."""
        if self._turn_running is None:
            return None
        return functools.partial(self._turn_running, row_id)

    async def _told(self, row: dict[str, Any], step: Any) -> None:
        """Write the step's notices to the row's chat, once the step is stored."""
        notices = getattr(step, "notices", None) or []
        if not notices or self._on_watch_notice is None:
            return
        for line in notices:
            try:
                await self._on_watch_notice(row, line)
            except Exception:  # noqa: BLE001 - the step is stored; only its notice is lost
                logger.debug("events: a notice of %s was not written", row["id"], exc_info=True)

    async def watch_turn(
        self,
        row_id: str,
        occurrence: str,
        chat: str,
        *,
        billed: tuple[Optional[int], Optional[int]] = (None, None),
        ended: Any = None,
    ) -> bool:
        """The wake *occurrence* of watch row *row_id* started a turn in the chat whose
        inbox is *chat*, with the chat's *billed* token totals, or (with *ended*,
        ``(disposition, input total, output total)``) that turn ended. Only that row is
        read, and only its own wake is settled (``pr_watch.turn_started``,
        ``turn_ended``). True when *occurrence* is that row's wake in flight, False when
        it is not; :class:`SourceClosed` when this source closed, so the caller keeps the
        fact for the next one. A source closed after this check still writes: the store
        stays open.

        A start by the chat whose start the row already holds is the same start, charged
        once: told again in this process (its first telling was cut off after the write),
        or told by this process after a process that is gone wrote it (the inbox delivered
        the wake again), which takes the flight over (``turn_reowned``). Which turn of this
        process tells it is the caller's to keep to one (``mcp_watch_turns``)."""
        from kiro_crew.events import pr_watch

        if self._closed:
            raise SourceClosed("the event source is closed")
        cause = str(ended[3]) if ended is not None and len(ended) > 3 else ""
        async with self._lock(row_id):
            current = await asyncio.to_thread(self._events.get, row_id)
            if (
                current is None
                or _src()._terminal(current)
                or _src().source_kind(current) != SOURCE_WATCH
                or current["to"] != chat
            ):
                return False
            flight = pr_watch.flight_of(current["state"]) or {}
            gated = pr_watch_gated.is_gated(current["state"])
            if ended is None and flight.get("occurrence") == occurrence and flight.get("chat"):
                if flight.get("chat") != chat:
                    return False
                if flight.get("process") == pr_watch.PROCESS:
                    return True  # Told again after its write: the same start, charged once.
                step = (
                    pr_watch_gated.turn_reowned(current["state"], occurrence, chat)
                    if gated
                    else pr_watch.turn_reowned(
                        current["state"], occurrence, chat, now=self._now(), billed=billed
                    )
                )
                await self._apply_watch(current, step)
                return True
            if flight.get("occurrence") != occurrence:
                return False
            now = self._now()
            if gated:
                step = (
                    pr_watch_gated.turn_started(current["state"], occurrence, chat, now=now)
                    if ended is None
                    else pr_watch_gated.turn_ended(
                        current["state"],
                        chat,
                        ended[0],
                        occurrence=occurrence,
                        now=now,
                        cause=cause,
                    )
                )
            elif ended is None:
                step = pr_watch.turn_started(
                    current["state"], occurrence, chat, now=now, billed=billed
                )
            else:
                disposition, input_tokens, output_tokens = ended[:3]
                step = pr_watch.turn_ended(
                    current["state"],
                    chat,
                    disposition,
                    occurrence=occurrence,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    now=now,
                )
            ended_now = await self._apply_watch(current, step)
        delay = pr_watch_gated.settles_after(step.state) if ended is not None else None
        if delay is not None and not ended_now:
            # Its final turn or its last cycle ended: the row settles now or within the
            # grace, as the loop does, not at the next read.
            self._spawn(
                self._settle_later(row_id, delay, _arming(step.state)), "events-watch-settle"
            )
        return True

    async def _settle_later(self, row_id: str, delay: float, arming: tuple[str, float]) -> None:
        """After *delay*, tick a gated row whose final turn landed or whose cap is spent, so
        it settles (``pr_watch_gated.on_page``), once the policy still lets it read. A
        restart before then leaves it to the next due tick, as a loop armed after a restart
        keeps its deadline. Only for the arming and the turn end it was scheduled for
        (*arming*): a watch cancelled and armed again on the same pull request reuses the
        row id, and a later turn's end schedules its own."""
        await self._sleep(delay)
        if self._closed or not await self._may(row_id, fresh=True, room=False):
            return
        async with self._lock(row_id):
            row = await asyncio.to_thread(self._events.get, row_id)
            if (
                row is None
                or _src()._terminal(row)
                or not pr_watch_gated.is_gated(row["state"])
                or _arming(row["state"]) != arming
            ):
                return
            target = str((row["source"].get("arguments") or {}).get("url") or "")
            step = await pr_watch_gated.on_page(
                row["state"],
                [],
                target=target,
                now=self._now(),
                fetch=self._fetch_reading,
                compose=self._compose_wake,
                turn_running=self._turn_running_of(row["id"]),
            )
            await self._apply_watch(row, step)

    async def hold_watches(self, slot_key: str, *, hold: bool) -> tuple[list[dict[str, Any]], bool]:
        """Hold every live gated row that wakes the chat *slot_key*, or (*hold* False)
        release it (``pr_watch_gated.hold``, ``unhold``), each row on its own. The rows
        that changed, as stored, and whether every row was written: one row's failed write
        is logged and the others still change. :class:`SourceClosed` when this source
        closed."""
        if self._closed:
            raise SourceClosed("the event source is closed")
        found = await asyncio.to_thread(self._events.rows_of_kind, SOURCE_WATCH)
        changed, complete = [], True
        for row in found:
            if _src()._terminal(row) or pr_watch_gated.slot_of(row["state"]) != slot_key:
                continue
            try:
                async with self._lock(row["id"]):
                    current = await asyncio.to_thread(self._events.get, row["id"])
                    if current is None or _src()._terminal(current):
                        continue
                    if pr_watch_gated.slot_of(current["state"]) != slot_key:
                        continue
                    change = pr_watch_gated.hold if hold else pr_watch_gated.unhold
                    step = change(current["state"], now=self._now())
                    if step is None:
                        continue
                    await self._apply_watch(current, step)
                    changed.append({**current, "state": step.state})
            except Exception:  # noqa: BLE001 - the chat's other rows still change
                complete = False
                logger.warning(
                    "events: watch %s was not held or released", row["id"], exc_info=True
                )
        return changed, complete

    async def held_slots(self) -> set[str]:
        """The chats a live gated row is held for, by slot key."""
        found = await asyncio.to_thread(self._events.rows_of_kind, SOURCE_WATCH)
        return {
            pr_watch_gated.slot_of(row["state"])
            for row in found
            if not _src()._terminal(row) and pr_watch_gated.is_held(row["state"])
        }


def _arming(state: dict[str, Any]) -> tuple[str, float]:
    """Which arming of a gated row *state* is, and its last turn's end."""
    loop = state.get(pr_watch_gated.LOOP)
    armed = str(loop.get("id") or "") if isinstance(loop, dict) else ""
    return armed, float(state.get(pr_watch_gated.TURN_END) or 0)


class SourceClosed(Exception):
    """A watch turn was told to a source that closed: nothing was read or written."""


def _finished_watch(row: Optional[dict[str, Any]]) -> str:
    """The stop reason of a watch row its own decision ended, else ""."""
    from kiro_crew.events import pr_watch

    if row is None or _src().source_kind(row) != SOURCE_WATCH or not _src()._terminal(row):
        return ""
    monitor = pr_watch.watch_of(row["state"])
    if monitor is None or monitor.outcome is None:
        return ""
    return str(monitor.stopped_reason or monitor.outcome.value)
