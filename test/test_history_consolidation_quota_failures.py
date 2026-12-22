"""A history span refused for quota or a rate limit is backed off, never abandoned.

``_call_llm`` turns a provider error tagged ``usage_limit`` (a spent allowance,
such as an overage limit) or ``throttle`` into ``_ConsolidationNotDispatched``, so
the span arms the environment backoff (15 min doubling, capped at 24 h) without
charging the 5-attempt abandon cap. Any other failure keeps that cap.
"""

from __future__ import annotations

import contextlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator, _seed_log

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation as consolidation_facade
from kiro_crew import usage_limit_pause
from kiro_crew.history_consolidation import (
    _CONSOLIDATION_BACKOFF_MAX_SECS,
    _CONSOLIDATION_MAX_ATTEMPTS,
)
from kiro_crew.usage_limit_contract import UsageWindowReading

ROWS = 5


class _ProviderRefusal(Exception):
    """Stands in for the ACP error, carrying the tags its frame classifier sets."""

    def __init__(self, **tags: bool) -> None:
        super().__init__("You've reached your overage limit.")
        self.usage_limit = tags.get("usage_limit", False)
        self.throttle = tags.get("throttle", False)


@contextlib.asynccontextmanager
async def _fake_turn(_sessions, **_kwargs):
    yield SimpleNamespace(served_model="m")


async def _fail_history_passes(c, error: Exception, times: int) -> None:
    collect = AsyncMock(side_effect=error)
    with (
        patch.object(consolidation_facade, "background_turn", _fake_turn),
        patch.object(history_mod, "stream_and_collect_json", collect),
        # Deadlines are not under test: every pass is let through the gate.
        patch.object(c, "retry_eligible", return_value=True),
    ):
        for _ in range(times):
            await c._consolidate(KEY, include_history=True)
    assert collect.await_count == times


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["usage_limit", "throttle"])
async def test_quota_refusals_past_the_cap_leave_the_span_pending(tmp_path, tag):
    log = _seed_log(tmp_path, count=ROWS)
    c = _make_consolidator(log, sessions=object())

    before = time.time()
    await _fail_history_passes(c, _ProviderRefusal(**{tag: True}), _CONSOLIDATION_MAX_ATTEMPTS + 2)

    assert log.consolidated_offset(KEY) == 0, "a quota refusal abandoned the span"
    assert log.unconsolidated_count(KEY) == ROWS
    attempts, retry_at = log.consolidation_retry_state(KEY)
    assert attempts == 0
    assert before < retry_at <= time.time() + _CONSOLIDATION_BACKOFF_MAX_SECS


@pytest.mark.asyncio
async def test_a_kiro_402_reads_usage_and_holds_until_the_reset(tmp_path):
    """With no dashboard tab polling, the pass reads usage itself, so the next pass waits
    for the spent window's reset instead of sending again on its ordinary backoff."""
    log = _seed_log(tmp_path, count=ROWS)
    c = _make_consolidator(log, sessions=object())
    reset_at = time.time() + 3600
    refusal = _ProviderRefusal(usage_limit=True)
    refusal.kiro_usage_limit = True  # the 402 names no reset

    async def refresher() -> None:
        usage_limit_pause.note_usage_windows([UsageWindowReading("5-hour limit", 100.0, reset_at)])

    usage_limit_pause.set_usage_refresher(refresher)
    await _fail_history_passes(c, refusal, 1)

    assert usage_limit_pause.hold_until() == reset_at


@pytest.mark.asyncio
async def test_any_other_failure_still_abandons_at_the_cap(tmp_path):
    log = _seed_log(tmp_path, count=ROWS)
    c = _make_consolidator(log, sessions=object())

    await _fail_history_passes(c, _ProviderRefusal(), _CONSOLIDATION_MAX_ATTEMPTS)

    assert log.consolidated_offset(KEY) == ROWS
    assert log.unconsolidated_count(KEY) == 0
