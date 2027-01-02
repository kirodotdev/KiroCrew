"""The nudge timer's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.autonudge_service.tick_bounds` keeps main's stand-down,
:mod:`kiro_crew.autonudge_service.firing` main's ``fire_now`` and
:mod:`kiro_crew.autonudge_service.timers` main's re-arm; their seams import this module
only with ``runtime_fabric_on()`` true. Here, for a work-ledger patrol:

* one whose board has open items backs off instead of standing down after failed cycles;
* a fire its busy chat refused is owed one turn: the end of the turn that refused it runs
  the patrol's tick, which starts that turn if the board has something for the conductor.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING

from kiro_crew import ledger_attention
from kiro_crew.autonudge_service.timers import _slot_turn_running
from kiro_crew.probes.work_ledger import has_open_items as board_is_open

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService, NudgeLoop

#: The longest a failing work-ledger patrol with open items waits between two tries.
LEDGER_BACKOFF_MAX_SECS = 3600

#: Whether a person's Fire now armed the running tick. Each tick sets it at its start.
PRESSED: ContextVar[bool] = ContextVar("nudge_tick_pressed", default=False)


async def ledger_backoff(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    past: int,
    has_open_items: Callable[[str], bool],
) -> bool | None:
    """Keep a work-ledger patrol whose board has open items, *past* failed cycles over its bound.

    ``None``: under the bound or not such a patrol, so it stands down as on main.
    ``True``: this wake is deferred by the loop's interval doubled per failure past the
    bound, at most :data:`LEDGER_BACKOFF_MAX_SECS`, and the first deferral of a streak
    seen from its start tells the person (event ``backing_off``). ``False``: this count
    already paid its deferral, so the cycle fires. A landed cycle clears the streak and
    the record.

    A tick a person's Fire now armed (:data:`PRESSED`) fires (``False``) and pays this
    count's deferral, so the person's press is never the one that waits. It defers
    nothing, so it tells nothing: a record of ``~past`` (negative) is a count a press
    paid while the notice is still owed, and the next deferral sends it.
    """
    paid = svc._ledger_backoff_paid.get(loop.id)
    if past < 0:
        return None
    failed = loop.consecutive_failed_cycles
    watched = loop.active and svc._observes_work_ledger(loop)
    if not (watched and await asyncio.to_thread(has_open_items, loop.slot_key)):
        return None
    # The streak as it is now: a turn may have landed while the board was read.
    past += loop.consecutive_failed_cycles - failed
    if past < 0:
        return None
    if paid in (past, ~past):
        return False
    owed = past == 0 or (paid is not None and paid < 0)
    if PRESSED.get():
        svc._ledger_backoff_paid[loop.id] = ~past if owed else past
        return False
    svc._ledger_backoff_paid[loop.id] = past
    if owed:
        svc._emit("backing_off", loop)
    # The exponent stops at 12: 4096 intervals is already far past the one-hour cap.
    delay = min(loop.idle_secs * 2 ** min(past, 12), LEDGER_BACKOFF_MAX_SECS)
    # The deadline moves with the deferral, persisted and announced: a dashboard left
    # on the passed one reads the loop as due and disables the person's Fire now.
    loop.next_due_ts = time.time() + delay
    svc._persist_soon()
    svc._arm_timer(loop, delay=delay)
    if svc._loops.get(loop.id) is loop:
        svc._emit("updated", loop)
    return True


def refused_fire_owed(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Whether *loop*, a work-ledger patrol, owes the turn of a fire its chat refused.

    ``followup_ticks`` is that mark, and it is on disk: for such a patrol only a refused
    fire sets it.
    """
    monitor = loop.monitor
    return monitor is not None and monitor.followup_ticks > 0 and svc._observes_work_ledger(loop)


def bring_refused_fire_back(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    """A turn of *loop*'s chat has ended: if it refused a fire, the patrol's tick runs now.

    Once for each such turn: the count of refusals is spent here, so the ends of later
    turns leave the patrol to its deadline. A cleared deadline with the mark still standing
    says that the turn took a later fire as a steer, which names its own news alone. A push
    armed already reads the board a moment later and keeps its window.
    """
    if not refused_fire_owed(svc, loop):
        return
    refused = svc._rearm_fail_count.pop(loop.id, 0) > 0
    if (refused or loop.next_due_ts <= 0) and loop.id not in svc._pushed_ticks:
        svc._boot_replays.add(loop.id)


async def patrol_tick_is_quiet(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """The gate's answer for this tick, with a refused fire paid from what the board says.

    A report that lands while a tick reads the board cuts that reading after the probe has
    counted what it read as told. So "nothing new" is not "nothing waits": a tick that owes
    a refused fire reads the board first, and where it finds nothing new it fires all the
    same if something is left for the conductor. A board that is done costs no turn.

    That is a tick a push or a turn's end brought, or one that still holds the refused
    fire's text. Any other tick (the back-off, the deadline) spends the mark as on main.

    The turn such a tick starts pays, whatever made the gate fire. A steer does not, for it
    names its own news alone. Nor does a board with nothing for the conductor: what was
    lost may be news no list carries, and the deadline's turn tells it.
    """
    monitor, told = loop.monitor, loop.id in svc._pending_monitor_wake
    reads_first = told or loop.id in svc._pushed_running
    if monitor is None or not (reads_first and refused_fire_owed(svc, loop)):
        return await svc._monitor_tick_is_quiet(loop)
    svc._pushed_running.add(loop.id)
    try:
        if await svc._monitor_tick_is_quiet(loop) and not await asyncio.to_thread(
            _still_waits, svc, monitor.target, told
        ):
            return True
    except Exception:
        monitor.followup_ticks = 0  # the caller fires on a defect, and that turn pays too
        raise
    if not _slot_turn_running(svc, loop.slot_key):
        monitor.followup_ticks = 0
    return False


def _still_waits(svc: AutoNudgeService, conductor: str, told: bool) -> bool:
    """Whether *conductor*'s board has something for a refused fire to call it for. Blocking.

    With the fire's own text at hand (*told*), any open item. Without it, an item that
    waits on the conductor: the ``[needs you]`` list, which opens the turn that follows.
    """
    if told:
        return board_is_open(conductor)
    return bool(ledger_attention.block_for(conductor, titles=False, service=svc))
