"""A claim and an agent binding are sent while the teardown pool is busy.

Both read the runtime's start token off the event loop before they send. They
did that on ``executors.subprocess_executor()``, whose workers teardown can hold
on a wedged kernel resource, so a claim queued behind them timed out before its
frame was built and a binding waited for them with no budget at all.
"""

from __future__ import annotations

import os
import threading
from typing import Any

import pytest

from kiro_crew import executors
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
