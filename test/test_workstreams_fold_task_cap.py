"""The ``workstreams`` fold at its task cap: a full board keeps its newest tasks.

A conductor Bot creates far more items over its life than ``WORKSTREAMS_TASK_LIMIT``,
while the store holds fewer OPEN items than that. These tests pin that a full board
lets its oldest closed task go for a new one, counts each task it lets go once, and
keeps the closed task a held sub-board hangs under.
"""

from __future__ import annotations

from test_workstreams_fold import CONDUCTOR, WORKER_A, _board, _fold, _opened, _work

from kiro_crew.crew_log import projection
from kiro_crew.crew_log.schema import Entry


def test_a_full_board_shows_its_newest_tasks_and_counts_each_one_let_go_once() -> None:
    """Sixty tasks, the newest three still running and the newest one asked.

    Keeping the first forty would show only finished work, with nothing open and
    nothing waiting on the person, and counting every entry of each task past the
    cap would put several times the real number in ``tasks_omitted``. A late report
    for a task already let go must not bring it back as a row.
    """
    limit = projection.WORKSTREAMS_TASK_LIMIT
    total = limit + 20
    entries: list[Entry] = [_opened(CONDUCTOR), _work("goal", goal="long run", round=1)]
    for index in range(total):
        item_id = f"it_{index}"
        entries += [
            _work("create", item_id=item_id, title=f"task {index}", round=1),
            _work("bind", item_id=item_id, worker_session_key=f"chat-{index + 10}-worker"),
            _work("report", actor="worker", item_id=item_id, status="progress"),
        ]
        if index < total - 3:
            entries.append(_work("close", item_id=item_id, state="accepted"))
    entries += [
        _work("report", actor="worker", item_id=f"it_{total - 1}", status="question"),
        _work("ask", item_id=f"it_{total - 1}", ask={"what": "?"}),
        _work("report", actor="worker", item_id="it_0", status="done"),
    ]
    board = _board(_fold(entries), "long run")
    titles = [task["title"] for task in board["tasks"]]
    assert titles == [f"task {index}" for index in range(20, total)]
    assert board["open"] == 3
    assert board["needs_you"] == 1
    assert board["tasks_omitted"] == 20


def test_the_task_cap_keeps_the_closed_task_a_held_sub_board_hangs_under() -> None:
    """The lead's oldest closed task is the one its sub-conductor was bound to.

    That sub-board finds its parent through the bind on that task, so letting it go
    would move the sub-board to the top level. A closed task no held board hangs
    under goes first.
    """
    entries: list[Entry] = [
        _opened(CONDUCTOR),
        _work("goal", goal="the epic", round=1),
        _work("create", item_id="it_lead", title="the lead task", round=1),
        _work("bind", item_id="it_lead", worker_session_key=WORKER_A),
        _work("goal", slot=WORKER_A, goal="the sub board", round=1),
        _work("close", item_id="it_lead", state="accepted"),
    ]
    for index in range(projection.WORKSTREAMS_TASK_LIMIT):
        entries += [
            _work("create", item_id=f"it_{index}", title=f"task {index}", round=1),
            _work("close", item_id=f"it_{index}", state="accepted"),
        ]
    value = _fold(entries)
    epic = _board(value, "the epic")
    assert _board(value, "the sub board")["parent"] == {
        "board": epic["id"],
        "item_id": "it_lead",
        "title": "the lead task",
    }
    assert "task 0" not in [task["title"] for task in epic["tasks"]]
    assert epic["tasks_omitted"] == 1
