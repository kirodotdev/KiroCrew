"""The dashboard's side of the start waits (``kiro_crew.start_waits_fabric``; switch on only).

A wait that opens or ends pushes the slot list, so the chat's row says what its start waits
for, and a session that closes wakes the ledger starts parked for a free session
(``work_dispatch_batch.STARTS``).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import work_dispatch_batch

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.dashboard.state import DashboardState


def bind(state: DashboardState) -> None:
    """Push *state*'s slot list (coalesced there) whenever a start begins or ends a wait."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    AGENT_BUDGET.waits.changed = lambda: state.push_slots_update()


def put_on_rows(state: DashboardState, rows: list[dict[str, Any]]) -> None:
    """Put the open waits on *rows*, whole rows or a sub-agent patch's. One pass a frame."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    waits = AGENT_BUDGET.waits
    if not waits:
        return
    from kiro_crew.dashboard.chat_utils import effective_session_key

    for row in rows:
        if (slot := state._slots.get(row["key"])) is not None:
            waits.put_on_row(row, effective_session_key(slot))


def slot_closing() -> None:
    """A session is closing: once this step has taken its slot out, parked starts look again."""
    asyncio.get_running_loop().call_soon(lambda: work_dispatch_batch.STARTS.seat_changed())


def slots_listed(state: DashboardState) -> None:
    """The slot list is about to be sent: parked starts look again when a slot came or went,
    whatever path took it out."""
    work_dispatch_batch.STARTS.slots_are(state._slots)
