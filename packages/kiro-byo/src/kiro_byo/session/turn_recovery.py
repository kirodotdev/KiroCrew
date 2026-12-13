"""Turn-scoped transcript recovery and steering receipts. No new persistence or ACP control plane."""
from __future__ import annotations

from typing import Any

from .session_events import append_lifecycle, append_message, truncate_messages
from ..session.tool_transcript_repair import MISSING_TOOL_RESULT, missing_tail_tool_results
from .steering import consume_queued_steers, rollback_injected_steers, confirm_injected_steers
from ..errors import DurableCheckpointError

_SIDE_EFFECT_NONE = "none"
_SIDE_EFFECT_POSSIBLE = "possible"
_SIDE_EFFECT_UNKNOWN = "unknown"
_RESOLVED = "resolved"
_UNRESOLVED = "unresolved"


def _unknown_receipt() -> dict[str, Any]:
    return {
        "side_effect_risk": _SIDE_EFFECT_UNKNOWN,
        "completed_tool_ids": [],
        "pending_tool_ids": [],
    }


def no_side_effect_receipt() -> dict[str, Any]:
    """Receipt for a cancelled turn that provably admitted no tools."""
    return {
        "side_effect_risk": _SIDE_EFFECT_NONE,
        "completed_tool_ids": [],
        "pending_tool_ids": [],
    }


def _current_turn_start(session: Any, message_count: int) -> int | None:
    """Return the current turn's transcript anchor, or None if unverifiable."""
    events = getattr(session, "events", None)
    if not isinstance(events, list):
        return None
    for event in reversed(events):
        if not isinstance(event, dict) or event.get("type") != "turn/start":
            continue
        data = event.get("data")
        start = data.get("history_start") if isinstance(data, dict) else None
        if isinstance(start, bool) or not isinstance(start, int):
            return None
        return start if 0 <= start <= message_count else None
    return None


def _scan_turn_tool_effects(messages: list[Any]) -> dict[str, Any] | None:
    """Attribute real tool results to calls in one turn; None means ambiguous."""
    call_ids: list[str] = []
    resolution: dict[str, str] = {}
    for message in messages:
        if not isinstance(message, dict):
            return None
        role = message.get("role")
        if role == "assistant":
            calls = message.get("tool_calls")
            if calls is None:
                continue
            if not isinstance(calls, list):
                return None
            for call in calls:
                call_id = call.get("id") if isinstance(call, dict) else None
                if not isinstance(call_id, str) or not call_id or call_id in resolution:
                    # Duplicate/missing ids make result attribution ambiguous.
                    return None
                call_ids.append(call_id)
                resolution[call_id] = _UNRESOLVED
        elif role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or call_id not in resolution:
                return None
            if resolution[call_id] != _UNRESOLVED:
                # A second result for one call cannot be attributed safely.
                return None
            resolution[call_id] = (
                _SIDE_EFFECT_UNKNOWN
                if message.get("content") == MISSING_TOOL_RESULT
                else _RESOLVED
            )
    if not call_ids:
        return no_side_effect_receipt()
    completed = [call_id for call_id in call_ids if resolution[call_id] == _RESOLVED]
    pending = [call_id for call_id in call_ids if resolution[call_id] != _RESOLVED]
    return {
        "side_effect_risk": _SIDE_EFFECT_UNKNOWN if pending else _SIDE_EFFECT_POSSIBLE,
        "completed_tool_ids": completed,
        "pending_tool_ids": pending,
    }


def cancellation_side_effect_receipt(
    session: Any,
    *,
    history_start: int | None = None,
    risk_seen: bool = False,
) -> dict[str, Any]:
    """Describe tool effects a cancelled/interrupted turn may already have had.

    Fail-closed: a corrupt or unattributable transcript reports ``unknown``
    with empty id lists rather than guessing. ``risk_seen`` is the loop's own
    conservative flag; if it fired but the transcript shows no calls (for
    example a partial batch was never written), the receipt is still
    ``unknown``. Read-only and idempotent, so repeated cancels agree.
    """
    try:
        messages = getattr(session, "messages", None)
        if not isinstance(messages, list):
            return _unknown_receipt()
        start = history_start
        if start is None:
            start = _current_turn_start(session, len(messages))
        if isinstance(start, bool) or not isinstance(start, int) or not 0 <= start <= len(messages):
            return _unknown_receipt()
        receipt = _scan_turn_tool_effects(messages[start:])
        if receipt is None:
            return _unknown_receipt()
        if risk_seen and receipt["side_effect_risk"] == _SIDE_EFFECT_NONE:
            return {**receipt, "side_effect_risk": _SIDE_EFFECT_UNKNOWN}
        return receipt
    except Exception:
        # Restored snapshots are untrusted input; never leak a shape error
        # into terminal response construction.
        return _unknown_receipt()


class TurnRecoveryMixin:
    @staticmethod
    def _rollback_current_turn(session: Any, history_start: int, *, reason: str = "turn_failure") -> None:
        with session.state_lock:
            truncate_messages(session, history_start, reason="turn_rollback")
            append_lifecycle(
                session, "turn/rollback",
                {"history_start": int(history_start), "reason": str(reason or "turn_failure")},
            )

    def _recover_current_turn(
        self, session: Any, history_start: int, *, reason: str, preserve_side_effects: bool,
        partial_text: str = "",
    ) -> bool:
        """Recover a failed/cancelled turn; return whether its snapshot committed.

        Read-only/pristine turns can be transactionally truncated. Once a tool
        with possible external side effects has been admitted, the transcript is
        retained so a later turn can see what was already attempted instead of
        blindly replaying it. A hidden system boundary warns the next model not
        to repeat mutations automatically.
        """
        if not preserve_side_effects:
            self._rollback_current_turn(session, history_start, reason=reason)
            self._runtime_event(
                "turn.rollback", session,
                data={"history_start": int(history_start), "reason": reason, "preserved_side_effects": False},
            )
        else:
            with session.state_lock:
                append_lifecycle(
                    session, "turn/recovery_preserved",
                    {"history_start": int(history_start), "reason": str(reason or "turn_failure")},
                )
                # Persist any provider text the user already saw before the
                # interruption, so a cancel does not silently erase it from the
                # transcript. Only on the preserve path -- a rollback turn is
                # transactionally truncated and the partial text goes with it.
                for call_id in missing_tail_tool_results(session.messages):
                    append_message(
                        session,
                        {"role": "tool", "tool_call_id": call_id, "content": MISSING_TOOL_RESULT},
                    )
                if partial_text.strip():
                    append_message(
                        session,
                        {"role": "assistant", "content": partial_text},
                    )
                append_message(
                    session,
                    {
                        "role": "system",
                        "content": (
                            "Recovery boundary: the previous turn stopped after one or more tools with "
                            "possible external side effects were admitted. Treat completed tool results "
                            "above as authoritative and do not automatically repeat mutating actions. "
                            "If an attempted action has no result, verify its real-world state before retrying."
                        ),
                    },
                )
            self._runtime_event(
                "turn.recovery_preserved", session,
                data={"history_start": int(history_start), "reason": reason, "preserved_side_effects": True},
            )
        # A transcript/steer rollback only exists on restart if its Session
        # snapshot was committed. False is an explicit disk I/O failure; it
        # must not be projected as a safely recovered turn in the Run ledger.
        committed = self._persist_session(session) is not False
        # A durable transcript rollback also withdraws current-turn steer
        # receipts. Do not withdraw a previous turn or an unconfirmed rollback.
        if committed and not preserve_side_effects and getattr(session, "turn_injected_steer_ids", ()):
            self._rollback_turn_injected_steers(session)
        return committed

    def _consume_queued_steers_for_turn(self, session: Any, partial_assistant: str = "", *, close_if_empty: bool = False) -> bool:
        return consume_queued_steers(session, partial_assistant, close_if_empty=close_if_empty,
                                    persist=self._persist_session,
                                    apply_language=lambda *a: self._apply_reasoning_language_policy(*a),
                                    emit_consumed=lambda *a: self._emit_steer_consumed(*a))

    def _rollback_turn_injected_steers(self, session: Any) -> None:
        rollback_injected_steers(session, emit=self._emit_steer_info)

    def _confirm_turn_injected_steers(self, session: Any) -> None:
        confirm_injected_steers(session)
