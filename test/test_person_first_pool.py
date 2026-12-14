"""The gateway's default thread pool narrows background work while a person waits.

Beside 300 dispatched workers (no model) the gateway's pool threads
held 58% of its interpreter lock, and a person's new chat took 2.5-11 s against
0.3 s alone: every runnable thread takes an equal share of the lock. While a
person's (or a conductor's) turn runs, a background call takes a place first; at
most ``cpu_lane.BACKGROUND_WIDTH_UNDER_PERSON`` run at once and the rest wait in
order, never refused. A person's own call never waits for a place.
"""

from __future__ import annotations

import contextvars
import threading

import pytest

from kiro_crew import cpu_lane
from kiro_crew.enqueue_only_pool_fabric import GatedEnqueueOnlyThreadPoolExecutor
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

WIDTH = cpu_lane.BACKGROUND_WIDTH_UNDER_PERSON


@pytest.fixture()
def gate(monkeypatch):
    # The hold bound is its own test below; here no held call may go early.
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
    held = cpu_lane.ThreadGate()
    yield held
    held.people = 0
    held.release_all()


def _submit(pool, fn, priority=StartPriority.BACKGROUND):
    def run():
        cpu_lane.set_priority(priority)
        return pool.submit(fn)

    return contextvars.copy_context().run(run)


def test_background_calls_run_at_the_narrow_width_while_a_person_waits(gate):
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=8, thread_name_prefix="t-pf", gate=gate)
    release = threading.Event()
    running = [0]
    peak = [0]
    lock = threading.Lock()

    def work():
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        release.wait(default_timeout())
        with lock:
            running[0] -= 1
        return "done"

    try:
        gate.person_started()
        background = [_submit(pool, work) for _ in range(6)]
        wait_until(lambda: running[0] == WIDTH, describe=lambda: f"running={running[0]}")
        # A person's call runs at once, beside the held background ones.
        assert (
            _submit(pool, lambda: "mine", StartPriority.FOREGROUND).result(default_timeout())
            == "mine"
        )
        assert running[0] == WIDTH
        assert peak[0] == WIDTH  # never wider while the person waited
        gate.person_ended()  # the person's turn ended: the rest go
        release.set()
        assert [f.result(default_timeout()) for f in background] == ["done"] * 6
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_an_unmarked_call_a_persons_browser_sent_is_never_held(gate):
    """An HTTP request task from the person's own browser sets no class; its calls
    run at once even while a person's turn holds background work back."""
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=8, thread_name_prefix="t-pf6", gate=gate)
    release = threading.Event()
    try:
        gate.person_started()
        blockers = [_submit(pool, lambda: release.wait(default_timeout())) for _ in range(WIDTH)]
        unmarked = contextvars.copy_context().run(pool.submit, lambda: "page")
        assert unmarked.result(default_timeout()) == "page"
        release.set()
        for f in blockers:
            f.result(default_timeout())
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_with_no_person_background_runs_at_the_pools_width(gate):
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=8, thread_name_prefix="t-pf2", gate=gate)
    release = threading.Event()
    running = [0]
    lock = threading.Lock()

    def work():
        with lock:
            running[0] += 1
        release.wait(default_timeout())

    try:
        futures = [_submit(pool, work) for _ in range(6)]
        wait_until(lambda: running[0] == 6, describe=lambda: f"running={running[0]}")
        release.set()
        for f in futures:
            f.result(default_timeout())
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_a_shutdown_runs_the_calls_it_held(gate):
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=4, thread_name_prefix="t-pf3", gate=gate)
    release = threading.Event()
    gate.person_started()
    blockers = [_submit(pool, lambda: release.wait(default_timeout())) for _ in range(WIDTH)]
    held = _submit(pool, lambda: "late")
    release.set()
    for f in blockers:
        f.result(default_timeout())
    pool.shutdown(wait=True)
    assert held.result(default_timeout()) == "late"


def test_a_held_call_goes_at_its_bound_even_while_the_person_waits(gate, monkeypatch):
    """A call a person's own work ends up waiting on is late, never stuck."""
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", 0.0)
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=4, thread_name_prefix="t-pf4", gate=gate)
    release = threading.Event()
    try:
        gate.person_started()
        blockers = [_submit(pool, lambda: release.wait(default_timeout())) for _ in range(WIDTH)]
        assert _submit(pool, lambda: "went").result(default_timeout()) == "went"
        release.set()
        for f in blockers:
            f.result(default_timeout())
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_a_call_cancelled_while_held_takes_no_place(gate):
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=4, thread_name_prefix="t-pf5", gate=gate)
    release = threading.Event()
    try:
        gate.person_started()
        blockers = [_submit(pool, lambda: release.wait(default_timeout())) for _ in range(WIDTH)]
        held = _submit(pool, lambda: "never")
        assert held.cancel()
        release.set()
        for f in blockers:
            f.result(default_timeout())
        wait_until(lambda: gate.running == 0, describe=lambda: f"running={gate.running}")
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_a_call_made_under_the_session_registry_lock_is_not_held(gate, runtime_fabric_on):
    """A background start registers its session under the registry lock and awaits
    thread calls inside it; a person's claim takes the same lock. Held at the gate,
    each call made the person's claim wait up to the hold bound (two claims of
    3.9-4.1 s beside 300 workers). Under the lock the call runs at once."""
    import asyncio

    from kiro_crew.session_allocation import SessionRegistryState

    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=8, thread_name_prefix="t-pf8", gate=gate)
    release = threading.Event()

    async def background_start() -> str:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        lock = SessionRegistryState().lock
        async with lock:
            inside = await asyncio.wait_for(
                asyncio.wrap_future(pool.submit(lambda: "registered")), default_timeout()
            )
        # Outside the lock the same call is background work again, and waits.
        outside = pool.submit(lambda: "after")
        assert not outside.done()
        release.set()
        gate.person_ended()
        return (
            inside + "/" + await asyncio.wait_for(asyncio.wrap_future(outside), default_timeout())
        )

    try:
        gate.person_started()
        blockers = [_submit(pool, lambda: release.wait(default_timeout())) for _ in range(WIDTH)]
        assert contextvars.copy_context().run(asyncio.run, background_start()) == "registered/after"
        for f in blockers:
            f.result(default_timeout())
    finally:
        release.set()
        pool.shutdown(wait=True)
