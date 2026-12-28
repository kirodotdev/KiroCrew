"""``kirocrew-watch`` shares reads across subscriptions and waits out GitHub's rate limit.

Two chats watching one pull request through the one server the gateway runs cost one
provider read per interval (``providers.ProviderProbe``). A new subscription gets a read
of now. A read belongs to a task no poll can cancel. A partial read is never shared. A
rate-limited read opens one cooldown window that queued reads also wait out, each poll
answered with ``retryAfterMs`` so a subscriber waits.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from typing import Any, Literal

import pytest
from test_kirocrew_watch import EXTRA, PR, pr_result

from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.monitoring.pull_request import provider_error_result
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until
from kirocrew_watch import providers
from kirocrew_watch.providers import ProviderProbe
from kirocrew_watch.watch import (
    ALREADY_ENDED,
    PR_CHANGED,
    PR_ENDED,
    PROVIDER_ERROR,
    Watch,
    WatchError,
)

KIND = "github_pull_request"


class _Provider:
    def __init__(self) -> None:
        self.reads: list[tuple[str, ...]] = []
        self.answer: Any = None
        self.gate: threading.Event | None = None

    def probe(self, subjects: Sequence[str], **kw: Any) -> dict[str, Any]:
        self.reads.append(tuple(subjects))
        if self.gate is not None:
            assert self.gate.wait(FALLBACK_TIMEOUT_SECS)
        return {s: self.answer or pr_result("a") for s in subjects}


def _probe(now: list[float]) -> tuple[ProviderProbe, _Provider]:
    probe = ProviderProbe(clock=lambda: now[0])
    provider = _Provider()
    probe._providers[KIND] = provider  # type: ignore[assignment]
    return probe, provider


class _Joins(dict):  # type: ignore[type-arg]
    """``ProviderProbe._running`` that counts the polls joining a running read."""

    joined = 0

    def __getitem__(self, key: Any) -> Any:
        self.joined += 1
        return super().__getitem__(key)


class _Capacity(asyncio.Semaphore):
    """``ProviderProbe._capacity`` that counts the reads that had to wait for a worker."""

    def __init__(self, value: int) -> None:
        super().__init__(value)
        self.queued = 0

    async def acquire(self) -> Literal[True]:
        if self.locked():
            self.queued += 1
        return await super().acquire()


def _track_joins(probe: ProviderProbe) -> _Joins:
    joins = _Joins()
    probe._running = joins  # type: ignore[assignment]
    return joins


def _limited() -> Any:
    return provider_error_result(ProviderErrorKind.RATE_LIMITED, "rate_limited")


def test_a_read_younger_than_the_interval_answers_another_poll() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    asyncio.run(probe(KIND, (PR,), 300))
    now[0] += 100
    asyncio.run(probe(KIND, (PR,), 300))
    assert provider.reads == [(PR,)]
    now[0] += 201
    asyncio.run(probe(KIND, (PR,), 300))
    assert provider.reads == [(PR,), (PR,)]


def test_with_no_interval_every_poll_reads() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    asyncio.run(probe(KIND, (PR,), 300))
    asyncio.run(probe(KIND, (PR,)))
    assert len(provider.reads) == 2


@pytest.mark.asyncio
async def test_a_poll_joins_a_read_already_running() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.gate = threading.Event()
    joins = _track_joins(probe)
    first = asyncio.ensure_future(probe(KIND, (PR,), 300))
    await async_wait_until(lambda: provider.reads == [(PR,)])
    second = asyncio.ensure_future(probe(KIND, (PR,), 300))
    await async_wait_until(lambda: joins.joined == 1)
    # Past the interval: a poll not already joined would read again, not hit the cache.
    now[0] += 1000
    provider.gate.set()
    a, b = await asyncio.gather(first, second)
    assert provider.reads == [(PR,)]
    assert a[PR] is b[PR]


@pytest.mark.asyncio
async def test_a_cancelled_poll_ends_neither_the_read_nor_the_other_poll() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.gate = threading.Event()
    joins = _track_joins(probe)
    first = asyncio.ensure_future(probe(KIND, (PR,), 300))
    await async_wait_until(lambda: provider.reads == [(PR,)])
    second = asyncio.ensure_future(probe(KIND, (PR,), 300))
    await async_wait_until(lambda: joins.joined == 1)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    provider.gate.set()
    answered = await second
    assert answered[PR].observation.provider_error is None
    assert provider.reads == [(PR,)]


class _Scripted:
    """Answers each read in order with its own answer, each held until its gate opens."""

    def __init__(self, *answers: Any) -> None:
        self.script = [(threading.Event(), answer) for answer in answers]
        self.reads = 0

    def probe(self, subjects: Sequence[str], **kw: Any) -> dict[str, Any]:
        gate, answer = self.script[self.reads]
        self.reads += 1
        assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return {s: answer for s in subjects}

    def release(self, index: int) -> None:
        self.script[index][0].set()


def _scripted(now: list[float], *answers: Any) -> tuple[ProviderProbe, _Scripted]:
    probe = ProviderProbe(clock=lambda: now[0])
    provider = _Scripted(*answers)
    probe._providers[KIND] = provider  # type: ignore[assignment]
    return probe, provider


@pytest.mark.asyncio
async def test_an_older_open_read_never_answers_or_replaces_a_newer_merged_one() -> None:
    now = [1000.0]
    merged = pr_result("m", state="merged", ended_at="2026-12-27T10:00:00Z")
    probe, provider = _scripted(now, pr_result("open"), merged, merged)
    older = asyncio.ensure_future(probe(KIND, (PR,)))
    await async_wait_until(lambda: provider.reads == 1)
    now[0] += 1
    newer = asyncio.ensure_future(probe(KIND, (PR,)))
    await async_wait_until(lambda: provider.reads == 2)
    provider.release(1)
    assert (await newer)[PR] is merged
    # The newer read's cached answer expires while the older read still runs: a going
    # poll reads again rather than joining the older, superseded read.
    now[0] += 100
    provider.release(2)
    going = await probe(KIND, (PR,), 15)
    assert going[PR] is merged
    assert provider.reads == 3
    provider.release(0)
    assert (await older)[PR].observation.fingerprint == "open"  # its own waiter's answer
    assert probe._reads[_key_of(PR)][1] is merged  # never overwrites the newer one


@pytest.mark.asyncio
async def test_a_read_that_fails_first_leaves_the_running_newer_one_to_join() -> None:
    now = [1000.0]
    failed = provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
    probe, provider = _scripted(now, failed, pr_result("a"))
    joins = _track_joins(probe)
    first = asyncio.ensure_future(probe(KIND, (PR,)))
    await async_wait_until(lambda: provider.reads == 1)
    second = asyncio.ensure_future(probe(KIND, (PR,)))
    await async_wait_until(lambda: provider.reads == 2)
    provider.release(0)
    assert (await first)[PR] is failed
    going = asyncio.ensure_future(probe(KIND, (PR,), 15))
    await async_wait_until(lambda: joins.joined == 1)
    provider.release(1)
    a, b = await asyncio.gather(second, going)
    assert a[PR] is b[PR]
    assert provider.reads == 2


def _key_of(subject: str) -> Any:
    return (KIND, subject.casefold(), True)


def test_github_subjects_share_a_read_in_any_case() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    upper = PR.replace("acme/app", "Acme/App")
    asyncio.run(probe(KIND, (PR,), 300))
    answered = asyncio.run(probe(KIND, (upper,), 300))
    assert provider.reads == [(PR,)]
    assert upper in answered


def test_a_failed_read_is_not_shared() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
    asyncio.run(probe(KIND, (PR,), 300))
    asyncio.run(probe(KIND, (PR,), 300))
    assert len(provider.reads) == 2


def test_a_partial_read_is_not_shared_and_its_rate_limit_counts() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = pr_result("x", supplemental=ProviderErrorKind.RATE_LIMITED)
    asyncio.run(probe(KIND, (PR,), 300))
    assert probe.retry_at(KIND, now[0]) == now[0] + providers.RATE_LIMIT_FIRST_SECS
    now[0] += providers.RATE_LIMIT_FIRST_SECS
    provider.answer = pr_result("x", supplemental=ProviderErrorKind.TRANSIENT)
    asyncio.run(probe(KIND, (PR,), 300))
    asyncio.run(probe(KIND, (PR,), 300))
    assert len(provider.reads) == 3


def test_a_rate_limit_stops_github_reads_until_it_ends() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = _limited()
    asyncio.run(probe(KIND, (PR,), 15))
    assert probe.retry_at(KIND, now[0]) == 1000.0 + providers.RATE_LIMIT_FIRST_SECS
    now[0] += 30
    answered = asyncio.run(probe(KIND, (PR,), 15))
    assert len(provider.reads) == 1  # no read while the cooldown runs
    assert answered[PR].observation.provider_error is ProviderErrorKind.RATE_LIMITED
    now[0] += providers.RATE_LIMIT_FIRST_SECS
    provider.answer = None
    asyncio.run(probe(KIND, (PR,), 15))
    assert len(provider.reads) == 2
    assert probe.retry_at(KIND, now[0]) is None


@pytest.mark.asyncio
async def test_a_success_started_before_the_window_leaves_its_backoff() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.gate = threading.Event()
    older = asyncio.ensure_future(probe(KIND, (EXTRA,), 15))
    await async_wait_until(lambda: len(provider.reads) == 1)
    now[0] += 5
    # Another read is refused and opens the window while the older one still runs.
    probe._note_github(now[0], now[0], True, False)
    provider.gate.set()
    await older
    assert probe._github_wait == providers.RATE_LIMIT_FIRST_SECS * 2


def test_the_wait_doubles_per_window_while_the_limit_holds() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = _limited()
    waits = []
    for _ in range(6):
        asyncio.run(probe(KIND, (PR,), 15))
        until = probe.retry_at(KIND, now[0])
        assert until is not None
        waits.append(until - now[0])
        now[0] = until
    assert waits[:2] == [providers.RATE_LIMIT_FIRST_SECS, providers.RATE_LIMIT_FIRST_SECS * 2]
    assert max(waits) == providers.RATE_LIMIT_MAX_SECS


@pytest.mark.asyncio
async def test_reads_refused_in_one_window_move_the_wait_once() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = _limited()
    provider.gate = threading.Event()
    both = [
        asyncio.ensure_future(probe(KIND, (PR,), 15)),
        asyncio.ensure_future(probe(KIND, (EXTRA,), 15)),
    ]
    await async_wait_until(lambda: len(provider.reads) == 2)
    provider.gate.set()
    await asyncio.gather(*both)
    assert probe.retry_at(KIND, now[0]) == now[0] + providers.RATE_LIMIT_FIRST_SECS
    assert probe._github_wait == providers.RATE_LIMIT_FIRST_SECS * 2


@pytest.mark.asyncio
async def test_a_read_queued_for_a_worker_checks_the_cooldown_when_it_runs() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    capacity = _Capacity(1)
    probe._capacity = capacity
    provider.answer = _limited()
    provider.gate = threading.Event()
    first = asyncio.ensure_future(probe(KIND, (PR,), 15))
    await async_wait_until(lambda: len(provider.reads) == 1)
    queued = asyncio.ensure_future(probe(KIND, (EXTRA,), 15))
    await async_wait_until(lambda: capacity.queued == 1)
    provider.gate.set()
    await first
    answered = await queued
    assert provider.reads == [(PR,)]
    assert answered[EXTRA].observation.provider_error is ProviderErrorKind.RATE_LIMITED


def test_a_rate_limited_poll_tells_the_subscriber_when_to_come_back() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    watch = Watch(probe, clock=lambda: now[0], retry_at=probe.retry_at, share_reads=True)
    cursor = asyncio.run(watch.poll(PR_CHANGED, {"url": PR, "interval_secs": 15}, None))["cursor"]
    provider.answer = _limited()
    now[0] += 20
    with pytest.raises(WatchError) as raised:
        asyncio.run(watch.poll(PR_CHANGED, {"url": PR, "interval_secs": 15}, cursor))
    assert raised.value.code == PROVIDER_ERROR
    data = raised.value.data or {}
    assert data["kind"] == "rate_limited"
    assert data["retryAfterMs"] == int(providers.RATE_LIMIT_FIRST_SECS * 1000)


def test_a_new_subscription_reads_now_and_sees_an_end_before_it() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    watch = Watch(probe, clock=lambda: now[0], retry_at=probe.retry_at, share_reads=True)
    asyncio.run(watch.poll(PR_CHANGED, {"url": PR, "interval_secs": 300}, None))
    provider.answer = pr_result("m", state="merged", ended_at="2026-12-27T10:00:00Z")
    now[0] += 10
    with pytest.raises(WatchError) as raised:
        asyncio.run(watch.poll(PR_ENDED, {"url": PR, "interval_secs": 300}, None))
    assert raised.value.code == ALREADY_ENDED
    assert len(provider.reads) == 2


def test_two_subscriptions_to_one_pull_request_cost_one_read_per_interval() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    watch = Watch(probe, clock=lambda: now[0], retry_at=probe.retry_at, share_reads=True)
    args = {"url": PR, "interval_secs": 60}
    a = asyncio.run(watch.poll(PR_CHANGED, args, None))["cursor"]
    now[0] += 20
    b = asyncio.run(watch.poll(PR_CHANGED, args, None))["cursor"]
    for _ in range(5):
        now[0] += 40
        a = asyncio.run(watch.poll(PR_CHANGED, args, a))["cursor"]
        now[0] += 20
        b = asyncio.run(watch.poll(PR_CHANGED, args, b))["cursor"]
    # Twelve polls: each new subscription's own read, then one read per interval.
    assert len(provider.reads) == 7


def test_without_sharing_the_probe_is_called_as_before() -> None:
    calls: list[tuple[Any, ...]] = []

    async def read(*args: Any) -> dict[str, Any]:
        calls.append(args)
        return {PR: pr_result("a")}

    watch = Watch(read, clock=lambda: 1000.0)
    asyncio.run(watch.poll(PR_CHANGED, {"url": PR}, None))
    assert calls == [(KIND, (PR,))]
