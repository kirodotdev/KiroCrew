# SPDX-License-Identifier: Apache-2.0
"""``work_ledger_read``'s ``awaits_person`` flag: the Board's "needs you" test on the read.

A patrol reads the board with ``compact=true``, which carries no events, so the row
itself has to say whether an item waits on a person or on the conductor.
"""

from __future__ import annotations

import pytest
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures apply here too
    CONDUCTOR_A,
    WORKER_A,
    _clean_slots,
    _isolated_home,
    _open_route,
    _read_with,
    _report,
    two_by_two,
)

from kiro_crew import work_ledger as wl


@pytest.mark.asyncio
async def test_a_compact_read_tells_an_ask_passed_to_a_person_from_an_unanswered_report():
    """The patrol's compact read carries the Board's ``awaits_person``: a
    ``question`` nobody answered reads ``False``, the same item once the conductor
    records an ``ask`` reads ``True``, and a report after the ask is a new question
    again. The flag is the Board's own test over the Board's event tail."""
    from kiro_crew.dashboard.handlers import work_ledger_board as board

    ids = await two_by_two()
    item_id = ids["item_a"]

    async def flag() -> bool:
        _, body = await _read_with(CONDUCTOR_A, "state=open&compact=true")
        row = next(r for r in body["items"] if r["item_id"] == item_id)
        item = wl.read_work_item(CONDUCTOR_A, item_id)
        assert item is not None
        tail = [
            e.to_dict() for e in board._tail_events(CONDUCTOR_A, item_id, board._MAX_EVENT_TAIL)
        ]
        assert row["awaits_person"] is board.awaits_person(item, tail)
        return row["awaits_person"]

    status, _ = await _report(WORKER_A, {"status": "question", "summary": "which API?"})
    assert status == 200
    assert await flag() is False, "a report nobody answered is the conductor's"
    wl.apply_ask_record(CONDUCTOR_A, item_id, what="which API to use")
    assert await flag() is True, "an ask passed to a person waits on them"
    status, _ = await _report(WORKER_A, {"status": "blocked", "summary": "still stuck"})
    assert status == 200
    assert await flag() is False, "a report after the ask is a new question"
