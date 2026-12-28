"""A pull-request watch with a red check is not retired while other checks still run.

Every tick runs the real ``build_pull_request_probe_result`` and ``decide_monitor``
on the shared pull-request facts, the one path every provider takes, then
persists what the production driver persists after a decision: the canonical
reading, its fingerprint and a wake's re-alert stamp. No provider and no forge.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from kiro_crew.monitoring import models
from kiro_crew.monitoring.decision import (
    decide_monitor,
    monitor_stall_reason,
    stamp_monitor_alerted,
)
from kiro_crew.monitoring.models import (
    MONITOR_STOP_VERDICT_STALL,
    MonitorDecision,
    MonitorObservation,
    MonitorObservationStatus,
    MonitorState,
    ProviderErrorKind,
)
from kiro_crew.monitoring.pull_request import (
    PullRequestCheck,
    PullRequestFacts,
    build_pull_request_probe_result,
)
from kiro_crew.monitoring.registry import PULL_REQUEST_MONITOR_KINDS

_HEAD = "0123456789abcdef0123456789abcdef01234567"
_CADENCE = float(models.DEFAULT_MONITOR_CADENCE_SECS)
# A test suite longer than the stall floor, so the old rule retires the watch
# while it still runs.
_SUITE = models.DEFAULT_MONITOR_STALL_TICKS + 8

_STOPS = {decision for decision in MonitorDecision if decision.name.startswith("STOP_")}
assert _STOPS and PULL_REQUEST_MONITOR_KINDS

kinds = pytest.mark.parametrize("kind", sorted(PULL_REQUEST_MONITOR_KINDS))


class _Watch:
    """One armed watch on a board with a failed lint job and a running test suite."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.checks = {"ci / lint": "failed"}
        self.checks.update({f"ci / test-{index}": "pending" for index in range(_SUITE)})
        self.state = MonitorState(
            kind=kind,
            target="owner/repo#123",
            objective="review_ready",
            created_ts=0.0,
            cadence_secs=int(_CADENCE),
        )
        self.now = 0.0

    def pending(self) -> int:
        return sum(state == "pending" for state in self.checks.values())

    def finish_one(self, state: str = "passed") -> None:
        name = next(name for name, value in self.checks.items() if value == "pending")
        self.checks[name] = state

    def tick(self) -> MonitorDecision:
        self.now += _CADENCE
        facts = PullRequestFacts(
            kind=self.kind,
            target="owner/repo#123",
            state="open",
            draft=False,
            head_revision=_HEAD,
            mergeability="blocked",
            review_decision="review_required",
            checks=tuple(PullRequestCheck(name, value) for name, value in self.checks.items()),
            unresolved_review_threads=0,
            review_threads_complete=True,
        )
        state = self.state
        result = build_pull_request_probe_result(
            facts, previous_observation=deepcopy(state.last_observation)
        )
        decision = decide_monitor(state, result.observation, now=self.now).decision
        state.last_observation = deepcopy(result.canonical)
        state.last_fingerprint = result.observation.fingerprint
        if decision is MonitorDecision.WAKE_ACTIONABLE:
            state.last_wake_fingerprint = result.observation.fingerprint
            state.last_wake_reason_code = result.observation.reason_code
            stamp_monitor_alerted(state, now=self.now)
        return decision


@kinds
def test_a_red_board_keeps_watching_while_its_other_checks_run(kind: str) -> None:
    watch = _Watch(kind)
    decisions = [watch.tick()]
    while watch.pending():
        watch.finish_one()
        decisions.append(watch.tick())

    assert decisions[0] is MonitorDecision.WAKE_ACTIONABLE
    assert not _STOPS & set(decisions), decisions
    # The last tick read a finished board, so it is the streak's first counted one.
    assert watch.state.stall_streak == 1
    assert watch.now - _CADENCE > models.DEFAULT_MONITOR_STALL_MIN_SECS


@kinds
def test_a_red_board_that_stopped_running_still_retires_as_a_stall(kind: str) -> None:
    watch = _Watch(kind)
    watch.tick()
    while watch.pending():
        watch.finish_one()
        watch.tick()

    decisions = [watch.tick() for _ in range(models.DEFAULT_MONITOR_STALL_TICKS - 1)]

    assert decisions[:-1] == [MonitorDecision.NO_CHANGE] * (len(decisions) - 1)
    assert decisions[-1] is MonitorDecision.STOP_BLOCKED
    assert monitor_stall_reason(watch.state, now=watch.now) == MONITOR_STOP_VERDICT_STALL


@kinds
def test_a_new_failure_while_checks_run_still_wakes(kind: str) -> None:
    watch = _Watch(kind)
    watch.tick()
    for _ in range(3):
        watch.finish_one()
        assert watch.tick() is MonitorDecision.NO_CHANGE

    watch.finish_one("failed")

    assert watch.tick() is MonitorDecision.WAKE_ACTIONABLE


def test_in_flight_must_be_a_boolean() -> None:
    with pytest.raises(ValueError, match="in_flight must be a boolean"):
        MonitorObservation(
            "red", MonitorObservationStatus.ACTIONABLE, in_flight=1  # type: ignore[arg-type]
        )


def test_a_provider_error_can_never_claim_work_in_flight() -> None:
    with pytest.raises(ValueError, match="in_flight is not valid"):
        MonitorObservation(
            "",
            MonitorObservationStatus.PROVIDER_ERROR,
            provider_error=ProviderErrorKind.TRANSIENT,
            in_flight=True,
        )
