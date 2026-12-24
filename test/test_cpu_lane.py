"""A person's start and turn build go before background ones (``kiro_crew.cpu_lane``).

With 100 workers starting, a person's question waited behind all of them for the
gateway's CPU (first token 29 s against 6 s alone). The turn-build admission and the
session-start build lane now serve a waiter whose work a person waits on first.
"""

from __future__ import annotations

import asyncio
import contextvars

import pytest

from kiro_crew import cpu_lane, executors
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_BOUND_SECS = 10.0


async def _queue_up(sem, priority: StartPriority, order: list[str], name: str) -> None:
    cpu_lane.set_priority(priority)
    await sem.acquire()
    order.append(name)


@pytest.mark.asyncio
async def test_a_person_behind_a_hundred_background_waiters_is_served_next():
    sem = cpu_lane.PriorityCountingSemaphore(1)
    await sem.acquire()
    order: list[str] = []
    background = [
        asyncio.create_task(
            _queue_up(sem, StartPriority.BACKGROUND, order, f"bg{i}"),
            context=contextvars.copy_context(),
        )
        for i in range(100)
    ]
    await async_wait_until(lambda: len(sem._bg) == 100)
    person = asyncio.create_task(
        _queue_up(sem, StartPriority.FOREGROUND, order, "person"),
        context=contextvars.copy_context(),
    )
    await async_wait_until(lambda: len(sem._fg) == 1)
    sem.release()
    await finished(person, "person")
    assert order == ["person"]
    for _ in range(100):
        sem.release()
    await finished(asyncio.gather(*background), "asyncio.gather(*background)")
    assert order[1:] == [f"bg{i}" for i in range(100)]


@pytest.mark.asyncio
async def test_a_cancelled_waiter_leaves_and_a_granted_cancel_hands_its_permit_on():
    sem = cpu_lane.PriorityCountingSemaphore(1)
    await sem.acquire()
    gone = asyncio.create_task(sem.acquire())
    await async_wait_until(lambda: len(sem._bg) == 1)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gone
    assert not sem._bg
    sem.release()
    assert not sem.locked() and sem.releases == 1


def test_the_turn_build_admission_is_person_first():
    loop = asyncio.new_event_loop()
    try:
        admission = executors._loop_admission(loop, "_kirocrew_test_admission", 2)
    finally:
        loop.close()
    assert isinstance(admission, cpu_lane.PriorityCountingSemaphore)


@pytest.mark.asyncio
async def test_the_start_build_lane_runs_the_work_and_frees_its_place(monkeypatch):
    assert await cpu_lane.to_thread(lambda x: x + 1, 1) == 2
    lane = cpu_lane._start_build_lane()
    assert not lane.locked()
    assert lane._value == cpu_lane.START_BUILD_WIDTH


@pytest.mark.asyncio
async def test_a_persons_start_build_does_not_wait_behind_a_full_lane(monkeypatch):
    lane = cpu_lane._start_build_lane()
    for _ in range(cpu_lane.START_BUILD_WIDTH):
        await lane.acquire()
    try:

        async def person() -> int:
            cpu_lane.set_priority(StartPriority.FOREGROUND)
            return await cpu_lane.to_thread(lambda: 7)

        assert (
            await finished(
                asyncio.create_task(person(), context=contextvars.copy_context()),
                "asyncio.create_task(person(), context=contextvars.copy_co...",
            )
            == 7
        )
        assert lane.locked() and not lane._fg
    finally:
        for _ in range(cpu_lane.START_BUILD_WIDTH):
            lane.release()


async def _background_build(order: list[str], name: str, gate: asyncio.Event) -> None:
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    leave = await cpu_lane.background_place()
    order.append(name)
    try:
        await gate.wait()
    finally:
        leave()


@pytest.mark.asyncio
async def test_a_persons_turn_holds_new_background_builds_to_the_width(monkeypatch):
    # Only the person's turn ending lets a held build go.
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", 3600.0)  # flake-ok: never waited out
    started: list[str] = []
    gate = asyncio.Event()
    cpu_lane.person_turn_started()
    try:
        tasks = [
            asyncio.create_task(
                _background_build(started, f"bg{i}", gate), context=contextvars.copy_context()
            )
            for i in range(6)
        ]
        waiting = cpu_lane._background_gate()._waiters
        await async_wait_until(
            lambda: len(waiting) == len(tasks) - cpu_lane.BACKGROUND_WIDTH_UNDER_PERSON,
            describe=lambda: f"{len(waiting)} held, started {started}",
        )

        async def person() -> None:
            cpu_lane.set_priority(StartPriority.FOREGROUND)
            leave = await cpu_lane.background_place()
            started.append("person")
            leave()

        await finished(
            asyncio.create_task(person(), context=contextvars.copy_context()),
            "asyncio.create_task(person(), context=contextvars.copy_co...",
        )
        assert started[-1] == "person"
        assert len([n for n in started if n.startswith("bg")]) == (
            cpu_lane.BACKGROUND_WIDTH_UNDER_PERSON
        )
    finally:
        cpu_lane.person_turn_ended()
    # The person's turn ended: every waiting background build goes.
    await async_wait_until(lambda: len(started) == 7)
    gate.set()
    await finished(asyncio.gather(*tasks), "asyncio.gather(*tasks)")
    assert cpu_lane._background_gate().running == 0


@pytest.mark.asyncio
async def test_with_no_person_background_builds_are_not_held(monkeypatch):
    started: list[str] = []
    gate = asyncio.Event()
    tasks = [
        asyncio.create_task(
            _background_build(started, f"bg{i}", gate), context=contextvars.copy_context()
        )
        for i in range(6)
    ]
    await async_wait_until(lambda: len(started) == 6)
    gate.set()
    await finished(asyncio.gather(*tasks), "asyncio.gather(*tasks)")


@pytest.mark.asyncio
async def test_a_channel_persons_turn_counts_while_it_runs(monkeypatch):
    gate = cpu_lane._background_gate()
    before = gate.people

    async def turn() -> None:
        with cpu_lane.person_turn():
            assert gate.people == before + 1
            assert cpu_lane.PRIORITY.get() is StartPriority.FOREGROUND

    await asyncio.create_task(turn(), context=contextvars.copy_context())
    assert gate.people == before


@pytest.mark.asyncio
async def test_a_persons_turn_counts_through_its_claim_and_build_and_not_its_stream(
    monkeypatch,
):
    """Background work yields only while a person waits on the claim and the prompt
    build: a person's own sub-agents and workflow steps start mid-stream and must
    not be held for the rest of the turn."""
    from turn_harness import Do, TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent

    counted: list[str] = []
    seen: dict[str, int] = {}
    real_begin = cpu_lane.person_turn_begin

    def begin(turn):
        counted.append("begin")
        real_begin(turn)

    monkeypatch.setattr(cpu_lane, "person_turn_begin", begin)

    def at_stream(_ctx):
        seen["people"] = cpu_lane.THREAD_GATE.people

    before = cpu_lane.THREAD_GATE.people
    await run_turn(
        TurnScript(
            events=[
                Do(at_stream),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
            user_row=True,
        )
    )
    assert counted  # a person's turn was counted at its admission
    assert seen["people"] == before  # and not while its stream runs
    assert cpu_lane.THREAD_GATE.people == before


class _PersonTurn:
    _turn_priority = StartPriority.FOREGROUND


@pytest.mark.asyncio
async def test_a_second_end_of_a_persons_turn_uncounts_nothing():
    other = _PersonTurn()
    turn = _PersonTurn()
    cpu_lane.person_turn_end(turn)  # never begun
    cpu_lane.person_turn_begin(other)
    cpu_lane.person_turn_begin(turn)
    try:
        cpu_lane.person_turn_end(turn)
        people = cpu_lane._background_gate().people
        threads = cpu_lane.THREAD_GATE.people
        cpu_lane.person_turn_end(turn)
        assert cpu_lane._background_gate().people == people == 1
        assert cpu_lane.THREAD_GATE.people == threads
    finally:
        cpu_lane.person_turn_end(other)
