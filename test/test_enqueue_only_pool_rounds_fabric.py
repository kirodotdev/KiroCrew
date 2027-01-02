"""In a gateway that rests, one pool worker takes the calls of its polls one after another.

The real pool and the real event loop. A task becomes one of the clock's loops by asking it
for its pause, as those loops do.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from kiro_crew import (
    cpu_lane,
    enqueue_only_pool_fabric,
    gateway_rest_fabric,
    poll_clock_fabric,
)
from kiro_crew.enqueue_only_pool_fabric import GatedEnqueueOnlyThreadPoolExecutor
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, finished

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), pytest.mark.asyncio]


@pytest_asyncio.fixture
async def pool(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """The default pool of a gateway that rests, whose rounds end only with their calls."""
    monkeypatch.setattr(enqueue_only_pool_fabric, "_ROUND_SECS", FALLBACK_TIMEOUT_SECS)
    made = GatedEnqueueOnlyThreadPoolExecutor(
        max_workers=8, thread_name_prefix="t-round", gate=cpu_lane.ThreadGate()
    )
    asyncio.get_running_loop().set_default_executor(made)
    state = SimpleNamespace(_ws_clients=[], _sse_queues=[], channel_manager=None)
    poll_clock_fabric.watch(state)  # type: ignore[arg-type]
    yield made
    made.shutdown(wait=True)


def _look(call: Callable[[], Any], *, marked: bool = False) -> asyncio.Task[Any]:
    """One of the clock's loops hands *call* to a worker, once the event loop runs.

    *marked*: a turn started that loop, so its task carries the turn's class.
    """

    async def look() -> Any:
        if marked:
            cpu_lane.set_priority(StartPriority.BACKGROUND)
        poll_clock_fabric.next_look(5.0)
        return await asyncio.to_thread(call)

    return asyncio.ensure_future(look())


class _Blocking:
    """A call that runs until :attr:`release`."""

    def __init__(self) -> None:
        self.runs = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> str:
        self.runs.set()
        assert self.release.wait(default_timeout()), "never released"
        return "released"

    async def taken(self) -> None:
        """Let the looks hand over their calls, and hold the loop until this one runs."""
        await asyncio.sleep(0)
        assert self.runs.wait(default_timeout()), "no worker took the call"


async def test_one_worker_takes_the_calls_of_a_tick_and_hands_back_once(
    pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop, home = asyncio.get_running_loop(), threading.get_ident()
    handed: list[int] = []
    taken: list[tuple[int, int]] = []
    call_soon_threadsafe = loop.call_soon_threadsafe

    def noted(callback: Any, *args: Any, **kwargs: Any) -> Any:
        if threading.get_ident() != home:
            handed.append(threading.get_ident())
        return call_soon_threadsafe(callback, *args, **kwargs)

    def call(n: int) -> int:
        taken.append((n, threading.get_ident()))
        return n

    monkeypatch.setattr(loop, "call_soon_threadsafe", noted)
    first = _Blocking()  # the others are in the round before its worker could run out of calls
    looks = [_look(first), *(_look(lambda n=n: call(n)) for n in range(6))]
    await first.taken()
    first.release.set()
    assert await finished(asyncio.gather(*looks), "the looks") == ["released", *range(6)]
    assert [n for n, _worker in taken] == list(range(6))
    assert {worker for _n, worker in taken} == set(handed) and len(handed) == 1
    assert pool._round._late.cancelled(), "its timer wakes the loop once more for nothing"


async def test_a_loop_that_a_turn_started_waits_in_the_round_too(pool) -> None:
    first = _Blocking()
    looks = [_look(first), _look(lambda: "own"), _look(lambda: "a turn's", marked=True)]
    await first.taken()
    assert len(pool._round.calls) == 2, "a call has a worker of its own"
    first.release.set()
    assert await finished(asyncio.gather(*looks), "the looks") == ["released", "own", "a turn's"]


async def test_the_next_tick_gets_a_round_of_its_own(pool) -> None:
    assert await finished(_look(lambda: "first"), "the first tick") == "first"
    assert await finished(_look(lambda: "second"), "the second tick") == "second"


async def test_a_call_that_fails_fails_its_own_caller_only(pool) -> None:
    def fails() -> None:
        raise LookupError("mine")

    looks = [_look(lambda: 1), _look(fails), _look(lambda: 3)]
    first, second, third = await finished(
        asyncio.gather(*looks, return_exceptions=True), "the looks"
    )
    assert (first, third) == (1, 3) and isinstance(second, LookupError)


async def test_a_call_whose_caller_gave_up_is_not_run(pool) -> None:
    ran: list[str] = []
    first = _Blocking()
    _look(first)
    gone, last = _look(lambda: ran.append("gone")), _look(lambda: ran.append("last"))
    await first.taken()
    gone.cancel()
    await asyncio.sleep(0)
    first.release.set()
    await finished(last, "the last look")
    assert gone.cancelled() and ran == ["last"]


async def test_a_call_that_blocks_keeps_the_others_for_the_rounds_time_only(
    pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(enqueue_only_pool_fabric, "_ROUND_SECS", 0.0)
    ahead, blocks = _look(lambda: "ahead"), _Blocking()
    blocked = _look(blocks)
    behind = [_look(lambda n=n: n) for n in range(3)]
    await blocks.taken()  # the round's time is over the next time the loop runs
    answers = await finished(asyncio.gather(ahead, *behind), "the others")
    assert answers == ["ahead", 0, 1, 2] and not blocked.done()
    blocks.release.set()
    assert await finished(blocked, "the call that blocks") == "released"


async def test_a_call_that_never_ends_holds_up_no_later_tick(
    pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file on a disk that is gone: its look keeps one worker, and the others look as ever."""
    monkeypatch.setattr(enqueue_only_pool_fabric, "_ROUND_SECS", 0.0)
    hangs = _Blocking()
    hung = _look(hangs)
    await hangs.taken()
    for tick in range(3):
        assert await finished(_look(lambda n=tick: n), f"a look {tick + 1} ticks later") == tick
    assert not hung.done()
    hangs.release.set()
    assert await finished(hung, "the call that hung") == "released"


async def test_nobody_else_waits_for_a_round(pool) -> None:
    """A page's call and one from another thread are answered while a round is held up."""
    first = _Blocking()
    blocked = _look(first)
    await first.taken()
    assert await finished(asyncio.to_thread(lambda: "a page's"), "a page's call") == "a page's"
    from_a_thread = asyncio.to_thread(lambda: pool.submit(lambda: "x").result(default_timeout()))
    assert await finished(from_a_thread, "a thread's call") == "x"
    first.release.set()
    await finished(blocked, "the round")


async def test_at_work_each_call_has_a_worker_of_its_own(pool) -> None:
    gateway_rest_fabric._gateway.state._ws_clients.append(object())  # type: ignore[union-attr]
    both = threading.Barrier(2, timeout=default_timeout())
    looks = asyncio.gather(_look(both.wait), _look(both.wait))
    assert sorted(await finished(looks, "two calls that meet")) == [0, 1]


@pytest.mark.parametrize("round_secs", [FALLBACK_TIMEOUT_SECS, 0.0], ids=["in-time", "parted"])
async def test_a_stop_of_the_pool_still_runs_what_waits_in_a_round(
    pool, monkeypatch: pytest.MonkeyPatch, round_secs: float
) -> None:
    monkeypatch.setattr(enqueue_only_pool_fabric, "_ROUND_SECS", round_secs)
    first = _Blocking()
    looks = asyncio.gather(_look(first), _look(lambda: "waited"))
    await first.taken()
    pool.shutdown(wait=False)
    await asyncio.sleep(0)
    first.release.set()
    assert await finished(looks, "the round") == ["released", "waited"]


async def test_a_stop_that_cancels_drops_what_waits_in_a_round(pool) -> None:
    ran: list[str] = []
    first = _Blocking()
    blocked, waits = _look(first), _look(lambda: ran.append("waits"))
    await first.taken()
    pool.shutdown(wait=False, cancel_futures=True)
    first.release.set()
    assert await finished(blocked, "the running call") == "released"
    with pytest.raises(asyncio.CancelledError):
        await finished(waits, "the dropped call")
    assert ran == []
