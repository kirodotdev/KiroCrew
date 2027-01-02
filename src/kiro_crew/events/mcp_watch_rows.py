"""The pull request watch rows of :class:`~kiro_crew.events.mcp_source.McpSource`.

A watch row (``SOURCE_WATCH``) is polled, resumed and cancelled as an event row is; what
its pages, errors and wake turns do is here, beside the source, and the state change is
``events.pr_watch`` on ``monitoring.transitions``.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import logging
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import (
    HEALTH_GONE,
    HEALTH_OK,
    HEALTH_PAUSED,
    HEALTH_RETRYING,
    SOURCE_WATCH,
    WATCH_EVENT,
    WATCH_SERVER,
)

if TYPE_CHECKING:
    from kiro_crew.events.local import LocalEvents
    from kiro_crew.events.mcp_source import Holders, WatchStopped

logger = logging.getLogger("kiro_crew.events.mcp_source")

#: The order of the facts that start or end a gated row's failure streaks: a wake turn's
#: end, a landed turn's mark (``mcp_watch_turns.landed``) and a refused wake each take the
#: next number, and a row applies them in that order. A counter, not a clock: two facts can
#: share a timestamp, and the wall clock can step.
_SEQ = itertools.count(1)
#: A watch row's reason while its wake waits for a signing key this process cannot read.
KEY_WAIT = "its wake waits: the signing key cannot be read; it is sent after a restart"
#: The causes ``recovery.cycle_failure_kind`` gives a wake turn, as the loop reads the same
#: turn: one that died after it started counts one failed turn (``notify_cycle_failed``),
#: and a structural rejection stops the watch at once, with the loop's own stop reason
#: (``autonudge_service.model.STRUCTURAL_TERMINAL_REASON``, the same string).
CAUSE_FAILED = "failed"
CAUSE_STRUCTURAL = "structural_terminal"


#: The last number :func:`next_seq` gave.
_LAST_SEQ = [0]


def holds_nothing(row: dict[str, Any]) -> bool:
    """The hold a source with no check handed in applies: none."""
    return False


def chat_mode_row(row: dict[str, Any], state: dict[str, Any]) -> bool:
    """Whether watch row *row*, with *state*, may send a wake that runs in the chat's mode:
    armed under the switch by a turn that followed the chat's mode, on the gateway-owned
    ``kirocrew-watch``. Every other row, an opt-in ``deliver: "events"`` one included, is
    no (``dashboard.mcp_event_sink.signed_event``)."""
    found = row.get("source")
    source: dict[str, Any] = found if isinstance(found, dict) else {}
    return (
        isinstance(state, dict)
        and state.get("under_switch") is True
        and state.get("chat_mode") is True
        and source.get("server") == WATCH_SERVER
        and source.get("event") == WATCH_EVENT
    )


def next_seq() -> int:
    """The next number in the order of streak facts (:data:`_SEQ`)."""
    _LAST_SEQ[0] = next(_SEQ)
    return _LAST_SEQ[0]


def last_seq() -> int:
    """The last number :func:`next_seq` gave, 0 before the first."""
    return _LAST_SEQ[0]


def _counted(disposition: Any, cause: str) -> tuple[Any, str]:
    """How a gated row counts a wake turn's end: by the *cause* the turn's exception arm
    or refusal left (``recovery.cycle_failure_kind``,
    ``model_fallback._record_refused_cycle``), as the loop counts its cycle in those
    places only. A turn with no cause counts neither way, whatever its stop reason: if it
    landed, its mark clears the streaks (:meth:`WatchRows.clear_streaks`), so no turn both
    clears and counts. An approval stall stays one; a structural rejection is told apart
    (:data:`CAUSE_STRUCTURAL`), since it stops the row."""
    from kiro_crew.monitoring.models import MonitorActionDisposition

    if disposition is MonitorActionDisposition.APPROVAL_STALL:
        return disposition, ""
    if cause == CAUSE_STRUCTURAL:
        return MonitorActionDisposition.CANCELLATION, cause
    if cause in (
        pr_watch_gated.CAUSE_START_FAILURE,
        pr_watch_gated.CAUSE_USAGE_LIMIT,
        pr_watch_gated.CAUSE_MODEL_REFUSED,
    ):
        return MonitorActionDisposition.FAILURE, cause
    if cause == CAUSE_FAILED:
        return MonitorActionDisposition.FAILURE, ""
    return MonitorActionDisposition.CANCELLATION, ""


def _src() -> ModuleType:
    """``events.mcp_source``, which imports this module: read when called."""
    from kiro_crew.events import mcp_source

    return mcp_source


def _count_ticks(state: dict[str, Any], ticks: list[str]) -> None:
    """Count a stored gated step's tick outcomes as the loop counts its own
    (``monitor_loops.record_tick``). Never raises: the step is stored and its wake sent."""
    if not ticks:
        return
    try:
        from kiro_crew.metrics import monitor_loops

        loop = pr_watch_gated._loop_of(state)
        if loop is not None:
            for outcome in ticks:
                monitor_loops.record_tick(loop, outcome)
    except Exception:  # noqa: BLE001 - telemetry never breaks a stored step
        logger.warning("events: a watch's tick was not counted", exc_info=True)


#: Each detached decisions-log write of a row's labels until it is done
#: (``gated_tick.append_judge_labels``), as the service keeps its own.
_LABEL_WRITES: "set[asyncio.Future[None]]" = set()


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
    #: The gateway's check of whether a row's way back to today's engine is due
    #: (``dashboard.watches_on_events.held_back``); :func:`holds_nothing` when none.
    _held_back: Callable[[dict[str, Any]], bool] = holds_nothing
    #: Stores the kept turn facts in order and answers the conversations whose facts are
    #: not all stored yet (``mcp_watch_turns``), given by :meth:`journal`.
    _journal_drain: Optional[Callable[[], Awaitable[set[str]]]] = None
    #: The conversations whose kept facts were not all stored when :meth:`start` read the
    #: rows: their rows neither poll nor send until they are.
    _journal_held: frozenset[str] = frozenset()

    def _watch_held_back(self, row: dict[str, Any]) -> bool:
        """Whether the source must not resume watch row *row* at start: the check handed in
        says its way back to today's engine is due. Only watch rows are asked."""
        return _src().source_kind(row) == SOURCE_WATCH and bool(self._held_back(row))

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
            try:
                written = await asyncio.to_thread(
                    functools.partial(
                        self._events.take,
                        row["id"],
                        state=step.state,
                        entries=entries,
                        health=health,
                    )
                )
            except Exception:
                if entries and pr_watch_gated.is_gated(step.state):
                    # The decided wake was never sent: the loop's fire that raised.
                    from kiro_crew.metrics.monitor_loops import OUTCOME_FAILED

                    _count_ticks(step.state, [OUTCOME_FAILED])
                raise
            self._note_flight(row, step.state)
            await self._watch_changed(row["id"])
            if entries:
                self._send_soon(row["id"])
            if written:
                _count_ticks(step.state, step.ticks)
            await self._told(row, step)
            return False
        reason = _src()._cut(str(step.stopped.stopped_reason or "stopped"), _src().REASON_MAX_CHARS)
        written = await asyncio.to_thread(
            functools.partial(
                self._events.take,
                row["id"],
                state={**step.state, "ended": HEALTH_GONE, "reason": reason},
                health=HEALTH_GONE,
                reason=reason,
            )
        )
        if written:
            _count_ticks(step.state, step.ticks)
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
                # A row held back (moving to today's engine) has no wake in flight here: one
                # the inbox still holds is dropped at delivery, never run beside the move.
                live = not _src()._terminal(row) and not self._watch_held_back(row)
                self._note_flight(row, row["state"], live=live)
        self.__dict__["_flights_seeded"] = True

    def _wake_taken(self, row: dict[str, Any], body: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The state that owes the watch wake *body*, which the inbox just took, its turn
        by a deadline from now, however long it was held (``pr_watch_gated.wake_taken``),
        to store with the entry's removal; None for any other send."""
        if "wake" not in body:
            return None
        occurrence = str(body["wake"]["occurrence"])
        return pr_watch_gated.wake_taken(row["state"], occurrence, now=self._now())

    async def _unsent_wake(
        self, row: dict[str, Any], body: dict[str, Any]
    ) -> tuple[dict[str, Any], str]:
        """Before the sender sends *body*: a gated row's wake no turn took, whose runtime
        budget ran out while it waited (a signing key unreadable until a restart), is not
        sent. The watch stops as its next page would stop it (``runtime_spent``), under
        the sender's row lock. The row as it is now, and why the wake was dropped ("" to
        send it)."""
        flight = row["state"].get(pr_watch_gated.FLIGHT)
        if "wake" not in body or _src()._terminal(row) or not isinstance(flight, dict):
            return row, ""
        if flight.get("chat"):
            return row, ""
        spent = pr_watch_gated.runtime_spent(row["state"])
        if spent is None:
            return row, ""
        await self._apply_watch(row, spent)
        ended = {**row, "health": HEALTH_GONE, "state": {**spent.state, "ended": HEALTH_GONE}}
        return ended, "a wake was dropped: the watch's runtime budget ran out"

    async def _key_wait(self, row: dict[str, Any], body: dict[str, Any]) -> str:
        """The signer will not build *body* unsigned (``KeyUnreadable``). An ended row's
        wake can never run, so it is dropped: why, and the outbox goes on to its stop
        notice. Anything else stays owed (raises ``KeyUnreadable`` again), said once in the
        log; a live watch row reads ``retrying`` with :data:`KEY_WAIT`, set again when a
        holder's trouble replaced it, so its owner sees why nothing comes."""
        from kiro_crew.events.api import KeyUnreadable

        waits: set[str] = self.__dict__.setdefault("_key_waits", set())
        if row["id"] not in waits:
            waits.add(row["id"])
            logger.warning("events: %s waits: the signing key cannot be read", row["id"])
        if "wake" not in body:
            raise KeyUnreadable()  # A Bot's event: it stays owed, as it always has.
        if _src()._terminal(row):
            return "a wake was dropped: its watch ended before it could be signed"
        if row["health"] in (HEALTH_OK, HEALTH_RETRYING) and row["reason"] != KEY_WAIT:
            await asyncio.to_thread(self._events.set_health, row["id"], HEALTH_RETRYING, KEY_WAIT)
        raise KeyUnreadable()

    def _note_flight(
        self, row: dict[str, Any], state: dict[str, Any], *, live: bool = True
    ) -> None:
        """Keep :attr:`_flights` as watch row *row*'s stored *state* says, while it is
        live: its wake in flight ("" for none), the conversation it wakes (its inbox
        address), and whether a gated row has a failure streak. The gated rows are also
        kept apart (``_gated_ids``): only they have streaks a landed turn clears."""
        from kiro_crew.events import pr_watch

        gated: set[str] = self.__dict__.setdefault("_gated_ids", set())
        chat_mode: set[str] = self.__dict__.setdefault("_chat_mode_ids", set())
        if not live:
            self._flights.pop(row["id"], None)
            gated.discard(row["id"])
            chat_mode.discard(row["id"])
            return
        if pr_watch_gated.is_gated(state):
            gated.add(row["id"])
        if chat_mode_row(row, state):
            chat_mode.add(row["id"])
        else:
            chat_mode.discard(row["id"])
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

    def wake_in_chat_mode(self, row_id: str, occurrence: str, inbox: str) -> bool:
        """Whether the wake *occurrence* of watch row *row_id* may run in the chat's mode
        (``channel_host.wake_rights.runs_as_watch_wake``): the row is that wake's in flight
        now, it wakes *inbox*, and it is a ``kirocrew-watch`` row armed under
        ``channel_servers.watches_on_events`` by a turn that followed the chat's mode
        (:func:`chat_mode_row`). Anything else, or not known yet, is no."""
        found = self._flights.get(row_id)
        return (
            self.wake_live(row_id, occurrence) is True
            and found is not None
            and found[1] == inbox
            and row_id in self.__dict__.get("_chat_mode_ids", set())
        )

    @property
    def _marks(self) -> dict[str, int]:
        """The newest landed mark of each conversation inbox, by its number
        (:func:`next_seq`), until every live watch row that wakes it applied it."""
        found: dict[str, int] = self.__dict__.setdefault("_marks_map", {})
        return found

    @property
    def _cleared(self) -> dict[str, int]:
        """The number of the newest landed mark each live gated row applied, so the same
        mark is not applied to it twice: once by a refusal under the row lock, then by
        the caller walking the conversation's facts in order (:meth:`clear_streaks`)."""
        found: dict[str, int] = self.__dict__.setdefault("_cleared_map", {})
        return found

    def journal(self, drain: Callable[[], Awaitable[set[str]]]) -> None:
        """Store the kept turn facts through *drain* once :meth:`start` has read the rows,
        before any of them polls or sends."""
        self._journal_drain = drain

    async def _journal_pending(self) -> frozenset[str]:
        """The conversations whose kept facts are not all stored yet, after one more try."""
        if self._journal_drain is None:
            return frozenset()
        try:
            return frozenset(await self._journal_drain())
        except Exception:  # noqa: BLE001 - those chats' rows wait and it is tried again
            logger.warning("events: the kept watch turn facts were not stored", exc_info=True)
            return self._journal_held

    async def _seed_and_drain(self, rows: list[dict[str, Any]]) -> None:
        """At start, note every row's flight (:meth:`_seed_flights`), then store what a
        watch turn kept from before (an end, a landed turn), in order, before any row
        polls or sends: a conversation whose facts cannot all be stored yet holds back its
        own rows only (:meth:`_journal_allows`, :meth:`_send_or_hold`), and is tried again
        until they are stored, whether or not one of its rows polls again."""
        self._seed_flights(rows)
        self._set_journal_held(await self._journal_pending())
        if self._journal_held:
            self._spawn(self._journal_retry(), "events-journal-retry")

    def _set_journal_held(self, held: frozenset[str]) -> None:
        """The conversations whose kept facts are not all stored yet are *held*: what a
        row of any other conversation held back from its outbox is sent now."""
        self._journal_held = held
        sends: dict[str, str] = self.__dict__.setdefault("_sends_held", {})
        for row_id, chat in list(sends.items()):
            if chat not in held:
                del sends[row_id]
                self._send_soon(row_id)

    async def _journal_retry(self) -> None:
        """Store the held conversations' kept facts again every ``RESUME_RETRY_SECS``
        until none is held: a chat with no live row left to poll is released too."""
        while self._journal_held and not self._closed:
            await self._sleep(_src().RESUME_RETRY_SECS)
            self._set_journal_held(await self._journal_pending())

    def _send_or_hold(self, row: dict[str, Any]) -> None:
        """Send what *row*'s outbox holds, unless its chat's kept facts wait: then it is
        sent once they are stored (:meth:`_set_journal_held`), a stopped row's last
        notice too."""
        if self._journal_holds_back(row):
            self.__dict__.setdefault("_sends_held", {})[row["id"]] = row["to"]
        else:
            self._send_soon(row["id"])

    def _journal_allows(
        self, rows: list[dict[str, Any]], waiting: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """The *rows* whose chat's kept facts are all stored; the others join *waiting*."""
        held = [row for row in rows if self._journal_holds_back(row)]
        waiting.extend(held)
        return [row for row in rows if row not in held]

    def _journal_holds_back(self, row: dict[str, Any]) -> bool:
        """Whether *row* waits for its chat's kept facts: a watch row only, since an
        ordinary subscription keeps no watch state to restore."""
        return row["to"] in self._journal_held and _src().source_kind(row) == SOURCE_WATCH

    async def _journal_freed(self, rows: list[dict[str, Any]]) -> bool:
        """Whether *rows* held back for their chat's kept facts may resume now, after one
        more try to store those facts."""
        if not any(self._journal_holds_back(row) for row in rows):
            return False
        self._set_journal_held(await self._journal_pending())
        return not any(self._journal_holds_back(row) for row in rows)

    def wakes(self, chat: str) -> Optional[bool]:
        """Whether a live gated watch row (the kind with failure streaks) wakes the
        conversation whose inbox is *chat*; None until :meth:`start` has read every row."""
        gated = self.__dict__.get("_gated_ids", set())
        if any(to == chat and rid in gated for rid, (_, to, _) in self._flights.items()):
            return True
        return False if self.__dict__.get("_flights_seeded") else None

    def note_landed(self, chat: str, seq: int) -> None:
        """A turn landed in the conversation whose inbox is *chat*, as fact *seq*: every
        live gated row that wakes it starts its failure streaks again before it counts a
        later fact, as any landed turn on a loop's slot clears them
        (``timers.notify_cycle_landed``). Kept here, with no await, so a refusal counted
        under a row lock already held sees it (:meth:`_wake_refused`)."""
        if chat not in self._marks or seq > self._marks[chat]:
            self._marks[chat] = seq

    def _mark_of(self, row_id: str, chat: str) -> Optional[int]:
        """The number of *chat*'s landed mark that row *row_id* has not applied yet."""
        mark, done = self._marks.get(chat), self._cleared.get(row_id)
        return mark if mark is not None and (done is None or mark > done) else None

    @staticmethod
    def _with_mark(state: dict[str, Any]) -> dict[str, Any]:
        """*state* with both failure streaks cleared, when a landed mark is applied."""
        step = pr_watch_gated.streak_cleared(state)
        return step.state if step is not None else state

    async def clear_streaks(self, chat: str, mark: int) -> bool:
        """Apply landed mark *mark* of *chat* to every live watch row that wakes that
        conversation, each under its row lock. The caller applies a conversation's facts
        in order (``mcp_watch_turns``), so every end before *mark* is stored by now.
        Matched by the conversation, not the tab, so a tab that shows another
        conversation now clears none of the first's. False while :meth:`start` has not
        read every row: the caller keeps the mark and asks again. A failed write
        raises."""
        self.note_landed(chat, mark)
        for row_id, (_, to, _) in list(self._flights.items()):
            if to != chat:
                continue
            async with self._lock(row_id):
                done = self._cleared.get(row_id)
                if done is not None and done >= mark:
                    continue
                current = await asyncio.to_thread(self._events.get, row_id)
                if current is None or _src()._terminal(current) or current["to"] != chat:
                    continue
                if pr_watch_gated.streak_of(current["state"]):
                    step = pr_watch_gated.streak_cleared(current["state"])
                    if step is not None:
                        await self._apply_watch(current, step)
                self._cleared[row_id] = mark
        if not self.__dict__.get("_flights_seeded"):
            return False
        if self._marks.get(chat) == mark:
            del self._marks[chat]
        return True

    def forget_landed(self, chat: str) -> None:
        """No mark of *chat* is owed any more: none waits to be applied."""
        self._marks.pop(chat, None)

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
        gated = pr_watch_gated.is_gated(row["state"])
        refused = pr_watch_gated.wake_refused if gated else pr_watch.wake_refused
        state, mark = row["state"], self._mark_of(row["id"], row["to"]) if gated else None
        if mark is not None:
            # A turn landed in the chat before this refusal: the streak starts again first.
            state = self._with_mark(state)
        step = refused(state, occurrence, now=self._now())
        if step is None:
            return row
        logger.info("events: watch %s lost its wake: %s", row["id"], reason)
        if await self._apply_watch(row, step):
            return {**row, "health": HEALTH_GONE, "state": {**step.state, "ended": HEALTH_GONE}}
        if mark is not None:
            self._cleared[row["id"]] = mark
        return {**row, "state": step.state}

    async def _watch_ended(self, row: dict[str, Any]) -> None:
        """Tell the gateway that the gated watch *row* (as it was while live) ended, so a
        note waiting on its hold can go. A failure is logged: the end is stored."""
        self._flights.pop(row["id"], None)
        self.__dict__.get("_gated_ids", set()).discard(row["id"])
        self._cleared.pop(row["id"], None)
        await self._watch_changed(row["id"])
        if self._on_watch_ended is None or not pr_watch_gated.is_gated(row.get("state") or {}):
            return
        try:
            await self._on_watch_ended(row)
        except Exception:  # noqa: BLE001 - the end is stored; only the note may stay
            logger.warning("events: the end of %s was not told", row["id"], exc_info=True)

    def watch_view(self, told: Optional[Callable[[str, Optional[dict[str, Any]]], None]]) -> None:
        """Tell *told* ``(row id, row or None)`` each watch row as this source stored or
        deleted it (the auto-nudge service's view of them, ``event_bridge``); None stops."""
        self.__dict__["_view_told"] = told

    async def _watch_changed(self, row_id: str) -> None:
        """Tell the view of watch rows (:meth:`watch_view`) that *row_id* was stored or
        deleted, as it is on disk now: the view never runs ahead of the store. A failure
        is logged: the write is stored, and the next one tells it again."""
        told = self.__dict__.get("_view_told")
        if told is None:
            return
        try:
            row = await asyncio.to_thread(self._events.get, row_id)
            told(row_id, row)
        except Exception:  # noqa: BLE001 - only the popover's view is late
            logger.warning("events: the view of watch %s was not told", row_id, exc_info=True)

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
        seq: Optional[int] = None,
    ) -> bool:
        """The wake *occurrence* of watch row *row_id* started a turn in the chat whose
        inbox is *chat*, with the chat's *billed* token totals, or (with *ended*,
        ``(disposition, input total, output total)``) that turn ended. Only that row is
        read, and only its own wake is settled (``pr_watch.turn_started``,
        ``turn_ended``). True when *occurrence* is that row's wake in flight, False when
        it is not; :class:`SourceClosed` when this source closed, so the caller keeps the
        fact for the next one. *seq* is the end's place among the streak facts
        (:func:`next_seq`): a gated row applies a landed mark of the chat numbered before
        it, and not yet applied, first. One numbered after it is the caller's to apply
        next, in order. A source closed after this check still writes: the store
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
            applied: Optional[int] = None
            if gated and ended is None:
                step = pr_watch_gated.turn_started(current["state"], occurrence, chat, now=now)
            elif gated:
                disposition, cause = _counted(ended[0], cause)
                state, mark = current["state"], self._mark_of(row_id, chat)
                if mark is not None and seq is not None and mark < seq:
                    state, applied = self._with_mark(state), mark
                step = pr_watch_gated.turn_ended(
                    state,
                    chat,
                    disposition,
                    occurrence=occurrence,
                    now=now,
                    cause="" if cause == CAUSE_STRUCTURAL else cause,
                )
                if cause == CAUSE_STRUCTURAL and step.stopped is None:
                    # The backend refused the payload's shape: the next wake would send
                    # the same, so the row stops now, as the loop does.
                    step = pr_watch_gated.ended(step.state, CAUSE_STRUCTURAL)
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
            if applied is not None and not ended_now:
                self._cleared[row_id] = applied
        delay = pr_watch_gated.settles_after(step.state) if ended is not None else None
        if delay is not None and not ended_now:
            # Its final turn or its last cycle ended: the row settles now or within the
            # grace, as the loop does, not at the next read.
            self._spawn(
                self._settle_later(row_id, delay, _arming(step.state)), "events-watch-settle"
            )
        return True

    async def watch_label(
        self,
        row_id: str,
        occurrence: str,
        chat: str,
        *,
        acted: bool,
        tool_calls: Optional[int],
        reply_chars: int,
        tool_names_known: bool,
    ) -> bool:
        """The turn that took watch row *row_id*'s wake *occurrence* in the chat whose inbox
        is *chat* landed: label the judge delivery its start stamped
        (``pr_watch_gated.turn_labelled``), then write the decisions-log rows, once the row
        stored it, as the loop writes them once its record did
        (``judge_tick._label_judge_delivery_locked``). True when a label was stored."""
        from kiro_crew.monitoring import gated_tick

        if self._closed:
            return False
        async with self._lock(row_id):
            current = await asyncio.to_thread(self._events.get, row_id)
            if (
                current is None
                or _src().source_kind(current) != SOURCE_WATCH
                or current["to"] != chat
            ):
                return False
            labelled = pr_watch_gated.turn_labelled(current["state"], occurrence, acted)
            if labelled is None:
                return False
            state, changed = labelled
            written = await asyncio.to_thread(
                functools.partial(self._events.take, row_id, state=state)
            )
            if written:
                await self._watch_changed(row_id)  # The popover's view reads the labels too.
        loop = pr_watch_gated._loop_of(state)
        if written and changed and loop is not None:
            gated_tick.append_judge_labels(
                _LABEL_WRITES,
                loop,
                changed,
                tool_calls=tool_calls,
                reply_chars=reply_chars,
                tool_names_known=tool_names_known,
            )
        return bool(written)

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
