"""With the runtime fabric on, a board's reports queue behind each other, not in front of
everything else that takes the board lock, and a worker's own copy is written after it.

One board can have hundreds of workers reporting at once. A ``work_brief`` that queues
behind every waiting report outlasts its client's 30 seconds, and that worker never starts.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_projection_helpers as helpers
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _board, _report, _req

from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_report_turns_fabric as turns
from kiro_crew.testing.wait import async_wait_until, await_until

_isolated = helpers._isolated
recorded = helpers.recorded

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

PROGRESS = {"status": "progress", "summary": "half way"}


def _queued(lock_map: Any) -> int:
    """How many calls hold or wait for *lock_map*'s lock of the board."""
    return lock_map._locks.get(CONDUCTOR, (None, 0))[1]


@pytest.mark.asyncio
async def test_a_call_waits_for_one_report_however_many_are_queued() -> None:
    order: list[str] = []
    first_in, go_on = asyncio.Event(), asyncio.Event()

    def report(name: str) -> Any:
        async def _file() -> Any:
            order.append(name)
            if name == "report 0":
                first_in.set()
                await go_on.wait()

        return turns.in_turn(CONDUCTOR, routes._board_lock, _file)

    async def read() -> None:
        async with routes._board_lock(CONDUCTOR):
            order.append("read")

    calls = [asyncio.ensure_future(report("report 0"))]
    await await_until(first_in, what="the first report's hold")
    calls += [asyncio.ensure_future(report(f"report {n}")) for n in range(1, 6)]
    await async_wait_until(lambda: _queued(turns._TURNS) == 6)
    calls.append(asyncio.ensure_future(read()))
    await async_wait_until(lambda: _queued(routes._BOARD_LOCKS) == 2)
    go_on.set()
    await await_until(asyncio.gather(*calls), what="every call")

    assert order == ["report 0", "read", *(f"report {n}" for n in range(1, 6))]
    assert not turns._TURNS._locks and not routes._BOARD_LOCKS._locks


@pytest.mark.asyncio
async def test_a_batchs_bind_takes_its_turn_behind_the_reports_that_came_first(
    monkeypatch,
) -> None:
    """Binds that went ahead of the queued reports would starve them: each worker whose
    report waits still holds the slot the next worker needs."""
    order: list[str] = []
    first_in, go_on = asyncio.Event(), asyncio.Event()

    async def record(_state: Any, key: str, body: dict[str, Any], **_kw: Any) -> Any:
        async with routes._board_lock(key):  # as the conductor's write takes it
            order.append(f"{body['action']} {body['item_id']}")
        return 200, {}

    def report(name: str) -> Any:
        async def _file() -> Any:
            order.append(name)
            if name == "report 0":
                first_in.set()
                await go_on.wait()

        return turns.in_turn(CONDUCTOR, routes._board_lock, _file)

    monkeypatch.setattr(fabric, "_batch_record", record)
    write, bind = fabric._batch_writers(SimpleNamespace(), CONDUCTOR)
    calls = [asyncio.ensure_future(report("report 0"))]
    await await_until(first_in, what="the first report's hold")
    in_line = [report("report 1"), report("report 2"), bind("it_a", WORKER), report("report 3")]
    for waiting, call in enumerate(in_line, start=2):
        calls.append(asyncio.ensure_future(call))
        await async_wait_until(lambda n=waiting: _queued(turns._TURNS) == n)
    # A failed start's decide is one short write and skips the line, as any other caller.
    calls.append(asyncio.ensure_future(write("decide", {"item_id": "it_b", "decision": "x"})))
    await async_wait_until(lambda: _queued(routes._BOARD_LOCKS) == 2)
    go_on.set()
    answers = await await_until(asyncio.gather(*calls), what="every call")

    first, *rest = order
    assert first == "report 0"
    assert rest == ["decide it_b", "report 1", "report 2", "bind it_a", "report 3"]
    assert answers[3] == ""  # the bind landed
    assert not turns._TURNS._locks and not routes._BOARD_LOCKS._locks


@pytest.mark.asyncio
async def test_the_route_queues_a_report_behind_the_others(recorded) -> None:
    await _board()
    async with turns._TURNS.hold(CONDUCTOR):  # another worker's report has its turn
        waiting = asyncio.ensure_future(_report(WORKER, dict(PROGRESS)))
        await async_wait_until(lambda: waiting.done() or _queued(turns._TURNS) == 2)
        assert not waiting.done()
        brief = asyncio.ensure_future(
            routes.api_work_brief(_req("GET", "/api/work-ledger/brief", sk=WORKER))
        )
        assert (await await_until(brief, what="the brief")).status == 200
        assert not waiting.done()
    status, body = await await_until(waiting, what="the report")
    assert status == 200, body


@pytest.mark.asyncio
async def test_the_workers_own_copy_is_written_once_the_board_is_free(
    recorded, monkeypatch
) -> None:
    await _board()
    held: list[tuple[str, bool]] = []
    real = routes.crew_log_emit.on_work_recorded

    def _seen(unit: str, entry: dict[str, Any]) -> Any:
        held.append((unit, bool(_queued(routes._BOARD_LOCKS))))
        return real(unit, entry)

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", _seen)
    status, body = await _report(WORKER, dict(PROGRESS))

    assert status == 200, body
    assert held == [(f"unit:{CONDUCTOR}", True), (f"unit:{WORKER}", False)]
    assert [entry.get("mirror") for _unit, entry in recorded[-2:]] == [None, True]


@pytest.mark.asyncio
async def test_a_crews_log_cites_the_worker_log_with_the_report_in_it(
    recorded, monkeypatch
) -> None:
    """The citation ends at the worker log's last entry, so the copy is there first."""
    await _board()
    copies_when_cited: list[int] = []
    monkeypatch.setattr(routes, "_crew_store", lambda slot: "crew-x")
    monkeypatch.setattr(
        routes.crew_log_emit,
        "on_crew_report",
        lambda store, data, *, cite_unit: copies_when_cited.append(
            sum(unit == cite_unit for unit, _entry in recorded)
        ),
    )

    status, body = await _report(WORKER, dict(PROGRESS))

    assert status == 200, body
    assert copies_when_cited == [1]
    assert [unit for unit, _entry in recorded].count(f"unit:{WORKER}") == 1


@pytest.mark.asyncio
async def test_a_report_cancelled_after_it_landed_still_writes_the_workers_copy(
    monkeypatch,
) -> None:
    written: list[str] = []
    monkeypatch.setattr(
        turns.crew_log_emit, "on_work_recorded", lambda unit, entry: written.append(unit) or True
    )
    landed = asyncio.Event()

    async def _file() -> Any:
        await turns.file_copy("unit:w", {"mirror": True}, "it_1", cited=False)
        landed.set()
        await asyncio.Event().wait()

    call = asyncio.ensure_future(turns.in_turn(CONDUCTOR, routes._board_lock, _file))
    await await_until(landed, what="the report's hold")
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(call, what="the cancelled report")

    assert written == ["unit:w"]
    assert not turns._TURNS._locks and not routes._BOARD_LOCKS._locks
