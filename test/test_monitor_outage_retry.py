"""An outage does not end a watch; a read no retry can fix does."""

from __future__ import annotations

import pytest

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.monitoring.decision import MonitorDecision, monitor_budget_reason
from kiro_crew.monitoring.models import (
    MonitorBudgets,
    MonitorOutcome,
    ProviderErrorKind,
)
from kiro_crew.monitoring.pull_request import provider_error_result

_TARGET = "https://github.com/acme/widgets/pull/7"


async def _armed(tmp_path):
    service = AutoNudgeService(base_dir=tmp_path)
    loop = await service.add_monitor(
        slot_key="chat-1",
        kind="github_pull_request",
        target=_TARGET,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(max_runtime_secs=600, max_provider_errors=3),
        now=100.0,
    )
    assert loop.monitor is not None
    return service, loop


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [ProviderErrorKind.TRANSIENT, ProviderErrorKind.RATE_LIMITED])
async def test_a_retryable_failure_is_retried_until_the_runtime_budget(tmp_path, kind):
    service, loop = await _armed(tmp_path)
    failed = provider_error_result(kind, f"provider_{kind.value}")

    for tick in range(10):
        verdict = await service.apply_monitor_probe(
            loop.id,
            failed,
            now=120.0 + tick,
            config_generation=loop.monitor.config_generation,
        )
        assert verdict.decision is MonitorDecision.RETRY_PROVIDER, tick

    assert loop.active and loop.monitor.outcome is None
    assert loop.monitor.consecutive_provider_errors == 10
    assert monitor_budget_reason(loop.monitor, now=130.0) == ""
    assert monitor_budget_reason(loop.monitor, now=100.0 + 600) != ""


@pytest.mark.asyncio
async def test_a_failure_no_retry_can_fix_stops_at_once(tmp_path):
    service, loop = await _armed(tmp_path)

    verdict = await service.apply_monitor_probe(
        loop.id,
        provider_error_result(ProviderErrorKind.NOT_FOUND, "provider_not_found"),
        now=120.0,
        config_generation=loop.monitor.config_generation,
    )

    assert verdict.decision is MonitorDecision.STOP_BLOCKED
    assert loop.monitor.outcome is MonitorOutcome.BLOCKED
    assert loop.monitor.stopped_reason == "provider_not_found"
