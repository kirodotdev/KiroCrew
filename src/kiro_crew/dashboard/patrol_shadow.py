"""The gateway's half of the patrol shadow: start it, feed it, stop it.

Off unless ``KIROCREW_PATROL_SHADOW=1`` is set for the gateway. Off, :func:`start`
returns before it creates a file, a task, a thread or an observer, and nothing in the
old patrol changes. On, the shadow (:mod:`kiro_crew.events.ledger_source`) looks every
push window on one thread of its own and ticks each board whose own tick is due; a
``ledger_wake`` charge observer hands it each charge the old patrol's probe lands, and an
AutoNudge observer each turn the old patrol delivered, the end of that turn, and each
old tick that gave no turn. It reads the loop table and never writes it: no loop, timer,
counter or rate file of the old patrol is touched, and every fault in it is caught and
logged, so it cannot change when or why the old patrol wakes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.events.ledger_source import LedgerShadow, OldPatrol

logger = logging.getLogger(__name__)

#: The switch: the gateway's environment, read once at start.
ENV = "KIROCREW_PATROL_SHADOW"
_ON = frozenset({"1", "true", "yes", "on"})


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def _counters(loop: Any) -> tuple[int, int, int, float]:
    """The old loop's delivered-wake, floor and fallback counters, and its last fire."""
    monitor = loop.monitor
    return (
        int(monitor.wakes),
        int(monitor.floor_ticks),
        int(monitor.gate_fallbacks),
        float(loop.last_fire_ts or loop.created_ts or 0.0),
    )


def _is_ledger_loop(loop: Any) -> bool:
    from kiro_crew import probes

    monitor = getattr(loop, "monitor", None)
    return monitor is not None and str(getattr(monitor, "kind", "")) == probes.WORK_LEDGER


def _state(svc: Any, loop: Any) -> str:
    """The old loop's state, as the shadow's records name it."""
    from kiro_crew.events.ledger_source import OLD_ACTIVE
    from kiro_crew.monitoring.models import MONITOR_STATE_VERSION

    if not loop.active:
        return f"stopped:{loop.stopped_reason or 'unknown'}"
    if loop.approval_stalled:
        return "held:approval"
    if loop.id in (getattr(svc, "_memory_held", None) or {}):
        return "held:memory"
    if getattr(loop.monitor, "version", None) != MONITOR_STATE_VERSION:
        return "held:version"
    return OLD_ACTIVE


class PatrolShadow:
    """One running shadow on one AutoNudge service."""

    def __init__(self, svc: Any, source: "LedgerShadow"):
        self._svc = svc
        self._source = source
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="patrol-shadow")
        self._seen: dict[str, tuple[int, int, int, float]] = {
            loop.id: _counters(loop) for loop in svc.list_all() if _is_ledger_loop(loop)
        }
        #: Per loop: its quiet streak and undelivered-fire count as last seen, and
        #: whether its delivered turn's end is still to come.
        self._streaks: dict[str, int] = {
            loop.id: int(loop.monitor.quiet_streak)
            for loop in svc.list_all()
            if _is_ledger_loop(loop)
        }
        self._refusals: dict[str, int] = dict(getattr(svc, "_rearm_fail_count", None) or {})
        self._turns: set[str] = set()
        self.task: "asyncio.Task[None] | None" = None
        from kiro_crew import ledger_wake

        self._unobserve = ledger_wake.observe_charges(source.note_old_charge)

    def patrols(self) -> dict[str, "OldPatrol"]:
        """Every board with a work-ledger loop, and where that loop stands. ON THE LOOP."""
        from kiro_crew.events.ledger_source import OLD_ACTIVE, OldPatrol

        found: dict[str, OldPatrol] = {}
        for loop in self._svc.list_all():
            if not _is_ledger_loop(loop) or not loop.slot_key:
                continue
            kept = found.get(loop.slot_key)
            if kept is not None and kept.state == OLD_ACTIVE:
                continue
            monitor = loop.monitor
            found[loop.slot_key] = OldPatrol(
                state=_state(self._svc, loop),
                loop_id=str(loop.id),
                last_fire=float(loop.last_fire_ts or 0.0),
                created=float(loop.created_ts or 0.0),
                streak=int(monitor.quiet_streak),
                delivered_rev=str(monitor.ledger_delivered_revision or ""),
                seen_fp=str(loop.ledger_seen_fp or ""),
                failures=int(loop.consecutive_start_failures or 0)
                + int(loop.consecutive_failed_cycles or 0),
            )
        return found

    def on_event(self, event: str, loop: Any) -> None:
        """AutoNudge observer, ON THE LOOP: hand the shadow a delivered patrol turn, that
        turn's end, and an old quiet tick.

        A delivered fire clears the loop's deadline, and the turn's end sets it again and
        announces it (``_arm_and_announce_deadline``): the first ``updated`` with a
        deadline after a ``fired`` is that turn's end. An ``updated`` whose quiet streak
        moved with no fire between is a quiet tick.

        shortcut: a default patrol displaced mid-fire still delivers but emits no
        ``fired``; its charges then ride the board's next delivered turn, so its row
        lands late. Observe the fire settlement in the service if the report shows it.
        shortcut: a quiet tick a worker's push brought forward that keeps an earlier
        deadline announces nothing, so it is recorded with the next one that does.
        """
        if loop is None or not _is_ledger_loop(loop) or not loop.slot_key:
            return
        streak = int(loop.monitor.quiet_streak)
        if event == "fired":
            self._streaks[loop.id] = streak
            self._turns.add(loop.id)
            self._fired(loop)
            return
        if event != "updated":
            return
        if loop.id in self._turns and float(loop.next_due_ts or 0.0) > 0:
            self._turns.discard(loop.id)
            self._pool.submit(_guarded, self._source.note_turn_end, loop.slot_key, time.time())
        if self._streaks.get(loop.id, streak) != streak:
            self._pool.submit(_guarded, self._source.note_old_tick, loop.slot_key, "quiet")
        self._streaks[loop.id] = streak

    def note_refusals(self) -> None:
        """ON THE LOOP: record each old fire that did not deliver since the last look, by
        the service's per-loop count of them (a slot found mid-turn, or a callback that
        failed; a delivered turn clears it).

        shortcut: read every push window, so a refusal whose retry delivers within one
        window is not seen; its late turn still shows in the pairing.
        """
        counts = dict(getattr(self._svc, "_rearm_fail_count", None) or {})
        for loop in self._svc.list_all():
            if not _is_ledger_loop(loop) or not loop.slot_key:
                continue
            count = int(counts.get(loop.id, 0))
            if count > self._refusals.get(loop.id, 0):
                self._pool.submit(_guarded, self._source.note_old_tick, loop.slot_key, "refused")
        self._refusals = counts

    def _fired(self, loop: Any) -> None:
        from kiro_crew.events.ledger_source import OldFire

        now = _counters(loop)
        wakes, floors, fallbacks, previous = self._seen.get(
            loop.id, (0, 0, 0, float(loop.created_ts or 0.0))
        )
        self._seen[loop.id] = now
        kinds = {
            kind
            for kind, moved in (
                ("wake", now[0] > wakes),
                ("floor", now[1] > floors),
                ("fallback", now[2] > fallbacks),
            )
            if moved
        }
        fire = OldFire(loop.slot_key, now[3], previous, frozenset(kinds))
        self._pool.submit(_guarded, self._source.note_old_fire, fire)

    async def run(self) -> None:
        """Look every push window: each board ticks when its own tick is due or its news
        is new (``LedgerShadow.poll``)."""
        from kiro_crew.events.ledger_source import PUSH_POLL_SECS

        running = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(PUSH_POLL_SECS)
            try:
                self.note_refusals()
                patrols = self.patrols()
                await running.run_in_executor(self._pool, self._source.poll, patrols)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the shadow must never stop or reach the patrol
                logger.warning("patrol shadow: a tick failed", exc_info=True)

    def close(self) -> None:
        """Stop ticking and observing. Records already queued still land, on the shadow's
        own thread; nothing here waits for them."""
        self._unobserve()
        if self.task is not None:
            self.task.cancel()
        self._pool.shutdown(wait=False)


def _guarded(call: Callable[..., Any], *args: Any) -> None:
    try:
        call(*args)
    except Exception:  # noqa: BLE001 - a record that fails is dropped, never raised
        logger.warning("patrol shadow: could not record an old patrol turn", exc_info=True)


def _turn_running(svc: Any, slot_key: str) -> bool:
    """The service's own answer to whether *slot_key* has a turn running or admitted;
    False when it has none or it raises, as the service reads it."""
    resolver = getattr(svc, "_slot_running_resolver", None)
    if resolver is None or not slot_key:
        return False
    try:
        return bool(resolver(slot_key))
    except Exception:  # noqa: BLE001 - a liveness read must not fail a look
        return False


_ACTIVE: PatrolShadow | None = None


def _observe(event: str, loop: Any) -> None:
    shadow = _ACTIVE
    if shadow is None:
        return
    try:
        shadow.on_event(event, loop)
    except Exception:  # noqa: BLE001 - an observer fault must not reach the service
        logger.debug("patrol shadow: observer failed", exc_info=True)


def start(svc: Any) -> None:
    """Start the shadow on *svc* when the switch is on. ON THE LOOP; never raises."""
    global _ACTIVE
    if not enabled() or _ACTIVE is not None or svc is None:
        return
    try:
        from kiro_crew import ledger_wake
        from kiro_crew.config.paths import data_home
        from kiro_crew.events.ledger_shadow_store import ShadowStore, store_path
        from kiro_crew.events.ledger_source import LedgerShadow, Liveness

        liveness = Liveness(
            running=svc._worker_running,
            closed=svc._worker_closed,
            looping=svc._worker_looping,
            held=svc._worker_loop_held,
            failing=lambda key: ledger_wake.worker_loop_failing(svc, key),
            background=svc._worker_background,
            turn=lambda key: _turn_running(svc, key),
        )
        shadow = PatrolShadow(svc, LedgerShadow(ShadowStore(store_path(data_home())), liveness))
        if not getattr(svc, "_patrol_shadow_installed", False):
            svc.subscribe(_observe)
            svc._patrol_shadow_installed = True
        shadow.task = asyncio.get_running_loop().create_task(shadow.run(), name="patrol-shadow")
        _ACTIVE = shadow
        logger.info("patrol shadow: on (%s); it records wakes and wakes nobody", ENV)
    except Exception:  # noqa: BLE001 - a shadow that cannot start leaves the patrol as it is
        logger.warning("patrol shadow: could not start", exc_info=True)


def stop() -> None:
    """Stop the shadow, if one runs. Never raises, never waits on its thread."""
    global _ACTIVE
    shadow, _ACTIVE = _ACTIVE, None
    if shadow is None:
        return
    try:
        shadow.close()
    except Exception:  # noqa: BLE001 - shutdown goes on whatever the shadow does
        logger.debug("patrol shadow: stop failed", exc_info=True)
