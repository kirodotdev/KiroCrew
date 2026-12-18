"""A storeless runner admission backs off a dependency error that names no retry instant.

``RunnerAdmission.yield_dependency`` with no store (every Incognito / Temporary workflow
call and TaskRunner step goes through ``RunnerAdmission.in_memory()``, and every run does
when ``agent.task_queue_enabled`` is off) keeps the dependency wait in memory. A signal
with ``retry_at=None`` means "back off" (``DependencySignal``'s own contract): a Bedrock
``ThrottlingException``, ``ServiceUnavailableException`` or a bare HTTP 429 / 503 all
classify that way. The wait must therefore take some time before the call is re-run,
or the re-run meets the same throttle and the call is failed after
``DEPENDENCY_MAX_ATTEMPTS`` re-runs that waited for nothing.

Counts re-runs and the seconds the admission's own (fake) sleep was asked for. No real
waits: the fake sleep advances a fake clock and yields one loop pass.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.recovery.ladder import RecoveryLadder
from kiro_crew.recovery.policy import RecoveryPolicy
from kiro_crew.taskq import model as m
from kiro_crew.taskq.adapters import runner as r
from kiro_crew.taskq.dependency import (
    DEFAULT_MAX_ATTEMPTS,
    KIND_RATE_LIMITED,
    DependencySignal,
    classify_exception,
    dependency_backoff,
)


class _Clock:
    def __init__(self) -> None:
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t


class _Sleeps:
    """Records each requested sleep and advances the fake clock by it."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.calls: list[float] = []

    async def __call__(self, secs: float) -> None:
        self.calls.append(float(secs))
        self.clock.t += float(secs)
        # flake-ok: the fake sleep yields one loop iteration instead of waiting
        await asyncio.sleep(0)


def _throttle() -> AcpError:
    return AcpError("ThrottlingException: Too many requests, please wait before trying again.")


def _storeless(
    clock: _Clock, ladder: RecoveryLadder | None = None
) -> tuple[r.RunnerAdmission, _Sleeps]:
    sleeps = _Sleeps(clock)
    persistent = r.RunnerAdmission(
        None, lane=r.RunnerLane(2), clock=clock, sleep=sleeps, ladder=ladder
    )
    # What a Temporary / Incognito run gets from the shared admission.
    return persistent.in_memory(), sleeps


def test_a_bedrock_throttle_names_no_retry_instant() -> None:
    signal = classify_exception(_throttle())
    assert signal is not None and signal.retryable
    assert signal.retry_at is None


@pytest.mark.asyncio
async def test_a_storeless_dependency_wait_with_no_retry_instant_waits_before_the_retry() -> None:
    clock = _Clock()
    adm, sleeps = _storeless(clock)
    handle = await adm.admit("workflow:tmp:agent1", kind=m.KIND_WORKFLOW_AGENT)
    signal = classify_exception(_throttle())
    assert await adm.yield_dependency(handle, signal) is True
    assert sum(sleeps.calls) > 0, (
        f"a storeless dependency wait on a throttle with no retry instant slept "
        f"{sum(sleeps.calls)} s before the re-run (sleeps requested: {sleeps.calls})"
    )
    assert handle.slot_held  # the slot is taken back for the re-run


@pytest.mark.asyncio
async def test_a_temporary_workflow_call_under_a_throttle_is_not_re_run_back_to_back() -> None:
    """The workflow sees ``ctx.agent()`` fail after every re-run met the same throttle."""
    from kiro_crew.workflows.agent_pool import admitted_agent_fn

    clock = _Clock()
    adm, sleeps = _storeless(clock)
    calls: list[float] = []

    async def _throttled(prompt, opts):
        calls.append(clock.t)
        raise _throttle()

    fn = admitted_agent_fn(_throttled, adm, run_id="tmp", session_key="chat:t")
    with pytest.raises(AcpError):
        await fn("summarise the diff", {})
    gaps = [b - a for a, b in zip(calls, calls[1:])]
    back_to_back = sum(1 for g in gaps if g <= 0)
    assert len(calls) == DEFAULT_MAX_ATTEMPTS + 1
    assert back_to_back == 0, (
        f"{len(calls)} calls to a throttled provider, {back_to_back} of the "
        f"{len(gaps)} re-runs started with no wait at all; {sum(sleeps.calls)} s slept in total"
    )


@pytest.mark.asyncio
async def test_a_stated_retry_instant_is_still_honoured_exactly() -> None:
    """The sibling input: a signal that names its instant waits exactly that long."""
    clock = _Clock()
    adm, sleeps = _storeless(clock)
    handle = await adm.admit("workflow:tmp:agent2", kind=m.KIND_WORKFLOW_AGENT)
    signal = DependencySignal(
        kind=KIND_RATE_LIMITED, dependency_scope="api", source="t", retry_at=clock.t + 30
    )
    assert await adm.yield_dependency(handle, signal) is True
    assert sleeps.calls == [pytest.approx(30.0)]


@pytest.mark.asyncio
async def test_a_stated_instant_counts_toward_the_next_headerless_back_off() -> None:
    """A wait on a stated instant is still a wait: the headerless one after it backs
    off at the row's second attempt, not its first."""
    policy = RecoveryPolicy(jitter=False)
    clock = _Clock()
    adm, sleeps = _storeless(clock, RecoveryLadder(policy))
    handle = await adm.admit("workflow:tmp:agent3", kind=m.KIND_WORKFLOW_AGENT)
    stated = DependencySignal(
        kind=KIND_RATE_LIMITED, dependency_scope="api", source="t", retry_at=clock.t + 30
    )
    assert await adm.yield_dependency(handle, stated) is True
    assert await adm.yield_dependency(handle, classify_exception(_throttle())) is True
    schedule = dependency_backoff(policy)
    assert schedule.raw_backoff_secs(2) != schedule.raw_backoff_secs(1)
    assert sleeps.calls == [pytest.approx(30.0), pytest.approx(schedule.raw_backoff_secs(2))]
