"""A conductor patrol wake kept on disk until its turn has it (``channel_servers.patrol_wake_outbox``).

With the switch on when the gateway started (not in an LTS build), the work-ledger patrol
of a conductor chat in the dashboard (its own, a Bot's or a crew member's) keeps each wake
it owes in the Event side's outbox (``events/patrol-outbox.db``,
:class:`kiro_crew.events.patrol_outbox.PatrolOutbox`) and hands it to today's turn starter
through :func:`kiro_crew.channel_host.patrol_wake.hand`. A wake a restart cut off is sent
again, with its item briefs, at most once. Off, :func:`attach` adds nothing: the service has
no keeper and the outbox file is never opened.

Only the delivery step changes. The patrol's clock, holds, bounds and gate stay the old
engine's (``firing._run_timer_callback``): the gate still sets the row's in-flight marker
and stages the wake's briefs, so the fire gets what it gets today. Then, for a claimed loop
(:meth:`PatrolKeep.claims`), ``firing._run_fire_cycle`` calls :meth:`PatrolKeep.fire` in
place of its own claim and callback:

* **Nothing of the row moves before the turn starts.** No cycle claim is written and
  ``last_fire_ts`` is not stamped, so the row's fingerprint (``cycle_count``,
  ``last_fire_ts``, ``monitor.gate_fallbacks``) stays the charge's until the write-back,
  and a kill anywhere before it leaves an active patrol with its marker set.
* **The wake is written first.** One outbox row per loop, with the fingerprint and briefs.
  A row that cannot be written falls back to today's fire.
* **One entry, one turn.** A hand-over that keeps the wake (busy, held, still loading, or
  a turn the model has not taken yet) keeps that same entry in memory and the next tick
  sends it again, before the gate, so the gate never consumes its marker. The hand-over's
  own checks (the sent mark, the chat's saved rows) keep a second send from starting a
  second turn.
* **The write-back** is today's delivered settlement (``_settle_fire_cycle``): the count,
  ``last_fire_ts``, the wake counters and the marker cleared, in one write. Only then is
  the outbox row dropped.
* **A charge sent once and not on disk** (the hand-over's ``MARKED_UNSEEN``: a kill between
  the sent mark and the chat row) is never sent again. It is settled, and the loop owes one
  plain patrol turn at once (its marker set again), in which the conductor reads the board:
  the kernel counts those items as reported already, so a board read alone would be quiet.

At the first tick of a claimed loop in this process, whatever armed it (an overdue row at
boot, its timer, a worker's push, Run now), :meth:`PatrolKeep.owes` reads the outbox
before the gate: a kept wake whose marker is still set and whose fingerprint still
matches is sent again instead of reading the board; any other row is dropped, and the
marker gives today's one fallback turn.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.events.patrol_wake_record import Fingerprint, PatrolWake
from kiro_crew.metrics import monitor_loops as monitor_loop_metrics

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.autonudge_service.model import NudgeLoop
    from kiro_crew.events.patrol_outbox import PatrolOutbox

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")

#: The switch, read as the gateway started.
SWITCH = "channel_servers.patrol_wake_outbox"

Hand = Callable[[PatrolWake, Any], Awaitable[Any]]


class _OutboxMark:
    """The hand-over's sent mark, kept on the wake's outbox row.

    A clear is a known refusal: this process saw the turn not reach the model. Until the
    clear lands on disk the charge is held unsent here, so a mark a failed clear left is
    never read as a send (and is cleared again before the next read)."""

    def __init__(self, outbox: PatrolOutbox) -> None:
        self._outbox = outbox
        #: Charges cleared in this process whose clear has not landed yet.
        self._unsent: set[tuple[str, Fingerprint]] = set()

    async def write(self, wake: PatrolWake) -> bool:
        self._unsent.discard((wake.loop_id, wake.fingerprint))
        return await asyncio.to_thread(self._outbox.mark, wake, time.time())

    async def clear(self, wake: PatrolWake) -> None:
        key = (wake.loop_id, wake.fingerprint)
        self._unsent.add(key)
        try:
            await asyncio.to_thread(self._outbox.unmark, wake)
        except Exception:  # noqa: BLE001 - held unsent in memory, cleared again later
            logger.warning(
                "patrol keep: could not clear the sent mark of %s", wake.loop_id, exc_info=True
            )
            return
        self._unsent.discard(key)

    async def is_set(self, wake: PatrolWake) -> bool:
        key = (wake.loop_id, wake.fingerprint)
        if key in self._unsent:
            await self.clear(wake)
            return False
        return await asyncio.to_thread(self._outbox.marked, wake)


class PatrolKeep:
    """The claimed patrols of one service: their kept wakes and their hand-over."""

    def __init__(self, svc: AutoNudgeService, hand: Hand, outbox: PatrolOutbox) -> None:
        self._svc = svc
        self._hand = hand
        self._outbox = outbox
        self._mark = _OutboxMark(outbox)
        #: The wake each loop still owes its turn, by loop id.
        self._owed: dict[str, PatrolWake] = {}
        #: Loops whose outbox row this process has read (:meth:`owes`).
        self._read: set[str] = set()

    def claims(self, loop: NudgeLoop) -> bool:
        """Whether *loop* is a patrol this keeper delivers: an active, gated default patrol
        of a dashboard board watching that board's own ledger, with the fixed payload.
        A Slack or Discord conductor, an edited row and a plain loop are not."""
        from kiro_crew.channel_host.patrol_wake import admits

        probe = PatrolWake(loop.slot_key, loop.id, "", 0.0, Fingerprint.of(loop))
        return bool(loop.active and loop.gate and loop.monitor is not None) and admits(probe, loop)

    async def _settle(self, loop_id: str) -> None:
        self._owed.pop(loop_id, None)
        try:
            await asyncio.to_thread(self._outbox.settle, loop_id)
        except Exception:  # noqa: BLE001 - a row left behind is dropped at the next start
            logger.warning(
                "patrol keep: could not drop the kept wake of %s", loop_id, exc_info=True
            )

    async def owes(self, loop: NudgeLoop) -> bool:
        """Before the gate: whether this tick sends *loop*'s kept wake instead of reading
        the board. The first tick in this process reads the outbox first."""
        if not self.claims(loop):
            if loop.id in self._owed:
                await self._settle(loop.id)
            return False
        if loop.id not in self._read:
            assert loop.monitor is not None
            try:
                kept = await asyncio.to_thread(
                    self._outbox.at_start,
                    loop.id,
                    marker=bool(loop.monitor.poll_in_flight),
                    now=Fingerprint.of(loop),
                )
            except Exception:  # noqa: BLE001 - the marker still gives its one fallback
                logger.warning(
                    "patrol keep: could not read the kept wake of %s", loop.id, exc_info=True
                )
                kept = None
            self._read.add(loop.id)
            if kept is not None:
                self._owed[loop.id] = kept
                logger.info("patrol keep: loop %s sends its kept wake again", loop.id)
        return loop.id in self._owed

    async def fire(self, loop: NudgeLoop) -> bool:
        """In the fire window: send this tick's wake through the outbox. False when *loop*
        is not claimed or its wake cannot be written, and today's fire runs instead."""
        if not self.claims(loop):
            return False
        svc = self._svc
        wake = self._owed.get(loop.id)
        if wake is None:
            fresh = PatrolWake(
                board=loop.slot_key,
                loop_id=loop.id,
                briefs=svc._pending_monitor_wake.get(loop.id, ""),
                charged_at=time.time(),
                fingerprint=Fingerprint.of(loop),
            )
            try:
                wake = await asyncio.to_thread(self._outbox.put, fresh)
            except Exception:  # noqa: BLE001 - today's fire still delivers it
                logger.warning(
                    "patrol keep: could not keep the wake of %s; firing it as before",
                    loop.id,
                    exc_info=True,
                )
                return False
            self._owed[loop.id] = wake
        await self._deliver(loop, wake)
        return True

    async def _deliver(self, loop: NudgeLoop, wake: PatrolWake) -> None:
        from kiro_crew.autonudge_service.gate import _delivery_basis, _failure_streak
        from kiro_crew.channel_host.patrol_wake import Outcome

        svc = self._svc
        basis = _delivery_basis(loop)
        streak = _failure_streak(loop)
        try:
            outcome = await self._hand(wake, self._mark)
        except Exception:  # noqa: BLE001 - kept and tried again, as a refused fire is
            logger.exception("patrol keep: the hand-over of %s failed", loop.id)
            monitor_loop_metrics.record_tick(loop, monitor_loop_metrics.OUTCOME_FAILED)
            self._retry(loop)
            return
        if outcome in (Outcome.DELIVERED, Outcome.DUPLICATE, Outcome.MARKED_UNSEEN):
            monitor_loop_metrics.record_tick(loop, monitor_loop_metrics.OUTCOME_DELIVERED)
            await self._written_back(loop, wake, basis, streak)
            if outcome is Outcome.MARKED_UNSEEN:
                # Sent once and not on disk: never sent again. The kernel already counts
                # its items as reported, so a board read would be quiet; a plain patrol
                # turn, at once, has the conductor read the board instead.
                await self._recovery_turn(loop)
            elif outcome is Outcome.DUPLICATE:
                # Its turn already ran, so no turn end is coming to re-arm the loop.
                svc._rearm_pending.add(loop.id)
            return
        if outcome in (Outcome.KEEP, Outcome.PENDING):
            if loop.active and loop.id in svc._loops:
                monitor_loop_metrics.record_tick(loop, monitor_loop_metrics.OUTCOME_REFUSED)
            self._retry(loop)
            return
        # Stale, refused or ended: the entry goes. The marker, still set for a wake the
        # gate charged, gives today's one fallback turn.
        await self._settle(loop.id)
        if loop.active and loop.id in svc._loops:
            monitor_loop_metrics.record_tick(loop, monitor_loop_metrics.OUTCOME_REFUSED)
            self._retry(loop)

    async def _recovery_turn(self, loop: NudgeLoop) -> None:
        """Owe *loop* one plain patrol turn now: its in-flight marker set durably (today's
        one fallback turn, on any engine or build) and its next tick pulled forward."""
        svc = self._svc
        monitor = loop.monitor
        if monitor is None or not loop.active or svc._loops.get(loop.id) is not loop:
            return
        monitor.poll_in_flight = True
        try:
            async with svc._lock:
                await svc._write_monitor_snapshot_locked()
        except Exception:  # noqa: BLE001 - still set in memory, saved by the next write
            logger.warning(
                "patrol keep: could not save the recovery turn of %s", loop.id, exc_info=True
            )
        svc._pulled_forward.add(loop.id)

    def _retry(self, loop: NudgeLoop) -> None:
        """Re-arm a loop whose wake did not go out, with today's refused-fire backoff."""
        from kiro_crew.autonudge_service.timers import (
            _REARM_BACKOFF_MAX_SHIFT,
            _REARM_BACKOFF_SECS,
            _REARM_MAX_BACKOFF_SECS,
        )

        svc = self._svc
        if not loop.active or svc._loops.get(loop.id) is not loop:
            svc._rearm_fail_count.pop(loop.id, None)
            return
        n = svc._rearm_fail_count.get(loop.id, 0) + 1
        svc._rearm_fail_count[loop.id] = n
        shift = min(n - 1, _REARM_BACKOFF_MAX_SHIFT)
        svc._arm_timer(
            loop,
            delay=min(_REARM_BACKOFF_SECS * (2**shift), _REARM_MAX_BACKOFF_SECS, loop.idle_secs),
        )

    async def _written_back(
        self, loop: NudgeLoop, wake: PatrolWake, basis: Any, streak: int
    ) -> None:
        """Charge the delivered turn in today's settlement, then drop the kept wake."""
        svc = self._svc
        monitor = loop.monitor
        if monitor is not None and monitor.poll_in_flight:
            # A wake sent again after a restart, or after a person's message dropped the
            # staged briefs: staged once more, so the settlement counts the wake and
            # clears its marker in the same write.
            svc._pending_monitor_wake.setdefault(loop.id, wake.briefs)
        await svc._settle_fire_cycle(
            loop, True, basis, loop.cycle_count, loop.last_fire_ts, loop.last_fire_ts, streak
        )
        await self._settle(loop.id)
        if monitor is not None and monitor.terminal_delivered:
            await svc._settle_delivered_terminal(loop)
        await svc._finish_fire_cycle(loop)


def attach(svc: AutoNudgeService, orch: Any) -> PatrolKeep | None:
    """Give *svc* its keeper when this gateway started with :data:`SWITCH` on and is not
    an LTS build; otherwise nothing, and the outbox file is never opened."""
    from kiro_crew import edition
    from kiro_crew.dashboard.dev_switches_at_start import started_on

    if not started_on(SWITCH) or edition.is_lts():
        return None
    from kiro_crew.channel_host import patrol_wake
    from kiro_crew.events.patrol_outbox import PatrolOutbox, store_path

    async def hand(wake: PatrolWake, mark: Any) -> Any:
        return await patrol_wake.hand(orch, wake, mark)

    keep = PatrolKeep(svc, hand, PatrolOutbox(store_path(svc._base_dir)))
    svc._patrol_keep = keep
    return keep
