"""The state changes every structured-watch driver makes, as pure functions.

A driver is what reads the provider and stores the watch: the monitor loop
(``autonudge_service.monitor_records``), the shadow path (:mod:`.shadow`) and the
Event service's watch rows (``events.pr_watch``). Each one owns its store, its lock,
its timer and its row; what it does to the :class:`MonitorState` itself lives here,
once, so a rule added to one driver reaches every driver.

Nothing here reads a clock, a store or a loop: each function takes the state and
*now* and changes the state in place.
"""

from __future__ import annotations

from copy import deepcopy

from kiro_crew.monitoring.decision import (
    decide_monitor,
    monitor_budget_reason,
    monitor_stall_reason,
    monitor_supplemental_stop_reason,
    stamp_monitor_alerted,
)

# The engine names no host anywhere else, and this import is the exception the
# observation type forces: a tick that sent no request is a third outcome
# ``MonitorObservation`` has no field for, so the only marker is the reason code
# the probe set -- and a reason code belongs to the kind that emits it.
from kiro_crew.monitoring.github_provider_errors import is_unattempted_probe
from kiro_crew.monitoring.models import (
    MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS,
    MONITOR_STOP_APPROVAL_STALL,
    MONITOR_STOP_COMPLETION_UNAVAILABLE,
    MonitorActionCompletion,
    MonitorActionDisposition,
    MonitorDecision,
    MonitorDispatchResult,
    MonitorObservation,
    MonitorObservationStatus,
    MonitorOutcome,
    MonitorProbeResult,
    MonitorState,
    MonitorVerdict,
)


def record_probe(state: MonitorState, result: MonitorProbeResult, *, now: float) -> MonitorVerdict:
    """Decide one probe *result* and record it on *state*: the verdict, the reading,
    the provider-error accounting and, for a wake, the re-alert stamp."""
    verdict = decide_monitor(state, result.observation, now=now)
    decision = verdict.decision
    state.probe_count += 1
    state.last_probe_at = now
    state.last_decision = decision
    observation = result.observation
    state.last_observation_status = observation.status
    state.last_observation_reason_code = observation.reason_code
    provider_error = observation.provider_error or observation.supplemental_provider_error
    if is_unattempted_probe(observation):
        # THE THIRD OUTCOME, and it moves neither counter. The provider-error
        # budget is finite and never refunded, so it has to measure refusals the
        # HOST gave this watch: charged for a request the probe declined to send,
        # a cooldown that unrelated work opened retires a healthy watch on its own
        # cadence. Clearing the streak instead is the opposite error -- an outage
        # interleaved with skips would never retire the watch it is blinding -- so
        # a tick that observed nothing leaves the accounting exactly as it was.
        pass
    elif provider_error is not None:
        state.provider_error_count += 1
        state.consecutive_provider_errors += 1
        state.last_provider_error = provider_error
    else:
        state.consecutive_provider_errors = 0
        state.last_provider_error = None
    if observation.status is not MonitorObservationStatus.PROVIDER_ERROR:
        state.last_observation = deepcopy(result.canonical)
        state.last_fingerprint = observation.fingerprint
        state.last_observed_at = now
    if decision is MonitorDecision.WAKE_ACTIONABLE:
        # Record that a wake was DECIDED for the conditions it delivers, next to
        # the persist so the stamp cannot outlive its write: the re-alert interval
        # is measured from here. decide_monitor only READS this map.
        stamp_monitor_alerted(state, now=now)
    return verdict


def claim_wake(state: MonitorState, observation: MonitorObservation) -> None:
    """The wake a delivering driver now owes for *observation*."""
    state.last_wake_fingerprint = observation.fingerprint
    state.last_wake_reason_code = observation.reason_code
    state.wake_in_flight = True
    state.wake_delivery = None


def stop_on_verdict(
    state: MonitorState, decision: MonitorDecision, observation: MonitorObservation, *, now: float
) -> None:
    """End *state* for a ``STOP_SUCCESS`` or ``STOP_BLOCKED`` *decision*."""
    state.outcome = (
        MonitorOutcome.SUCCESS
        if decision is MonitorDecision.STOP_SUCCESS
        else MonitorOutcome.BLOCKED
    )
    state.stopped_reason = (
        monitor_stall_reason(state, now=now)
        or monitor_supplemental_stop_reason(observation)
        or observation.reason_code
        or "monitor_blocked"
    )
    state.stopped_at = now


def stop_on_budget(state: MonitorState, reason: str, *, stopped_at: float) -> None:
    """End *state* for the spent budget *reason*."""
    state.outcome = MonitorOutcome.BUDGET
    state.stopped_reason = reason
    state.stopped_at = stopped_at


def mark_dispatched(state: MonitorState, *, now: float) -> float:
    """The owed wake started a turn: count it once and owe its completion by the
    deadline this returns."""
    deadline = now + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS
    if state.wake_delivery is not MonitorDispatchResult.DISPATCHED:
        state.wake_count += 1
    state.wake_delivery = MonitorDispatchResult.DISPATCHED
    state.completion_evidence_deadline = deadline
    return deadline


def charge_completion(
    state: MonitorState,
    completion: MonitorActionCompletion,
    disposition: MonitorActionDisposition,
) -> str:
    """Charge the wake turn that ended as *completion*, with *disposition* (an
    unanswered approval's own, or the turn's); the spent budget reason, or ""."""
    if state.wake_delivery is not MonitorDispatchResult.DISPATCHED:
        state.wake_count += 1
    state.wake_in_flight = False
    state.wake_delivery = None
    state.also_wake_claim = {}
    state.completion_evidence_deadline = 0.0
    state.last_completion_fingerprint = completion.fingerprint
    state.last_completion_disposition = disposition
    state.last_completed_at = completion.completed_ts
    state.agent_turns += 1
    if completion.input_tokens is None or completion.output_tokens is None:
        state.token_usage_known = False
    if completion.input_tokens is not None:
        state.input_tokens += completion.input_tokens
    if completion.output_tokens is not None:
        state.output_tokens += completion.output_tokens
    return monitor_budget_reason(state, now=completion.completed_ts)


def stop_on_approval_stall(state: MonitorState, *, stopped_at: float) -> None:
    """End *state*: its wake turn could not get a tool approval."""
    state.outcome = MonitorOutcome.BLOCKED
    state.stopped_reason = MONITOR_STOP_APPROVAL_STALL
    state.stopped_at = stopped_at


def completion_unavailable(state: MonitorState, *, now: float) -> bool:
    """The owed wake never reported: release it, and end *state* unless it already
    ended. True when it ended here."""
    terminal = state.outcome is not None
    state.wake_in_flight = False
    state.wake_delivery = None
    state.also_wake_claim = {}
    state.completion_evidence_deadline = 0.0
    if terminal:
        return False
    state.outcome = MonitorOutcome.BLOCKED
    state.stopped_reason = MONITOR_STOP_COMPLETION_UNAVAILABLE
    state.stopped_at = now
    return True
