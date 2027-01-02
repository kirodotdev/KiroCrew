"""With the runtime fabric on, a person's prompt build takes a free slot where it stands.

Every return to the event loop costs a person 10 to 30 ms while the gateway is busy, so a
build nobody is ahead of takes a slot that is free with no task and no ``await``
(``executors_fabric._free_slot``). All else about a slot holds: whoever started to wait
first is served first, a background build takes its place before a slot
(``test_person_first_admission``), and a cancelled, a timed-out and a failed build give back
what they took, however those fall together.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
from concurrent.futures import Future

import pytest

from kiro_crew import cpu_lane, executors, executors_fabric
from kiro_crew.embed_admission_wait import acquire
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, until_parked

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]

WIDTH = executors_fabric.EMBED_ADMISSION_WIDTH
KEY = "_kirocrew_memory_admission"


def _admission() -> executors.Admission:
    return executors._memory_admission(asyncio.get_running_loop())


def _whole(admission: executors.Admission) -> bool:
    return (admission._value, admission.waiting, admission.holders) == (WIDTH, 0, {})


def _context(priority: StartPriority = StartPriority.FOREGROUND) -> contextvars.Context:
    context = contextvars.copy_context()
    context.run(cpu_lane.set_priority, priority)
    return context


def _person(coro) -> asyncio.Task:
    return asyncio.get_running_loop().create_task(coro, context=_context())


def _at_once(coro):
    """What *coro* returns without once giving the event loop up."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    coro.close()
    raise AssertionError("it went back to the event loop although a slot was free")


async def _reserve() -> executors._AdmissionSlot:
    return await executors.acquire_embed_admission(default_timeout())


class _Pool:
    """An executor whose builds run until the test ends them."""

    def __init__(self) -> None:
        self.builds: list[Future] = []

    def submit(self, *_call) -> Future:
        build: Future = Future()
        build.set_running_or_notify_cancel()
        self.builds.append(build)
        return build


async def _build(pool: _Pool, timeout: float | None = None):
    """An unreserved build: what ``run_in_embed_pool`` does for a channel's message."""
    return await executors._run_admitted(
        lambda: pool, KEY, WIDTH, contextvars.copy_context(), lambda: None, timeout=timeout
    )


async def _full() -> list[object]:
    """Every slot taken; the tokens to give them back with."""
    return [await acquire(_admission(), "held", None) for _ in range(WIDTH)]


async def test_a_person_reserves_a_free_slot_without_a_task_or_a_return_to_the_loop():
    context, tasks = _context(), asyncio.all_tasks()
    slot = context.run(_at_once, _reserve())
    admission = _admission()
    assert asyncio.all_tasks() == tasks
    assert (admission._value, admission.waiting) == (WIDTH - 1, 0)
    assert [who for _since, who in admission.holders.values()] == ["a reserved prompt build"]
    context.run(slot.release)
    assert _whole(admission)


@pytest.mark.parametrize("timeout", [None, 30.0], ids=["unbounded", "bounded"])
async def test_a_persons_unreserved_build_is_submitted_in_its_first_step(timeout):
    pool, tasks = _Pool(), asyncio.all_tasks()
    build = _person(_build(pool, timeout))
    await asyncio.sleep(0)
    assert len(pool.builds) == 1 and asyncio.all_tasks() == tasks | {build}
    assert (_admission()._value, _admission().waiting) == (WIDTH - 1, 0)
    (holder,) = (who for _since, who in _admission().holders.values())
    assert holder == "_build.<locals>.<lambda>"
    pool.builds[0].set_result("built")
    assert await await_until(build, what="the build") == "built"
    await async_wait_until(lambda: _whole(_admission()))


async def test_only_a_background_build_takes_a_place_at_the_person_gate():
    gate = cpu_lane._background_gate()
    person = await await_until(_person(_reserve()), what="the person's slot")
    assert gate.running == 0
    background = asyncio.get_running_loop().create_task(
        _reserve(), context=_context(StartPriority.BACKGROUND)
    )
    slot = await await_until(background, what="the background build's slot")
    assert gate.running == 1
    slot.release()
    person.release()
    assert gate.running == 0 and _whole(_admission())


async def test_a_build_is_admitted_at_the_priority_it_runs_at():
    """Its own context says it, whoever's step submits it."""
    pool, gate = _Pool(), cpu_lane._background_gate()
    its_own = _context(StartPriority.BACKGROUND)
    build = _person(executors._run_admitted(lambda: pool, KEY, WIDTH, its_own, lambda: None))
    await async_wait_until(lambda: pool.builds)
    assert gate.running == 1
    pool.builds[0].set_result(None)
    await await_until(build, what="the build")
    await async_wait_until(lambda: gate.running == 0 and _whole(_admission()))


@pytest.mark.parametrize("reserved", [True, False], ids=["reserved", "unreserved"])
async def test_nobody_takes_a_freed_slot_ahead_of_one_who_started_to_wait(reserved):
    """A person who finds every slot taken is in line from that step on: a slot freed
    before the loop comes round again is theirs, not the next arrival's."""
    loop, admission, held = asyncio.get_running_loop(), _admission(), await _full()
    pools = [_Pool(), _Pool()]

    async def build(pool: _Pool) -> None:
        slot = await _reserve() if reserved else None
        await executors._run_admitted(
            lambda: pool, KEY, WIDTH, contextvars.copy_context(), lambda: None, held=slot
        )

    first = _person(build(pools[0]))
    loop.call_soon(admission.give_back, held.pop())
    second = _person(build(pools[1]))
    await async_wait_until(lambda: pools[0].builds or pools[1].builds)
    assert pools[0].builds and not pools[1].builds
    assert admission.waiting == 1
    pools[0].builds[0].set_result(None)
    await async_wait_until(lambda: pools[1].builds)
    pools[1].builds[0].set_result(None)
    await await_until(asyncio.gather(first, second), what="both builds")
    for token in held:
        admission.give_back(token)
    await async_wait_until(lambda: _whole(admission))


class _Windows:
    """``asyncio`` for ``executors_fabric`` whose ``wait`` runs out when the test says so.

    Built as the standard library's: one future, resolved by an awaited future's end or by
    the timer, whichever comes first. The test is the timer.
    """

    def __init__(self) -> None:
        self.open: list[asyncio.Future[None]] = []

    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    def run_out(self) -> None:
        """End the oldest window, unless what it waited for came first."""
        if not self.open[0].done():
            self.open[0].set_result(None)

    async def wait(self, futures, timeout=None):
        window = asyncio.get_running_loop().create_future()
        self.open.append(window)

        def over(_future: object) -> None:
            if not window.done():
                window.set_result(None)

        for future in futures:
            future.add_done_callback(over)
        try:
            await window
        finally:
            for future in futures:
                future.remove_done_callback(over)
        done = {future for future in futures if future.done()}
        return done, set(futures) - done


def _schedules() -> list[tuple[tuple[str, ...], ...]]:
    """Every way the three events fall into four passes of the loop, each order within a
    pass included."""
    return list(
        dict.fromkeys(
            tuple(tuple(e for e, at in zip(order, passes) if at == n) for n in range(4))
            for order in itertools.permutations(("leave", "free", "arrive"))
            for passes in itertools.product(range(4), repeat=3)
        )
    )


@pytest.mark.parametrize("leaves", ["cancelled", "timed out"])
async def test_a_wait_that_ends_a_slot_that_frees_and_an_arrival_lose_nothing(monkeypatch, leaves):
    """One person in line leaves, one slot frees and one more person comes, in every order:
    the slot goes to one of the two, never past the one in line, and is whole after both."""
    windows = _Windows()
    monkeypatch.setattr("kiro_crew.executors_fabric.asyncio", windows)
    loop, admission, served = asyncio.get_running_loop(), _admission(), set()
    for schedule in _schedules():
        windows.open.clear()
        held, arrived = await _full(), []
        waiter = _person(_reserve())
        await until_parked(admission, interval=0.001)
        happen = {
            "leave": lambda: loop.call_soon(
                waiter.cancel if leaves == "cancelled" else windows.run_out
            ),
            "free": lambda: loop.call_soon(admission.give_back, held.pop()),
            "arrive": lambda: arrived.append(_person(_reserve())),
        }
        for events in schedule:
            for event in events:
                happen[event]()
            await asyncio.sleep(0)
        await asyncio.wait(
            {waiter, arrived[0]}, return_when=asyncio.FIRST_COMPLETED, timeout=default_timeout()
        )
        assert waiter.done(), f"{schedule}: the arrival passed the one in line"
        left = (await asyncio.gather(waiter, return_exceptions=True))[0]
        if isinstance(left, executors._AdmissionSlot):
            served.add("the one in line")
            assert not arrived[0].done(), f"{schedule}: one slot freed and two were served"
            left.release()
        else:
            served.add("the arrival")
            expected = asyncio.CancelledError, executors.EmbedAdmissionTimeout
            assert isinstance(left, expected[leaves == "timed out"]), f"{schedule}: {left!r}"
        (await await_until(arrived[0], what=f"{schedule}: the arrival's slot")).release()
        for token in held:
            admission.give_back(token)
        assert _whole(admission), f"{schedule}: {admission._value} free, {admission.holders}"
    assert served == {"the one in line", "the arrival"}


async def test_a_build_whose_caller_was_cancelled_keeps_its_slot_until_it_ends():
    pool = _Pool()
    build = _person(_build(pool))
    await async_wait_until(lambda: pool.builds)
    build.cancel()
    await asyncio.gather(build, return_exceptions=True)
    assert build.cancelled() and _admission()._value == WIDTH - 1
    pool.builds[0].set_result(None)
    await async_wait_until(lambda: _whole(_admission()))


async def test_a_build_the_pool_refuses_gives_its_slot_back():
    class Refusing(_Pool):
        def submit(self, *_call) -> Future:
            raise RuntimeError("cannot schedule new futures after shutdown")

    with pytest.raises(RuntimeError, match="after shutdown"):
        await await_until(_person(_build(Refusing())), what="the refused build")
    assert _whole(_admission())
