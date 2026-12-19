"""Main's own tests for ``test_memv2_audit_c_runtime.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from kiro_crew import embeddings as emb
from kiro_crew import executors as pools
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    await_until,
)


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


async def _finished(coro, what: str, *, timeout: float | None = None):
    """Run ``coro`` under the lost-run bound; fail by name if it hangs (D8)."""
    task = asyncio.ensure_future(coro)
    try:
        return await await_until(task, timeout=timeout, what=what)
    finally:
        if not task.done():
            task.cancel()


@pytest.fixture
def expire_recall_deadline(monkeypatch):
    """Return `expire()`, which fires the timers `wait_for` armed inside a recall.

    A short `RECALL_TIMEOUT_SECS` can run out between the deadline being fixed and
    `wait_for` reading it (a GC pause, a descheduled thread), and `wait_for` then
    cancels the handler before it runs, so the recall never enters. Here the
    deadline is the lost-run bound, and each test expires it once the recall has
    entered. A recall's timer is one created while `embedding_work` is set.
    """
    armed = []
    arm = asyncio.timeouts.timeout

    def recorded(delay):
        timeout = arm(delay)
        if emb.embedding_work.get() is not None:
            armed.append(timeout)
        return timeout

    monkeypatch.setattr(pools, "RECALL_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(asyncio.timeouts, "timeout", recorded)  # flake-ok: main's own line

    def expire():
        now = asyncio.get_running_loop().time()
        assert armed, "no recall deadline was armed"
        for timeout in armed:
            # A finite deadline, at most what `RECALL_TIMEOUT_SECS` allows.
            assert timeout.when() is not None and timeout.when() <= now + FALLBACK_TIMEOUT_SECS
            timeout.reschedule(now)

    return expire


@pytest.fixture
def entered_recall_pool(monkeypatch):
    """A recall pool whose ``submit`` returns only once the worker is RUNNING the job.

    It yields one event per job it started, so a test can count the jobs the
    recall pool ran.
    """
    started: list[threading.Event] = []

    class EnteredPool(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            running = threading.Event()

            def entered(*a, **k):
                running.set()
                return fn(*a, **k)

            future = super().submit(entered, *args, **kwargs)
            assert running.wait(5), "recall worker never picked the job up"
            started.append(running)
            return future

    pool = EnteredPool(max_workers=pools._MAX_EMBED_WORKERS, thread_name_prefix="mc-recall")
    monkeypatch.setattr(pools, "recall_executor", lambda: pool)
    yield started
    pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_server_deadline_retains_running_worker_admission(
    entered_recall_pool, expire_recall_deadline
):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def blocked():
        entered.set()
        try:
            assert release.wait(5)
        finally:
            finished.set()

    task = asyncio.create_task(pools.run_with_recall_deadline(pools.run_in_embed_pool(blocked)))
    try:
        assert await asyncio.to_thread(entered.wait, 2)  # flake-ok: main's own line
        expire_recall_deadline()
        with pytest.raises(asyncio.TimeoutError):
            await await_until(task, what="the recall deadline")
        assert len(entered_recall_pool) == 1
        admission = asyncio.get_running_loop()._kirocrew_recall_admission
        assert admission._value == pools._MAX_EMBED_WORKERS - 1
        assert await pools.run_in_embed_pool(lambda: "prompt") == "prompt"
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)  # flake-ok: main's own line
        await asyncio.gather(task, return_exceptions=True)
