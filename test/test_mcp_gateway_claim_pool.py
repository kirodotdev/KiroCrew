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
from collections.abc import Awaitable, Iterator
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


@pytest.mark.asyncio
async def test_a_host_that_refuses_the_claim_pool_a_thread_fails_the_claim_not_the_chat_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Thread or commit exhaustion refuses the pool's first thread with RuntimeError.
    The chat start awaits the agent binding and then the claim, so neither may raise
    into it. The claim fails as an unanswered one does, returning False. The binding
    needs the pool only for its confinement read, so it is still recorded and sent,
    and the session's next claim, once the host gives the pool a thread, re-sends it."""
    refusals: list[str] = []
    claims: list[dict[str, Any]] = []
    bindings: list[tuple[Any, ...]] = []
    token = "tok-refused"

    def _refused_pool(*_args: Any, **_kwargs: Any) -> Any:
        refusals.append(threading.current_thread().name)
        raise RuntimeError("can't start new thread")

    async def _claim_frame(_socket_path: str, frame: dict[str, Any]) -> bool:
        claims.append(frame)
        return True

    async def _binding(*args: Any) -> bool:
        bindings.append(args)
        return True

    async def _outcome(call: Awaitable[bool], what: str) -> bool | BaseException:
        try:
            return await finished(call, what=what)
        except (RuntimeError, MemoryError) as exc:
            return exc

    real_pool = claim_pool.EnqueueOnlyThreadPoolExecutor
    monkeypatch.setattr(claim_pool, "_pool", None)
    monkeypatch.setattr(claim_pool, "EnqueueOnlyThreadPoolExecutor", _refused_pool)
    monkeypatch.setattr(claim_mod, "_send_claim_frame", _claim_frame)
    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)
    pid = os.getpid()
    try:
        bound = await _outcome(
            claim_mod.send_agent_binding(
                "/s", pid, token, frozenset({"agent"}), acp_backend="kiro", sandbox_mode="standard"
            ),
            "the agent binding on a host that refuses the claim pool a thread",
        )
        claimed = await _outcome(
            claim_mod.send_claim("/s", pid, "dashboard:chat-refused", None, token),
            "the claim on a host that refuses the claim pool a thread",
        )
        assert bound is True, f"the agent binding raised {bound!r} into the chat start"
        assert claimed is False, f"the claim raised {claimed!r} into the chat start"
        assert claims == [], "a claim frame was sent with no pool to build it"
        assert [args[3] for args in bindings] == [frozenset({"agent"})]
        # The binding's start-token read, its tier read, then the claim's frame build.
        assert len(refusals) == 3, "a read did not try the build"

        monkeypatch.setattr(claim_pool, "EnqueueOnlyThreadPoolExecutor", real_pool)
        reclaimed = await finished(
            claim_mod._claim_and_rebind("/s", pid, "dashboard:chat-refused", None, token),
            what="the session's next claim once the host gives the pool a thread",
        )
        assert reclaimed is True
        assert [frame["stub_session_token"] for frame in claims] == [token]
        assert len(bindings) == 2, "the next claim did not re-send the binding"
    finally:
        claim_mod._BOUND_AGENTS.pop(token, None)
        claim_mod._SENT_CLAIMS.pop(token, None)
        built = claim_pool._pool
        if built is not None:
            built.shutdown(wait=True)


@pytest.mark.parametrize("default_executor_refused", [False, True])
@pytest.mark.asyncio
async def test_a_confined_runtime_stays_confined_when_the_claim_pool_cannot_read_its_tier(
    monkeypatch: pytest.MonkeyPatch, default_executor_refused: bool
) -> None:
    """gatewayd refuses a confined runtime's Registers only when a binding says it is
    confined. With the claim pool refused a thread, the tier is read on the loop's
    default executor; when that cannot run it either, the tier is unreadable and the
    binding still says confined, as ``runtime_confined`` answers for an unreadable one."""
    bindings: list[tuple[Any, ...]] = []
    token = "tok-refused-strict"

    def _refused_pool(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("can't start new thread")

    async def _binding(*args: Any) -> bool:
        bindings.append(args)
        return True

    async def _refused_to_thread(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(claim_pool, "_pool", None)
    monkeypatch.setattr(claim_pool, "EnqueueOnlyThreadPoolExecutor", _refused_pool)
    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)
    if default_executor_refused:
        monkeypatch.setattr(claim_mod.asyncio, "to_thread", _refused_to_thread)
    try:
        bound = await finished(
            claim_mod.send_agent_binding(
                "/s", os.getpid(), token, frozenset(), acp_backend="kiro", sandbox_mode="strict"
            ),
            what="a strict runtime's binding on a host that refuses the claim pool a thread",
        )
        assert bound is True
        assert [args[5] for args in bindings] == [True], "the binding did not say confined"
    finally:
        claim_mod._BOUND_AGENTS.pop(token, None)
        claim_mod._CONFINED_BINDINGS.discard(token)
