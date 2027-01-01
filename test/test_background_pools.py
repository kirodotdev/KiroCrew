"""Session listing, the hourly scratch sweeps and the consolidation snapshot stay off the
loop's default executor.

Every test runs with a default executor whose ``submit`` fails the test: a worker taken
from it is the defect (``loop_watchdog: default executor busy``). The end-to-end burst
(a cold index and many concurrent listings) is run against a real gateway by the
evidence under ``~/.kirocrew/evidence/issues-63755-63757/63756``; the sweep and the
snapshot are pinned here only.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import background_pools as pools
from kiro_crew import history_listing_async as listing_async
from kiro_crew.chat_list_pool import chat_list_executor
from kiro_crew.history import ConversationLog
from kiro_crew.history_listing_index import SessionListingIndex
from kiro_crew.testing.wait import async_wait_until, wait_until


class _HeldDefault(ThreadPoolExecutor):
    """A default executor every worker of which is busy: any work handed to it fails."""

    def submit(self, *_args: object, **_kwargs: object) -> Any:
        raise AssertionError("work was queued on the loop's default executor")


@pytest.fixture(autouse=True)
def _flights_end_with_the_test():
    yield
    # The listing is published before its flight leaves the registry, on a pool worker.
    wait_until(
        lambda: not listing_async._running and not listing_async._queued,
        describe=lambda: f"running={listing_async._running} queued={listing_async._queued}",
    )


def _hold_default() -> None:
    # The listing pool is built once, off the loop, on the default executor
    # (``chat_list_pool_off_loop``); a running gateway has it from its first sidebar read.
    chat_list_executor()
    asyncio.get_running_loop().set_default_executor(_HeldDefault())


class _Log:
    """A log whose listing blocks until released, and counts how often it ran."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self.calls = 0
        self.rows: list[dict[str, Any]] = [{"key": "a", "tags": [1]}]
        self.fail: Exception | None = None
        self.threads: list[str] = []

    def list_sessions_indexed(self) -> list[dict[str, Any]]:
        self.calls += 1
        self.threads.append(threading.current_thread().name)
        rows = [dict(row) for row in self.rows]  # what the directory held when it began
        self.started.set()
        assert self.release.wait(10)
        if self.fail is not None:
            raise self.fail
        return rows


async def _until(event: threading.Event) -> None:
    await async_wait_until(event.is_set, describe=lambda: "the listing never started")


async def _joined_the_next_listing() -> None:
    await async_wait_until(lambda: bool(listing_async._queued), describe=lambda: "nobody queued")


@pytest.mark.asyncio
async def test_a_burst_of_listings_holds_no_default_worker() -> None:
    _hold_default()
    log = _Log()
    burst = [asyncio.ensure_future(listing_async.list_sessions_indexed(log)) for _ in range(40)]
    await _until(log.started)
    log.release.set()
    results = await asyncio.gather(*burst)
    assert all(r == [{"key": "a", "tags": [1]}] for r in results)
    # One running listing and one the rest joined, never one per caller.
    assert log.calls == 2
    assert all(t.startswith("mc-chatlist") for t in log.threads)


@pytest.mark.asyncio
async def test_each_caller_gets_its_own_copies() -> None:
    _hold_default()
    log = _Log()
    log.release.set()
    first, second = await asyncio.gather(
        listing_async.list_sessions_indexed(log), listing_async.list_sessions_indexed(log)
    )
    first[0]["key"] = "changed"
    first.append({})
    assert second == [{"key": "a", "tags": [1]}]


@pytest.mark.asyncio
async def test_a_caller_joins_a_listing_that_starts_after_it_arrived() -> None:
    _hold_default()
    # A listing that began before the caller could miss a write the caller just made.
    log = _Log()
    running = asyncio.ensure_future(listing_async.list_sessions_indexed(log))
    await _until(log.started)
    log.rows = [{"key": "written-after-the-first-began"}]
    late = asyncio.ensure_future(listing_async.list_sessions_indexed(log))
    await _joined_the_next_listing()
    log.release.set()
    assert await running == [{"key": "a", "tags": [1]}]
    assert await late == [{"key": "written-after-the-first-began"}]


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_listing_for_the_others() -> None:
    _hold_default()
    log = _Log()
    first = asyncio.ensure_future(listing_async.list_sessions_indexed(log))
    second = asyncio.ensure_future(listing_async.list_sessions_indexed(log))
    await _until(log.started)
    first.cancel()
    log.release.set()
    assert await second == [{"key": "a", "tags": [1]}]
    with pytest.raises(asyncio.CancelledError):
        await first


@pytest.mark.asyncio
async def test_a_failed_listing_raises_to_its_callers_and_the_next_call_starts_afresh() -> None:
    _hold_default()
    log = _Log()
    log.fail = OSError("boom")
    log.release.set()
    with pytest.raises(OSError, match="boom"):
        await listing_async.list_sessions_indexed(log)
    log.fail = None
    assert await listing_async.list_sessions_indexed(log) == [{"key": "a", "tags": [1]}]


@pytest.mark.asyncio
async def test_a_cold_index_holds_one_listing_worker_and_no_default_worker(tmp_path) -> None:
    _hold_default()
    # The real index: its lock is held (a build running), so each listing would wait on it.
    log = ConversationLog(base_dir=tmp_path)
    (tmp_path / "dashboard_chat-1-1.jsonl").write_text('{"_type": "metadata"}\n', encoding="utf-8")
    log._listing_index = SessionListingIndex(log, submit=lambda job: None)
    index_lock = log._listing_index._lock
    index_lock.acquire()
    try:
        burst = [asyncio.ensure_future(listing_async.list_sessions_indexed(log)) for _ in range(40)]
        await _joined_the_next_listing()  # the first listing is parked on the lock
    finally:
        index_lock.release()
    rows = await asyncio.gather(*burst)
    assert all([r["key"] for r in result] == ["dashboard_chat-1-1"] for result in rows)


@pytest.mark.asyncio
async def test_the_shared_crew_catalog_read_holds_no_default_worker() -> None:
    _hold_default()
    from kiro_crew.shared_crew.routes_identity import _catalog_rows

    log = _Log()
    log.release.set()
    assert await _catalog_rows(SimpleNamespace(conversation_log=log)) == [{"key": "a", "tags": [1]}]


@pytest.mark.asyncio
async def test_the_sweep_and_the_kill_reclaim_run_on_their_own_pools() -> None:
    _hold_default()
    hold = threading.Event()
    started = threading.Event()

    def hourly() -> str:
        started.set()
        assert hold.wait(10)
        return threading.current_thread().name

    sweep = asyncio.ensure_future(pools.run_in_sweep_pool(hourly))
    await _until(started)
    # The kill-time call does not queue behind the hourly sweep, which holds the one worker.
    killed = await pools.run_in_reclaim_pool(lambda: threading.current_thread().name)
    assert killed.startswith("mc-reclaim")
    hold.set()
    assert (await sweep).startswith("mc-sweep")


@pytest.mark.asyncio
async def test_a_pool_is_built_off_the_event_loop_and_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built_on: list[threading.Thread] = []

    def build(**kwargs: Any) -> ThreadPoolExecutor:
        built_on.append(threading.current_thread())
        return ThreadPoolExecutor(**kwargs)

    monkeypatch.setattr(pools, "EnqueueOnlyThreadPoolExecutor", build)
    pool = await pools._sweep_pool().off_loop()
    assert await pools._sweep_pool().off_loop() is pool
    assert len(built_on) == 1
    assert built_on[0] is not threading.current_thread()


def test_the_hourly_wake_takes_no_default_worker() -> None:
    from kiro_crew.slack.gateway_runtime import process_entry

    tree = ast.parse(inspect.getsource(process_entry))
    hourly = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_agent_scratch_sweep"
    )
    offenders = [
        call.lineno
        for call in ast.walk(hourly)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "to_thread"
    ]
    assert offenders == []


@pytest.mark.asyncio
async def test_the_semantic_snapshot_takes_no_default_worker() -> None:
    _hold_default()
    import logging

    from kiro_crew.executors import run_in_memory_background_pool
    from kiro_crew.history_consolidation_memory import _semantic_snapshot

    threads: list[str] = []

    def get_all_semantic(**_kwargs: Any) -> list[dict[str, Any]]:
        threads.append(threading.current_thread().name)
        return []

    store = SimpleNamespace(space_generation=0, get_all_semantic=get_all_semantic)
    await _semantic_snapshot(
        logging.getLogger("test"),
        store,
        private_policy=False,
        run_pool=run_in_memory_background_pool,
    )
    assert threads
    assert all(name.startswith("mc-membg") for name in threads)


@pytest.mark.asyncio
async def test_an_app_scoped_listing_takes_no_default_worker(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The direct scan and the ownership check read transcripts: both run on the listing pool.
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import sessions as sessions_facade
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    _hold_default()
    threads: list[str] = []
    log = ConversationLog(base_dir=tmp_path)
    (tmp_path / "dashboard_chat-1-1.jsonl").write_text('{"_type": "metadata"}\n', encoding="utf-8")
    scan = log.list_sessions

    def scanning(*args: Any, **kwargs: Any) -> Any:
        threads.append(threading.current_thread().name)
        return scan(*args, **kwargs)

    def owned(_log: Any, _app: str, rows: list[dict]) -> list[dict]:
        threads.append(threading.current_thread().name)
        return rows

    monkeypatch.setattr(log, "list_sessions", scanning)
    monkeypatch.setattr(sessions_facade, "_app_owned_sessions", owned)
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={})
    request = make_mocked_request("GET", "/api/sessions?limit=5", app=app)
    request["app"] = "some-app"
    response = await history_reads.api_sessions(request)
    assert response.status == 200
    assert len(threads) == 2
    assert all(name.startswith("mc-chatlist") for name in threads), threads
