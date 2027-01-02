"""``kiro_crew.start_lane``: the steps of marked session starts take turns.

Which starts are marked, and until when: a sub-agent's here, a turn's and a worker's in
``test_start_lane_turns.py``.

A step is held open by the test itself, so an order is proven by who was waiting when it
ended and never by a sleep. Every wait ends at the lost-run bound.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future

import pytest
from subagent_stop_reason_helpers import _manager, _mock_sessions, _single_turn, _spawn_and_wait

from kiro_crew import start_lane
from kiro_crew.start_lane import StartLanePool, started, starting
from kiro_crew.testing.wait import async_wait_until, default_timeout


@pytest.fixture(autouse=True)
def _a_busy_gateway_whose_line_only_the_test_looks_at(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    for bound in ("TURN_SECS", "WAIT_SECS", "LOOK_SECS"):
        _floor_monkeypatch.setattr(start_lane, bound, 3600.0)  # flake-ok: never elapses
    # As much CPU time as time passed: no moment without a thread at work.
    _floor_monkeypatch.setattr(start_lane, "_cpu_time", start_lane.time.monotonic)


@pytest.fixture
def pool() -> Iterator[StartLanePool]:
    pool = StartLanePool(max_workers=2, thread_name_prefix="t-lane")
    yield pool
    pool.shutdown(wait=True)


class _Held:
    """A step at work until :meth:`end`."""

    def __init__(self, submit: Callable[..., Future[None]]) -> None:
        self._go = threading.Event()
        self.began = threading.Event()
        self.step = submit(self._run)

    def _run(self) -> None:
        self.began.set()
        assert self._go.wait(default_timeout())

    def end(self) -> None:
        self._go.set()
        self.step.result(default_timeout())


def _going() -> bool:
    start = start_lane._START.get()
    return start is not None and start.going


async def _answer(step: Future[int]) -> int:
    return await asyncio.wait_for(asyncio.wrap_future(step), default_timeout())


@pytest.mark.asyncio
async def test_steps_run_one_at_a_time_in_the_order_they_came(pool: StartLanePool) -> None:
    ran: list[str] = []
    inside: list[str] = []
    crowded: list[list[str]] = []

    def step(name: str) -> None:
        inside.append(name)
        if len(inside) > 1:
            crowded.append(list(inside))
        ran.append(name)
        inside.remove(name)

    with starting():
        held = _Held(pool.submit)
        steps = [pool.submit(step, name) for name in ("first", "second", "third", "fourth")]
        assert ran == []
        held.end()
        for waiting in steps:
            await asyncio.wait_for(asyncio.wrap_future(waiting), default_timeout())
    assert ran == ["first", "second", "third", "fourth"]
    assert crowded == []
    assert pool._turns == {}


@pytest.mark.asyncio
async def test_a_line_of_waiting_steps_leaves_the_workers_to_other_calls(
    pool: StartLanePool,
) -> None:
    """More steps wait than the pool has workers; a person's call still gets one at once."""
    with starting():
        held = _Held(pool.submit)
        waiting = [pool.submit(int, str(n)) for n in range(8)]
    try:
        assert await _answer(pool.submit(int, "41")) == 41
        assert not any(step.done() for step in waiting)
    finally:
        held.end()
    assert [await _answer(step) for step in waiting] == list(range(8))


def _look(pool: StartLanePool) -> None:
    pool._look(asyncio.get_running_loop())


@pytest.mark.asyncio
async def test_more_steps_run_at_once_only_while_the_gateway_has_cpu_time_to_spare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Steps that wait for a slow disk would else wait for each other as well."""
    pool = StartLanePool(max_workers=3, thread_name_prefix="t-lane")
    busy, used = start_lane._cpu_time, []
    with starting():
        steps = [_Held(pool.submit) for _ in range(6)]
    try:
        for cpu in (lambda: 0.0, lambda: 0.0, busy, busy):
            monkeypatch.setattr(start_lane, "_cpu_time", cpu)
            pool._looked = (start_lane.time.monotonic() - 1.0, 0.0 if cpu is not busy else -1e9)
            _look(pool)
            used.append(pool._width)
        assert used == [2, 3, 1, 1], "twice as many up to the workers, then half as many"
        assert list(pool._turns) == [held.step for held in steps[:3]]
        steps[0].end()
        steps[1].end()
        # The line is back to one at a time. A step's result is out before its turn ends.
        await async_wait_until(lambda: list(pool._turns) == [steps[2].step])
    finally:
        for held in steps:
            held._go.set()
        pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_the_lane_gets_narrower_with_nobody_in_the_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Steps that waited for a slow disk left it wide, and the next ones all find a free
    turn: they would else compute all at once until more come than the lane is wide."""
    pool = StartLanePool(max_workers=3, thread_name_prefix="t-lane")
    with starting():
        steps = [_Held(pool.submit), _Held(pool.submit)]
        pool._width = 3
        steps.append(_Held(pool.submit))
    try:
        for cpu, width in ((0.0, 3), (1e9, 1)):
            assert not pool._line and pool._looked is not None
            pool._looked = (start_lane.time.monotonic() - 1.0, 0.0)
            monkeypatch.setattr(start_lane, "_cpu_time", lambda cpu=cpu: cpu)
            _look(pool)
            assert pool._width == width
        with starting():
            steps.append(_Held(pool.submit))
        assert [call[0] for call in pool._line] == [steps[-1].step]
    finally:
        for held in steps:
            held._go.set()
        pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_a_wave_starts_from_one_step_at_a_time(pool: StartLanePool) -> None:
    """However wide the steps of the wave before it were let run."""
    with starting():
        first, second = _Held(pool.submit), _Held(pool.submit)
    pool._width = 2
    first.end()
    second.end()
    await async_wait_until(lambda: not pool._turns)
    _look(pool)  # the one that was due
    assert pool._looked is None
    with starting():
        first, second = _Held(pool.submit), _Held(pool.submit)
    try:
        assert [call[0] for call in pool._line] == [second.step]
    finally:
        first.end()
        second.end()


@pytest.mark.asyncio
async def test_a_wait_in_the_line_is_no_wait_for_a_worker(
    pool: StartLanePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pool warns of a call no worker took for a second: a reason to widen the pool."""
    waits: list[float] = []
    monkeypatch.setattr(
        pool._slow_waits, "note", lambda _fn, queued, began, _ended: waits.append(began - queued)
    )
    with starting():
        first = _Held(pool.submit)
        behind = pool.submit(int, "2")
    step, *call, joined = pool._line[0]
    pool._line[0] = (step, *call, joined - 1800.0)
    first.end()
    assert await _answer(behind) == 2
    await async_wait_until(lambda: len(waits) == 2)
    assert max(waits) < 900.0


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", ["LOOK_SECS", "TURN_SECS", "WAIT_SECS"])
async def test_a_step_inside_another_one_passes_the_one_that_waits_for_it(
    pool: StartLanePool, monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    """With CPU time to spare, and without: then its own wait or the other's turn ends."""
    monkeypatch.setattr(start_lane, "LOOK_SECS", 0.0)
    if bound == "LOOK_SECS":
        monkeypatch.setattr(start_lane, "_cpu_time", lambda: 0.0)
    else:
        monkeypatch.setattr(start_lane, bound, 0.0)
    with starting():
        outer = _Held(pool.submit)
        inner = pool.submit(int, "2")
    try:
        assert await _answer(inner) == 2
        assert not outer.step.done()
    finally:
        outer.end()


@pytest.mark.asyncio
async def test_the_end_of_a_step_that_gave_up_its_turn_does_not_move_the_line(
    pool: StartLanePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    with starting():
        slow = _Held(pool.submit)
        beside = _Held(pool.submit)
        behind = pool.submit(int, "3")
    try:
        await async_wait_until(slow.began.is_set)
        with monkeypatch.context() as old:
            old.setattr(start_lane, "TURN_SECS", 0.0)
            _look(pool)
        await async_wait_until(beside.began.is_set)
        slow.end()
        assert list(pool._turns) == [beside.step]
        assert not behind.done()
    finally:
        slow.end()
        beside.end()
    assert await _answer(behind) == 3


@pytest.mark.asyncio
async def test_a_step_without_a_worker_keeps_its_turn(
    pool: StartLanePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step behind it would wait for the same worker, so the order stays."""
    others = [_Held(pool.submit) for _ in range(2)]
    with starting():
        first = pool.submit(int, "1")
        second = pool.submit(int, "2")
    try:
        monkeypatch.setattr(start_lane, "TURN_SECS", 0.0)
        _look(pool)
        assert list(pool._turns) == [first]
        assert [call[0] for call in pool._line] == [second]
    finally:
        for other in others:
            other.end()
    assert [await _answer(first), await _answer(second)] == [1, 2]


@pytest.mark.asyncio
async def test_a_step_that_raises_or_is_called_off_ends_its_turn(pool: StartLanePool) -> None:
    with starting():
        held = _Held(pool.submit)
        failed = pool.submit(int, "no number")
        called_off = pool.submit(int, "4")
        following = pool.submit(int, "5")
        assert called_off.cancel()
        held.end()
        with pytest.raises(ValueError):
            await _answer(failed)
        assert await _answer(following) == 5
    assert pool._turns == {}


@pytest.mark.asyncio
async def test_a_turn_called_off_before_a_worker_took_it_moves_the_line(
    pool: StartLanePool,
) -> None:
    others = [_Held(pool.submit) for _ in range(2)]
    with starting():
        first = pool.submit(int, "1")
        second = pool.submit(int, "2")
    assert first.cancel()
    assert list(pool._turns) == [second]
    for other in others:
        other.end()
    assert await _answer(second) == 2


@pytest.mark.asyncio
async def test_only_a_start_that_is_going_takes_turns(pool: StartLanePool) -> None:
    with starting():
        held = _Held(pool.submit)
    try:
        assert await _answer(pool.submit(int, "1")) == 1, "nothing starts here"
        with starting():
            waiting = pool.submit(int, "2")
            started()
            assert await _answer(pool.submit(int, "3")) == 3, "its prompt is out"
        with starting():
            left_running = contextvars.copy_context()
        call = left_running.run(pool.submit, int, "4")
        assert await _answer(call) == 4, "the start it came from is over"
        with starting():
            off_loop = contextvars.copy_context()
            answer = await asyncio.to_thread(off_loop.run, pool.submit, int, "5")
            assert await _answer(answer) == 5, "only the loop can look at the line"
        assert not waiting.done()
    finally:
        held.end()
    assert await _answer(waiting) == 2
    started()  # outside a start it says nothing


@pytest.mark.asyncio
async def test_a_shutdown_runs_the_line_and_takes_no_more(pool: StartLanePool) -> None:
    with starting():
        held = _Held(pool.submit)
        waiting = [pool.submit(int, str(n)) for n in range(3)]
        pool.shutdown(wait=False)
        with pytest.raises(RuntimeError, match="after shutdown"):
            pool.submit(int, "9")
    held.end()
    assert [await _answer(step) for step in waiting] == [0, 1, 2]


@pytest.mark.asyncio
async def test_a_shutdown_that_cancels_calls_the_line_off(pool: StartLanePool) -> None:
    with starting():
        held = _Held(pool.submit)
        waiting = [pool.submit(int, str(n)) for n in range(3)]
    await async_wait_until(held.began.is_set)
    pool.shutdown(wait=False, cancel_futures=True)
    held.end()
    assert all(step.cancelled() for step in waiting)


@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
@pytest.mark.asyncio
async def test_a_helper_takes_turns_from_its_start_until_its_prompt_goes_out() -> None:
    going: dict[str, bool] = {}
    answer, _calls = _single_turn("end_turn")

    def stream(message: str, *args, **kwargs):
        going["prompt"] = _going()
        return answer(message, *args, **kwargs)

    sessions = _mock_sessions(stream)
    open_session = sessions.get_or_create

    async def get_or_create(*args, **kwargs):
        going["session"] = _going()
        return await open_session(*args, **kwargs)

    sessions.get_or_create = get_or_create
    info = await _spawn_and_wait(_manager(sessions))
    assert info.done and not info.error, info.error
    assert going == {"session": True, "prompt": False}
    assert start_lane._START.get() is None
