"""The ``workstreams`` spender cap keeps the spend of the workers the report still shows.

``_workstreams_bill`` keeps one spend row per worker slot, up to
``WORKSTREAMS_SPENDER_LIMIT``. A conductor binds a new worker per task, so over a
board's life the fold meets more workers than the cap. A task bound after the map is
full must still read the credits its worker billed, the rows of tasks the fold still
holds must stay, and the map must stay bounded.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.crew_log import projection
from kiro_crew.crew_log.entry_types import WORK_ENTRY_TYPE
from kiro_crew.crew_log.projection_workstreams import (
    WORKSTREAMS_BOARD_LIMIT,
    WORKSTREAMS_SPENDER_LIMIT,
    WORKSTREAMS_TASK_LIMIT,
)
from kiro_crew.crew_log.schema import Entry

LEAD = "chat-1-lead"
SUB = "chat-9-sub-board"

NOON = 1_767_441_600_000
MINUTE = 60_000


class _Log:
    def __init__(self) -> None:
        self.entries: list[Entry] = []

    def add(self, etype: str, data: dict[str, Any]) -> None:
        seq = len(self.entries) + 1
        self.entries.append(
            Entry(type=etype, seq=seq, time=NOON + seq * MINUTE, src="t", data=data)
        )

    def work(self, action: str, slot: str = LEAD, **data: Any) -> None:
        self.add(WORK_ENTRY_TYPE, {"action": action, "slot": slot, "actor": "conductor", **data})

    def task(self, item_id: str, worker: str, *, slot: str = LEAD, close: bool = True) -> None:
        relay = {"relay": f"{slot}:{item_id}"} if slot != LEAD else {}
        self.work("create", slot=slot, item_id=item_id, title=item_id, **relay)
        self.work("bind", slot=slot, item_id=item_id, worker_session_key=worker, **relay)
        self.add(
            "work/charged",
            {"slot": LEAD, "by": worker, "closer": f"{worker}:1", "credits": 1.0},
        )
        if close:
            self.work("close", slot=slot, item_id=item_id, state="abandoned", **relay)


def _state(log: _Log) -> projection.Checkpoint:
    state = projection.initial("workstreams")
    bind = projection._FOLDS["workstreams"].bind_slot
    assert bind is not None
    bind(state.state, LEAD)
    return projection.advance(state, log.entries)


def _fold(log: _Log) -> dict[str, Any]:
    return projection.projection_of(_state(log)).value


def _board(value: dict[str, Any], goal: str) -> dict[str, Any]:
    [row] = [row for row in value["items"] if row["goal"] == goal]
    return row


def _task(board: dict[str, Any], title: str) -> dict[str, Any]:
    [row] = [row for row in board["tasks"] if row["title"] == title]
    return row


def _sub_board_then_churn(churn: int) -> _Log:
    """A sub-board opened early, then *churn* finished lead tasks, then a sub task."""
    log = _Log()
    log.add("session/opened", {"slot": LEAD})
    log.work("goal", goal="lead")
    log.work("goal", slot=SUB, goal="sub", relay="sub:goal")
    for index in range(churn):
        log.task(f"it_{index:04d}", f"chat-w-{index:04d}")
    log.task("it_sub", "chat-w-sub", slot=SUB, close=False)
    return log


def test_a_task_bound_below_the_cap_is_costed() -> None:
    """Control: fewer distinct workers than the cap, so nothing is dropped."""
    value = _fold(_sub_board_then_churn(WORKSTREAMS_SPENDER_LIMIT - 2))
    row = _task(_board(value, "sub"), "it_sub")
    assert (row["credits"], row["credits_reported"]) == (1.0, True)
    assert value["spenders_omitted"] == 0


def test_a_task_bound_after_the_cap_is_still_costed() -> None:
    """The sub-board's task bills 1 credit after the map met the cap's worth of others."""
    for churn in (WORKSTREAMS_SPENDER_LIMIT, WORKSTREAMS_SPENDER_LIMIT + 200):
        value = _fold(_sub_board_then_churn(churn))
        sub = _board(value, "sub")
        row = _task(sub, "it_sub")
        assert (row["credits"], row["credits_reported"]) == (1.0, True), churn
        assert (sub["credits"], sub["credits_reported"]) == (1.0, True), churn


def test_the_lead_tasks_still_drawn_keep_their_cost() -> None:
    """Making room never drops the row of a task the fold still holds.

    The lead board holds its first tasks, whose workers are the OLDEST rows, so a cap
    that dropped the oldest row whatever it was would strip their cost.
    """
    value = _fold(_sub_board_then_churn(WORKSTREAMS_SPENDER_LIMIT + 200))
    lead = _board(value, "lead")
    assert lead["tasks"]
    assert all(t["credits"] == 1.0 and t["credits_reported"] for t in lead["tasks"])


def test_the_spend_map_stays_bounded() -> None:
    """The cap still bounds the state, and every worker past it is counted."""
    churn = WORKSTREAMS_SPENDER_LIMIT + 200
    folded = _state(_sub_board_then_churn(churn)).state
    workers = churn + 1
    assert len(folded["spend"]) == WORKSTREAMS_SPENDER_LIMIT
    assert folded["spenders_omitted"] == workers - WORKSTREAMS_SPENDER_LIMIT


def test_a_map_of_bound_rows_refuses_the_new_worker() -> None:
    """Every row bound to a held task leaves nothing to drop: the new one is refused."""
    log = _Log()
    log.add("session/opened", {"slot": LEAD})
    log.work("goal", goal="lead")
    slots = [LEAD] + [f"chat-9-sub-{n:02d}" for n in range(1, WORKSTREAMS_BOARD_LIMIT)]
    for slot in slots[1:]:
        log.work("goal", slot=slot, goal=slot, relay=f"{slot}:goal")
    for slot in slots:
        for index in range(WORKSTREAMS_TASK_LIMIT):
            log.task(f"it_{index:02d}", f"{slot}-w-{index:02d}", slot=slot, close=False)
    log.add("work/charged", {"slot": LEAD, "by": "chat-w-late", "closer": "late:1", "credits": 1.0})
    folded = _state(log).state
    assert len(projection._workstreams_bound_tasks(folded)) == WORKSTREAMS_SPENDER_LIMIT
    assert len(folded["spend"]) == WORKSTREAMS_SPENDER_LIMIT
    assert "chat-w-late" not in folded["spend"]
    assert folded["spenders_omitted"] == 1
