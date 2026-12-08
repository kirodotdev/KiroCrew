"""A sub-conductor's project report must not grow a board out of its own report mirrors.

A Bot that conducts a sub-board is also a WORKER on its parent's board. When it files
``work_report`` on the parent's item, the report route writes the board's copy into the
parent's log and a ``mirror`` copy into the reporting Bot's OWN log (``api_work_report``).
The ``mirror`` field's declaration (``crew_log/entry_types_ledgers.py``) says the board
folds skip it, and the ``work`` and ``worktree`` folds do. These tests drive the real
crew-log writer on a temp data home and read the ``workstreams`` fold (the project
report) for the sub-conductor's slot, which folds that same log.

They count boards and tasks, never time, so they behave the same on Windows.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import work_relay
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

LEAD = "chat-mirror-lead"
SUB = "chat-mirror-sub"
LEAD_UNIT = "u-mirror-lead"
SUB_UNIT = "u-mirror-sub"


@pytest.fixture(autouse=True)
def _live_crew_log(tmp_path):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        patch.setenv("KIROCREW_CREW_LOG", "1")
        crew_log_emit.reset_caches()
        crew_log_eager.stop_for_tests()
        crew_log.forget_slot_folds()
        work_relay.forget_for_tests()
        # SUB is bound under LEAD, so SUB's own board records are relayed up as in a fleet.
        patch.setattr(work_relay, "_bound_board", lambda slot: LEAD if slot == SUB else "")
        yield patch
        crew_log_emit.flush()
        crew_log_eager.stop_for_tests()
        crew_log.forget_slot_folds()
        work_relay.forget_for_tests()
        crew_log_emit.reset_caches()


def _unit(unit: str, slot: str) -> None:
    CrewLog.create(lg.KIND_SESSION, unit, owner="owner", agent="lead", slot=slot)


def _settle() -> None:
    crew_log_emit.flush()
    assert crew_log_eager.drain(timeout=FALLBACK_TIMEOUT_SECS)
    crew_log_emit.flush()
    assert crew_log_eager.drain(timeout=FALLBACK_TIMEOUT_SECS)


def _record(unit: str, **fields: Any) -> None:
    assert crew_log_emit.on_work_recorded(unit, dict(fields), timeout=FALLBACK_TIMEOUT_SECS) is True
    _settle()


def _fleet(reports: int, status: str = "progress") -> None:
    """LEAD's board with one item bound to SUB; SUB conducts its own board with one
    item; SUB then reports *reports* times on LEAD's item, as the report route writes
    it: the board's copy in LEAD's log, the mirror in SUB's own log."""
    _unit(LEAD_UNIT, LEAD)
    lead = {"slot": LEAD, "actor": "conductor", "by": LEAD, "generation": "g-lead"}
    _record(LEAD_UNIT, **lead, action="goal", goal="ship the release", round=1)
    _record(LEAD_UNIT, **lead, action="create", item_id="it_lead", title="run the sub-board")
    _record(LEAD_UNIT, **lead, action="bind", item_id="it_lead", worker_session_key=SUB)

    _unit(SUB_UNIT, SUB)
    sub = {"slot": SUB, "actor": "conductor", "by": SUB, "generation": "g-sub"}
    _record(
        SUB_UNIT,
        **sub,
        action="goal",
        goal="the sub-goal",
        round=1,
        depth=1,
        parent_item="it_lead",
    )
    _record(SUB_UNIT, **sub, action="create", item_id="it_sub", title="sub task")

    for n in range(reports):
        report = {
            "slot": LEAD,
            "actor": "worker",
            "by": SUB,
            "action": "report",
            "item_id": "it_lead",
            "generation": "g-lead",
            "status": status,
            "summary": f"sub-board report {n}",
            "event": f"sub-board report {n}",
            "event_kind": "report",
        }
        _record(LEAD_UNIT, **report, board_copy=True)
        _record(SUB_UNIT, **report, mirror=True)


def _report(slot: str) -> dict[str, Any]:
    return crew_log.read_slot_projection(slot, "workstreams").value


def test_the_sub_conductors_report_lists_only_its_own_board() -> None:
    _fleet(reports=1)
    boards = _report(SUB)["items"]
    assert [board["goal"] for board in boards] == ["the sub-goal"]


def test_the_sub_conductors_report_counts_only_its_own_tasks() -> None:
    _fleet(reports=3)
    tasks = [task["item_id"] for board in _report(SUB)["items"] for task in board["tasks"]]
    assert tasks == ["it_sub"]


def test_the_report_mirror_adds_no_events_to_the_sub_conductors_report() -> None:
    _fleet(reports=3, status="question")
    value = _report(SUB)
    seen = sum(task["events_seen"] for board in value["items"] for task in board["tasks"])
    assert seen == 0
    assert sum(board["open"] for board in value["items"]) == 1


def test_the_lead_still_reads_the_report_and_the_nested_board() -> None:
    """The parent's report is unchanged: it shows its own task with the report, and the
    sub-board relayed up under it."""
    _fleet(reports=2)
    value = _report(LEAD)
    goals = sorted(board["goal"] for board in value["items"])
    assert goals == ["ship the release", "the sub-goal"]
    [lead] = [b for b in value["items"] if b["goal"] == "ship the release"]
    [task] = lead["tasks"]
    assert task["item_id"] == "it_lead"
    assert task["status"] == "progress"
