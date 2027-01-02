"""Requests of the Crew API while a write of an event stream or a kept record hangs.

A write holds ``RETENTION_LOCK`` until the disk answers. Here a thread holds that lock
instead, or takes every thread of the streams' pool, and the loop's default executor has
few threads. Each request is answered ``503 instance_unavailable`` in time, what was
answered so never runs, and other work still gets a thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import itertools
import threading
import weakref
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from test_crew_api_conversations import PATH, _conversations, _create
from test_crew_api_responses import AS_OWNER, ASK, _ask
from test_crew_api_responses import client as _responses_client
from test_crew_api_turn_end_stall import THREADS, _held

from kiro_crew.dashboard import crew_api_stream_pool as pool
from kiro_crew.dashboard.crew_api_conversations import OWNER
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK
from kiro_crew.executors import crew_stream_executor
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
)

client = _responses_client  # the route fixture of the POST /v1/responses tests

EVENTS = "/v1/crew/events"
#: How long an ask that is to be given up waits. No test needs work to start within it.
SHORT = 0.3


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest_asyncio.fixture
async def few_threads() -> AsyncIterator[None]:
    threads = ThreadPoolExecutor(max_workers=THREADS)
    asyncio.get_running_loop().set_default_executor(threads)
    yield
    threads.shutdown(wait=False)


@contextlib.contextmanager
def _pool_full() -> Iterator[None]:
    """Every thread of the streams' pool in a write that hangs."""
    threads = crew_stream_executor()
    release = threading.Event()
    # The barrier's last party is this thread: past it, each pool thread is taken.
    taken = threading.Barrier(threads._max_workers + 1)

    def hang() -> None:
        taken.wait(default_timeout())
        release.wait()

    hung = [threads.submit(hang) for _ in range(threads._max_workers)]
    try:
        taken.wait(default_timeout())
        yield
    finally:
        release.set()
        for write in hung:
            write.result(default_timeout())


def _stalled(how: str) -> Any:
    return _held(RETENTION_LOCK) if how == "lock" else _pool_full()


async def _default_threads_are_free() -> None:
    """Every thread of the default executor runs a piece of this at the same time."""
    together = threading.Barrier(THREADS)
    await await_until(
        asyncio.gather(
            *(
                asyncio.to_thread(together.wait, default_timeout())  # flake-ok: parked on purpose
                for _ in range(THREADS)
            )
        )
    )


async def _pool_drained() -> None:
    """What was queued on the streams' pool before this call has run or never will."""
    threads = crew_stream_executor()
    together = threading.Barrier(threads._max_workers)
    done = [
        asyncio.wrap_future(threads.submit(together.wait, default_timeout()))
        for _ in range(threads._max_workers)
    ]
    await await_until(asyncio.gather(*done))


async def _call(client, method: str, path: str, body: Any = None, **headers: str):
    response = await client.request(method, path, json=body, headers={**AS_OWNER, **headers})
    return response, await response.json()


def _busy(response, body: Any) -> None:
    assert (response.status, body["error"]["code"]) == (503, "instance_unavailable"), body


#: A request of each kind that reads or writes under the lock. ``{conv}`` and ``{resp}``
#: name a conversation and its turn.
REQUESTS = {
    "events": ("GET", EVENTS + "?since=0", None),
    "events-sse": ("GET", EVENTS + "?since=0&stream=true", None),
    "conversation-events": ("GET", EVENTS + "?since=0&conversation={conv}", None),
    "conversations": ("GET", PATH, None),
    "conversation-create": ("POST", PATH, {}),
    "conversation-read": ("GET", PATH + "/{conv}", None),
    "conversation-update": ("POST", PATH + "/{conv}", {"metadata": {"k": "new"}}),
    "conversation-delete": ("DELETE", PATH + "/{conv}", None),
    "conversation-items": ("GET", PATH + "/{conv}/items", None),
    "response-read": ("GET", "/v1/responses/{resp}", None),
    "response-inputs": ("GET", "/v1/responses/{resp}/input_items", None),
    "turn": ("POST", "/v1/responses", ASK),
    "turn-continued": ("POST", "/v1/responses", {**ASK, "conversation": "{conv}"}),
    "turn-after": ("POST", "/v1/responses", {**ASK, "previous_response_id": "{resp}"}),
    "turn-background": ("POST", "/v1/responses", {**ASK, "background": True}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["lock", "pool"])
@pytest.mark.parametrize("kind", REQUESTS)
async def test_a_request_is_answered_503_and_never_runs(client, monkeypatch, kind, how) -> None:
    _response, made = await _create(client)
    _response, first = await _ask(client, {**ASK, "conversation": made["id"]})
    named = {"{conv}": made["id"], "{resp}": first["id"]}
    method, path, body = REQUESTS[kind]
    for mark, value in named.items():
        path = path.replace(mark, value)
    if body is not None:
        body = {key: named.get(str(value), value) for key, value in body.items()}
    before = _conversations(client).listed(OWNER)
    turns = len(client.turn.entered)
    monkeypatch.setattr(pool, "ASK_SECS", SHORT)  # flake-ok: it runs out however fast the host
    with _stalled(how):
        asked = asyncio.ensure_future(_call(client, method, path, body))
        _busy(*await await_until(asked))
    await _pool_drained()
    assert _conversations(client).listed(OWNER) == before
    assert len(client.turn.entered) == turns
    assert _conversations(client)._busy == set()
    monkeypatch.setattr(pool, "ASK_SECS", default_timeout())
    response = await client.request(method, path, json=body, headers=AS_OWNER)
    assert response.status == 200
    response.close()


@pytest.mark.asyncio
async def test_more_reads_than_threads_leave_the_default_executor_free(
    client, few_threads, monkeypatch
) -> None:
    monkeypatch.setattr(pool, "ASK_SECS", FALLBACK_TIMEOUT_SECS)
    reads = 3 * THREADS
    with _held(RETENTION_LOCK):
        asked = [
            asyncio.ensure_future(_call(client, "GET", EVENTS + "?since=0")) for _ in range(reads)
        ]
        threads = crew_stream_executor()
        await async_wait_until(lambda: threads._work_queue.qsize() >= reads - threads._max_workers)
        await _default_threads_are_free()
        assert not any(read.done() for read in asked)
    # The lock came back in time, so each of them is answered.
    for response, body in await await_until(asyncio.gather(*asked)):
        assert response.status == 200, body


@pytest.mark.asyncio
async def test_a_retry_with_the_same_key_makes_one_conversation(client, monkeypatch) -> None:
    key = {"Idempotency-Key": "once"}
    with monkeypatch.context() as short, _held(RETENTION_LOCK):
        short.setattr(pool, "ASK_SECS", SHORT)  # flake-ok: the lock is held until it runs out
        asked = asyncio.ensure_future(_call(client, "POST", PATH, {}, **key))
        _busy(*await await_until(asked))
    await _pool_drained()
    assert _conversations(client).listed(OWNER) == []
    response, made = await _call(client, "POST", PATH, {}, **key)
    assert response.status == 200, made
    _response, again = await _call(client, "POST", PATH, {}, **key)
    assert again["id"] == made["id"]
    assert [record["id"] for record in _conversations(client).listed(OWNER)] == [made["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["work", "deadline"])
async def test_work_that_starts_as_its_time_ends_is_done_or_never_runs(monkeypatch, first) -> None:
    """Both sides come to the decision; whichever is first, the answer says what happened."""
    decided, given_up = threading.Event(), threading.Event()
    in_loop = threading.get_ident()
    ran: list[bool] = []

    class Start(pool._Start):
        def first(self) -> bool:
            on_loop = threading.get_ident() == in_loop
            mine, other = (given_up, decided) if on_loop else (decided, given_up)
            if on_loop is (first == "work"):
                # The side that comes second waits until the first has decided.
                assert other.wait(default_timeout())
            won = super().first()
            mine.set()
            return won

    monkeypatch.setattr(pool, "_Start", Start)
    monkeypatch.setattr(pool, "ASK_SECS", SHORT)  # flake-ok: Start sets the order, not the time
    finish = threading.Event()

    def work() -> str:
        ran.append(True)
        assert finish.wait(default_timeout())
        return "done"

    asked = asyncio.ensure_future(pool.stream_ask(None, work))
    if first == "work":
        await async_wait_until(given_up.is_set)
        assert not asked.done()
        finish.set()
        assert await await_until(asked) == "done"
        assert ran == [True]
    else:
        with pytest.raises(pool.StreamBusy):
            await await_until(asked)
        await _pool_drained()
        assert ran == []


@pytest.mark.asyncio
async def test_the_asks_of_one_request_share_its_time(monkeypatch) -> None:
    monkeypatch.setattr(pool, "ASK_SECS", FALLBACK_TIMEOUT_SECS)
    request: Any = {}
    with monkeypatch.context() as clock:
        # A second passes at each look at the clock, so an ask that runs uses some up.
        clock.setattr(pool, "time", SimpleNamespace(monotonic=itertools.count().__next__))
        assert await pool.stream_ask(request, lambda: "free") == "free"
    assert 0 < request[pool._LEFT_KEY] < FALLBACK_TIMEOUT_SECS
    request[pool._LEFT_KEY] = SHORT
    with _held(RETENTION_LOCK):
        with pytest.raises(pool.StreamBusy):
            await await_until(asyncio.ensure_future(pool.stream_ask(request, lambda: None)))
        # Not exactly 0: a coarse clock can end the wait a few milliseconds early.
        assert request[pool._LEFT_KEY] < SHORT
        # The time is used up: the next one is given up without a wait of its own.
        with pytest.raises(pool.StreamBusy):
            await await_until(asyncio.ensure_future(pool.stream_ask(request, lambda: None)))


class _Payload:
    def __call__(self) -> None:
        raise AssertionError("an ask that was given up ran")


@pytest.mark.asyncio
async def test_the_pool_holds_a_bounded_number_of_asks_and_nothing_of_those_given_up(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pool, "_asks", threading.BoundedSemaphore(3))
    given_up = []
    with _pool_full():
        with monkeypatch.context() as short:
            short.setattr(pool, "ASK_SECS", 0.01)  # flake-ok: the pool is held until it runs out
            for _ in range(3):
                payload = _Payload()
                given_up.append(weakref.ref(payload))
                with pytest.raises(pool.StreamBusy):
                    await await_until(asyncio.ensure_future(pool.stream_ask(None, payload)))
                del payload
        gc.collect()
        assert [ref() for ref in given_up] == [None] * 3
        # The three are still in the queue, so the next one does not wait: its time is long.
        longer = 10 * FALLBACK_TIMEOUT_SECS
        monkeypatch.setattr(pool, "ASK_SECS", longer)  # flake-ok: must outlast the wait below
        with pytest.raises(pool.StreamBusy):
            await await_until(asyncio.ensure_future(pool.stream_ask(None, _Payload())))
        # A write is never refused.
        write = asyncio.ensure_future(pool.stream_write(lambda: "written"))
    assert await await_until(write) == "written"
    await _pool_drained()
    asked = asyncio.ensure_future(pool.stream_ask(None, lambda: "asked"))
    assert await await_until(asked) == "asked"


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["lock", "pool"])
async def test_a_cancelled_ask_never_runs_and_a_cancelled_write_does(how) -> None:
    ran: list[str] = []
    with _stalled(how):
        tasks = [
            asyncio.ensure_future(pool.stream_ask(None, ran.append, "ask")),
            asyncio.ensure_future(pool.stream_write(ran.append, "write")),
        ]
        await asyncio.sleep(0)  # each has handed its work to the pool
        for task in tasks:
            task.cancel()
        for task in tasks:
            with pytest.raises(asyncio.CancelledError):
                await await_until(task)
    await _pool_drained()
    assert ran == ["write"]
