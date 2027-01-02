"""With the runtime fabric on, a reserved embed admission keeps main's bookkeeping.

Main's ``embed_admission_wait.acquire`` counts a waiter, records the holder of each
slot it grants and, when a bounded wait runs out, logs one WARNING naming the slots
in use, the callers still waiting and the oldest holder. The on reserved path
(``executors_fabric.acquire_embed_admission_on``) waits on its own, so these pin
that it does the same and that every reserved slot gives its holder back.
``test_wait_elapsed_records`` pins main's shape at main's width; this file pins it
at the on width.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace

import pytest
from runtime_fabric_fakes import Clock

from kiro_crew import executors, executors_fabric
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]


def _admission() -> executors.Admission:
    return executors._memory_admission(asyncio.get_running_loop())


async def test_on_a_timed_out_reserved_admission_logs_mains_warning(monkeypatch, caplog):
    assert runtime_fabric_on()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.executors")
    clock = Clock()
    fake = SimpleNamespace(monotonic=clock)
    monkeypatch.setattr("kiro_crew.embed_admission_wait.time", fake)
    monkeypatch.setattr("kiro_crew.executors_fabric.time", fake)
    workers = executors_fabric.EMBED_ADMISSION_WIDTH
    oldest = await executors.acquire_embed_admission(1.0)
    clock.now += 5.0
    slots = [await executors.acquire_embed_admission(1.0) for _ in range(workers - 1)]
    started = threading.Event()
    gate = threading.Event()

    def held_build() -> str:
        started.set()
        assert gate.wait(FALLBACK_TIMEOUT_SECS), "the build was never let go"
        return "built"

    build = asyncio.ensure_future(executors.run_in_embed_pool(held_build, _admission_held=oldest))
    queued = asyncio.ensure_future(executors.run_in_embed_pool(lambda: "queued"))
    try:
        await async_wait_until(started.is_set, describe=lambda: "the held build never started")
        await async_wait_until(
            lambda: _admission().waiting == 1, describe=lambda: "the queued call never waited"
        )
        clock.now += 30.0
        expire = asyncio.Event()

        async def ends_when_told(futures, timeout=None):
            await expire.wait()
            return set(), set(futures)

        with monkeypatch.context() as patched:
            window = SimpleNamespace(**{**vars(asyncio), "wait": ends_when_told})
            patched.setattr("kiro_crew.executors_fabric.asyncio", window)
            reserving = asyncio.ensure_future(executors.acquire_embed_admission(0.01))
            await async_wait_until(
                lambda: _admission().waiting == 2 or reserving.done(),
                describe=lambda: "the reserved wait was never counted",
            )
            assert _admission().waiting == 2
            expire.set()
            with pytest.raises(executors.EmbedAdmissionTimeout):
                await await_until(reserving, what="the reserved wait")
        assert _admission().waiting == 1
    finally:
        gate.set()
        assert await await_until(build, what="the held build") == "built"
        for slot in slots:
            slot.release()
        assert await await_until(queued, what="the queued call") == "queued"
    records = [
        r for r in caplog.records if r.name == "kiro_crew.executors" and "gave up" in r.getMessage()
    ]
    assert len(records) == 1
    record = records[0]
    assert record.name == "kiro_crew.executors"
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        f"embed admission gave up after 0.0s: {workers} of {workers} slots in use, "
        "1 more waiting; oldest holder a reserved prompt build for 35.0s"
    )
    assert _admission().waiting == 0
    assert _admission().holders == {}


async def test_on_a_reserved_build_gives_its_holder_back():
    assert runtime_fabric_on()
    slot = await executors.acquire_embed_admission(1.0)
    assert len(_admission().holders) == 1
    assert await executors.run_in_embed_pool(lambda: "built", _admission_held=slot) == "built"
    await async_wait_until(
        lambda: _admission().holders == {}, describe=lambda: "the build kept its holder"
    )
    assert _admission()._value == _admission().workers


async def test_on_a_reserved_slot_settled_after_a_timeout_gives_its_holder_back():
    assert runtime_fabric_on()
    workers = executors_fabric.EMBED_ADMISSION_WIDTH
    slots = [await executors.acquire_embed_admission(1.0) for _ in range(workers)]
    with pytest.raises(executors.EmbedAdmissionTimeout):
        await executors.acquire_embed_admission(0.01)
    assert len(_admission().holders) == workers
    for slot in slots:
        # The owner's cleanup path: no build was submitted, so the owner releases.
        assert not slot.handed_off
        slot.release()
    assert _admission().holders == {}
    assert _admission().waiting == 0
    assert _admission()._value == workers


async def test_on_a_cancelled_reserved_build_gives_its_holder_back():
    assert runtime_fabric_on()
    started = threading.Event()
    gate = threading.Event()

    def held_build() -> str:
        started.set()
        assert gate.wait(FALLBACK_TIMEOUT_SECS), "the build was never let go"
        return "built"

    slot = await executors.acquire_embed_admission(1.0)
    build = asyncio.ensure_future(executors.run_in_embed_pool(held_build, _admission_held=slot))
    try:
        await async_wait_until(started.is_set, describe=lambda: "the held build never started")
        build.cancel()
        with pytest.raises(asyncio.CancelledError):
            await build
        # The running thread still holds the slot; the owner must not free it.
        assert slot.handed_off
        assert len(_admission().holders) == 1
    finally:
        gate.set()
    await async_wait_until(
        lambda: _admission().holders == {}, describe=lambda: "the cancelled build kept its holder"
    )
    assert _admission()._value == _admission().workers


async def test_on_a_cancelled_reserved_wait_leaves_no_holder_and_no_waiter():
    assert runtime_fabric_on()
    workers = executors_fabric.EMBED_ADMISSION_WIDTH
    slots = [await executors.acquire_embed_admission(1.0) for _ in range(workers)]
    reserving = asyncio.ensure_future(executors.acquire_embed_admission(30.0))
    await async_wait_until(
        lambda: _admission().waiting == 1, describe=lambda: "the reserved wait was never counted"
    )
    reserving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reserving
    assert _admission().waiting == 0
    for slot in slots:
        slot.release()
    assert _admission().holders == {}
    assert _admission()._value == workers


class _WindowedAsyncio:
    """``asyncio`` for ``executors_fabric`` whose ``wait`` ends a window at once.

    The first *busy* windows each see a release that went to someone else (the
    pool kept serving), the next one sees none: a wait that spans several
    windows, driven without a real timer.
    """

    def __init__(self, sem: executors.Admission, busy: int) -> None:
        self._sem = sem
        self._busy = busy
        self.windows = 0

    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    async def wait(self, futures, timeout=None):
        self.windows += 1
        if self.windows <= self._busy:
            self._sem.releases += 1
        return set(), set(futures)


async def test_on_a_wait_over_several_windows_logs_one_warning_at_the_last(monkeypatch, caplog):
    assert runtime_fabric_on()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.executors")
    workers = executors_fabric.EMBED_ADMISSION_WIDTH
    slots = [await executors.acquire_embed_admission(1.0) for _ in range(workers)]
    windowed = _WindowedAsyncio(_admission(), busy=2)
    try:
        with monkeypatch.context() as patched:
            patched.setattr("kiro_crew.executors_fabric.asyncio", windowed)
            with pytest.raises(executors.EmbedAdmissionTimeout):
                await executors.acquire_embed_admission(0.01)
    finally:
        for slot in slots:
            slot.release()
    assert windowed.windows == 3
    records = [
        r for r in caplog.records if r.name == "kiro_crew.executors" and "gave up" in r.getMessage()
    ]
    assert len(records) == 1
    assert _admission().waiting == 0
    assert _admission().holders == {}
