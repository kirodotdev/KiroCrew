"""The two reads the Bot editor's Abilities pane waits on answer within a deadline.

``GET /api/agents/{name}/capabilities`` and ``GET .../worker-kit`` read the
Bot's own file off the event loop. On a hung mount that read blocks in the
kernel, and the pane shows its spinner for as long as the GET is pending. Each
GET therefore gives up on its read at a deadline and answers ``503
capabilities_unavailable``, which the pane shows as an error, while the read is
still blocked. The stubbed read below blocks until the test releases it, so the
deadline always expires first however slow the host is.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import mate_worker_kit
from kiro_crew.dashboard.handlers import _bounded_read as bounded_read_module
from kiro_crew.dashboard.handlers import agent_capabilities as capabilities_handler
from kiro_crew.dashboard.routes.agents import register
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished, wait_until


class _BlockedRead:
    """A read that blocks until released, recording whether it ever returned."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.returned = False
        self.threads: list[str] = []

    def __call__(self, *_args: object) -> dict:
        self.threads.append(threading.current_thread().name)
        self.release.wait()
        self.returned = True
        return {}


@pytest.fixture
def capability_pool(monkeypatch):
    """A capability-read pool of the test's own, its one worker idle before any read.

    The pool's idle count then matches its idle workers, so each held read past the
    first starts a worker of its own, whatever reads earlier tests ran on the
    module's pool.
    """
    pool = EnqueueOnlyThreadPoolExecutor(
        max_workers=bounded_read_module._MAX_READ_WORKERS, thread_name_prefix="mc-capread"
    )
    wait_until(lambda: pool._idle_semaphore._value == 1, describe=lambda: "no idle worker")
    monkeypatch.setattr(bounded_read_module, "_pool", pool)
    yield pool
    pool.shutdown(wait=False, cancel_futures=True)


def _app(read: _BlockedRead) -> web.Application:
    @web.middleware
    async def owner(request, handler):
        request["user"], request["app"] = "owner", ""
        return await handler(request)

    app = web.Application(middlewares=[owner])
    app["state"] = SimpleNamespace(owner_id="owner", push_refresh=lambda _topic: None)
    app[capabilities_handler._SERVICE] = SimpleNamespace(get=read)
    register(app)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route, body, what",
    [
        (
            "/api/agents/pixel/capabilities",
            {
                "error": "capabilities_unavailable",
                "code": "capabilities_unavailable",
                "reason": "timed_out",
            },
            "Capabilities",
        ),
        (
            "/api/agents/pixel/worker-kit",
            {
                "error": "capabilities_unavailable",
                "code": "capabilities_unavailable",
                "detail": "",
                "reason": "timed_out",
            },
            "Worker-kit",
        ),
    ],
)
async def test_a_stalled_read_answers_503_while_it_is_still_blocked(
    monkeypatch, caplog, route, body, what
):
    read = _BlockedRead()
    monkeypatch.setattr(mate_worker_kit, "view", read)
    monkeypatch.setattr(
        bounded_read_module, "GET_TIMEOUT_SECS", 0.05
    )  # flake-ok: the read blocks until released, so the deadline always expires first
    caplog.set_level(logging.WARNING, logger=bounded_read_module.__name__)
    async with TestClient(TestServer(_app(read))) as client:
        try:
            response = await finished(client.get(route), f"GET {route} with its read blocked")
            assert response.status == 503
            assert await response.json() == body
            assert not read.returned
        finally:
            # Inside the client: the server waits for its handler on close, and a
            # handler without a deadline waits for this read.
            read.release.set()
    # The gateway log names the Bot, so the owner can find which one was slow.
    assert f"{what} read for Bot 'pixel' did not finish in 0 s" in caplog.text


@pytest.mark.asyncio
async def test_a_read_that_finishes_past_the_deadline_logs_how_long_it_took(monkeypatch, caplog):
    clock = iter([100.0, 135.6])
    monkeypatch.setattr(bounded_read_module, "_monotonic", lambda: next(clock))
    caplog.set_level(logging.WARNING, logger=bounded_read_module.__name__)
    result = await bounded_read_module.bounded_read(
        lambda member: {"member": member}, "pixel", what="Capabilities"
    )
    assert result == {"member": "pixel"}
    assert "Capabilities read for Bot 'pixel' finished after 35.6 s, past the 20 s limit" in (
        caplog.text
    )


@pytest.mark.asyncio
async def test_a_read_within_the_deadline_logs_nothing(caplog):
    caplog.set_level(logging.WARNING, logger=bounded_read_module.__name__)
    result = await bounded_read_module.bounded_read(
        lambda member: member, "pixel", what="Capabilities"
    )
    assert result == "pixel"
    assert [r for r in caplog.records if r.name == bounded_read_module.__name__] == []


@pytest.mark.asyncio
async def test_held_reads_leave_the_default_executor_free(capability_pool):
    # Four held reads of four Bots, and a default executor of four workers: were the
    # reads on it, the unrelated call below would have no worker to run on.
    workers = 4
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mc-default")
    )
    read = _BlockedRead()
    reads = [
        asyncio.ensure_future(
            bounded_read_module.bounded_read(
                read, f"bot-{n}", what="Capabilities", timeout=default_timeout()
            )
        )
        for n in range(workers)
    ]
    try:
        await async_wait_until(lambda: len(read.threads) == workers, describe=lambda: read.threads)
        assert all(name.startswith("mc-capread") for name in read.threads), read.threads
        await finished(
            asyncio.to_thread(lambda: None), "a default-executor call while every read is held"
        )
    finally:
        read.release.set()
    assert await finished(asyncio.gather(*reads), "the reads once released") == [{}] * workers


@pytest.mark.asyncio
async def test_a_bot_with_three_held_reads_is_answered_without_another(capability_pool, caplog):
    read = _BlockedRead()
    held = [
        asyncio.ensure_future(
            bounded_read_module.bounded_read(
                read, "stuck", what="Capabilities", timeout=default_timeout()
            )
        )
        for _ in range(3)
    ]
    caplog.set_level(logging.WARNING, logger=bounded_read_module.__name__)
    try:
        await async_wait_until(lambda: len(read.threads) == 3, describe=lambda: read.threads)
        with pytest.raises(TimeoutError):
            await finished(
                bounded_read_module.bounded_read(read, "stuck", what="Worker-kit"),
                "a fourth read of a Bot with three held",
            )
        assert len(read.threads) == 3
        assert "Worker-kit read for Bot 'stuck' not started" in caplog.text
        # The pool still has a worker for another Bot.
        assert (
            await finished(
                bounded_read_module.bounded_read(
                    lambda member: member, "pixel", what="Capabilities"
                ),
                "another Bot's read while three are held",
            )
            == "pixel"
        )
    finally:
        read.release.set()
    assert await finished(asyncio.gather(*held), "the held reads once released") == [{}] * 3
    assert (
        await finished(
            bounded_read_module.bounded_read(lambda member: member, "stuck", what="Capabilities"),
            "a read of the Bot once its reads returned",
        )
        == "stuck"
    )
