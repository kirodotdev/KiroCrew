"""The Messaging Channels page answers while the default executor is full.

The page sends every channel's config read at once and a browser keeps six
connections, so reads that wait on that executor hold back the whole dashboard.
The first read also builds the pool the reads run on: off the event loop, once.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import executors
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished, wait_until

_FACADE = "kiro_crew.dashboard.handlers.messaging"
READS = {
    **{
        name: (_FACADE, f"api_{name}_config_get")
        for name in (
            "slack",
            "discord",
            "telegram",
            "webex",
            "wecom",
            "feishu",
            "teams",
            "imessage",
        )
    },
    "weixin": ("kiro_crew.dashboard.handlers.weixin_qr", "weixin_config_get"),
    "whatsapp": ("kiro_crew.dashboard.handlers.whatsapp_setup", "whatsapp_config_get"),
}


async def run_channel_read(fn: Callable[[], str]) -> str:
    # Imported here, so a tree without the module fails a test and not the collection.
    from kiro_crew.dashboard import channel_config_read

    return await channel_config_read.run_channel_read(fn)


class _SubprocessPool(EnqueueOnlyThreadPoolExecutor):
    """One worker, and a record of every call submitted to it."""

    def __init__(self) -> None:
        super().__init__(max_workers=1, thread_name_prefix="mc-subproc")
        self.submitted: list[object] = []

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        self.submitted.append(fn)
        return super().submit(fn, *args, **kwargs)


@pytest.fixture
def subprocess_pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[_SubprocessPool]:
    """A process that has built the subprocess pool and not the channel settings pool."""
    borrowed = _SubprocessPool()
    monkeypatch.setattr(executors, "_subprocess_pool", borrowed)
    monkeypatch.setattr(executors, "_channel_settings_pool", None, raising=False)
    yield borrowed
    borrowed.shutdown()
    built = executors._channel_settings_pool
    if built is not None:
        built.shutdown()


def _thread_name() -> str:
    return threading.current_thread().name


def _record_builds(
    monkeypatch: pytest.MonkeyPatch, *, failures: int = 0, hold: threading.Event | None = None
) -> list[int]:
    """The thread that built each channel settings pool.

    The first *failures* builds raise, and a build waits inside for *hold*.
    """
    built_on: list[int] = []

    def build(*args: Any, **kwargs: Any) -> EnqueueOnlyThreadPoolExecutor:
        if kwargs.get("thread_name_prefix") == "mc-chanset":
            built_on.append(threading.get_ident())
            if len(built_on) <= failures:
                raise RuntimeError("can't start new thread")
            if hold is not None:
                hold.wait(default_timeout())
        return EnqueueOnlyThreadPoolExecutor(*args, **kwargs)

    monkeypatch.setattr(executors, "EnqueueOnlyThreadPoolExecutor", build)
    return built_on


def test_a_first_read_starts_no_thread_on_the_event_loop(
    subprocess_pool: _SubprocessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    built_on = _record_builds(monkeypatch)
    loop_thread = threading.get_ident()
    started_by_loop: list[str] = []
    start = threading.Thread.start

    def _start(thread: threading.Thread) -> None:
        if threading.get_ident() == loop_thread:
            started_by_loop.append(thread.name)
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", _start)
    ran_on = asyncio.run(finished(run_channel_read(_thread_name), "the first read"))

    assert ran_on.startswith("mc-chanset")
    assert started_by_loop == []
    assert len(built_on) == 1 and built_on != [loop_thread]


def test_first_reads_share_one_build_that_outlives_a_cancelled_reader(
    subprocess_pool: _SubprocessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    built_on = _record_builds(monkeypatch)
    release = threading.Event()

    async def _page() -> list[str]:
        # Hold the one worker, so the build is still queued, where a cancel would drop it.
        held = subprocess_pool.submit(release.wait, default_timeout())
        try:
            first, *others = [asyncio.create_task(run_channel_read(_thread_name)) for _ in READS]
            # The ten tasks run their first step in one pass of the loop, so by the time
            # this wait sees a submission each of them is waiting for a build.
            await async_wait_until(lambda: len(subprocess_pool.submitted) > 1)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        finally:
            release.set()
        answers = await finished(asyncio.gather(*others), "the other nine reads")
        assert held.result(default_timeout())
        return answers

    answers = asyncio.run(_page())
    assert len(answers) == len(READS) - 1
    assert all(name.startswith("mc-chanset") for name in answers), answers
    assert len(built_on) == 1
    assert len(subprocess_pool.submitted) == 2, "the held call and one build"


def test_a_failed_build_raises_for_its_readers_and_the_next_read_builds_again(
    subprocess_pool: _SubprocessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    built_on = _record_builds(monkeypatch, failures=1)
    release = threading.Event()

    async def _reads() -> str:
        # Hold the one worker, so the build cannot fail before both readers wait for it.
        subprocess_pool.submit(release.wait, default_timeout())
        try:
            shared = [asyncio.create_task(run_channel_read(_thread_name)) for _ in range(2)]
            # Both tasks run their first step in one pass of the loop, as above.
            await async_wait_until(lambda: len(subprocess_pool.submitted) > 1)
        finally:
            release.set()
        failed = await asyncio.gather(*shared, return_exceptions=True)
        assert [str(error) for error in failed] == ["can't start new thread"] * 2
        assert len(subprocess_pool.submitted) == 2, "the held call and one build"
        return await run_channel_read(_thread_name)

    assert asyncio.run(finished(_reads(), "the reads")).startswith("mc-chanset")
    assert len(built_on) == 2


def test_a_governance_lookup_returns_while_the_pool_is_being_built(
    subprocess_pool: _SubprocessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event loop makes that lookup, so it must not wait for this pool's thread starts."""
    release = threading.Event()
    built_on = _record_builds(monkeypatch, hold=release)
    monkeypatch.setattr(executors, "_governance_pool", None)
    found: list[ThreadPoolExecutor] = []
    lookup = threading.Thread(target=lambda: found.append(executors.governance_executor()))
    build = subprocess_pool.submit(executors.channel_settings_executor)
    try:
        wait_until(lambda: bool(built_on))
        lookup.start()
        lookup.join(default_timeout())
        returned = not lookup.is_alive()
        still_building = not build.done()
    finally:
        release.set()
    lookup.join(default_timeout())
    assert not lookup.is_alive()
    found[0].shutdown()
    assert still_building
    assert returned, "the lookup waited for the channel settings pool's build"
    assert build.result(default_timeout()) is executors._channel_settings_pool


def test_a_shutdown_during_a_build_stops_the_pool_it_builds(
    subprocess_pool: _SubprocessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    built_on = _record_builds(monkeypatch, hold=release)
    stop = threading.Thread(target=executors.shutdown_maintenance_executor)
    build = subprocess_pool.submit(executors.channel_settings_executor)
    try:
        wait_until(lambda: bool(built_on))
        stop.start()
        # Shut down just before the channel settings pool is taken.
        wait_until(lambda: subprocess_pool._shutdown)
    finally:
        release.set()
    stop.join(default_timeout())
    assert not stop.is_alive()
    assert executors._channel_settings_pool is None
    with pytest.raises(RuntimeError, match="after shutdown"):
        build.result(default_timeout()).submit(_thread_name)


def test_a_read_after_a_shutdown_builds_a_new_pool_on_a_new_loop(
    subprocess_pool: _SubprocessPool,
) -> None:
    asyncio.run(finished(run_channel_read(_thread_name), "the first read"))
    first = executors._channel_settings_pool
    assert first is not None
    # What shutdown_maintenance_executor does to this pool, leaving the others alone.
    executors._channel_settings_pool = None
    first.shutdown()

    ran_on = asyncio.run(finished(run_channel_read(_thread_name), "the read after shutdown"))
    assert ran_on.startswith("mc-chanset")
    assert executors._channel_settings_pool is not first


@pytest.mark.parametrize("channel", sorted(READS))
def test_a_first_channel_read_answers_while_the_default_executor_is_full(
    channel: str, subprocess_pool: _SubprocessPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, name = READS[channel]
    handler = getattr(importlib.import_module(module), name)
    loaded_on: list[str] = []
    load = KiroCrewConfig.load

    def _load(*args: object, **kwargs: object) -> KiroCrewConfig:
        loaded_on.append(threading.current_thread().name)
        return load(*args, **kwargs)

    async def _read() -> web.Response:
        pool = ThreadPoolExecutor(max_workers=1)
        asyncio.get_running_loop().set_default_executor(pool)
        release = threading.Event()
        app = web.Application()
        app["state"] = MagicMock(folders=[])
        request = make_mocked_request("GET", f"/api/{channel}/config", app=app)
        monkeypatch.setattr(KiroCrewConfig, "load", _load)
        try:
            pool.submit(release.wait)
            return await finished(handler(request), f"the first {channel} read")
        finally:
            release.set()

    response = asyncio.run(_read())
    assert response.status == 200
    assert "read_only" in json.loads(response.body)
    # Never on the event loop's own thread: a slow config disk would stop every request.
    assert loaded_on and all(name.startswith("mc-") for name in loaded_on), loaded_on
