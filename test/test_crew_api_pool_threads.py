"""No call of the Crew API starts the threads of its pools on the event loop.

Building a pool starts threads, which can take seconds or be refused. The gateway's start
builds both pools off the loop. Here every place on the loop that hands them work is asked
in each state a pool can be in: built, not built because the host refused, and shut down.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import Mock

import pytest

from kiro_crew import executors
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_response_background as background
from kiro_crew.dashboard import crew_api_stream_pool as pool
from kiro_crew.dashboard import local_authorization_streams as grant_streams
from kiro_crew.dashboard.crew_api_responses import _TurnStream
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

Work = Callable[[], None]


async def _turn_first(work: Work) -> None:
    await _TurnStream(Mock(), "conv", "resp")._then(work)


async def _turn_next(work: Work) -> None:
    turn = _TurnStream(Mock(), "conv", "resp")
    turn._last = before = asyncio.get_running_loop().create_future()
    written = turn._then(work)
    before.set_result(None)
    await asyncio.sleep(0)  # the callback that hands the work on
    if (threads := executors._crew_stream_pool) is None or not threads._shutdown:
        await written  # a pool that was shut down refused it there, and nothing follows


async def _background(work: Work) -> None:
    background._queue_write("stream", work)
    await asyncio.gather(*background._HELD)


async def _grant_change(work: Work) -> None:
    future = grant_streams.later(Mock(), work)
    if future is not None:
        await asyncio.wrap_future(future)


async def _revoke(work: Work) -> None:
    revokes = await executors.crew_revoke_pool_off_loop()
    await asyncio.wrap_future(revokes.submit(work))


async def _start(work: Work) -> None:
    turn_events._open_streams = work  # put back by the test's monkeypatch
    await turn_events.open_chat_turn_streams(None)
    await asyncio.gather(*turn_events._OPEN_TASKS)


#: Every place on the event loop that hands work to one of the two pools.
SITES: dict[str, Callable[[Work], Awaitable[Any]]] = {
    "ask": lambda work: pool.stream_ask(None, work),
    "write": lambda work: pool.stream_write(work),
    "turn-first": _turn_first,
    "turn-next": _turn_next,
    "background": _background,
    "grant-change": _grant_change,
    "revoke": _revoke,
    "start": _start,
}


class _Host:
    """Builds the Crew API's pools, or refuses their threads, and notes where."""

    def __init__(self) -> None:
        self.refuses = False
        self.built_on: list[int] = []
        self._build = executors.EnqueueOnlyThreadPoolExecutor

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if kwargs["thread_name_prefix"].startswith("mc-crew"):
            self.built_on.append(threading.get_ident())
            if self.refuses:
                raise RuntimeError("can't start new thread")
        return self._build(*args, **kwargs)


@pytest.fixture
def host(monkeypatch) -> Iterator[_Host]:
    executors.shutdown_maintenance_executor()
    executors.subprocess_executor()  # the gateway builds it before these pools
    built = _Host()
    monkeypatch.setattr(executors, "EnqueueOnlyThreadPoolExecutor", built)
    monkeypatch.setattr(pool, "ASK_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(turn_events, "_open_streams", turn_events._open_streams)
    monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
    monkeypatch.setattr(background, "_HELD", set())
    yield built
    executors.shutdown_maintenance_executor()


async def _asked(site: str, work: Work) -> None:
    """Hand *work* over at *site*, and wait until it ran or was refused."""
    with contextlib.suppress(RuntimeError):
        await await_until(asyncio.ensure_future(SITES[site](work)))


@pytest.mark.asyncio
@pytest.mark.parametrize("site", SITES)
async def test_a_pool_built_at_the_start_is_used_as_it_is(host, site) -> None:
    await asyncio.to_thread(executors.warm_crew_executors)
    host.built_on.clear()
    ran = threading.Event()
    await _asked(site, ran.set)
    assert ran.is_set()
    assert host.built_on == []


@pytest.mark.asyncio
@pytest.mark.parametrize("site", SITES)
async def test_a_pool_the_start_could_not_build_is_tried_again_off_the_loop(host, site) -> None:
    host.refuses = True
    await asyncio.to_thread(executors.warm_crew_executors)
    host.built_on.clear()
    dropped, ran = threading.Event(), threading.Event()
    await _asked(site, dropped.set)
    assert host.built_on
    host.refuses = False
    await _asked(site, ran.set)
    assert ran.is_set()
    assert threading.get_ident() not in host.built_on
    assert not dropped.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("site", SITES)
async def test_a_pool_that_was_shut_down_is_not_built_again(host, site) -> None:
    await asyncio.to_thread(executors.warm_crew_executors)
    for threads in (executors.crew_stream_executor(), executors.crew_revoke_executor()):
        threads.shutdown()
    host.built_on.clear()
    ran = threading.Event()
    await _asked(site, ran.set)
    assert host.built_on == []
    assert not ran.is_set()


@pytest.mark.asyncio
async def test_work_cancelled_while_its_pool_is_built_never_runs(host) -> None:
    building, release = threading.Event(), threading.Event()
    build = executors.crew_stream_executor
    ran = threading.Event()

    def slow_build() -> Any:
        building.set()
        release.wait()
        return build()

    with pytest.MonkeyPatch.context() as slow:
        slow.setattr(executors, "crew_stream_executor", slow_build)
        try:
            asked = executors.submit_crew_stream(ran.set)
            await async_wait_until(building.is_set)
            assert asked.cancel()
        finally:
            release.set()
        # A pool thread reached the cancelled call: only that moves it on to this state.
        await async_wait_until(lambda: asked._state == "CANCELLED_AND_NOTIFIED")
    assert not ran.is_set()
