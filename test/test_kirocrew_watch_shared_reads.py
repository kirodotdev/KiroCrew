"""``kirocrew-watch`` shares reads across subscriptions and waits out GitHub's rate limit.

Two chats watching one pull request through the one server the gateway runs cost one
provider read per interval (``providers.ProviderProbe``), and a rate-limited read stops
GitHub reads in this process until its cooldown ends, each poll answered with
``retryAfterMs`` so a subscriber waits.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from typing import Any

from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.monitoring.pull_request import provider_error_result
from kirocrew_watch import providers
from kirocrew_watch.providers import ProviderProbe
from kirocrew_watch.watch import PR_CHANGED, PROVIDER_ERROR, Watch, WatchError
from test_kirocrew_watch import PR, pr_result

KIND = "github_pull_request"


class _Provider:
    def __init__(self) -> None:
        self.reads: list[tuple[str, ...]] = []
        self.answer: Any = None
        self.gate: threading.Event | None = None

    def probe(self, subjects: Sequence[str], **kw: Any) -> dict[str, Any]:
        self.reads.append(tuple(subjects))
        if self.gate is not None:
            self.gate.wait(10)
        return {s: self.answer or pr_result("a") for s in subjects}


def _probe(now: list[float]) -> tuple[ProviderProbe, _Provider]:
    probe = ProviderProbe(clock=lambda: now[0])
    provider = _Provider()
    probe._providers[KIND] = provider  # type: ignore[assignment]
    return probe, provider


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
    asyncio.run(probe(KIND, (PR,)))
    asyncio.run(probe(KIND, (PR,)))
    assert len(provider.reads) == 2


def test_two_polls_at_once_wait_on_one_read() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.gate = threading.Event()

    async def both() -> list[Any]:
        first = asyncio.ensure_future(probe(KIND, (PR,), 300))
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(probe(KIND, (PR,), 300))
        await asyncio.sleep(0.05)
        provider.gate.set()  # type: ignore[union-attr]
        return list(await asyncio.gather(first, second))

    first, second = asyncio.run(both())
    assert provider.reads == [(PR,)]
    assert first[PR] is second[PR]


def test_a_failed_read_is_not_shared() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
    asyncio.run(probe(KIND, (PR,), 300))
    asyncio.run(probe(KIND, (PR,), 300))
    assert len(provider.reads) == 2


def test_a_rate_limit_stops_github_reads_until_it_ends() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = provider_error_result(ProviderErrorKind.RATE_LIMITED, "rate_limited")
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


def test_the_wait_doubles_while_the_limit_holds() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    provider.answer = provider_error_result(ProviderErrorKind.RATE_LIMITED, "rate_limited")
    waits = []
    for _ in range(6):
        asyncio.run(probe(KIND, (PR,), 15))
        until = probe.retry_at(KIND, now[0])
        assert until is not None
        waits.append(until - now[0])
        now[0] = until
    assert waits[:2] == [providers.RATE_LIMIT_FIRST_SECS, providers.RATE_LIMIT_FIRST_SECS * 2]
    assert max(waits) == providers.RATE_LIMIT_MAX_SECS


def test_a_rate_limited_poll_tells_the_subscriber_when_to_come_back() -> None:
    now = [1000.0]
    probe, provider = _probe(now)
    watch = Watch(probe, clock=lambda: now[0], retry_at=probe.retry_at, share_reads=True)
    cursor = asyncio.run(watch.poll(PR_CHANGED, {"url": PR, "interval_secs": 15}, None))["cursor"]
    provider.answer = provider_error_result(ProviderErrorKind.RATE_LIMITED, "rate_limited")
    now[0] += 20
    try:
        asyncio.run(watch.poll(PR_CHANGED, {"url": PR, "interval_secs": 15}, cursor))
    except WatchError as exc:
        assert exc.code == PROVIDER_ERROR
        data = exc.data or {}
        assert data["kind"] == "rate_limited"
        assert data["retryAfterMs"] == int(providers.RATE_LIMIT_FIRST_SECS * 1000)
    else:  # pragma: no cover - the poll must fail
        raise AssertionError("a rate-limited poll answered")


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
    # Twelve polls, six from each subscription: the six reads are the first one's alone.
    assert len(provider.reads) == 6


def test_without_sharing_the_probe_is_called_as_before() -> None:
    calls: list[tuple[Any, ...]] = []

    async def read(*args: Any) -> dict[str, Any]:
        calls.append(args)
        return {PR: pr_result("a")}

    watch = Watch(read, clock=lambda: 1000.0)
    asyncio.run(watch.poll(PR_CHANGED, {"url": PR}, None))
    assert calls == [(KIND, (PR,))]
