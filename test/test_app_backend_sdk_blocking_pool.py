"""The backend SDK's ``blocking_pool`` (seam level 68).

What is pinned: the name is exported at level 68 and bound lazily; each call builds a new
``EnqueueOnlyThreadPoolExecutor``, the gateway's own class looked up at call time and never
one of the gateway's shared pools; its ``submit`` starts no thread on the submitting thread
and returns while another thread holds the stdlib's process-wide shutdown lock, which a
stdlib pool's ``submit`` waits on; the caller's ``shutdown`` finishes queued work, cancels
it when asked and refuses more; and an argument of the wrong type or outside its bound is
refused before a thread starts. The tests hold work on events they release themselves, so no
sleep stands in for a slow start; a hold still in place at the bound fails by name.
"""

from __future__ import annotations

import concurrent.futures.thread as cf_thread
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from kiro_crew import enqueue_only_pool, executors
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.testing.wait import default_timeout, wait_until

#: A lost-run bound only: each test releases what it holds itself.
_HOLD_BOUND_SECS = 10.0


def _pool(max_workers: int, prefix: str = "t-app-pool") -> ThreadPoolExecutor:
    """A pool built through the SDK whose first worker, started where it is built, is idle."""
    pool = sdk.blocking_pool(max_workers, prefix)
    wait_until(lambda: pool._idle_semaphore._value == 1, describe=lambda: "no idle worker")
    return pool


def test_the_name_is_exported_at_seam_level_sixty_eight() -> None:
    assert "blocking_pool" in sdk.__all__ and "blocking_pool" in dir(sdk)
    assert sdk._LAZY_EXPORTS["blocking_pool"] == "pools"
    assert sdk._EXPORT_LEVELS["blocking_pool"] == 68 <= sdk.SDK_LEVEL
    assert callable(sdk.blocking_pool)


def test_each_call_builds_a_new_pool_of_the_gateways_class() -> None:
    first = sdk.blocking_pool(2, "t-app-pool-a")
    second = sdk.blocking_pool(3, "t-app-pool-b")
    try:
        assert first is not second
        for pool in (first, second):
            assert isinstance(pool, EnqueueOnlyThreadPoolExecutor)
            assert isinstance(pool, ThreadPoolExecutor)
        assert (first._max_workers, second._max_workers) == (2, 3)
        assert (
            first.submit(threading.current_thread)
            .result(default_timeout())
            .name.startswith("t-app-pool-a_")
        )
        # Never one of the gateway's own pools, built or not.
        shared = {id(v) for v in vars(executors).values() if isinstance(v, ThreadPoolExecutor)}
        assert id(first) not in shared and id(second) not in shared
    finally:
        first.shutdown(wait=True)
        second.shutdown(wait=True)


def test_it_is_the_gateway_class_looked_up_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[dict[str, Any]] = []

    class Recorder:
        def __init__(self, **kwargs: Any) -> None:
            built.append(kwargs)

    monkeypatch.setattr(enqueue_only_pool, "EnqueueOnlyThreadPoolExecutor", Recorder)
    pool = sdk.blocking_pool(4, "t-app-pool")
    assert isinstance(pool, Recorder)
    assert built == [{"max_workers": 4, "thread_name_prefix": "t-app-pool"}]


def test_submit_starts_no_thread_on_the_submitting_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    started_from: list[tuple[str, int]] = []
    real_start = threading.Thread.start

    def recording_start(thread: threading.Thread) -> None:
        started_from.append((thread.name, threading.get_ident()))
        real_start(thread)

    monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", recording_start)
    gate = threading.Event()
    pool = _pool(max_workers=2)
    try:
        before = len(started_from)
        busy = pool.submit(gate.wait, _HOLD_BOUND_SECS)  # takes the one idle worker
        queued = pool.submit(int, "5")  # needs a second worker: the grower starts it
        assert queued.result(default_timeout()) == 5
        me = threading.get_ident()
        grown = [(name, ident) for name, ident in started_from[before:] if name.startswith("t-app")]
        assert [name for name, _ in grown] == ["t-app-pool_1"]
        assert all(ident != me for _, ident in grown), grown
        gate.set()
        assert busy.result(default_timeout())
    finally:
        gate.set()
        pool.shutdown(wait=True)


def test_submit_returns_while_another_thread_holds_the_stdlib_shutdown_lock() -> None:
    gate = threading.Event()
    submitted = threading.Event()
    futures: list[Any] = []
    pool = _pool(max_workers=2)

    def submit_two() -> None:
        futures.append(pool.submit(gate.wait, _HOLD_BOUND_SECS))
        futures.append(pool.submit(int, "7"))  # the stdlib's submit would start a worker here
        submitted.set()

    submitter = threading.Thread(target=submit_two, name="t-app-pool-submitter", daemon=True)
    try:
        with cf_thread._global_shutdown_lock:
            submitter.start()
            assert submitted.wait(default_timeout()), "submit waited on the stdlib's shutdown lock"
        assert futures[1].result(default_timeout()) == 7
        gate.set()
        assert futures[0].result(default_timeout())
    finally:
        gate.set()
        submitter.join(default_timeout())
        pool.shutdown(wait=True)
    assert not submitter.is_alive()


def test_shutdown_finishes_queued_work_and_refuses_more() -> None:
    gate = threading.Event()
    pool = _pool(max_workers=1)
    try:
        busy = pool.submit(gate.wait, _HOLD_BOUND_SECS)
        queued = pool.submit(int, "9")
    finally:
        gate.set()
        pool.shutdown(wait=True)
    assert busy.result(default_timeout()) and queued.result(default_timeout()) == 9
    assert not any(worker.is_alive() for worker in pool._threads)
    with pytest.raises(RuntimeError, match="after shutdown"):
        pool.submit(int, "1")


def test_shutdown_with_cancel_futures_cancels_what_has_not_started() -> None:
    gate = threading.Event()
    running = threading.Event()
    pool = _pool(max_workers=1)

    def hold() -> bool:
        running.set()
        return gate.wait(_HOLD_BOUND_SECS)

    try:
        busy = pool.submit(hold)
        assert running.wait(default_timeout())
        queued = pool.submit(int, "3")
        pool.shutdown(wait=False, cancel_futures=True)
        assert queued.cancelled()
        gate.set()
        assert busy.result(default_timeout())
    finally:
        gate.set()
        pool.shutdown(wait=True)


@pytest.mark.parametrize("max_workers", [1, 32])
def test_both_ends_of_the_worker_bound_build_a_pool(max_workers: int) -> None:
    pool = sdk.blocking_pool(max_workers, "t-app-pool")
    try:
        assert pool._max_workers == max_workers
        assert pool.submit(int, "4").result(default_timeout()) == 4
    finally:
        pool.shutdown(wait=True)


@pytest.mark.parametrize(
    ("max_workers", "error"),
    [
        (0, ValueError),
        (-1, ValueError),
        (33, ValueError),
        (True, TypeError),
        (2.0, TypeError),
        ("4", TypeError),
        (None, TypeError),
    ],
)
def test_a_worker_count_outside_the_bound_builds_nothing(
    monkeypatch: pytest.MonkeyPatch, max_workers: Any, error: type[Exception]
) -> None:
    built: list[object] = []
    monkeypatch.setattr(
        enqueue_only_pool, "EnqueueOnlyThreadPoolExecutor", lambda **kw: built.append(kw)
    )
    with pytest.raises(error):
        sdk.blocking_pool(max_workers, "t-app-pool")
    assert built == []


@pytest.mark.parametrize(
    ("prefix", "error"),
    [
        ("", ValueError),
        ("x" * 65, ValueError),
        ("app\npool", ValueError),
        ("app\x00pool", ValueError),
        (None, TypeError),
        (b"app-pool", TypeError),
        (3, TypeError),
    ],
)
def test_a_thread_name_prefix_outside_the_bound_builds_nothing(
    monkeypatch: pytest.MonkeyPatch, prefix: Any, error: type[Exception]
) -> None:
    built: list[object] = []
    monkeypatch.setattr(
        enqueue_only_pool, "EnqueueOnlyThreadPoolExecutor", lambda **kw: built.append(kw)
    )
    with pytest.raises(error):
        sdk.blocking_pool(2, prefix)
    assert built == []


def test_a_prefix_at_the_length_bound_names_the_threads() -> None:
    prefix = "p" * 64
    pool = sdk.blocking_pool(1, prefix)
    try:
        name = pool.submit(lambda: threading.current_thread().name).result(default_timeout())
        assert name == f"{prefix}_0"
    finally:
        pool.shutdown(wait=True)
