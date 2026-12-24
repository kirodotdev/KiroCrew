"""A dismiss that cannot read the crew-log store says so, and leaves the ask pending.

The dismiss route answers ``409`` ("this ask changed or was answered") only when the
ask really moved on. A board with no live session finds the unit its steer lands in
by listing the board's crew-log units; when that listing cannot be made (the session
root cannot be read), the answer is a retryable ``503``, nothing is written, and the
ask stays on the Board. A work-order file that cannot be read still leaves a listing:
the units are placed by succession, so the dismiss lands.

Runs the real unit lookup (``work_ledger_worker._steer_unit``) on a temp data home
holding one real session unit for the board.
"""

from __future__ import annotations

import shutil

import pytest
from crew_log_type_helpers import minimal_data
from test_crew_board_needs_you_dismiss import _asks, _dismiss, _rows, _state
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures ride along
    CONDUCTOR_A,
    _clean_slots,
    _isolated_home,
    _open_route,
    two_by_two,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.store_paths import crew_log_root
from kiro_crew.dashboard.handlers import work_ledger_board as board
from kiro_crew.dashboard.handlers import work_ledger_worker as worker_routes
from kiro_crew.session_ledger_control import _WORK_UNIT_ORDER_FILE
from kiro_crew.session_ledger_layout import _control_file

BOARD_UNIT = "unit-board-a"
NEWER_BOARD_UNIT = "unit-board-z"


@pytest.fixture(autouse=True)
def _board_unit(_isolated_home):  # noqa: F811 - the home comes first
    """One real session unit for the board, recorded in its work-order file."""
    from kiro_crew import session_ledger

    crew_log_emit.reset_caches()
    handle = CrewLog.create(
        lg.KIND_SESSION, BOARD_UNIT, owner="owner", agent="lead", slot=CONDUCTOR_A
    )
    session_ledger.note_work_unit_recorded(CONDUCTOR_A, BOARD_UNIT)
    yield
    handle.release_ownership()
    crew_log_emit.reset_caches()


def _unreadable_session_root() -> None:
    root = crew_log_root(lg.KIND_SESSION)
    shutil.rmtree(root)
    root.write_text("not a directory", encoding="utf-8")


def _unreadable_work_order() -> None:
    order = _control_file(CONDUCTOR_A, _WORK_UNIT_ORDER_FILE)
    order.unlink()
    order.mkdir()


def _steers(item_id: str) -> list[dict]:
    return [e for e in _rows(item_id)[0]["events"] if e["kind"] == "steer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("break_store", [None, _unreadable_work_order])
async def test_a_board_with_no_live_session_dismisses_into_its_recorded_unit(break_store):
    ids = await two_by_two()
    await _asks()
    if break_store is not None:
        break_store()

    status, body = await _dismiss(ids["item_a"])

    assert status == 200, body
    assert [e["text"] for e in _steers(ids["item_a"])] == [board.DISMISSED_TEXT]


@pytest.mark.asyncio
async def test_an_unreadable_session_root_answers_503_and_the_ask_stays():
    ids = await two_by_two()
    await _asks()
    item_id = ids["item_a"]
    _unreadable_session_root()

    status, body = await _dismiss(item_id)

    assert status == 503, body
    assert body["code"] == "ledger_unreadable"
    assert _steers(item_id) == []
    assert board.with_worker_facts(_rows(item_id), _state(running=False))[0]["awaits_person"]


@pytest.mark.asyncio
async def test_an_unreadable_newer_unit_answers_503_and_the_ask_stays(monkeypatch):
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import store

    ids = await two_by_two()
    await _asks()
    item_id = ids["item_a"]
    newer = CrewLog.create(
        lg.KIND_SESSION,
        NEWER_BOARD_UNIT,
        owner="owner",
        agent="lead",
        slot=CONDUCTOR_A,
    )
    try:
        newer.append(
            "session/opened",
            {
                **minimal_data(lg.KIND_SESSION, "session/opened"),
                "slot": CONDUCTOR_A,
                "resumed": False,
                "previous": {"sid": BOARD_UNIT},
            },
            src="gateway",
        )
        session_ledger.note_work_unit_recorded(CONDUCTOR_A, NEWER_BOARD_UNIT)
        read_header = store._read_header_line

        def unreadable_newer_header(path):
            if path.parent == newer.path.parent:
                raise OSError("header momentarily unreadable")
            return read_header(path)

        monkeypatch.setattr(store, "_read_header_line", unreadable_newer_header)

        status, body = await _dismiss(item_id)

        assert status == 503, body
        assert body["code"] == "ledger_unreadable"
        assert _steers(item_id) == []
        assert board.with_worker_facts(_rows(item_id), _state(running=False))[0]["awaits_person"]
    finally:
        newer.release_ownership()


@pytest.mark.asyncio
async def test_every_steer_caller_is_told_the_store_was_unreadable_not_that_no_unit_exists():
    """The composer steer passes the reason on as ``ledger_error``; the approval answer
    records nothing and does not raise. Both read this one result."""
    ids = await two_by_two()
    _unreadable_session_root()

    landed, why = await worker_routes.record_person_steer_result(
        _state(running=False), CONDUCTOR_A, ids["item_a"], "go"
    )

    assert (landed, why) == ("", worker_routes.STEER_STORE_UNREADABLE)
    assert _steers(ids["item_a"]) == []
