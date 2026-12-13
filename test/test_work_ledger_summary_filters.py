"""A filtered ``summary=true`` read checks the whole board for lost items.

``state``, ``item_id`` and ``since`` narrow the rows a summary counts. Whether an item
the ledger created is missing from the board is a fact about the whole board, so a
filter must neither hide a lost item nor count an item it filtered out as lost.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import pytest
from test_conductor_control_plane import _lifted, _read  # noqa: F401 - autouse fixture
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures ride along
    CONDUCTOR_A,
    _clean_slots,
    _isolated_home,
    _open_route,
)

from kiro_crew import work_ledger as wl

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _one_accepted_one_open() -> tuple[str, str]:
    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    ids = [
        wl.apply_conductor_action(
            CONDUCTOR_A, "create", title=f"item {n}", acceptance={"kind": "human_approval"}
        )["item"].item_id
        for n in range(2)
    ]
    wl.apply_conductor_action(CONDUCTOR_A, "verdict", item_id=ids[0], verdict="pass")
    wl.apply_conductor_action(CONDUCTOR_A, "close", item_id=ids[0], state="accepted")
    return ids[0], ids[1]


def _filters(open_id: str) -> list[dict[str, Any]]:
    late = wl.read_work_item(CONDUCTOR_A, open_id).created_at
    return [
        {"state": "open"},
        {"item_id": open_id},
        {"item_id": "it_00000000"},
        {"since": late},
        {"limit": 1},
    ]


async def _summary(**query: Any) -> dict[str, Any]:
    return (await _read("?" + urlencode({"summary": "true", **query})))["reconcile"]


@pytest.mark.asyncio
async def test_a_filter_does_not_count_the_items_it_hides_as_lost():
    accepted, open_id = _one_accepted_one_open()
    for query in _filters(open_id):
        reconcile = await _summary(**query)
        assert (reconcile["on_board"], reconcile["not_on_board"]) == (2, 0), query
        assert reconcile["balanced"] is True, query
    whole = await _summary()
    assert (whole["on_board"], whole["closed"], whole["open"]) == (2, 1, 1)
    assert (whole["not_on_board"], whole["balanced"]) == (0, True)


@pytest.mark.asyncio
async def test_a_filtered_read_still_says_an_item_is_lost():
    accepted, open_id = _one_accepted_one_open()
    wl.item_path(CONDUCTOR_A, accepted).unlink()
    for query in [*_filters(open_id), {}]:
        reconcile = await _summary(**query)
        assert (reconcile["created_total"], reconcile["on_board"]) == (2, 1), query
        assert (reconcile["not_on_board"], reconcile["balanced"]) == (1, False), query
