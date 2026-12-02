"""``/api/system`` does not wait on the subprocess pool.

The subprocess pool (``mc-subproc``) runs every spawn and PTY teardown, which get
slow on a busy host. The first test swaps in a one-worker subprocess pool and holds
its worker, then polls ``/api/system``. While the collection ran on that pool the
poll hung until the deadline below.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from kiro_crew import executors
from kiro_crew.dashboard import handlers_system as hs
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

DEADLINE_SECS = 10


@pytest.fixture(autouse=True)
def _fresh_metrics_cache(monkeypatch):
    monkeypatch.setattr(hs, "_metrics_cache", {})
    monkeypatch.setattr(hs, "_metrics_cache_ts", 0.0)
    monkeypatch.setattr(hs, "_metrics_lock", hs.LoopBoundLock())


class _Req(dict):
    """Stand-in for ``web.Request``: ``api_system`` reads nothing off it."""


@contextlib.contextmanager
def _subprocess_pool_held(monkeypatch) -> Iterator[None]:
    """Make the subprocess pool one worker, and hold that worker."""
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="test-subproc")
    monkeypatch.setattr(executors, "_subprocess_pool", pool)
    release = threading.Event()
    started = threading.Event()

    def _hold() -> None:
        started.set()
        release.wait()

    try:
        pool.submit(_hold)
        assert started.wait(DEADLINE_SECS)
        yield
    finally:
        release.set()
        pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_system_metrics_answer_while_the_subprocess_pool_is_full(monkeypatch) -> None:
    ran_on: list[str] = []

    def _collect() -> dict[str, object]:
        ran_on.append(threading.current_thread().name)
        return {"cpu_pct": 1.0}

    monkeypatch.setattr(hs, "_collect_system_metrics", _collect)

    with _subprocess_pool_held(monkeypatch):
        task = asyncio.ensure_future(hs.api_system(_Req()))
        done, _pending = await asyncio.wait({task}, timeout=DEADLINE_SECS)
        if task not in done:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert task in done, "/api/system is still queued behind the subprocess pool"

    assert task.result().status == 200
    assert ran_on and ran_on[0].startswith("mc-sysmetrics")


@pytest.mark.asyncio
async def test_the_pool_is_one_worker_built_off_the_loop_and_shut_down_at_exit(
    monkeypatch,
) -> None:
    from kiro_crew import system_metrics_pool

    registered: list[tuple[object, dict[str, object], threading.Thread]] = []
    monkeypatch.setattr(system_metrics_pool, "_pool", None)
    monkeypatch.setattr(
        system_metrics_pool,
        "atexit",
        SimpleNamespace(
            register=lambda fn, **kwargs: registered.append(
                (fn, kwargs, threading.current_thread())
            )
        ),
    )

    pool = await system_metrics_pool.system_metrics_executor()
    try:
        assert await system_metrics_pool.system_metrics_executor() is pool
        assert pool._max_workers == 1
        assert pool._thread_name_prefix == "mc-sysmetrics"
        assert len(registered) == 1
        shutdown, kwargs, built_on = registered[0]
        assert shutdown == pool.shutdown
        assert kwargs == {"wait": False, "cancel_futures": True}
        assert built_on is not threading.current_thread(), "the pool was built on the event loop"
    finally:
        pool.shutdown(wait=True)
