"""When people send many turns to one engine together, they are prepared one after another.

The session claim and the prompt of a turn are work for the gateway's one thread, and the
prompt is as much again for the engine's. Thirty turns prepared side by side are all ready
at the end of that work. In order the first is ready at once, and the engine gets the
prompts one by one too. A turn is prepared from the save of its message until its prompt is
built. An engine takes :data:`BUSY_TURNS` of them side by side: chats opened together share an
engine by fours (``START_BURST``), and in an order of so few the last ones are later. The turns
that come then go in one by one: first the chat with the least history, whose turn costs the
engine least. A long chat lets shorter ones pass for :data:`YIELD_SECS`. A turn that stands
still holds the others up for :data:`HOLD_SECS` at most: then the engine takes a few side by
side again.

Order pays where one engine has most of the turns and the gateway's thread is free for them.
With many on several engines, that thread is what they all wait for, and it gets through them
in about two thirds of the time side by side, before the first replies stream: when a turn
comes, every turn goes that waits for an engine with less than :data:`MOST` of them. A thread that other turns keep busy gives
each turn that is prepared one share of its time, so one at a time gets less done than thirty: no
order begins while more than :data:`OTHER_TURNS` run.

Three kinds of turn take no part: one nobody waits for (``cpu_lane`` puts it behind a
person's), one that waited in its chat's own queue, and one whose claim has to open its
session, which is the engine's work.

Fabric-only: imported only in the switch-on branches of ``turn_admission`` and
``turn_reply_seams``, and loaded early in that of ``late_imports``.
"""

from __future__ import annotations

import asyncio
import math
import time
import weakref
from typing import Any, cast

from kiro_crew import runtime_ownership, turn_timing
from kiro_crew.memory_startup import memory_prepared
from kiro_crew.runtime_ownership_leases_fabric import BUSY_TURNS, FabricRuntimeOwnership
from kiro_crew.session import SessionClosingError, process_shutdown_requested
from kiro_crew.start_priority import StartPriority

#: How long the others wait for a turn that is prepared: several times what it needs on a
#: free thread.
HOLD_SECS = 1.0
#: How many turns may run on the gateway's engines for an order to begin. Beside 25 workers it
#: still pays for every chat of a burst; beside 50 the last of 30 comes a fifth later.
OTHER_TURNS = 25
#: The share of the turns that are prepared or wait, on all engines, which one engine must have
#: for its order to go on. With 24 of 30 an order brings the median first word a fifth forward,
#: and the slowest of long chats stays where it is; with 15 the slowest comes half as late again.
MOST = 2 / 3
#: How much later the turn of a chat without history may come and still go before one of a
#: chat with a MiB of it or more. Less history yields in proportion.
YIELD_SECS = 10.0


class _Order:
    """One engine's turns: how many are prepared, and those that wait for them."""

    def __init__(self) -> None:
        self.prepared = 0
        #: When each turn that waits is due, and what lets it in. In the order they came.
        self.waiting: dict[Any, tuple[float, asyncio.Future[None]]] = {}

    def let_in(self, turn: Any) -> None:
        self.prepared += 1
        _places[turn] = self
        asyncio.get_running_loop().call_later(HOLD_SECS, give_back, turn, BUSY_TURNS)

    def go_on(self, room: float) -> None:
        """Let turns in while fewer than *room* are prepared."""
        while self.waiting and self.prepared < room:
            turn = min(self.waiting, key=lambda each: self.waiting[each][0])
            _due, let_in = self.waiting.pop(turn)
            if not let_in.done():  # cancelled: a Stop has just ended the turn
                self.let_in(turn)
                let_in.set_result(None)


#: Each engine's order, and the order each turn that is prepared counts in. The event loop's
#: alone.
_orders: weakref.WeakKeyDictionary[Any, _Order] = weakref.WeakKeyDictionary()
_places: weakref.WeakKeyDictionary[Any, _Order] = weakref.WeakKeyDictionary()


async def wait(turn: Any) -> None:
    """Return once *turn* may be prepared, at once when its engine has few others. A Stop ends
    the wait. When the gateway stopped meanwhile, this raises what the turn's claim would."""
    if turn._turn_priority is not StartPriority.FOREGROUND or turn._queued_entries:
        return
    provider = turn.sessions.get_provider(turn.session_key)
    engine = getattr(getattr(provider, "_client", None), "_runtime", None)
    if engine is None or not engine.is_alive():
        return
    table = cast(FabricRuntimeOwnership, runtime_ownership.table())
    order = _orders.setdefault(engine, _Order())
    if order.prepared < BUSY_TURNS and not order.waiting:
        if sum(each.running_turns() for each in table._entries) <= OTHER_TURNS:
            order.let_in(turn)
            _end_orders_of_few()
        return
    began = time.monotonic()
    # As last read for a placement (``engine_heap_fabric``): an old reading costs its place only.
    history = table.heap.histories.get(provider.session_id)
    yields = YIELD_SECS * min(1.0, history.mib) if history else 0.0
    let_in = asyncio.get_running_loop().create_future()
    order.waiting[turn] = (began + yields, let_in)
    _end_orders_of_few()
    try:
        await let_in
    finally:
        order.waiting.pop(turn, None)  # it is still there when a Stop ends the wait
    turn_timing.note(turn_order_wait_ms=round((time.monotonic() - began) * 1000.0, 1))
    if process_shutdown_requested(turn.sessions) and not memory_prepared():
        # No prompt can be built any more. The stop cut this turn: it did not fail.
        raise SessionClosingError("The gateway stopped while the turn waited for its place.")
    if not engine.is_alive():
        give_back(turn)  # its claim opens the session elsewhere


def give_back(turn: Any, room: int = 1) -> None:
    """Let the next turn in, if *turn* was the last one that is prepared: its prompt is built, or
    it ended. After :data:`HOLD_SECS` the engine has *room* for a few side by side."""
    if turn not in _places:
        return
    order = _places.pop(turn)
    order.prepared -= 1
    order.go_on(room)


def _end_orders_of_few() -> None:
    """Let every turn go that waits for an engine with less than :data:`MOST` of the turns."""
    turns = {order: order.prepared + len(order.waiting) for order in _orders.values()}
    for order, own in turns.items():
        if own < MOST * sum(turns.values()):
            order.go_on(math.inf)
