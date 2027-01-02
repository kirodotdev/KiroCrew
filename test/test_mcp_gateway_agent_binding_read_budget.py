"""An agent binding's two reads finish inside the claim budget, whatever holds the claim pool.

A binding reads the runtime's start token and its sandbox tier on the claim pool
before it sends, and a chat start awaits it before ``session/new``. Reads stuck in
the kernel (a ``/proc`` read of a D-state process, a hung mount) can hold every
claim-pool worker, so each read waits at most the claim budget. A read still waiting
for a worker then says nothing about the tier and is re-read off the pool; a tier
read that ran and gave no answer is unreadable, and counts as confined, as
``runtime_confined`` answers for an unreadable tier.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import claim_pool, runtime_confinement
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")


@pytest.fixture
def bindings(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[Any, ...]]]:
    """The binding frames' arguments, recorded instead of sent to a daemon."""
    sent: list[tuple[Any, ...]] = []

    async def _binding(*args: Any) -> bool:
        sent.append(args)
        return True

    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)
    yield sent
    for args in sent:
        claim_mod._BOUND_AGENTS.pop(args[2], None)
        claim_mod._CONFINED_BINDINGS.discard(args[2])


@pytest.fixture
def short_claim_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """A short claim budget, for a test that waits it out on reads that never answer."""
    monkeypatch.setattr(
        claim_mod,
        "_CLAIM_TIMEOUT_SECS",
        1.0,  # flake-ok: how long the test waits for reads that never answer
    )


@pytest.fixture
def held_claim_pool() -> Iterator[None]:
    """Every claim-pool worker runs a read that does not return until the test ends."""
    pool = claim_pool.claim_executor()
    release = threading.Event()
    all_running = threading.Barrier(claim_pool.MAX_CLAIM_WORKERS + 1)

    def _stuck_read() -> None:
        all_running.wait(timeout=FALLBACK_TIMEOUT_SECS)
        if not release.wait(timeout=FALLBACK_TIMEOUT_SECS):
            raise TimeoutError("the test never released the claim pool's workers")

    reads = [pool.submit(_stuck_read) for _ in range(claim_pool.MAX_CLAIM_WORKERS)]
    try:
        all_running.wait(timeout=FALLBACK_TIMEOUT_SECS)
        yield
    finally:
        release.set()
        for read in reads:
            read.result(timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_binding_sent_while_every_claim_pool_worker_is_stuck_still_reads_the_tier(
    held_claim_pool: None,
    short_claim_budget: None,
    bindings: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither read gets a worker. The start token is then unknown, as for an
    unreadable ``/proc``, and the tier is read off the pool, so a runtime that is not
    confined is not reported confined because the pool was busy."""
    tier_reads: list[str] = []

    def _not_confined(_backend: str, _mode: str) -> bool:
        tier_reads.append(threading.current_thread().name)
        return False

    monkeypatch.setattr(runtime_confinement, "runtime_confined", _not_confined)
    bound = await finished(
        claim_mod.send_agent_binding(
            "/s",
            os.getpid(),
            "tok-held-pool",
            frozenset({"agent"}),
            acp_backend="kiro",
            sandbox_mode="standard",
        ),
        what="the agent binding sent while every claim-pool worker is stuck",
    )
    assert bound is True
    assert len(tier_reads) == 1, "the tier was not read once off the held pool"
    assert not tier_reads[0].startswith("mc-claim"), "the tier read waited on the held pool"
    [(_socket, _pid, _token, agents, start_id, confined)] = bindings
    assert agents == frozenset({"agent"})
    assert start_id is None, "a start token no worker read was not left unknown"
    assert confined is False


@pytest.mark.asyncio
async def test_a_tier_read_that_runs_and_never_answers_counts_as_confined(
    short_claim_budget: None,
    bindings: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tier read itself is stuck, so the tier is unreadable: the binding is sent
    within the budget and says confined, never unconfined."""
    release = threading.Event()
    started = threading.Event()

    def _stuck_tier_read(_backend: str, _mode: str) -> bool:
        started.set()
        release.wait(timeout=FALLBACK_TIMEOUT_SECS)
        return False

    monkeypatch.setattr(runtime_confinement, "runtime_confined", _stuck_tier_read)
    try:
        bound = await finished(
            claim_mod.send_agent_binding(
                "/s",
                os.getpid(),
                "tok-stuck-tier",
                frozenset({"agent"}),
                acp_backend="kiro",
                sandbox_mode="standard",
            ),
            what="the agent binding whose tier read never answers",
        )
    finally:
        release.set()
    assert started.is_set(), "the tier read never ran"
    assert bound is True
    [(_socket, _pid, token, _agents, _start_id, confined)] = bindings
    assert confined is True, "an unanswered tier read was sent as unconfined"
    assert token in claim_mod._CONFINED_BINDINGS


@pytest.mark.asyncio
async def test_a_binding_on_a_free_claim_pool_is_sent_with_both_reads(
    bindings: list[tuple[Any, ...]],
) -> None:
    pid = os.getpid()
    bound = await finished(
        claim_mod.send_agent_binding(
            "/s",
            pid,
            "tok-free-pool",
            frozenset({"agent"}),
            acp_backend="kiro",
            sandbox_mode="strict",
        ),
        what="the agent binding on a free claim pool",
    )
    assert bound is True
    [(_socket, _pid, _token, _agents, start_id, confined)] = bindings
    assert start_id == claim_mod.platform_compat.get_process_start_id(pid)
    assert confined is True
