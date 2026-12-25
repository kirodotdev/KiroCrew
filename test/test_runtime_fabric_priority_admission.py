"""The on embed admission is main's ``Admission`` served person first (``executors_fabric``).

Main's ``embed_admission_wait.acquire`` reads ``workers``, ``waiting`` and ``holders`` and a
slot is given back with ``give_back``; with the runtime fabric on the per-loop admission is
:class:`~kiro_crew.executors_fabric.PriorityAdmission`, which must keep all four and still
serve a person's build before background ones and count its releases.
"""

from __future__ import annotations

import asyncio
import contextvars

import pytest

from kiro_crew import cpu_lane, executors
from kiro_crew.embed_admission_wait import Admission, acquire
from kiro_crew.executors_fabric import PriorityAdmission
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


async def _take(admission, priority: StartPriority, order: list[str], name: str) -> object:
    cpu_lane.set_priority(priority)
    token = await acquire(admission, name, None)
    order.append(name)
    return token


@pytest.mark.asyncio
async def test_the_on_admission_is_mains_admission_served_person_first():
    admission = PriorityAdmission(2)
    assert isinstance(admission, Admission)
    assert (admission.workers, admission.waiting, admission.holders) == (2, 0, {})
    order: list[str] = []
    first = await _take(admission, StartPriority.BACKGROUND, order, "a")
    second = await _take(admission, StartPriority.BACKGROUND, order, "b")
    assert set(admission.holders) == {first, second} and admission.locked()
    background = asyncio.create_task(
        _take(admission, StartPriority.BACKGROUND, order, "bg"), context=contextvars.copy_context()
    )
    await async_wait_until(lambda: admission.waiting == 1)
    person = asyncio.create_task(
        _take(admission, StartPriority.FOREGROUND, order, "person"),
        context=contextvars.copy_context(),
    )
    await async_wait_until(lambda: admission.waiting == 2)
    admission.give_back(first)
    person_token = await finished(person, "person")
    assert order == ["a", "b", "person"] and first not in admission.holders
    admission.give_back(second)
    bg_token = await finished(background, "background")
    assert order[-1] == "bg" and admission.waiting == 0
    assert admission.releases == 2
    admission.give_back(person_token)
    admission.give_back(bg_token)
    assert admission.holders == {} and admission.releases == 4 and not admission.locked()


@pytest.mark.asyncio
async def test_a_timed_out_acquire_leaves_nothing_counted_or_held():
    admission = PriorityAdmission(1)
    held = await acquire(admission, "holder", None)
    with pytest.raises(asyncio.TimeoutError):
        await acquire(admission, "late", 0.01)
    assert admission.waiting == 0 and list(admission.holders) == [held]
    admission.give_back(held)
    assert admission.holders == {} and not admission.locked()


def test_the_on_loop_admission_is_a_priority_admission():
    loop = asyncio.new_event_loop()
    try:
        admission = executors._loop_admission(loop, "_kirocrew_test_priority_admission", 2)
    finally:
        loop.close()
    assert isinstance(admission, PriorityAdmission)


class _Line:
    """One slot, a line of builds waiting for it, and a clock the test moves."""

    def __init__(self) -> None:
        self.now = 0.0
        self.order: list[str] = []
        self.admission = PriorityAdmission(1)
        self.admission._clock = lambda: self.now
        self._tokens: list[object] = []
        self._tasks: list[asyncio.Task[object]] = []

    async def join(self, name: str) -> None:
        priority = StartPriority.FOREGROUND if name[0] == "p" else StartPriority.BACKGROUND
        waiting, served = self.admission.waiting, len(self.order)

        async def take() -> None:
            self._tokens.append(await _take(self.admission, priority, self.order, name))

        self._tasks.append(asyncio.create_task(take(), context=contextvars.copy_context()))
        await async_wait_until(
            lambda: self.admission.waiting == waiting + 1 or len(self.order) > served
        )

    async def serve(self, *join: str) -> str:
        """End the running build once *join* are in line; the name that runs next."""
        for name in join:
            await self.join(name)
        served = len(self.order)
        self.admission.give_back(self._tokens.pop())
        await async_wait_until(lambda: len(self.order) == served + 1)
        assert len(self.admission.holders) == 1, "more builds at once than there are slots"
        return self.order[-1]


async def _busy_line() -> _Line:
    line = _Line()
    await line.join("p-running")
    await async_wait_until(lambda: line.order == ["p-running"])
    return line


@pytest.mark.asyncio
async def test_a_background_build_gets_its_turn_while_people_keep_coming():
    line = await _busy_line()
    await line.join("bg")
    served = []
    for n in range(8):  # one build a second, and the next person is always in line already
        line.now += 1.0
        served.append(await line.serve(f"p{n}", *([f"p{n}+"] if n == 0 else [])))
    assert "bg" in served, "people kept coming and the background build never ran"
    assert served.index("bg") == 4, "it goes ahead at 5 s: not sooner, and not later"


@pytest.mark.asyncio
async def test_no_person_waits_for_more_than_one_late_background_build():
    line = await _busy_line()
    for n in range(4):
        await line.join(f"bg{n}")
    for n in range(3):
        await line.join(f"p{n}")
    line.now = 60.0
    served = [await line.serve() for _ in range(3)]
    served.append(await line.serve("p3"))
    served += [await line.serve() for _ in range(4)]
    assert served == ["bg0", "p0", "p1", "p2", "bg1", "p3", "bg2", "bg3"]


@pytest.mark.asyncio
async def test_a_late_background_build_that_left_the_line_passes_nobody():
    line = await _busy_line()
    await line.join("bg-gone")
    await line.join("p0")
    line._tasks[1].cancel()
    await asyncio.gather(line._tasks[1], return_exceptions=True)
    await line.join("bg-new")
    line.now = 4.0
    assert await line.serve() == "p0"
