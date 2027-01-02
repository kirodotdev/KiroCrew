"""What a gateway that stops in the middle of a settle leaves, and what its next start does.

The route, the store and the crew log are the real ones here, on a temp data home (the
harness of ``test_work_batch_create_fabric``). Each item is in the log before the next one is
written, so a stop leaves one item that the store holds further on than the log, as a stop in
the middle of a verdict sent alone does, however many items the settle has.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    _live_crew_log,
    _restart,
)
from test_work_batch_create_fabric import _Board, _items, _stop_before

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.projection import read_slot_projection
from kiro_crew.dashboard import board_notes_fabric as notes
from kiro_crew.dashboard import worker_closes_fabric as closes
from kiro_crew.dashboard import worker_recovery
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_batch_create_fabric as creates
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.ledger_writes_fabric import report_identity

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DONE = {"status": "done", "summary": "built", "artifacts": {"report": "/w/report.md"}}


class _Settling(_Board):
    """The harness's gateway, whose workers report and whose conductor settles."""

    def done(self, count: int) -> list[str]:
        """*count* items whose workers reported done."""
        self.dispatch(count)
        _restart(self)
        for item in _items():
            self.report(str(item.worker_session_key))
        return [item.item_id for item in _items()]

    def report(self, worker: str) -> None:
        app = web.Application()
        app["state"] = self.state
        request = make_mocked_request("POST", "/", app=app, headers={"X-Session-Key": worker})
        request["internal_auth"] = True
        request.json = AsyncMock(return_value=dict(DONE))  # type: ignore[method-assign]
        reply = asyncio.run(routes.api_work_report(request))
        crew_log_emit.flush()
        assert reply.status == 200, json.loads(reply.text or "{}")

    def settle(self, verdicts: dict[str, str]) -> dict[str, Any]:
        rows = []
        for item_id, verdict in verdicts.items():
            item = wl.read_work_item(CONDUCTOR, item_id)
            assert item is not None
            row = {"item_id": item_id, "verdict": verdict, "acceptance": item.acceptance}
            fails = {"fails": item.fails + 1} if verdict == "fail" else {}
            rows.append({**row, **fails, "judged_report": report_identity(item.to_dict())})
        return self.call("/api/work-ledger/record", {"action": "settle", "items": rows})


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch, _live_crew_log: None) -> _Settling:  # noqa: F811
    made = _Settling(monkeypatch)
    made.goal()
    return made


def _stored() -> dict[str, tuple[Any, ...]]:
    return {item.item_id: (item.state, item.verdict, item.fails) for item in _items()}


def _logged() -> dict[str, tuple[Any, ...]]:
    """The same, as the board reads from its crew log."""
    items = read_slot_projection(CONDUCTOR, "work").value["items"]
    return {item["item_id"]: (item["state"], item["verdict"], item["fails"]) for item in items}


@pytest.mark.parametrize("at", range(4))
@pytest.mark.parametrize("write", ["_write", "on_work_recorded_together"])
def test_a_stop_leaves_at_most_one_item_ahead_of_the_log(board, write, at):
    """Wherever it comes: what was written before that item is in both, and the next settle
    goes on from there."""
    ids = board.done(5)
    verdicts = dict(zip(ids, ["pass", "fail", "pass", "pass", "pass"]))
    before = _stored()
    with _stop_before(fabric if write == "on_work_recorded_together" else routes, write, at):
        board.settle(verdicts)
    stored, logged = _stored(), _logged()
    written = [i for i in ids if stored[i] != before[i]]
    ahead = [i for i in ids if stored[i] != logged[i]]
    assert written == ids[: len(written)] and ahead in ([], written[-1:])
    rest = {i: verdicts[i] for i in ids if i not in written}
    assert board.settle(rest)["refused"] == []
    assert [i for i in rest if _stored()[i] != _logged()[i]] == []


@pytest.mark.parametrize("fault", ["the log takes nothing", "the write breaks off"])
def test_a_row_the_log_does_not_take_is_undone_before_the_next_is_written(
    board, monkeypatch, fault
):
    """So however many rows fail, a stop finds one of them in the store at most."""
    ids, real = board.done(3), routes._write
    before, seen = _stored(), []

    def write(*args: Any, **kw: Any) -> Any:
        seen.append(_stored() == before)
        result = real(*args, **kw)
        if fault == "the write breaks off":
            raise RuntimeError("its own fault")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(routes, "_write", write)
        patch.setattr(fabric, "on_work_recorded_together", lambda *_a, **_kw: False)
        refused = board.settle(dict.fromkeys(ids, "fail"))["refused"]
    assert seen == [True] * 3
    assert [(row["item_id"], row["code"]) for row in refused] == [
        (i, "crew_log_unrecorded") for i in ids
    ]
    assert _stored() == _logged() == before
    assert board.settle(dict.fromkeys(ids, "pass"))["refused"] == []


def test_a_boards_unreadable_file_does_not_hide_the_other_boards(monkeypatch):
    def read(key: str) -> list[str]:
        if key == "chat-1":
            raise OSError("eio")
        return [f"an item of {key}"]

    monkeypatch.setattr(notes, "read", read)
    assert notes.of_boards(["chat-1", "chat-2"]) == {"chat-2": ["an item of chat-2"]}


@pytest.mark.parametrize("fails", [0, 1])
def test_a_step_of_the_start_that_fails_keeps_nothing_else_back(board, monkeypatch, caplog, fails):
    steps = [closes, creates]
    ran: list[Any] = []

    def resume_of(step: Any) -> Any:
        async def resume(_state: Any) -> None:
            ran.append(step)
            if step is steps[fails]:
                raise RuntimeError("its own fault")

        return resume

    async def no_further(_state: Any) -> None:
        raise RuntimeError("the start goes no further here")

    for step in steps:
        monkeypatch.setattr(step, "resume", resume_of(step))
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_resume_all._memory_preparation_settled", no_further
    )
    with caplog.at_level(logging.WARNING):
        asyncio.run(worker_recovery.resume_after_start(board.state))
    assert ran == steps and f"{steps[fails].__name__}.resume failed" in caplog.text
    assert "memory preparation failed" in caplog.text  # the step after them was reached
