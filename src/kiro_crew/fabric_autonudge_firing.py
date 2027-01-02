"""The nudge timer's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.autonudge_service.tick_bounds` keeps main's stand-down and
:mod:`kiro_crew.autonudge_service.firing` main's ``fire_now``; their seams import this
module only with ``runtime_fabric_on()`` true.
Here: a work-ledger patrol whose board has open items backs off instead of standing
down after failed cycles.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING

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
