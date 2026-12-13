"""A pull-request watch stopped by a failed checks read names that failure.

The GitHub probe reads the pull request apart from its checks and review threads.
When only the checks read fails, the pull request is still readable: its own
classification (``checks_incomplete``) stays in ``reason_code`` and the failure
rides in ``supplemental_provider_error``. The engine stops such a watch (at once for
a refused read, after ``max_provider_errors`` for a flaking one), and the stop must
be filed as the provider failure, the code the same failure on the primary read is
filed as. ``checks_incomplete`` names a pull request still building, and the stop
notice then has no specific text for it.

Real ``GitHubPullRequestProvider`` (a stub ``gh`` runner), real ``AutoNudgeService``,
real ``MonitorController`` and the real shadow probe. No gateway, no network.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from github_pull_request_monitor_helpers import (
    _completed,
    _CompletedRunner,
    _core_and_rollup,
    _threads,
)

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.monitoring.controller import MonitorController
from kiro_crew.monitoring.github_pull_request import (
    _PROVIDER_ERROR_REASONS,
    GitHubPullRequestProvider,
)
from kiro_crew.monitoring.models import (
    MonitorBudgets,
    MonitorDecision,
    MonitorOutcome,
    MonitorState,
)

PR = "https://github.com/owner/repo/pull/123"
REFUSED = "HTTP 403: Resource not accessible"
FLAKY = "HTTP 502: Bad Gateway"
MAX_PROVIDER_ERRORS = 3


async def _no_wake(_loop, _envelope):  # pragma: no cover - a stop owes no wake
    raise AssertionError("no wake is expected")


def _one_tick(checks_stderr: str) -> list:
    core, _rollup = _core_and_rollup()
    return [
        _completed(core),
        _completed(returncode=1, stderr=checks_stderr),
        _completed(_threads()),
    ]


def _provider(replies: list) -> GitHubPullRequestProvider:
    return GitHubPullRequestProvider(
        resolver=lambda: "/trusted/bin/gh", runner=_CompletedRunner(replies)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stderr", "ticks", "expected"),
    [(REFUSED, 1, "provider_authorization"), (FLAKY, MAX_PROVIDER_ERRORS, "provider_transient")],
)
async def test_live_stop_on_a_failed_checks_read_names_the_failure(
    tmp_path, stderr, ticks, expected
):
    service = AutoNudgeService(base_dir=tmp_path)
    loop = await service.add_monitor(
        slot_key="chat-1",
        kind="github_pull_request",
        target=PR,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(max_runtime_secs=6_000, max_provider_errors=MAX_PROVIDER_ERRORS),
        now=100.0,
    )
    controller = MonitorController(
        service,
        _no_wake,
        providers={"github_pull_request": _provider(_one_tick(stderr) * ticks)},
        clock=lambda: 130.0,
    )
    try:
        decisions = [
            (await controller.tick(loop, now=200.0 + 100.0 * i)).decision for i in range(ticks)
        ]
        state = loop.monitor
        assert decisions[-1] is MonitorDecision.STOP_BLOCKED
        assert state.outcome is MonitorOutcome.BLOCKED
        assert state.last_observation_reason_code == "checks_incomplete"
        assert state.stopped_reason == expected
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_shadow_stop_on_a_refused_checks_read_names_the_failure():
    from kiro_crew.monitoring.shadow import run_shadow_probe

    saved: list[MonitorState] = []

    async def persist(updated: MonitorState) -> None:
        saved.append(updated)

    state = MonitorState(
        kind="github_pull_request",
        target=PR,
        objective="review_ready",
        created_ts=100.0,
    )
    verdict = await run_shadow_probe(state, _provider(_one_tick(REFUSED)), persist, now=200.0)
    assert verdict.decision is MonitorDecision.STOP_BLOCKED
    assert state.stopped_reason == "provider_authorization"


@pytest.mark.asyncio
async def test_control_a_refused_primary_read_is_filed_as_the_failure(tmp_path):
    service = AutoNudgeService(base_dir=tmp_path)
    loop = await service.add_monitor(
        slot_key="chat-1",
        kind="github_pull_request",
        target=PR,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(max_runtime_secs=6_000, max_provider_errors=MAX_PROVIDER_ERRORS),
        now=100.0,
    )
    controller = MonitorController(
        service,
        _no_wake,
        providers={"github_pull_request": _provider([_completed(returncode=1, stderr=REFUSED)])},
        clock=lambda: 130.0,
    )
    try:
        await controller.tick(loop, now=200.0)
        assert loop.monitor.stopped_reason == "provider_authorization"
    finally:
        service.stop()


@pytest.mark.parametrize("kind", sorted(_PROVIDER_ERROR_REASONS, key=lambda k: k.value))
def test_stop_reason_is_the_code_a_failed_primary_read_of_that_kind_gets(kind):
    from kiro_crew.monitoring.decision import monitor_supplemental_stop_reason

    observation = SimpleNamespace(supplemental_provider_error=kind)
    assert monitor_supplemental_stop_reason(observation) == _PROVIDER_ERROR_REASONS[kind]


def test_no_supplemental_failure_gives_no_reason():
    from kiro_crew.monitoring.decision import monitor_supplemental_stop_reason

    assert monitor_supplemental_stop_reason(SimpleNamespace(supplemental_provider_error=None)) == ""
