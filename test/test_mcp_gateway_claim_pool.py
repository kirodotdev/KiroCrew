"""A claim and an agent binding are sent while the teardown pool is busy.

Both read the runtime's start token off the event loop before they send. They
did that on ``executors.subprocess_executor()``, whose workers teardown can hold
on a wedged kernel resource, so a claim queued behind them timed out before its
frame was built and a binding waited for them with no budget at all.

The pool is built by the first claim or binding that needs it. Building it starts
threads, which a host near its commit limit can take seconds over, so the build
runs on a worker thread and never on the event loop every chat shares.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from kiro_crew import executors
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import claim_pool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")


@pytest.mark.asyncio
async def test_a_busy_subprocess_pool_holds_neither_a_claim_nor_a_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claims: list[dict[str, Any]] = []
    bindings: list[tuple[Any, ...]] = []

    async def _claim_frame(_socket_path: str, frame: dict[str, Any]) -> bool:
        claims.append(frame)
        return True

    async def _binding(*args: Any) -> bool:
        bindings.append(args)
        return True

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _claim_frame)
    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)

    pool = executors.subprocess_executor()
    release = threading.Event()
    all_running = threading.Barrier(executors._MAX_SUBPROCESS_WORKERS + 1)

    def _occupy() -> None:
        all_running.wait(timeout=FALLBACK_TIMEOUT_SECS)
        if not release.wait(timeout=FALLBACK_TIMEOUT_SECS):
            raise TimeoutError("the test never released the teardown pool's workers")

    jobs = [pool.submit(_occupy) for _ in range(executors._MAX_SUBPROCESS_WORKERS)]
    try:
        all_running.wait(timeout=30)
        pid = os.getpid()
        sent = await finished(
            claim_mod.send_claim("/s", pid, "dashboard:x", None, "tok"),
            what="the claim sent while the teardown pool is busy",
        )
        bound = await finished(
            claim_mod.send_agent_binding(
                "/s",
                pid,
                "tok",
                frozenset({"agent"}),
                acp_backend="kiro",
                sandbox_mode="standard",
            ),
            what="the agent binding sent while the teardown pool is busy",
        )
    finally:
        release.set()
        for job in jobs:
            job.result(timeout=30)

    assert sent is True
    assert [frame["caller"]["session_key"] for frame in claims] == ["dashboard:x"]
    assert bound is True
    assert len(bindings) == 1


def test_the_claim_pool_is_created_once_and_named() -> None:
    pool = claim_pool.claim_executor()
    assert pool is claim_pool.claim_executor()
    assert pool._thread_name_prefix == "mc-claim"
    assert pool._max_workers == claim_pool.MAX_CLAIM_WORKERS


@pytest.fixture
def cold_claim_pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[threading.Thread]]:
    """No claim pool yet, as after a gateway start; yields the thread of each build.

    Building the pool starts its threads on the building thread, so the thread a
    build runs on is the thread that waits for those starts. The pool the test
    builds is shut down after it, and the process's own pool is put back.
    """
    built_on: list[threading.Thread] = []

    class _RecordingPool(EnqueueOnlyThreadPoolExecutor):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            built_on.append(threading.current_thread())
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(claim_pool, "_pool", None)
    monkeypatch.setattr(claim_pool, "EnqueueOnlyThreadPoolExecutor", _RecordingPool)
    yield built_on
    built = claim_pool._pool
    if built is not None:
        built.shutdown(wait=True)


@pytest.mark.asyncio
async def test_a_claim_sent_before_any_broker_start_builds_the_claim_pool_off_the_event_loop(
    cold_claim_pool: list[threading.Thread], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first claim after a gateway start builds the pool, and the event loop that
    serves every chat must not wait for the build's thread starts."""
    claims: list[dict[str, Any]] = []

    async def _claim_frame(_socket_path: str, frame: dict[str, Any]) -> bool:
        claims.append(frame)
        return True

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _claim_frame)
    sent = await finished(
        claim_mod.send_claim("/s", os.getpid(), "dashboard:chat-early", None, "tok-early"),
        what="the first claim after a gateway start",
    )
    assert sent is True
    assert [frame["stub_session_token"] for frame in claims] == ["tok-early"]
    assert len(cold_claim_pool) == 1, "the claim did not build the claim pool exactly once"
    assert cold_claim_pool[0] is not threading.current_thread(), "built on the event loop"


@pytest.mark.asyncio
async def test_a_first_agent_binding_builds_the_claim_pool_off_the_event_loop(
    cold_claim_pool: list[threading.Thread], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _binding(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)
    bound = await finished(
        claim_mod.send_agent_binding(
            "/s",
            os.getpid(),
            "tok-early-binding",
            frozenset({"agent"}),
            acp_backend="kiro",
            sandbox_mode="standard",
        ),
        what="the first agent binding after a gateway start",
    )
    assert bound is True
    assert len(cold_claim_pool) == 1, "the binding did not build the claim pool exactly once"
    assert cold_claim_pool[0] is not threading.current_thread(), "built on the event loop"
