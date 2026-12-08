"""The ``workstreams`` caps keep the work a reader opened the page for.

Both caps bound the fold's state: tasks per board and boards per fold. What they must
not do is decide WHICH tasks and boards survive by first sight. A conductor's board
lives for its slot's whole life and creates far more items than the task cap over it,
and a team lead's log collects a sub-board per dispatched conductor. Keeping the first
ones seen keeps the oldest, finished work and refuses everything running now, so the
project report reads "In flight 0" and "Needs you 0" while workers run and wait.

Each test drives real work records through the registered fold, the way a reader's
bind does, and asserts on the rendered value the page draws.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.crew_log import projection
from kiro_crew.crew_log.entry_types import WORK_ENTRY_TYPE
from kiro_crew.crew_log.schema import Entry

CONDUCTOR = "chat-1-lead"
TASKS = projection.WORKSTREAMS_TASK_LIMIT
BOARDS = projection.WORKSTREAMS_BOARD_LIMIT

#: 2026-01-03T12:00:00Z; each record below is one minute after the last.
NOON = 1_767_441_600_000
MINUTE = 60_000


class _Log:
    """A slot's log as the fold reads it: entries in order, one minute apart."""

    def __init__(self) -> None:
        self.entries: list[Entry] = []

    def add(self, etype: str, data: dict[str, Any]) -> None:
        seq = len(self.entries) + 1
        self.entries.append(
            Entry(type=etype, seq=seq, time=NOON + seq * MINUTE, src="test", data=data)
        )

    def work(self, action: str, slot: str = CONDUCTOR, **data: Any) -> None:
        self.add(WORK_ENTRY_TYPE, {"action": action, "slot": slot, **data})


def _advance(entries: list[Entry]) -> Any:
    checkpoint = projection.initial("workstreams")
    bind = projection._FOLDS["workstreams"].bind_slot
    assert bind is not None
    bind(checkpoint.state, CONDUCTOR)
    return projection.advance(checkpoint, entries)


def _value(entries: list[Entry]) -> dict[str, Any]:
    return projection.projection_of(_advance(entries)).value


def _board_log(items: int, still_open: int = 3) -> _Log:
    """One board that created *items* tasks, every one bound to its own worker,
    reported and accepted, except the newest *still_open*. The newest one is
    asked to the person and not yet answered."""
    log = _Log()
    log.add("session/opened", {"slot": CONDUCTOR})
    log.work("goal", goal="the queue", round=1)
    for index in range(items):
        item_id = f"it_{index}"
        log.work("create", item_id=item_id, title=f"task {index}", round=1)
        log.work("bind", item_id=item_id, worker_session_key=f"chat-w{index}-worker")
        log.work("report", actor="worker", item_id=item_id, status="done", reason="done")
        if index < items - still_open:
            log.work("close", item_id=item_id, state="accepted")
    log.work("ask", item_id=f"it_{items - 1}", ask={"what": "which one?"})
    return log


@pytest.mark.parametrize("items", [TASKS + 1, TASKS + 20, 5 * TASKS])
def test_a_board_past_the_task_cap_keeps_its_running_tasks(items: int) -> None:
    value = _value(_board_log(items).entries)
    (board,) = value["items"]
    titles = {task["title"] for task in board["tasks"]}
    running = {f"task {index}" for index in range(items - 3, items)}
    assert running <= titles, (
        f"{items} tasks: {len(running & titles)} of 3 running tasks shown; "
        f"the board kept {sorted(titles)[:3]}..."
    )
    assert board["open"] == 3, f"{items} tasks: board open {board['open']}, want 3"
    assert board["needs_you"] == 1, f"{items} tasks: needs_you {board['needs_you']}, want 1"
    assert len(board["tasks"]) == TASKS
    assert board["tasks_omitted"] == items - TASKS, (
        f"{items} tasks: tasks_omitted {board['tasks_omitted']} counts entries, "
        f"want {items - TASKS} tasks"
    )


@pytest.mark.parametrize("extra", [5, 20 * TASKS])
def test_a_late_entry_for_a_task_let_go_does_not_come_back_untitled(extra: int) -> None:
    """Both while the let-go id is remembered and long after it has left that
    bounded memory: a late report is not an opener, so it makes no room."""
    log = _board_log(TASKS + extra)
    # A worker's late word on the oldest task, long after it was accepted.
    log.work("report", actor="worker", item_id="it_0", status="done", reason="again")
    value = _value(log.entries)
    (board,) = value["items"]
    assert all(task["title"] for task in board["tasks"]), "an untitled row came back"
    assert "it_0" not in {task["item_id"] for task in board["tasks"]}
    assert board["tasks_omitted"] == extra


def test_the_task_caps_state_stays_bounded() -> None:
    """Letting go must not trade the refused tasks for an unbounded memory of them:
    past ten caps of creates, the only rows that still grow are the board's hourly
    buckets, which have their own window."""
    rows = projection._FOLDS["workstreams"].count_rows
    assert rows is not None
    smaller = _advance(_board_log(10 * TASKS).entries).state
    larger = _advance(_board_log(20 * TASKS).entries).state
    board = larger["boards"][CONDUCTOR]
    assert len(board["items"]) == TASKS
    assert len(board["order"]) == TASKS
    hours = len(board["series"]) - len(smaller["boards"][CONDUCTOR]["series"])
    assert (
        rows(larger) - rows(smaller) == hours
    ), "the fold's rows grew with the board's lifetime creates"


def _lead_log(sub_boards: int, still_running: int = 2, awaited: int = 0) -> _Log:
    """A lead whose own board dispatched *sub_boards* conductors, one item each,
    every sub-board relayed into the lead's log. All finished except the newest
    *still_running*; the oldest *awaited* sub-boards finished their own item while
    the lead's task for them stays open."""
    log = _Log()
    log.add("session/opened", {"slot": CONDUCTOR})
    log.work("goal", goal="the lead", round=1)
    for index in range(sub_boards):
        sub = f"chat-s{index}-conductor"
        log.work("create", item_id=f"lead_{index}", title=f"branch {index}", round=1)
        log.work("bind", item_id=f"lead_{index}", worker_session_key=sub)
        log.work("goal", slot=sub, goal=f"sub {index}", round=1, generation=f"g{index}")
        log.work("create", slot=sub, generation=f"g{index}", item_id="it_1", title="step")
        if index < sub_boards - still_running:
            log.work("close", slot=sub, generation=f"g{index}", item_id="it_1", state="accepted")
            if index >= awaited:
                log.work("close", item_id=f"lead_{index}", state="accepted")
    return log


@pytest.mark.parametrize("sub_boards", [BOARDS, BOARDS + 8, BOARDS + 27])
def test_a_lead_past_the_board_cap_keeps_its_running_sub_boards(sub_boards: int) -> None:
    value = _value(_lead_log(sub_boards).entries)
    goals = {board["goal"] for board in value["items"]}
    running = {f"sub {index}" for index in range(sub_boards - 2, sub_boards)}
    assert "the lead" in goals, "the subject's own board was let go"
    assert (
        running <= goals
    ), f"{sub_boards + 1} boards: {len(running & goals)} of 2 running sub-boards shown"
    assert len(value["items"]) == BOARDS
    want = sub_boards + 1 - BOARDS
    assert (
        value["omitted"] == want
    ), f"{sub_boards + 1} boards: omitted {value['omitted']} counts entries, want {want} boards"


def test_a_sub_board_its_lead_still_waits_on_is_not_let_go() -> None:
    """Its own item is closed, but the lead's task for it is open: it may start a new
    round, and that round's task must show."""
    log = _lead_log(BOARDS + 8, awaited=1)
    sub = "chat-s0-conductor"
    log.work("goal", slot=sub, goal="sub 0", round=2, generation="g0")
    log.work("create", slot=sub, generation="g0", item_id="it_2", title="next step")
    value = _value(log.entries)
    (resumed,) = [board for board in value["items"] if board["goal"] == "sub 0"]
    assert "next step" in {task["title"] for task in resumed["tasks"]}
    assert resumed["open"] == 1
    assert value["omitted"] == BOARDS + 8 + 1 - BOARDS


def test_a_new_sub_board_shows_when_every_finished_one_is_still_awaited() -> None:
    """Every sub-board finished its own item while the lead still waits on each, so
    the only boards to let go are awaited ones: the newest running one still shows,
    and an awaited one let go comes back on its next round, each counted once."""
    log = _lead_log(BOARDS - 1, still_running=0, awaited=BOARDS - 1)
    log.work("create", item_id="lead_new", title="branch new", round=1)
    log.work("bind", item_id="lead_new", worker_session_key="chat-snew-conductor")
    log.work("goal", slot="chat-snew-conductor", goal="sub new", round=1, generation="gn")
    log.work("create", slot="chat-snew-conductor", generation="gn", item_id="it_1", title="step")
    value = _value(log.entries)
    assert "sub new" in {board["goal"] for board in value["items"]}
    assert value["omitted"] == 1
    log.work("goal", slot="chat-s0-conductor", goal="sub 0", round=2, generation="g0")
    log.work("create", slot="chat-s0-conductor", generation="g0", item_id="it_2", title="again")
    value = _value(log.entries)
    goals = {board["goal"] for board in value["items"]}
    assert {"sub new", "sub 0"} <= goals
    assert len(value["items"]) == BOARDS
    assert value["omitted"] == 1


@pytest.mark.parametrize("extra", [8, 20 * BOARDS])
def test_a_late_entry_for_a_board_let_go_does_not_come_back_goalless(extra: int) -> None:
    log = _lead_log(BOARDS + extra)
    log.work("report", slot="chat-s0-conductor", generation="g0", actor="worker", item_id="it_1")
    value = _value(log.entries)
    assert all(board["goal"] for board in value["items"]), "a goalless board came back"
    assert value["omitted"] == extra + 1


def test_the_board_caps_state_stays_bounded() -> None:
    state = _advance(_lead_log(BOARDS + 27).entries).state
    assert len(state["boards"]) == BOARDS
    assert len(state["order"]) == BOARDS


def test_the_task_cap_keeps_the_task_a_held_sub_board_hangs_under() -> None:
    """The lead's oldest closed task is the parent of a sub-board the fold still
    holds. Letting that task go would draw the sub-board as a top-level board, so a
    closed task bound to no held board goes first."""
    log = _lead_log(1, still_running=0)
    for index in range(TASKS + 5):
        item_id = f"plain_{index}"
        log.work("create", item_id=item_id, title=f"plain {index}", round=1)
        log.work("bind", item_id=item_id, worker_session_key=f"chat-p{index}-worker")
        log.work("close", item_id=item_id, state="accepted")
    value = _value(log.entries)
    lead = next(board for board in value["items"] if board["goal"] == "the lead")
    (sub,) = [board for board in value["items"] if board["goal"] == "sub 0"]
    assert sub["parent"] is not None, "the held sub-board lost its parent task"
    assert "branch 0" in {task["title"] for task in lead["tasks"]}
    assert lead["tasks_omitted"] == 1 + TASKS + 5 - TASKS


def test_a_sub_board_let_go_comes_back_when_its_lead_binds_it_again() -> None:
    """Nobody awaited the sub-board when it was let go. The lead then opens a new
    task for the same conductor, so its next round is awaited and must show."""
    log = _lead_log(BOARDS + 8)
    sub = "chat-s0-conductor"
    log.work("create", item_id="lead_again", title="branch again", round=2)
    log.work("bind", item_id="lead_again", worker_session_key=sub)
    log.work("create", slot=sub, generation="g0", item_id="it_2", title="next step")
    value = _value(log.entries)
    (resumed,) = [board for board in value["items"] if board["goal"] == "sub 0"]
    assert "next step" in {task["title"] for task in resumed["tasks"]}
    assert resumed["parent"] is not None
    assert resumed["parent"]["title"] == "branch again", "it hangs under its closed task"
    assert value["omitted"] == BOARDS + 8 + 1 - BOARDS


def test_a_board_that_comes_back_keeps_its_goal_and_counts_its_earlier_tasks() -> None:
    """An awaited board let go comes back on a ``create`` that carries no goal. It
    still reads its goal, and the task it held before it left is counted, not lost."""
    log = _lead_log(BOARDS - 1, still_running=0, awaited=BOARDS - 1)
    log.work("create", item_id="lead_new", title="branch new", round=1)
    log.work("bind", item_id="lead_new", worker_session_key="chat-snew-conductor")
    log.work("goal", slot="chat-snew-conductor", goal="sub new", round=1, generation="gn")
    log.work("create", slot="chat-snew-conductor", generation="gn", item_id="it_1", title="step")
    log.work("create", slot="chat-s0-conductor", generation="g0", item_id="it_2", title="again")
    # A late word on the task it held before it left does not come back untitled.
    log.work("report", slot="chat-s0-conductor", generation="g0", actor="worker", item_id="it_1")
    value = _value(log.entries)
    (resumed,) = [board for board in value["items"] if board["goal"] == "sub 0"]
    assert [task["title"] for task in resumed["tasks"]] == ["again"]
    assert resumed["tasks_omitted"] == 1
    assert value["omitted"] == 1


def test_a_board_that_comes_back_drops_a_late_word_on_a_task_its_own_cap_let_go() -> None:
    """The board ran past its task cap before it was let go, so its oldest tasks had
    already left it. A late word on one of those, after it comes back, is dropped:
    it is counted in ``tasks_omitted`` already."""
    log = _Log()
    log.add("session/opened", {"slot": CONDUCTOR})
    log.work("goal", goal="the lead", round=1)
    for index in range(BOARDS - 1):
        sub = f"chat-s{index}-conductor"
        log.work("create", item_id=f"lead_{index}", title=f"branch {index}", round=1)
        log.work("bind", item_id=f"lead_{index}", worker_session_key=sub)
        log.work("goal", slot=sub, goal=f"sub {index}", round=1, generation=f"g{index}")
        steps = TASKS + 5 if index == 0 else 1
        for step in range(steps):
            item = {"slot": sub, "generation": f"g{index}", "item_id": f"it_{step}"}
            log.work("create", title=f"step {step}", **item)
            log.work("close", state="accepted", **item)
    log.work("create", item_id="lead_new", title="branch new", round=1)
    log.work("bind", item_id="lead_new", worker_session_key="chat-snew-conductor")
    log.work("goal", slot="chat-snew-conductor", goal="sub new", round=1, generation="gn")
    log.work("create", slot="chat-snew-conductor", generation="gn", item_id="it_1", title="step")
    log.work("create", slot="chat-s0-conductor", generation="g0", item_id="again", title="again")
    log.work("report", slot="chat-s0-conductor", generation="g0", actor="worker", item_id="it_0")
    value = _value(log.entries)
    (resumed,) = [board for board in value["items"] if board["goal"] == "sub 0"]
    assert [task["title"] for task in resumed["tasks"]] == ["again"]
    assert resumed["tasks_omitted"] == TASKS + 5
    assert value["omitted"] == 1


def test_a_sub_boards_own_open_task_bound_to_itself_does_not_cut_its_parent_link() -> None:
    """The lead's task for the sub-board is closed, and the sub-board has an open
    task bound to its own slot. A self-bind is no parent, so the lead's task still is."""
    sub = "chat-s0-conductor"
    log = _Log()
    log.add("session/opened", {"slot": CONDUCTOR})
    log.work("goal", goal="the lead", round=1)
    log.work("create", item_id="lead_0", title="branch 0", round=1)
    log.work("bind", item_id="lead_0", worker_session_key=sub)
    log.work("close", item_id="lead_0", state="accepted")
    log.work("goal", slot=sub, goal="sub 0", round=1)
    log.work("create", slot=sub, item_id="it_1", title="its own worker", round=1)
    log.work("bind", slot=sub, item_id="it_1", worker_session_key=sub)
    value = _value(log.entries)
    (child,) = [board for board in value["items"] if board["goal"] == "sub 0"]
    assert child["parent"] is not None, "the self-bind replaced the lead's task"
    assert child["parent"]["item_id"] == "lead_0"


def test_a_refused_board_that_comes_back_keeps_the_tasks_it_opened_while_out() -> None:
    """Eleven sub-boards run, so the cap has no finished board to let go and a new
    awaited sub-board is refused with the tasks it opens. Once a held board finishes,
    the refused one comes back: the tasks it opened while out show with their titles
    and state, and a question asked on one still needs the person."""
    sub = "chat-sx-conductor"
    held = {"slot": sub, "generation": "gx"}
    log = _lead_log(BOARDS - 1, still_running=BOARDS - 1)
    log.work("create", item_id="lead_x", title="branch x", round=1)
    log.work("bind", item_id="lead_x", worker_session_key=sub)
    log.work("goal", goal="sub x", round=1, **held)
    log.work("create", item_id="A", title="task A", event_kind="created", **held)
    log.work("report", actor="worker", item_id="A", event_kind="report", **held)
    log.work("create", item_id="C", title="task C", **held)
    log.work("close", item_id="C", state="accepted", **held)
    assert "sub x" not in {board["goal"] for board in _value(log.entries)["items"]}
    log.work("close", slot="chat-s0-conductor", generation="g0", item_id="it_1", state="accepted")
    log.work("create", item_id="B", title="task B", **held)
    log.work("report", actor="worker", item_id="A", status="question", reason="which?", **held)
    log.work("ask", item_id="A", ask={"what": "which one?"}, **held)
    value = _value(log.entries)
    (back,) = [board for board in value["items"] if board["goal"] == "sub x"]
    states = {task["title"]: task["state"] for task in back["tasks"]}
    assert states == {"task A": "open", "task C": "accepted", "task B": "open"}
    assert back["open"] == 2
    assert back["needs_you"] == 1
    assert back["tasks_omitted"] == 0
    (task_a,) = [task for task in back["tasks"] if task["title"] == "task A"]
    assert task_a["events_seen"] == 2, "events while the board was out went uncounted"
