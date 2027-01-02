"""A pull request watch on MCP events: ``monitor_watch``'s rules, run on what
``kirocrew-watch`` sends.

A watch row (source kind :data:`~kiro_crew.events.api.SOURCE_WATCH`) keeps the watch's
:class:`~kiro_crew.monitoring.models.MonitorState` in its state, under :data:`STATE`.
Each page the holder reads is one tick: the newest typed observation the server sent
(``data.observation``, :mod:`kiro_crew.monitoring.observation_wire`) goes to
:func:`~kiro_crew.monitoring.decision.decide_monitor`, and its verdict is applied as the
monitor loop applies it (``autonudge_service.monitor_records.apply_monitor_probe``): a
wake, a record, a retry or a stop. A quiet page is a tick too once ``cadence_secs`` has
passed, so the verdict stall and the budgets run while nothing changes.

The wake turn's start and end come back through :func:`turn_started` and
:func:`turn_ended`, as a monitor loop's dispatch and completion do, so the turn and
token budgets and the completion deadline hold. Both are stored on the row, so a
restart between the wake and the turn's end loses nothing: the turn still reports, and
a turn that never does stops the watch at its deadline.

Nothing here reads a store or a clock: each function takes the row's state and *now*
and answers a :class:`Step`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.monitoring import transitions
from kiro_crew.monitoring.decision import monitor_budget_note, monitor_budget_reason
from kiro_crew.monitoring.github_provider_errors import REASON_SHARED_COOLDOWN
from kiro_crew.monitoring.models import (
    MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS,
    MONITOR_STOP_SESSION_UNAVAILABLE,
    MonitorActionCompletion,
    MonitorActionDisposition,
    MonitorDecision,
    MonitorDispatchResult,
    MonitorObservation,
    MonitorObservationStatus,
    MonitorOutcome,
    MonitorProbeResult,
    MonitorState,
    ProviderErrorKind,
    monitor_condition_dedupe_key,
    monitor_dedupe_key_resets_on_revision,
    monitor_state_from_dict,
    monitor_state_to_dict,
)
from kiro_crew.monitoring.observation_wire import observation_from_payload

#: The row state's key for the watch's ``MonitorState``.
STATE = "watch"
#: The row state's key for the newest observation sent and not yet decided on.
OBSERVED = "observed"
#: The row state's key for the wake in flight: its occurrence and the chat that took it.
FLIGHT = "flight"
#: This gateway process, as a turn's flight records it: a flight started under another
#: value ran in a process that is gone, so a start told under this one takes it over
#: (:func:`turn_reowned`).
PROCESS = uuid.uuid4().hex
#: The row state's key for its arming in this process, ``[PROCESS, created_ts, spent,
#: awake time]``: the budget's anchor is taken there, as ``runtime_elapsed`` takes it at
#: a first read, so a host suspend before the first poll spends none of it. A
#: stamp from another process is ignored: the first read takes the anchor from the wall
#: clock then, as a loop's is taken after a load.
ARMED = "armed"


@dataclass
class Step:
    """What one call decided: the row state to store, a wake to send, and the
    watch's state when it stopped."""

    state: dict[str, Any]
    wake: dict[str, Any] | None = None
    stopped: MonitorState | None = None
    decision: MonitorDecision | None = None
    #: Lines for the chat's transcript, written once the step is stored.
    notices: list[str] = field(default_factory=list)
    #: The loop's tick outcomes this step decided (``metrics.monitor_loops``), counted
    #: once the step is stored.
    ticks: list[str] = field(default_factory=list)


def new_state(monitor: MonitorState) -> dict[str, Any]:
    """The state a new watch row starts with, its budget anchored now (:data:`ARMED`)."""
    from kiro_crew.autonudge_service.model import keep_monitor_budget_awake

    keep_monitor_budget_awake(monitor)  # Takes the anchor, as a first read does.
    return {STATE: _dumped(monitor), ARMED: armed_stamp(monitor.__dict__.get(_ANCHOR_KEY))}


def armed_stamp(anchor: Any) -> list[Any] | None:
    """The :data:`ARMED` value for a budget *anchor* ``runtime_elapsed`` just took."""
    return [PROCESS, *anchor] if isinstance(anchor, tuple) and len(anchor) == 3 else None


def armed_anchor(state: Mapping[str, Any], created_ts: float) -> tuple[float, float, float] | None:
    """The budget anchor *state*'s arming took in this process for *created_ts*, else None."""
    stamp = state.get(ARMED)
    if not isinstance(stamp, list) or len(stamp) != 4 or stamp[:2] != [PROCESS, created_ts]:
        return None
    return (created_ts, float(stamp[2]), float(stamp[3]))


#: What an arming chooses; the same arming again with other values is refused.
_SETTINGS = ("cadence_secs", "budgets", "wake_instructions", "wake_on_terminal", "target", "kind")


def same_settings(state: Mapping[str, Any], initial: Mapping[str, Any]) -> bool:
    """Whether the live watch in *state* was armed with the settings *initial* asks for."""
    live, asked = state.get(STATE), initial.get(STATE)
    if not isinstance(live, dict) or not isinstance(asked, dict):
        return False
    if state.get("policy") != initial.get("policy"):
        return False
    if not all(live.get(name) == asked.get(name) for name in _SETTINGS):
        return False
    # A gated watch is also armed with the owner's message, judge brief and bounds.
    live_loop, asked_loop = state.get("loop") or {}, initial.get("loop") or {}
    return all(live_loop.get(name) == asked_loop.get(name) for name in _LOOP_SETTINGS)


#: What a gated arming chooses beside the watch's own settings.
_LOOP_SETTINGS = ("message", "judge", "max_cycles", "max_runtime_secs")


def watch_of(state: Mapping[str, Any]) -> MonitorState | None:
    """The watch a row state holds, or None."""
    raw = state.get(STATE)
    if not isinstance(raw, dict):
        return None
    try:
        return monitor_state_from_dict(raw)
    except (TypeError, ValueError):
        return None


#: Each live watch's awake-time anchor, by its ``created_ts``: the monitor loop keeps it
#: on its in-memory state (``model.runtime_elapsed``); a watch's state is read anew from
#: its row each time, so the anchor is kept here. Per process, as the loop's is.
_ANCHORS: dict[float, Any] = {}
_ANCHOR_KEY = "_runtime_anchor"


def _awake(monitor: MonitorState, state: Mapping[str, Any]) -> None:
    """Move *monitor*'s ``created_ts`` so its runtime budget reads awake time, as the
    monitor loop does before a tick and a completion (``keep_monitor_budget_awake``)."""
    from kiro_crew.autonudge_service.model import keep_monitor_budget_awake

    if monitor.outcome is not None:
        _ANCHORS.pop(monitor.created_ts, None)
        return
    before = monitor.created_ts
    anchor = _ANCHORS.pop(before, None) or armed_anchor(state, before)
    if anchor is not None:
        monitor.__dict__[_ANCHOR_KEY] = anchor
    keep_monitor_budget_awake(monitor)
    if _ANCHOR_KEY in monitor.__dict__:
        _ANCHORS[monitor.created_ts] = monitor.__dict__[_ANCHOR_KEY]


def release(state: Mapping[str, Any]) -> None:
    """A watch row ended: its awake-time anchor goes with it."""
    monitor = watch_of(state)
    if monitor is not None:
        _ANCHORS.pop(monitor.created_ts, None)


def _dumped(monitor: MonitorState) -> dict[str, Any]:
    # Through JSON: the row state is stored as JSON, and the enums become their values.
    loaded: dict[str, Any] = json.loads(json.dumps(monitor_state_to_dict(monitor), default=str))
    return loaded


def on_page(
    state: Mapping[str, Any], events: list[dict[str, Any]], *, target: str, now: float
) -> Step:
    """One page from ``kirocrew-watch``: keep its newest observation, then tick."""
    kept = dict(state)
    for event in events:
        data = event.get("data") if isinstance(event, dict) else None
        if (
            isinstance(data, dict)
            and data.get("change") == "facts"
            and data.get("subject") == target
            and isinstance(data.get("observation"), dict)
        ):
            kept[OBSERVED] = {
                "observation": _carried(kept.get(OBSERVED), data["observation"]),
                "facts": data.get("facts") if isinstance(data.get("facts"), dict) else {},
                "new": True,
            }
    return _tick(kept, now=now)


def _carried(before: object, payload: dict[str, Any]) -> dict[str, Any]:
    """*payload*, keeping what an observation not yet decided on (a wake turn ran
    meanwhile) said once only: its head change and, while both read pending, its
    one-tick edges. So no change the server sent is lost before the decision sees it."""
    if not isinstance(before, dict) or not before.get("new"):
        return payload
    old = before.get("observation")
    if not isinstance(old, dict):
        return payload
    merged = dict(payload)
    merged["head_changed"] = bool(payload.get("head_changed")) or bool(old.get("head_changed"))
    pending = MonitorObservationStatus.PENDING.value
    if payload.get("status") == pending and old.get("status") == pending:
        keys = {c.get("key") for c in payload.get("conditions") or [] if isinstance(c, dict)}
        extra = [
            c
            for c in old.get("conditions") or []
            if isinstance(c, dict) and c.get("key") not in keys
        ]
        merged["conditions"] = [*(payload.get("conditions") or []), *extra]
    return merged


#: ``kirocrew-watch``'s answer for a read it did not send while its own GitHub cooldown
#: runs (``kirocrew_watch.providers``): a skip, as the gateway's shared cooldown's is.
SERVER_COOLDOWN_REASON = "rate_limited"


def on_provider_error(state: Mapping[str, Any], kind: str, reason: str = "", *, now: float) -> Step:
    """A poll that could not read the pull request, as the server's error *kind* and
    *reason* say: a failed probe (``transitions.record_probe`` charges it), or a read
    the server's cooldown skipped, which charges nothing."""
    kept = dict(state)
    monitor = watch_of(kept)
    if monitor is None or monitor.outcome is not None:
        return Step(kept)
    if expired := _expire_wake(kept, monitor, now=now):
        return expired
    try:
        error = ProviderErrorKind(kind)
    except ValueError:
        error = ProviderErrorKind.TRANSIENT
    observation = MonitorObservation(
        "",
        MonitorObservationStatus.PROVIDER_ERROR,
        provider_error=error,
        reason_code=(
            REASON_SHARED_COOLDOWN
            if reason == SERVER_COOLDOWN_REASON
            else reason or f"provider_{error.value}"
        ),
    )
    return _decided(kept, monitor, observation, complete=True, facts=None, now=now)


def ended(state: Mapping[str, Any], reason: str, *, now: float) -> Step:
    """The server ended the subscription: the watch stops, blocked, for *reason*."""
    kept = dict(state)
    monitor = watch_of(kept)
    if monitor is None or monitor.outcome is not None:
        return Step(kept, stopped=monitor)
    monitor.outcome = MonitorOutcome.BLOCKED
    monitor.stopped_reason = reason
    monitor.stopped_at = now
    kept[STATE] = _dumped(monitor)
    return Step(kept, stopped=monitor, decision=MonitorDecision.STOP_BLOCKED)


def turn_started(
    state: Mapping[str, Any],
    occurrence: str,
    chat: str,
    *,
    now: float,
    billed: tuple[int | None, int | None] = (None, None),
) -> Step:
    """The wake *occurrence* started a turn in *chat*: dispatched, as a monitor
    wake's dispatch is (``transitions.mark_dispatched``). *billed* is the chat's
    billed token totals as the turn starts, so its end charges this turn only."""
    kept = dict(state)
    monitor = watch_of(kept)
    flight = kept.get(FLIGHT)
    if (
        monitor is None
        or not monitor.wake_in_flight
        or not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat")
    ):
        return Step(kept)
    transitions.mark_dispatched(monitor, now=now)
    kept[FLIGHT] = {**flight, "chat": chat, "billed": list(billed), "process": PROCESS}
    kept[STATE] = _dumped(monitor)
    return Step(kept)


def wake_taken(state: Mapping[str, Any], occurrence: str, *, now: float) -> dict[str, Any] | None:
    """The inbox took the wake *occurrence*, which no turn took yet: its completion is owed
    by a deadline from *now*, so the time it waited in the outbox (a signing key this
    process cannot read, until a restart) is not counted against it. None for any other
    wake."""
    kept = dict(state)
    monitor = watch_of(kept)
    flight = kept.get(FLIGHT)
    if (
        monitor is None
        or not monitor.wake_in_flight
        or not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat")
    ):
        return None
    monitor.completion_evidence_deadline = now + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS
    kept[STATE] = _dumped(monitor)
    return kept


def wake_refused(state: Mapping[str, Any], occurrence: str, *, now: float) -> Step | None:
    """The inbox refused the wake *occurrence* for good before any turn took it: the
    watch stops, as a structured monitor whose wake could not be dispatched stops
    (``record_monitor_dispatch_failure``: ``session_unavailable``), now and not at the
    completion deadline. None when that is not the row's wake in flight."""
    kept = dict(state)
    monitor = watch_of(kept)
    flight = kept.get(FLIGHT)
    if (
        monitor is None
        or monitor.outcome is not None
        or not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat")
    ):
        return None
    kept.pop(FLIGHT, None)
    monitor.wake_in_flight = False
    monitor.completion_evidence_deadline = 0.0
    monitor.wake_delivery = MonitorDispatchResult.UNAVAILABLE
    monitor.outcome = MonitorOutcome.TARGET_UNAVAILABLE
    monitor.stopped_reason = MONITOR_STOP_SESSION_UNAVAILABLE
    monitor.stopped_at = now
    kept[STATE] = _dumped(monitor)
    return Step(kept, stopped=monitor, decision=MonitorDecision.STOP_BLOCKED)


def turn_reowned(
    state: Mapping[str, Any],
    occurrence: str,
    chat: str,
    *,
    now: float,
    billed: tuple[int | None, int | None] = (None, None),
) -> Step:
    """*chat* started the wake *occurrence* again in this process, after a process that is
    gone started it (the inbox delivered it again, its receipt not saved): the dispatch
    stays counted once (``transitions.mark_dispatched`` counts an already dispatched wake
    once), its completion is owed by a deadline from this start, and this turn's end is
    charged from *billed*, this process's totals, as the first turn's end will never be
    told."""
    kept = dict(state)
    monitor = watch_of(kept)
    flight = kept.get(FLIGHT)
    if (
        monitor is None
        or not isinstance(flight, dict)
        or flight.get("occurrence") != occurrence
        or flight.get("chat") != chat
        or flight.get("process") == PROCESS
    ):
        return Step(kept)
    transitions.mark_dispatched(monitor, now=now)
    kept[FLIGHT] = {**flight, "billed": list(billed), "process": PROCESS}
    kept[STATE] = _dumped(monitor)
    return Step(kept)


def turn_ended(
    state: Mapping[str, Any],
    chat: str,
    disposition: MonitorActionDisposition,
    *,
    occurrence: str,
    input_tokens: int | None,
    output_tokens: int | None,
    now: float,
) -> Step:
    """The turn the wake started in *chat* ended, the chat's billed totals then being
    *input_tokens* and *output_tokens*: charged as a monitor loop's completion is
    (``transitions.charge_completion``)."""
    kept = dict(state)
    monitor = watch_of(kept)
    flight = kept.get(FLIGHT)
    if (
        monitor is None
        or not monitor.wake_in_flight
        or not isinstance(flight, dict)
        or flight.get("chat") != chat
        or flight.get("occurrence") != occurrence
    ):
        return Step(kept)
    kept.pop(FLIGHT, None)
    _awake(monitor, kept)
    found = flight.get("billed")
    before: list[Any] = found if isinstance(found, list) and len(found) == 2 else [None, None]
    used_in, used_out = _used(before[0], input_tokens), _used(before[1], output_tokens)
    known = used_in is not None and used_out is not None
    completion = MonitorActionCompletion(
        monitor_id="watch",
        fingerprint=monitor.last_wake_fingerprint or "watch",
        disposition=disposition,
        completed_ts=now,
        input_tokens=used_in if known else None,
        output_tokens=used_out if known else None,
    )
    reason = transitions.charge_completion(monitor, completion, disposition)
    if reason and monitor.outcome is None:
        transitions.stop_on_budget(monitor, reason, stopped_at=now)
        kept[STATE] = _dumped(monitor)
        return Step(kept, stopped=monitor, decision=MonitorDecision.STOP_BUDGET)
    if disposition is MonitorActionDisposition.APPROVAL_STALL and monitor.outcome is None:
        transitions.stop_on_approval_stall(monitor, stopped_at=now)
        kept[STATE] = _dumped(monitor)
        return Step(kept, stopped=monitor, decision=MonitorDecision.STOP_BLOCKED)
    kept[STATE] = _dumped(monitor)
    # No tick here: as after a monitor loop's completion, the next read decides.
    return Step(kept)


def _used(before: object, after: int | None) -> int | None:
    """What one turn added to a running total, or None when it cannot be told: a
    total unknown at either end, or one that went down (a new process's session)."""
    if after is None or not isinstance(before, int) or isinstance(before, bool):
        return None
    used = after - before
    return used if used >= 0 else None


def flight_of(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """The wake in flight on a row: ``occurrence`` and, once its turn started, ``chat``."""
    flight = state.get(FLIGHT)
    return flight if isinstance(flight, dict) else None


def _expire_wake(state: dict[str, Any], monitor: MonitorState, *, now: float) -> Step | None:
    if monitor.wake_in_flight and 0 < monitor.completion_evidence_deadline <= now:
        state.pop(FLIGHT, None)
        transitions.completion_unavailable(monitor, now=now)
        state[STATE] = _dumped(monitor)
        return Step(state, stopped=monitor, decision=MonitorDecision.STOP_BLOCKED)
    return None


def _tick(state: dict[str, Any], *, now: float) -> Step:
    monitor = watch_of(state)
    if monitor is None or monitor.outcome is not None:
        return Step(state)
    if expired := _expire_wake(state, monitor, now=now):
        return expired
    if monitor.wake_in_flight:
        return Step(state)
    observed = state.get(OBSERVED)
    if not isinstance(observed, dict):
        # Nothing read yet (the first poll keeps failing): the runtime budget still runs.
        _awake(monitor, state)
        reason = monitor_budget_reason(monitor, now=now)
        if reason:
            transitions.stop_on_budget(monitor, reason, stopped_at=now)
            state[STATE] = _dumped(monitor)
            return Step(state, stopped=monitor, decision=MonitorDecision.STOP_BUDGET)
        return Step(state)
    fresh = bool(observed.get("new"))
    if not (fresh or now - monitor.last_probe_at >= monitor.cadence_secs):
        return Step(state)
    payload = observed.get("observation")
    try:
        observation = observation_from_payload(payload if isinstance(payload, dict) else {})
    except ValueError:
        return Step(state)
    complete = not isinstance(payload, dict) or payload.get("conditions_complete") is not False
    facts = observed.get("facts") if isinstance(observed.get("facts"), dict) else {}
    # The head change and a pending reading's edges hold for one tick only: a later
    # tick on this observation is the same reading with nothing new.
    consumed = {**payload, "head_changed": False} if isinstance(payload, dict) else {}
    if observation.status is MonitorObservationStatus.PENDING:
        consumed["conditions"] = []
    state[OBSERVED] = {**observed, "new": False, "observation": consumed}
    return _decided(state, monitor, observation, complete=complete, facts=facts, now=now)


def _decided(
    state: dict[str, Any],
    monitor: MonitorState,
    observation: MonitorObservation,
    *,
    complete: bool,
    facts: Mapping[str, Any] | None,
    now: float,
) -> Step:
    """Apply one verdict with the transitions every driver uses (``monitoring.transitions``).

    The event carries the public facts, not the provider's canonical reading, so the
    reading recorded is empty; the wake text reads the event's facts instead."""
    windows = dict(monitor.coalesce_windows)
    alerted = dict(monitor.coalesce_alerted)
    _awake(monitor, state)
    result = MonitorProbeResult(canonical={}, observation=observation)
    decision = transitions.record_probe(monitor, result, now=now).decision
    if not complete:
        # A cut condition list says nothing about the conditions it lacks: their
        # windows and masks keep the times they had, neither cleared nor stamped by
        # this tick, except what a new head clears anyway.
        named = {monitor_condition_dedupe_key(c) for c in observation.conditions}
        for record, before in (
            (monitor.coalesce_windows, windows),
            (monitor.coalesce_alerted, alerted),
        ):
            for key in [k for k in record if k not in named]:
                del record[key]
            for key, value in before.items():
                if key in named:
                    continue
                if observation.head_changed and monitor_dedupe_key_resets_on_revision(key):
                    continue
                record[key] = value
    step = Step(state, decision=decision)
    if decision is MonitorDecision.WAKE_ACTIONABLE:
        transitions.claim_wake(monitor, observation)
        # Owed from the wake on: a wake whose turn never starts, a restart between the
        # two included, stops the watch at this deadline rather than holding it.
        monitor.completion_evidence_deadline = now + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS
        # Unique per arming as well: a watch armed again on the same row counts its
        # probes from 0 again, and the inbox keeps an id it was sent for 14 days.
        occurrence = f"w{int(monitor.created_ts * 1000)}_{monitor.probe_count}"
        state[FLIGHT] = {"occurrence": occurrence}
        step.wake = {
            "occurrence": occurrence,
            "facts": dict(facts or {}),
            "fingerprint": observation.fingerprint,
            "reason_code": observation.reason_code,
        }
    elif decision is MonitorDecision.STOP_BUDGET:
        reason = monitor_budget_reason(monitor, now=now)
        transitions.stop_on_budget(monitor, reason, stopped_at=now)
        step.stopped = monitor
    elif decision in (MonitorDecision.STOP_SUCCESS, MonitorDecision.STOP_BLOCKED):
        transitions.stop_on_verdict(monitor, decision, observation, now=now)
        step.stopped = monitor
    state[STATE] = _dumped(monitor)
    return step


def wake_text(row_id: str, monitor: MonitorState, wake: Mapping[str, Any], *, now: float) -> str:
    """The ``[Monitor wake]`` text a monitor loop's wake has, from the event's facts."""
    from kiro_crew.monitoring.controller import format_monitor_wake
    from kiro_crew.monitoring.limits import budget_notice_pct

    found = wake.get("facts")
    facts: dict[str, Any] = found if isinstance(found, dict) else {}
    canonical = dict(facts)
    counts = facts.get("checks")
    if isinstance(counts, dict):
        # The facts carry checks as counts; the envelope says how many of each.
        canonical["checks"] = {
            name: [""] * count
            for name, count in counts.items()
            if isinstance(count, int) and not isinstance(count, bool) and count > 0
        }
    return format_monitor_wake(
        monitor_id=row_id,
        kind=monitor.kind,
        target=monitor.target,
        objective=monitor.objective,
        fingerprint=str(wake.get("fingerprint") or ""),
        reason_code=str(wake.get("reason_code") or ""),
        canonical=canonical,
        wake_instructions=monitor.wake_instructions,
        budget_note=monitor_budget_note(monitor, now=now, pct=budget_notice_pct()),
    )
