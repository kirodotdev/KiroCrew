"""Restore a loop row changed outside the gateway from the gateway's own sealed copy.

The store is agent-writable, so a row whose digest the gateway never recorded must not
run as stored. The gateway also keeps the last row it committed for each loop in the
digest record under ``.vault/`` (:meth:`~kiro_crew.autonudge_service.store.LoopStore.read_row_seals`),
which no sandboxed process can read or write. A changed row with such a copy is rebuilt
from it: every field the copy holds wins, so the changed text, chat, caps, stop file,
gate, judge and watch subject are thrown away and the loop keeps running as the gateway
last saved it, with its normal rights.

From the changed row only progress that can make the loop do LESS is taken: spend
counters never go down, an owed wake is dropped if either side dropped it, and a
terminal turn or notice delivered for the copy's own outcome stays delivered.
A row the copy has running but the changed row has stopped is held for its owner, so a
pause or a finish an older build recorded is never undone.

:data:`LOOP_FIELD_RULES` and :data:`MONITOR_FIELD_RULES` name a rule for every field of
:class:`NudgeLoop` and :class:`MonitorState`; a test fails when a new field has none.
"""

from __future__ import annotations

import dataclasses
from copy import deepcopy
from typing import Any

from kiro_crew.autonudge_service.model import NudgeLoop
from kiro_crew.monitoring.models import MonitorState

#: The sealed copy's value stands; the changed row's is ignored.
SEALED = "sealed"
#: The larger of the two: a spend counter, which an edit must not lower.
MAX = "max"
#: True only when both are: an owed wake, which an edit must not add.
AND = "and"
#: The changed row's value only when it records the notice for the copy's own outcome.
DELIVERED_NOTICE = "delivered_notice"
#: The changed row's value only when it settled the terminal turn the copy owed.
TERMINAL_DELIVERY = "terminal_delivery"
#: Running only when both are; a copy running beside a stopped row is held.
ACTIVE = "active"


LOOP_FIELD_RULES: dict[str, str] = {
    "id": SEALED,
    "slot_key": SEALED,
    "message": SEALED,
    "idle_secs": SEALED,
    "max_cycles": SEALED,
    "cycle_count": MAX,
    "active": ACTIVE,
    "last_fire_ts": SEALED,
    "created_ts": SEALED,
    "stop_sentinel_path": SEALED,
    "goal_token": SEALED,
    "max_runtime_secs": SEALED,
    "gate": SEALED,
    "judge": SEALED,
    # Cursors and verdicts are the copy's: an older cursor re-reads rows the judge saw,
    # which costs one read, while a forged one could skip what it has not seen.
    "judge_cursors": SEALED,
    "judge_pr_seen": SEALED,
    "judge_quiet_streak": SEALED,
    "judge_wake_pending": AND,
    "judge_last_verdict": SEALED,
    "judge_recent_verdicts": SEALED,
    "stopped_reason": SEALED,
    # Holds and their start times are the copy's: a start from the row could hand back
    # runtime at release. A hold the copy lacks costs one more wake, which sets it again.
    "approval_stalled": SEALED,
    "approval_stalled_at": SEALED,
    "ledger_seen_fp": SEALED,
    "waiting_on_person": SEALED,
    "waiting_on_person_at": SEALED,
    # The copy's: a failure streak also decides that a patrol's ledger is not idle, so a
    # higher one from the row could buy a wake.
    "consecutive_start_failures": SEALED,
    "consecutive_failed_cycles": SEALED,
    "next_due_ts": SEALED,
    "monitor": SEALED,
    "terminal_notification_outcome": DELIVERED_NOTICE,
    "terminal_notification_stopped_at": DELIVERED_NOTICE,
    "banner": SEALED,
    "self_armed": SEALED,
    "config_generation": SEALED,
    "default_patrol": SEALED,
}

MONITOR_FIELD_RULES: dict[str, str] = {
    "kind": SEALED,
    "target": SEALED,
    "objective": SEALED,
    "created_ts": SEALED,
    "creation_surface": SEALED,
    "version": SEALED,
    "config_generation": SEALED,
    "budgets": SEALED,
    "cadence_secs": SEALED,
    "wake_instructions": SEALED,
    "wake_on_terminal": SEALED,
    "also_wake_on": SEALED,
    # The copy's: an older state can repeat one wake per extra pull request it names.
    "also_wake_state": SEALED,
    "also_wake_claim": SEALED,
    # Observations and fingerprints are the copy's: an older one makes the next probe
    # see the subject moved and wake once, which the save after that wake seals.
    "last_observation": SEALED,
    "last_observation_status": SEALED,
    "last_observation_reason_code": SEALED,
    "last_fingerprint": SEALED,
    "last_observed_at": SEALED,
    "last_wake_fingerprint": SEALED,
    "wake_in_flight": SEALED,
    "wake_delivery": SEALED,
    "wake_count": MAX,
    "completion_evidence_deadline": SEALED,
    "last_wake_reason_code": SEALED,
    "last_completion_fingerprint": SEALED,
    "last_completion_disposition": SEALED,
    "last_completed_at": SEALED,
    "token_usage_known": SEALED,
    "agent_turns": MAX,
    "input_tokens": MAX,
    "output_tokens": MAX,
    "consecutive_provider_errors": MAX,
    "probe_count": MAX,
    "provider_error_count": MAX,
    "last_probe_at": SEALED,
    "last_decision": SEALED,
    "last_provider_error": SEALED,
    "coalesce_windows": SEALED,
    "coalesce_alerted": SEALED,
    "stall_digest": SEALED,
    "stall_streak": SEALED,
    "stall_started_at": SEALED,
    "quiet_ticks": SEALED,
    "wakes": SEALED,
    "gate_fallbacks": SEALED,
    "followup_ticks": SEALED,
    "quiet_streak": SEALED,
    "floor_ticks": SEALED,
    "floor_fire_pending": AND,
    "short_reading_digest": SEALED,
    "short_reading_held": SEALED,
    "delivered_failed_checks": SEALED,
    "delivered_conflicting": SEALED,
    "ledger_revision": SEALED,
    "ledger_delivered_revision": SEALED,
    "poll_in_flight": SEALED,
    "terminal_pending": TERMINAL_DELIVERY,
    "terminal_note": SEALED,
    "terminal_delivered": TERMINAL_DELIVERY,
    "next_probe_at": SEALED,
    "outcome": SEALED,
    "stopped_reason": SEALED,
    "user_stop_reason": SEALED,
    "stopped_at": SEALED,
    "terminal_notification_delivered": DELIVERED_NOTICE,
    "extra_fields": SEALED,
    "_raw_payload": SEALED,
}


#: A count past this is no count.
_MAX_COUNT = 2**53


def _default(cls: type, name: str) -> Any:
    for item in dataclasses.fields(cls):
        if item.name == name:
            return item.default
    return dataclasses.MISSING


def _flag(values: dict, name: str, cls: type) -> bool:
    """The boolean *name* in *values*, decoded as the dataclass decodes an absent one."""
    value = values.get(name, _default(cls, name))
    return value if isinstance(value, bool) else bool(_default(cls, name) is True)


def _count(value: Any) -> int | None:
    """*value* as a whole count from 0 to :data:`_MAX_COUNT`, else ``None``.

    Only an ``int`` that is not a ``bool``, compared as an integer: a float or a huge
    integer is never converted, so nothing here can overflow.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= _MAX_COUNT else None


def _apply(merged: dict, row: dict, rules: dict[str, str], cls: type) -> None:
    for name, rule in rules.items():
        if rule == MAX and name in merged and name in row:
            base, other = _count(merged[name]), _count(row[name])
            if base is not None and other is not None and other > base:
                merged[name] = other
        elif rule == AND and _flag(merged, name, cls) and not _flag(row, name, cls):
            merged[name] = False


def _same_watch(monitor: dict, row_monitor: Any) -> bool:
    """Whether *row_monitor* watches what the sealed *monitor* watches, as configured."""
    return isinstance(row_monitor, dict) and all(
        row_monitor.get(key) == monitor.get(key) for key in ("kind", "target", "config_generation")
    )


def _notice_is_delivered(monitor: dict, row_monitor: dict) -> bool:
    """Whether *row_monitor* records the sealed watch's own terminal outcome."""
    outcome = monitor.get("outcome")
    return (
        isinstance(outcome, str)
        and bool(outcome)
        and _same_watch(monitor, row_monitor)
        and row_monitor.get("outcome") == outcome
        and row_monitor.get("stopped_at") == monitor.get("stopped_at")
    )


def _merge_monitor(monitor: dict, row_monitor: dict) -> None:
    _apply(monitor, row_monitor, MONITOR_FIELD_RULES, MonitorState)
    if _notice_is_delivered(monitor, row_monitor):
        if row_monitor.get("terminal_notification_delivered") is True:
            monitor["terminal_notification_delivered"] = True
    # The terminal turn the copy owed, which the row's writer delivered: delivery moves
    # the classification out of ``terminal_pending`` into ``terminal_delivered``.
    pending = monitor.get("terminal_pending")
    if (
        isinstance(pending, str)
        and pending
        and _same_watch(monitor, row_monitor)
        and row_monitor.get("terminal_delivered") == pending
        and not row_monitor.get("terminal_pending")
    ):
        monitor["terminal_delivered"] = pending
        monitor["terminal_pending"] = ""


def _unsettled_claim(values: dict) -> bool:
    """Whether *values* claims a cycle it never settled, with its delivery unknown."""
    claim, settled = _count(values.get("inflight_cycle")), _count(values.get("cycle_count", 0))
    return (
        claim is not None
        and settled is not None
        and claim > settled
        and values.get("inflight_undelivered") is not True
    )


def restore_sealed_row(sealed: dict, row: dict) -> tuple[dict[str, Any], bool]:
    """The row to load in place of the changed *row*, and whether to hold it for its owner.

    Built from *sealed*, the last row the gateway committed for this loop. Only the
    fields whose rule is not :data:`SEALED` read *row*, and each only toward less.
    The loop is held when the row records a stop the copy does not, so a pause or a
    finish is never undone. A cycle either side claimed and never settled reaches the
    loader as a claim, which holds the loop exactly as it holds a verified row's.
    """
    merged = deepcopy(sealed)
    _apply(merged, row, LOOP_FIELD_RULES, NudgeLoop)
    if _unsettled_claim(sealed):
        # The copy's own claim holds the loop at load; a count taken from the row
        # would settle it.
        merged["cycle_count"] = sealed.get("cycle_count", 0)
    elif _unsettled_claim(row):
        # Only the claim's number: the turn it claims may have gone out.
        merged["inflight_cycle"] = row["inflight_cycle"]
        merged.pop("inflight_undelivered", None)
    monitor, row_monitor = merged.get("monitor"), row.get("monitor")
    if isinstance(monitor, dict) and isinstance(row_monitor, dict):
        _merge_monitor(monitor, row_monitor)
    # The loop's own record of the terminal notice it delivered, for the same outcome.
    if (
        isinstance(monitor, dict)
        and isinstance(monitor.get("outcome"), str)
        and _same_watch(monitor, row_monitor)
        and row.get("terminal_notification_outcome") == monitor.get("outcome")
        and row.get("terminal_notification_stopped_at") == monitor.get("stopped_at")
    ):
        merged["terminal_notification_outcome"] = row["terminal_notification_outcome"]
        merged["terminal_notification_stopped_at"] = row["terminal_notification_stopped_at"]
    sealed_active = _flag(sealed, "active", NudgeLoop)
    row_active = _flag(row, "active", NudgeLoop)
    hold = (sealed_active and not row_active) or (
        not sealed_active
        and not row_active
        and row.get("stopped_reason", "") != sealed.get("stopped_reason", "")
    )
    return merged, hold
