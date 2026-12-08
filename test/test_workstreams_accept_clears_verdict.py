"""An ``accept`` (a corrected or re-armed bar) clears the item's verdict in every reader.

The store's ``accept`` write (``work_ledger_writes.apply_acceptance_update``) sets
``verdict``, ``pending_since`` and ``pending_wake_at`` back to unset, because a verdict
belongs to the bar it measured, and the ``work`` fold applies the same rule on rebuild
(``projection_work``'s ``accept`` arm). The ``workstreams`` fold, which the Project
report draws from, copied only the fields ``WORK_CONDUCTOR_FIELDS["accept"]`` names
(``acceptance``, a field it does not keep), so it held the old verdict: a task whose bar
the conductor corrected after a ``fail`` kept its red "Rejected" pill, and one re-armed
after a ``pass`` kept "Accepted" while its new bar had not passed.

Driven through the real routes into a temporary home: every ``work/recorded`` entry the
routes append is captured and folded by both folds, beside the store's own item.
"""

from __future__ import annotations

from typing import Any

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _board, _record, _report

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import projection
from kiro_crew.crew_log.entry_types import WORK_ENTRY_TYPE
from kiro_crew.crew_log.schema import Entry

# The shared fixtures, bound here by name so pytest registers them for this module.
_isolated = work_ledger_projection_helpers._isolated
recorded = work_ledger_projection_helpers.recorded

CORRECTED_BAR = {"kind": "pr_checks", "pr": 42, "repo": "owner/name"}
NOON = 1_767_441_600_000


def _fold(name: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    """*entries* (the board unit's appends, in order) folded by fold *name*."""
    state = projection.initial(name)
    bind = projection._FOLDS[name].bind_slot
    assert bind is not None
    bind(state.state, CONDUCTOR)
    log = [
        Entry(type=WORK_ENTRY_TYPE, seq=n, time=NOON + n * 1000, src="test", data=data)
        for n, data in enumerate(entries, start=1)
    ]
    return projection.projection_of(projection.advance(state, log)).value


async def _item_ruled(verdict: str) -> str:
    """goal, create, bind, the worker's ``done``, then the conductor's *verdict*."""
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "done", "summary": "PR 41 is up", "pr": 41})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "verdict", "item_id": item_id, "verdict": verdict}
    )
    assert status == 200, body
    return item_id


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["fail", "pending", "pass"])
async def test_an_accept_clears_the_verdict_on_the_project_reports_task(recorded, verdict):
    item_id = await _item_ruled(verdict)
    # The conductor corrects the bar (SKILL.md: "or `action=accept` a corrected bar").
    status, body = await _record(
        CONDUCTOR, {"action": "accept", "item_id": item_id, "acceptance": CORRECTED_BAR}
    )
    assert status == 200, body

    stored = wl.read_work_item(CONDUCTOR, item_id)
    assert stored is not None and stored.verdict is None
    board_unit = [data for unit, data in recorded if unit == f"unit:{CONDUCTOR}"]
    assert [data["action"] for data in board_unit][-2:] == ["verdict", "accept"]

    (board_item,) = _fold("work", board_unit)["items"]
    assert board_item["verdict"] is None

    (row,) = _fold("workstreams", board_unit)["items"]
    (task,) = row["tasks"]
    # The Project report's task reads what the store and the Board read.
    assert task["verdict"] is None, f"the report's task still says {task['verdict']!r}"


@pytest.mark.asyncio
async def test_a_verdict_after_the_accept_is_still_the_tasks_verdict(recorded):
    """The fix clears only on ``accept``: the new bar's own verdict lands as before."""
    item_id = await _item_ruled("fail")
    status, body = await _record(
        CONDUCTOR, {"action": "accept", "item_id": item_id, "acceptance": CORRECTED_BAR}
    )
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "verdict", "item_id": item_id, "verdict": "pass"}
    )
    assert status == 200, body
    board_unit = [data for unit, data in recorded if unit == f"unit:{CONDUCTOR}"]
    (row,) = _fold("workstreams", board_unit)["items"]
    (task,) = row["tasks"]
    assert task["verdict"] == "pass"
