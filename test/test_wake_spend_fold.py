# SPDX-License-Identifier: Apache-2.0
"""What the workers of each of the owner's wakes used, kept by the ``workstreams`` fold.

The gateway stamps a work item with the ref of the wake it is for; the stamp goes to the
worker's binding, from there onto each ``work/charged`` copy, and the fold adds by ref.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_work_board_own_units import (  # noqa: F401 -- the autouse fixture registers by import
    LEAD,
    LEAD_UNIT,
    WORKER,
    WORKER_UNIT,
    _live_crew_log,
    _settle,
    _state,
    _unit,
)
from test_workstreams_fold import _entry

from kiro_crew import work_ledger
from kiro_crew.crew_log import emit, projection
from kiro_crew.crew_log.emit_runtime import _write as emit_write
from kiro_crew.crew_log.projection_workstreams import WORKSTREAMS_WAKE_LIMIT
from kiro_crew.dashboard.handlers.member_goals import wake_spend, work_spend

BAR = {"kind": "human_approval"}


class Board:
    """The entries of one Bot's own log, folded on demand."""

    def __init__(self, generation: str = "g1") -> None:
        self.generation = generation
        self.entries: list[Any] = [_entry("session/opened", {"slot": LEAD})]
        self.closers = 0

    def work(self, action: str, item: str, ref: str = "", **more: Any) -> None:
        data = {"slot": LEAD, "action": action, "item_id": item, "generation": self.generation}
        self.entries.append(
            _entry("work/recorded", {**data, **({"wake_ref": ref} if ref else {}), **more})
        )

    def charge(self, ref: str = "", credits: float | None = None, closer: str = "") -> None:
        self.closers += 1
        data: dict[str, Any] = {"slot": LEAD, "by": WORKER, "source": "turn"}
        data["closer"] = closer or f"u:{self.closers}"
        if ref:
            data["wake_ref"] = ref
        if credits is not None:
            data["credits"] = credits
        self.entries.append(_entry("work/charged", data))

    def state(self) -> dict[str, Any]:
        start = projection.initial("workstreams")
        bind = projection._FOLDS["workstreams"].bind_slot
        assert bind is not None
        bind(start.state, LEAD)
        return projection.advance(start, self.entries).state

    def spend(self, *running: str) -> dict[str, Any]:
        return wake_spend(self.state(), running)


def _row(ref: str, credits: float | None, unreported: int = 0, open_items: int = 0) -> dict:
    row: dict[str, Any] = {"wake_ref": ref}
    if credits is not None:
        row["credits"] = credits
    return {**row, "unreported": unreported, "open_items": open_items, "running": False}


def test_two_wakes_at_once_are_added_apart() -> None:
    board = Board()
    board.work("create", "it_1", "a")
    board.work("create", "it_2", "b")
    board.charge("a", 1.5)
    board.charge("b", 2.0)
    board.charge("a", 0.25)
    assert board.spend("b") == {
        "wakes": [_row("a", 1.75, open_items=1), {**_row("b", 2.0, open_items=1), "running": True}],
        "wakes_omitted": 0,
    }


def test_a_figure_nobody_reported_is_left_out_and_counted() -> None:
    board = Board()
    board.work("create", "it_1", "a")
    assert board.spend()["wakes"] == [_row("a", None, open_items=1)]
    board.charge("a")
    assert board.spend()["wakes"] == [_row("a", None, unreported=1, open_items=1)]
    board.charge("a", 2.0)
    assert board.spend()["wakes"] == [_row("a", 2.0, unreported=1, open_items=1)]


def test_one_charge_copied_twice_is_added_once() -> None:
    board = Board()
    board.charge("", 1.0, closer="u:9")
    board.work("create", "it_1", "a")
    board.charge("a", 1.5, closer="u:1")
    board.charge("a", 1.5, closer="u:1")
    assert board.spend()["wakes"] == [_row("a", 1.5, open_items=1)]
    assert board.spend()["no_wake_credits"] == 1.0


def test_work_for_no_wake_has_no_row() -> None:
    board = Board()
    board.work("create", "it_1")
    assert board.spend() == {"wakes": [], "wakes_omitted": 0}
    board.charge("", 3.0)
    assert board.spend() == {"wakes": [], "wakes_omitted": 0, "no_wake_credits": 3.0}


def test_a_wake_keeps_its_figure_when_the_board_lets_its_task_go() -> None:
    """The total falls at the 41st task; the wake's own figure does not."""
    board = Board()
    for index in range(projection.WORKSTREAMS_TASK_LIMIT + 1):
        item = f"it_{index}"
        board.work("create", item, "a" if index == 0 else "b", title=item)
        board.entries.append(
            _entry(
                "work/recorded",
                {"slot": LEAD, "action": "bind", "item_id": item, "worker_session_key": WORKER},
            )
        )
        if index == 0:
            board.charge("a", 100.0)
        board.work("close", item, "a" if index == 0 else "b", state="accepted")
    assert board.spend()["wakes"][1] == _row("a", 100.0)


def test_closing_and_a_second_item_keep_the_open_count() -> None:
    board = Board()
    board.work("create", "it_1", "a")
    board.work("create", "it_2", "a")
    board.work("close", "it_1", "a", state="accepted")
    assert board.spend()["wakes"][0]["open_items"] == 1
    board.work("close", "it_2", "a", state="abandoned")
    assert board.spend()["wakes"][0]["open_items"] == 0


def test_a_close_that_lost_its_ref_still_closes_the_item() -> None:
    """A gateway from before the wakes rewrites an item without the ref it does not know."""
    board = Board()
    board.work("create", "it_1", "a")
    board.work("create", "it_2", "a")
    board.work("close", "it_1", state="accepted")
    assert board.spend()["wakes"] == [_row("a", None, open_items=1)]


def test_a_new_board_leaves_no_item_of_the_old_one_open() -> None:
    board = Board()
    board.work("create", "it_1", "a")
    board.charge("a", 1.0)
    board.generation = "g2"
    board.work("create", "it_2", "b")
    rows = {row["wake_ref"]: row["open_items"] for row in board.spend()["wakes"]}
    assert rows == {"a": 0, "b": 1}


def test_an_item_of_a_nested_board_is_not_counted_open() -> None:
    board = Board()
    board.work("create", "it_1", "a")
    board.work("create", "it_9", "a", slot=WORKER)
    assert board.spend()["wakes"][0]["open_items"] == 1


def test_over_the_limit_the_oldest_ref_with_nothing_open_goes_and_its_credits_stay() -> None:
    board = Board()
    board.work("create", "it_open", "open")
    board.charge("open", 7.0)
    for index in range(WORKSTREAMS_WAKE_LIMIT + 1):
        board.work("create", f"it_{index}", f"r{index}")
        board.charge(f"r{index}", 1.0)
        board.work("close", f"it_{index}", f"r{index}", state="accepted")
    spend = board.spend()
    refs = [row["wake_ref"] for row in spend["wakes"]]
    assert len(refs) == WORKSTREAMS_WAKE_LIMIT
    assert refs[-1] == "open" and "r0" not in refs and "r1" not in refs
    assert spend["wakes_omitted"] == 2 and spend["no_wake_credits"] == 2.0
    # Nothing is lost: what the rows hold and what they do not is the whole.
    total = sum(row["credits"] for row in spend["wakes"]) + spend["no_wake_credits"]
    assert total == 7.0 + WORKSTREAMS_WAKE_LIMIT + 1
    # A late charge of a ref let go is not lost, and brings no row back.
    board.charge("r0", 0.5)
    assert board.spend()["no_wake_credits"] == 2.5
    # Nor does the close of an item on a worker's own board, which no row counts as open.
    board.work("close", "it_sub", "r0", slot=WORKER, state="accepted")
    assert board.spend()["wakes_omitted"] == 2
    assert "r0" not in [row["wake_ref"] for row in board.spend()["wakes"]]
    # A new item for it starts a row from nothing.
    board.work("create", "it_again", "r0")
    first = board.spend()["wakes"][0]
    assert first == _row("r0", None, open_items=1)


def test_refs_with_open_items_are_kept_past_the_limit() -> None:
    board = Board()
    for index in range(WORKSTREAMS_WAKE_LIMIT + 5):
        board.work("create", f"it_{index}", f"r{index}")
    spend = board.spend()
    assert len(spend["wakes"]) == WORKSTREAMS_WAKE_LIMIT + 5
    assert spend["wakes_omitted"] == 0


def test_the_limit_is_made_up_for_once_the_open_items_close() -> None:
    board = Board()
    extra = 5
    for index in range(WORKSTREAMS_WAKE_LIMIT + extra):
        board.work("create", f"it_{index}", f"r{index}")
    for index in range(WORKSTREAMS_WAKE_LIMIT + extra):
        board.work("close", f"it_{index}", f"r{index}", state="accepted")
    assert len(board.spend()["wakes"]) == WORKSTREAMS_WAKE_LIMIT


def test_no_page_reads_a_wake_from_the_rendered_fold() -> None:
    """The render is what every dashboard caller's pages are minted from."""
    board = Board()
    board.work("create", "it_1", "secret-ref")
    board.charge("secret-ref", 1.0)
    start = projection.initial("workstreams")
    projection._FOLDS["workstreams"].bind_slot(start.state, LEAD)
    value = projection.projection_of(projection.advance(start, board.entries)).value
    assert "secret-ref" not in repr(value)
    assert work_spend(value)["status"] in ("reported", "not_reported")


# ── the stamp: store, binding, relay ─────────────────────────────────────────


def _item(board: str, ref: str = "") -> str:
    work_ledger.ensure_conductor(board)
    made = work_ledger.apply_conductor_action(
        board, "create", title="t", acceptance=BAR, wake_ref=ref
    )
    return made["item"].item_id


def _bind(board: str, item: str, worker: str) -> None:
    work_ledger.apply_conductor_action(board, "bind", item_id=item, worker_session_key=worker)


def test_the_stamp_reaches_the_worker_and_what_it_hands_on() -> None:
    item = _item(LEAD, "a")
    _bind(LEAD, item, WORKER)
    assert work_ledger.read_binding_wake(WORKER) == "a"
    # A worker with a board of its own: its item is for the same wake, with no ref named.
    _bind(WORKER, _item(WORKER), "chat-sub")
    assert work_ledger.read_binding_wake("chat-sub") == "a"
    # The next item the worker takes, for no wake, takes the ref off.
    work_ledger.apply_conductor_action(LEAD, "close", item_id=item, state="abandoned")
    _bind(LEAD, _item(LEAD), WORKER)
    assert work_ledger.read_binding_wake(WORKER) == ""


@pytest.mark.parametrize("credits", [2.5, None])
def test_a_workers_closer_is_added_to_its_wake(credits: float | None) -> None:
    """Through the real writer: the closer in the worker's log, its copy in the Bot's."""
    _unit(LEAD_UNIT, LEAD)
    _unit(WORKER_UNIT, WORKER)
    item = _item(LEAD, "a")
    _bind(LEAD, item, WORKER)
    record = {"slot": LEAD, "actor": "conductor", "by": LEAD, "action": "create"}
    assert emit.on_work_recorded(
        LEAD_UNIT,
        {**record, "item_id": item, "title": "t", "acceptance": BAR, "wake_ref": "a"},
    )
    data = {"turn": 1, "stop_reason": "end_turn", "depth": 0, "duration_ms": 0}
    emit_write(WORKER_UNIT, "turn/started", {"turn": 1, "actor": "user", "depth": 0})
    emit_write(
        WORKER_UNIT,
        "turn/completed",
        {**data, **({"credits": credits} if credits is not None else {})},
    )
    _settle()
    [row] = wake_spend(_state("workstreams"), ())["wakes"]
    assert row == _row("a", credits, unreported=0 if credits else 1, open_items=1)
