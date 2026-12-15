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
