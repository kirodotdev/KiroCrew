"""Watches on the Event service go back to today's engine when their switch is off.

``channel_servers.watches_on_events`` arms pull request watches on the Event service
(``dashboard.watches_on_events``). When a gateway starts with it off, or with a start
fact false, every watch row armed under it goes back to the auto-nudge service's own store,
as the watch it was, with its counts (:func:`before_arm`). It runs inside the service's
start, after its store is loaded and before it arms any timer (``AutoNudgeService.start``'s
``before_arm``), and before the Event source starts (the source waits on
``watches_on_events.way_back_done``), so no timer, tick, cancel, re-arm or Resume reaches a
row while it moves. It reads the rows itself, only when the store's file is there, so it
needs no Event source.

Each row moves in three steps:

1. the row is ended ``moving_back`` in its own store, so no source resumes it;
2. the service's own loop is written whole, with the row's id, settings, reading, counts,
   pause, approval hold and wake claim, in one store write with every other moving row;
3. the watch row is deleted.

A start cut off after 1 finds the row ``moving_back`` and does 2 and 3, whatever the switch
says by then; one cut off after 2 finds the loop under the row's id, which means the write
was whole, and only does 3. A delete that fails leaves its row ``moved_back``: the next
start only deletes it, even when its loop was removed or ended meanwhile, so a removed
watch never comes back. A failed write keeps every row ``moving_back`` and held for the
next start; the service's other loops start as they would. A row whose chat holds another
loop of the service ends stopped (:data:`REFUSED_REASON`), shown and clearable where a
stopped watch is. An ended row (stopped, finished) is left where it is, and its outbox
drains.

A wake the row decided goes with it: one whose turn started is waited on as a dispatched
wake, and one no turn took (held for the signing key, or queued) is a busy claim today's
engine sends once, or a gated loop's owed turn. The turn journal (``mcp_watch_turns``'s
kept ends) is read as yes or no only, never applied: a gated row it holds a fact for that
would change it (a kept end of its wake in flight, or a landed mark of its chat while the
row holds a failure streak) goes back paused, ``interrupted_cycle``, with its stored
counts, and its chat is told once; Resume continues it.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.autonudge_service.model import NudgeLoop

logger = logging.getLogger("kiro_crew.autonudge")
#: The wall clock the moved rows are read on, as the Event source reads them.
_now = time.time

#: The reason of a watch row ended by step 1.
MOVING_BACK = "moving_back"
#: The reason of a watch row whose loop step 2 wrote but whose delete failed: only its
#: delete is left, and no later start makes its loop again.
MOVED_BACK = "moved_back"
#: The reason a row that could not go back ends with: its chat holds another loop.
REFUSED_REASON = "chat_holds_another_loop"


class _NoSends:
    """The sender of a store opened only to move its rows: it sends nothing."""

    def send(self, *, address: str, event: dict) -> dict:  # pragma: no cover - never called
        raise RuntimeError("the way back sends nothing")


def _open(home: Path) -> Any:
    """The Event service's store of *home*, or None when its file is not there. Blocking."""
    from kiro_crew.dashboard.resource_event_sink import store_path
    from kiro_crew.events.local import LocalEvents

    path = store_path(home)
    if not path.is_file():
        return None
    return LocalEvents(path, _NoSends())


def _due_rows(events: Any, *, due: bool) -> list[dict[str, Any]]:
    """The watch rows armed under the switch still to go back: ones a cut-off start left
    ``moving_back``, whatever the switch says now, and, when the way back is *due*, the
    live ones. Blocking."""
    from kiro_crew.dashboard.watches_on_events import under_switch
    from kiro_crew.events.api import HEALTHS_ENDED, SOURCE_WATCH

    rows = []
    for row in events.rows_of_kind(SOURCE_WATCH):
        if not under_switch(row.get("state")):
            continue
        if row.get("reason") in (MOVING_BACK, MOVED_BACK) or (
            due and row.get("health") not in HEALTHS_ENDED
        ):
            rows.append(row)
    return rows


@dataclass(frozen=True)
class Journal:
    """Which facts the turn journal (``mcp_watch_turns``'s kept ends) still holds: the
    ``(row, occurrence)`` of every wake a kept turn end names, and the conversations with a
    landed mark. Read as yes or no only: the way back applies none of them."""

    ends: frozenset[tuple[str, str]] = frozenset()
    #: The disposition of each wake's first kept end, as the Event source settles it.
    dispositions: Mapping[tuple[str, str], Any] = field(default_factory=dict)
    #: The wakes one of whose kept ends is an unanswered approval.
    stalls: frozenset[tuple[str, str]] = frozenset()
    landed: frozenset[str] = frozenset()


def _journaled(home: Path) -> Journal:
    """The turn journal of *home*. Blocking; a missing or unreadable one reads as empty."""
    from kiro_crew.dashboard import mcp_watch_turns
    from kiro_crew.dashboard.resource_event_sink import store_path

    path = store_path(home).parent / mcp_watch_turns.ENDS_FILE
    marks: list[tuple[str, int]] = []
    turns = mcp_watch_turns._read_ends(path, marks)
    from kiro_crew.monitoring.models import MonitorActionDisposition

    ends: set[tuple[str, str]] = set()
    stalls: set[tuple[str, str]] = set()
    first: dict[tuple[str, str], Any] = {}
    for turn in turns:
        wakes = {(str(r), str(o)) for r, o in turn.get("wakes", [])}
        ends |= wakes
        for wake in wakes:
            first.setdefault(wake, turn["end"][0])
        if turn["end"][0] is MonitorActionDisposition.APPROVAL_STALL:
            stalls |= wakes
    return Journal(frozenset(ends), first, frozenset(stalls), frozenset(chat for chat, _ in marks))


def _unsettled(row: dict[str, Any], journal: Journal) -> bool:
    """Whether the journal holds a fact that would change gated watch *row*, which the way
    back does not apply: a kept end of its wake in flight (an unanswered approval's
    included), or a landed mark of its conversation while the row holds a failure streak.
    Such a row goes back paused, its stored counts kept, for its owner to resume."""
    from kiro_crew.events import pr_watch, pr_watch_gated

    state = row.get("state") or {}
    if not pr_watch_gated.is_gated(state):
        return False
    flight = pr_watch.flight_of(state) or {}
    occurrence = str(flight.get("occurrence") or "")
    if occurrence and (str(row["id"]), occurrence) in journal.ends:
        return True
    return str(row.get("to") or "") in journal.landed and pr_watch_gated.streak_of(state)


async def before_arm(svc: AutoNudgeService, home: Path, orch: Any = None) -> int:
    """Move every due watch row back into *svc*, loaded and not armed yet (see the module).
    Never raises: the service's start goes on, and a row not moved stays held. It releases
    the Event source's start when it is done, whatever happened. How many moved. *orch*,
    the gateway, tells the chat of each watch that went back paused or stopped, once."""
    from kiro_crew.dashboard import watches_on_events

    try:
        await watches_on_events.read_offer()
        due = watches_on_events.way_back_due()
        events = await asyncio.to_thread(_open, home)
        rows = await asyncio.to_thread(_due_rows, events, due=due) if events is not None else []
        if not rows:
            return 0
        journal = await asyncio.to_thread(_journaled, home)
        return await _move_all(svc, events, rows, journal, orch=orch)
    except Exception:  # noqa: BLE001 - the rows stay held; the next start tries again
        logger.warning("AutoNudge: the watches on MCP events did not move back", exc_info=True)
        return 0
    finally:
        watches_on_events.way_back_ran()


async def _move_all(
    svc: AutoNudgeService,
    events: Any,
    rows: list[dict[str, Any]],
    journal: Journal,
    *,
    orch: Any = None,
) -> int:
    from kiro_crew.autonudge_service.model import INTERRUPTED_CYCLE_REASON
    from kiro_crew.events.api import HEALTH_GONE

    made: dict[str, NudgeLoop] = {}
    done: list[str] = []
    for row in rows:
        row_id = row["id"]
        if row.get("reason") == MOVED_BACK:
            done.append(row_id)  # Its loop was written at an earlier start: only step 3.
            continue
        if row.get("reason") != MOVING_BACK:
            if not await asyncio.to_thread(events.set_health, row_id, HEALTH_GONE, MOVING_BACK):
                continue  # Gone meanwhile: nothing moves.
        claimed = await asyncio.to_thread(events.get, row_id)
        if claimed is None:
            continue
        if row_id in svc._loops:
            done.append(row_id)  # Written whole by a start cut off after it: only step 3.
            continue
        loop = _loop_of(claimed, journal)
        if loop is None:
            logger.warning("AutoNudge: watch %s cannot be read; it stays held", row_id)
            continue
        if _slot_held(svc, loop.slot_key, made):
            logger.info("AutoNudge: watch %s did not go back: its chat holds another loop", row_id)
            await asyncio.to_thread(events.set_health, row_id, HEALTH_GONE, REFUSED_REASON)
            continue
        made[row_id] = loop
    if made:
        svc._loops.update(made)
        try:
            await svc._persist_locked()
        except Exception:
            for row_id in made:
                svc._loops.pop(row_id, None)
            raise
    for loop in made.values():
        if loop.stopped_reason == INTERRUPTED_CYCLE_REASON:
            await _tell(orch, loop)  # Written: paused by this move, told once.
    for row_id in [*done, *made]:
        await _delete(events, row_id)
    if made:
        logger.info("AutoNudge: %d watch(es) on MCP events now run on this engine", len(made))
    return len(made) + len(done)


#: The chat's line for a watch that went back paused: the goal popover's own words for
#: ``interrupted_cycle`` (``components.autoNudgePopover.paused_interrupted_cycle``).
PAUSED_LINE = "Paused · a restart interrupted the last cycle. Play resumes the goal."


async def _tell(orch: Any, loop: NudgeLoop) -> None:
    """Tell paused *loop*'s chat once, as a notice line in its chat. A watch that went
    back stopped is told by the gateway's own start, which tells every stopped loop it
    loads once (``nudge_wiring``). Best effort: a lost line is logged."""
    state = getattr(orch, "dashboard_state", None)
    try:
        slot = state.get_slot(loop.slot_key) if state is not None else None
        if state is None or slot is None:
            return
        from kiro_crew.dashboard.state import append_and_surface

        await asyncio.to_thread(
            append_and_surface, state, slot, "notice", PAUSED_LINE, "msg msg-info"
        )
    except Exception:  # noqa: BLE001 - the loop is written; only its notice is lost
        logger.warning("AutoNudge: watch %s was not told it went back", loop.id, exc_info=True)


async def _delete(events: Any, row_id: str) -> None:
    """Step 3 for *row_id*, whose loop is written. A failed delete marks it
    :data:`MOVED_BACK`, so the next start only deletes it; the other rows go on."""
    from kiro_crew.events.api import HEALTH_GONE

    try:
        await asyncio.to_thread(events.delete, id=row_id)
        return
    except Exception:  # noqa: BLE001 - the loop runs; only the row is left
        logger.warning("AutoNudge: watch %s moved back, its row not deleted", row_id, exc_info=True)
    try:
        await asyncio.to_thread(events.set_health, row_id, HEALTH_GONE, MOVED_BACK)
    except Exception:  # noqa: BLE001 - logged; the next start reads it as moving_back
        # shortcut: a failed delete then a failed mark leaves it moving_back, and a start
        # after its loop was removed makes it again; both writes failing is not covered.
        logger.error("AutoNudge: watch %s could not be marked moved back", row_id, exc_info=True)


def _slot_held(svc: AutoNudgeService, slot_key: str, made: dict[str, Any]) -> bool:
    """Whether the chat *slot_key* holds a loop of the service's own, or one moving now."""
    from kiro_crew.autonudge_service import schedule_bridge

    own = svc._find_by_slot(slot_key)
    return schedule_bridge.shown(svc, own) or any(m.slot_key == slot_key for m in made.values())


def _clamped_runtime(value: int) -> int:
    """*value* within the runtime ceiling in force now: a lowered ceiling is kept, as an arm
    would be held to it, and the budget's spent time stays in the counts."""
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    return min(int(value), runtime_ceiling_secs()) if value else 0


#: The loop fields a gated watch row keeps as counts.
_GATED_COUNTS = (
    "cycle_count",
    "last_fire_ts",
    "judge_cursors",
    "judge_last_verdict",
    "judge_recent_verdicts",
    "judge_quiet_streak",
    "judge_pr_seen",
    "judge_wake_pending",
    "consecutive_start_failures",
    "consecutive_failed_cycles",
)


def _loop_of(row: dict[str, Any], journal: Journal | None = None) -> NudgeLoop | None:
    """The service's whole loop for watch *row*: its id, settings, reading, counts, pause,
    approval hold and wake claim, read against the turn *journal* as yes or no only. A
    gated row it holds an unapplied fact for (:func:`_unsettled`) goes back paused,
    ``interrupted_cycle`` as a loop a restart caught mid-delivery, its stored counts kept
    and no wake owed. A typed row whose wake in flight has a kept end: that turn is over,
    so its claim is spent and the watch reads on; one of those ends an unanswered
    approval ends it ``approval_stall``, as ``pr_watch.turn_ended`` and today's engine end
    it. None for a row with no chat or no watch in it."""
    import dataclasses

    from kiro_crew.autonudge_service.model import (
        INTERRUPTED_CYCLE_REASON,
        MANUAL_STOP_REASON,
        NudgeLoop,
        new_goal_token,
    )
    from kiro_crew.events import pr_watch, pr_watch_gated
    from kiro_crew.events.pr_watch import FLIGHT
    from kiro_crew.monitoring import transitions
    from kiro_crew.monitoring.models import (
        MonitorActionCompletion,
        MonitorActionDisposition,
        MonitorDispatchResult,
    )

    state = row.get("state") or {}
    slot_key = str(state.get("slot") or "")
    monitor = pr_watch.watch_of(state)
    if not slot_key or monitor is None:
        return None
    journal = journal or Journal()
    flight = state.get(FLIGHT) if isinstance(state.get(FLIGHT), dict) else None
    started = bool((flight or {}).get("chat"))
    wake = (str(row["id"]), str((flight or {}).get("occurrence") or ""))
    now = _now()
    if not pr_watch_gated.is_gated(state):
        monitor.budgets = dataclasses.replace(
            monitor.budgets, max_runtime_secs=_clamped_runtime(monitor.budgets.max_runtime_secs)
        )
        ended = monitor.wake_in_flight and wake in journal.ends
        if ended:
            # The journal keeps its turn's end: the claim is spent, never sent again, and
            # the turn is counted once (``charge_completion``), its turn bound checked.
            # shortcut: that turn's tokens are not charged (reported unknown), so after
            # such a crash a token budget can be overrun by that one turn; rebuilding the
            # charge would replay the journal, which only the Event source does.
            stalled = wake in journal.stalls
            disposition = (
                MonitorActionDisposition.APPROVAL_STALL
                if stalled
                else journal.dispositions.get(wake, MonitorActionDisposition.SUCCESS)
            )
            completion = MonitorActionCompletion(
                monitor_id="watch",
                fingerprint=monitor.last_wake_fingerprint or "watch",
                disposition=disposition,
                completed_ts=now,
                input_tokens=None,
                output_tokens=None,
            )
            spent = transitions.charge_completion(monitor, completion, disposition)
            if spent and monitor.outcome is None:
                transitions.stop_on_budget(monitor, spent, stopped_at=now)
            elif stalled and monitor.outcome is None:
                transitions.stop_on_approval_stall(monitor, stopped_at=now)
        elif monitor.wake_in_flight and started:
            monitor.wake_delivery = MonitorDispatchResult.DISPATCHED
        elif monitor.wake_in_flight:
            # Today's engine sends again a claim it found busy (``MonitorController.tick``).
            monitor.wake_delivery = MonitorDispatchResult.BUSY
            monitor.next_probe_at = 0.0
        return NudgeLoop(
            id=row["id"],
            slot_key=slot_key,
            message="",
            idle_secs=int(monitor.cadence_secs),
            created_ts=float(monitor.created_ts),
            next_due_ts=max(float(monitor.next_probe_at), now) if monitor.next_probe_at else now,
            goal_token=new_goal_token(),
            active=monitor.outcome is None,
            monitor=monitor,
        )
    gated = pr_watch_gated._loop_of(state)
    if gated is None:
        return None
    paused = _unsettled(row, journal)
    by_hand = pr_watch_gated.is_paused(state)
    reason = MANUAL_STOP_REASON if by_hand else INTERRUPTED_CYCLE_REASON if paused else ""
    held = state.get(pr_watch_gated.HELD) if pr_watch_gated.is_held(state) else None
    cadence = int(monitor.cadence_secs)
    # Due a cadence after its last read, which an overdue one keeps, so the boot pacer
    # runs it now as it runs any loop overdue at start; now plus a cadence when it has
    # never read the pull request.
    last = float(state.get(pr_watch_gated.LAST_TICK) or 0.0)
    due = float(monitor.next_probe_at or 0.0) or (last + cadence if last else now + cadence)
    loop = NudgeLoop(
        id=row["id"],
        slot_key=slot_key,
        message=gated.message,
        idle_secs=cadence,
        max_cycles=int(gated.max_cycles),
        max_runtime_secs=_clamped_runtime(int(gated.max_runtime_secs)),
        created_ts=float(gated.created_ts),
        gate=True,
        judge=dict(gated.judge),
        goal_token=new_goal_token(),
        next_due_ts=due,
        active=not reason,
        stopped_reason=reason,
        approval_stalled=held is not None,
        approval_stalled_at=float((held or {}).get("at") or 0.0),
        monitor=monitor,
    )
    for name in _GATED_COUNTS:
        setattr(loop, name, copy.deepcopy(getattr(gated, name)))
    if flight is not None and not started and not paused:
        loop.judge_wake_pending = True  # A decided wake no turn took: the owed turn.
    return loop
