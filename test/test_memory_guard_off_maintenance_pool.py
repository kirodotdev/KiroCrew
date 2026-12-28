"""A memory guard pass does not wait for the maintenance pool.

The cleanup sweeps and the heartbeat's index rebuild hold maintenance workers for
minutes on a busy host, so a pass started at critical memory that queued its scans
and its stop behind them stopped no tree until one of those jobs ended.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from types import SimpleNamespace

import pytest
from test_session_memory_guard import (
    GATEWAY,
    FakeHost,
    FakeManager,
    _pytest_tree,
    _runtime,
    _status,
)

import kiro_crew.executors as ex
from kiro_crew import session_memory_guard, session_memory_guard_hold
from kiro_crew.session_memory_guard import Candidate
from kiro_crew.testing.wait import default_timeout


@pytest.fixture(name="busy_maintenance_pool")
def busy_maintenance_pool_fixture():
    """Every maintenance worker blocked, as during a long cleanup pass.

    Yields the release event: a test sets it in its own ``finally``, since the teardown's
    pool join runs before this fixture's ``finally`` and would wait out its bound.
    """
    ex.shutdown_maintenance_executor()
    release = threading.Event()
    started = threading.Barrier(ex._MAX_MAINT_WORKERS + 1)

    def hold() -> None:
        started.wait()
        release.wait()

    pool = ex.maintenance_executor()
    held = [pool.submit(hold) for _ in range(ex._MAX_MAINT_WORKERS)]
    started.wait(timeout=default_timeout())
    try:
        yield release
    finally:
        release.set()
        for future in held:
            future.result(timeout=default_timeout())
        ex.shutdown_maintenance_executor()


@pytest.mark.asyncio
async def test_a_critical_pass_stops_a_tree_while_the_maintenance_pool_is_busy(
    busy_maintenance_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost()
    _runtime(host, 100)
    _pytest_tree(host, 100, 110, 1500.0)
    monkeypatch.setattr(session_memory_guard, "host_view", host.view)
    monkeypatch.setattr(session_memory_guard_hold, "os", SimpleNamespace(getpid=lambda: GATEWAY))
    monkeypatch.setattr(session_memory_guard, "can_stop_trees", lambda: True)
    stopped: list[int] = []

    def fake_stop(candidate: Candidate, protected: frozenset[int]) -> tuple[int, str]:
        stopped.append(candidate.root_pid)
        return candidate.procs, "TERM"

    monkeypatch.setattr(session_memory_guard, "stop", fake_stop)
    manager = FakeManager({"chat-a": 100})

    try:
        reclaim = asyncio.ensure_future(
            session_memory_guard.pressure_reclaim(manager, _status(), 23.5, "critical")
        )
        done, _pending = await asyncio.wait({reclaim}, timeout=default_timeout())
        if not done:
            reclaim.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reclaim
    finally:
        busy_maintenance_pool.set()
    # An assertion, not wait_for's TimeoutError: a pass queued behind the held
    # workers is the bug, and it must fail as a judgement, not an error mid-call.
    assert done, f"the pass did not finish while the maintenance pool was busy: {stopped=}"
    reclaim.result()
    assert stopped == [110]
