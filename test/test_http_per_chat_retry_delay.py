"""Backoff delays the PR adds stay bounded for any count of failures (no float overflow)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_per_chat, per_chat_record
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[http_per_chat.PerChatCopy]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    made = http_per_chat.copy_for("k-retry", "browser", "rk", lambda: (_FailingVirtual(), None))
    yield made
    for each in list(http_per_chat._COPIES.values()):
        each.close()


class _FailingVirtual:
    closed = False

    async def open(self, serve: Any) -> None:
        raise ConnectionError("spawn refused")

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [0, 1, 5, 6, 1023, 1024, 5000, 10**6])
async def test_a_failed_start_after_any_number_of_failures_waits_at_most_the_cap(
    copy: http_per_chat.PerChatCopy, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, http_per_chat)
    copy._failures = failures
    failure = await copy._ensure(lambda: (_FailingVirtual(), None))
    assert failure is not None and "spawn refused" in failure
    assert copy._failures == failures + 1
    expected = min(http_per_chat._MAX_RETRY_DELAY_SECS, float(2 ** min(failures, 64)))
    assert copy._retry_at == 1000.0 + expected


@pytest.mark.parametrize("tries", [-1, 0, 1, 4, 5, 20, 1023, 1024, 10**6])
def test_worker_recovery_backoff_is_bounded_for_any_number_of_tries(
    monkeypatch: pytest.MonkeyPatch, tries: int
) -> None:
    from kiro_crew.dashboard import worker_recovery as wr

    monkeypatch.setattr(wr.random, "uniform", lambda low, high: 1.0)
    expected = min(wr.MAX_DELAY_SECS, wr.FIRST_DELAY_SECS * 2 ** min(max(0, tries), 64))
    assert wr.backoff_secs(tries) == expected
