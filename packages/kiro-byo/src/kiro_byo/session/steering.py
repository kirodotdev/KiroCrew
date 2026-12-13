"""Protocol-neutral steering admission and receipt transaction.

Crew owns the durable queue. Callers provide wire callbacks; Session owns the
in-memory queue, event-log checkpoint, and receipt state. No provider call.
"""
from __future__ import annotations
from typing import Any, Callable
from .session_events import append_lifecycle, append_message
from ..errors import DurableCheckpointError

# ---------------------------------------------------------------------------
# Injection boundaries (owned by the runtime loop, documented here so the
# session ledger and its callers agree on one contract):
#
#   * after a tool batch, before the next provider call
#   * after a final provider candidate with no tool calls, before the next
#     provider call
#   * when a provider request is interrupted by a steer, before the resend
#
# Compaction never consumes steering. A steer admitted while a compaction
# request is in flight stays queued and is retracted at the turn boundary
# (``clear_steers``); a manual/typed compaction that is not an active prompt
# rejects steering at ``queue_steer`` because ``active_turn`` is false.
# Nothing in this module calls a provider or mutates Crew ownership.
#
# All bookkeeping below is process-local session state. It is never written to
# the durable session record and never becomes a persisted user decision.
# ---------------------------------------------------------------------------

def _steer_anchors(session: Any) -> dict[str, tuple[int, str]]:
    """Return the per-turn message-id -> (transcript index, text) ledger.

    Created on demand so sessions loaded from older records (or constructed by
    callers that never injected a steer) work unchanged.
    """
    anchors = getattr(session, "turn_injected_steer_anchors", None)
    if not isinstance(anchors, dict):
        anchors = {}
        setattr(session, "turn_injected_steer_anchors", anchors)
    return anchors


def _orphaned_cleared_ids(session: Any) -> list[str]:
    """Ids withdrawn by a failed injection, awaiting the terminal clear notice."""
    ids = getattr(session, "steer_orphaned_cleared_ids", None)
    if not isinstance(ids, list):
        ids = []
        setattr(session, "steer_orphaned_cleared_ids", ids)
    return ids


def _legacy_message_id(session: Any) -> str:
    """Allocate a process-unique id for a queue entry without an ACP id.

    A per-turn ``legacy-0`` would collide with the retained ``cleared`` receipt
    from the previous turn and permanently fail closed on the next injection.
    """
    sequence = int(getattr(session, "steer_legacy_sequence", 0) or 0)
    setattr(session, "steer_legacy_sequence", sequence + 1)
    return f"legacy-{sequence}"


def _steer_survives(messages: list[dict[str, Any]], anchor: tuple[int, str] | None) -> bool:
    """Whether an injected steer's transcript row is still present unchanged.

    A cancelled turn may truncate at ``history_start`` (the steer is gone) or
    preserve side effects (the steer remains in history). Retract only the
    former: marking a steer "cleared" because its turn was cancelled must not
    withdraw guidance that is still part of the transcript.
    """
    if not anchor:
        return False
    try:
        index, text = anchor
    except (TypeError, ValueError):
        return False
    return (
        isinstance(index, int)
        and 0 <= index < len(messages)
        and isinstance(messages[index], dict)
        and messages[index].get("role") == "user"
        and messages[index].get("content") == text
    )


def prepare_turn_steering(session: Any) -> None:
    """Reset the ephemeral steering ledgers for a newly admitted turn.

    The caller already owns turn admission. Receipts are retained so a retried
    messageId stays idempotent across turns; only entries that never took
    effect are withdrawn here (a previous turn's normal settlement normally
    already did this). No steering text is persisted as session truth.
    """
    with session.state_lock:
        for message_id in tuple(session.steer_pending_ids):
            prior = session.steer_receipts.get(message_id)
            if prior is not None and prior[1] == "queued":
                session.steer_receipts[message_id] = (prior[0], "cleared")
        session.steer_pending_ids.clear()
        session.steer_queue.clear()
        session.steer_event.clear()
        session.steer_restart_pending = False
        # A new turn cannot inherit an unconfirmed injection from a prior turn.
        session.turn_injected_steer_ids.clear()
        _steer_anchors(session).clear()
        _orphaned_cleared_ids(session).clear()


def queue_steer(
    session: Any, message: str, message_id: str, *, unwrap: Callable[[str], str],
    emit: Callable[..., Any], origin: str = "user"
) -> tuple[bool, str]:
    """Admit a single Crew-owned steering receipt without duplicate delivery.

    The true/false return remains Crew's queued acknowledgement; status is
    diagnostic only. A completed receipt is retained across turn boundaries
    so a retried messageId cannot be executed a second time.
    """
    # Keep the exact client payload for receipt correlation. Only the
    # provider-facing copy is normalized; Crew may match the original echo.
    wire_text = str(message or "")
    text = unwrap(wire_text)
    if not text:
        return False, "empty"
    with session.state_lock:
        prior = session.steer_receipts.get(message_id)
        if prior is not None:
            previous_text, status = prior
            if previous_text != wire_text:
                return False, "conflicting_message_id"
            return status in {"queued", "injected"}, f"duplicate_{status}"
        if (not session.active_turn or not session.steer_accepting or session.cancel_event.is_set()
                or getattr(session, "retired", False) or getattr(session, "replacing", False)):
            return False, "session_not_accepting"
        # Only a small number of pending corrections should be buffered
        # inside a running turn. The durable, unbounded queue belongs to Crew.
        if len(session.steer_queue) >= 64:
            return False, "steer_queue_full"
        if len(session.steer_receipts) >= 256:
            old_id = next((key for key, value in session.steer_receipts.items()
                           if value[1] != "queued"
                           and key not in session.turn_injected_steer_ids), "")
            if not old_id:
                return False, "steer_receipts_full"
            del session.steer_receipts[old_id]
        session.steer_queue.append(
            "[LIVE STEERING - New message from host application]\n" + text
            if origin == "automation" else text
        )
        session.steer_pending_ids.append(message_id)
        session.steer_receipts[message_id] = (wire_text, "queued")
        # Order the queued event before a worker can observe the interrupt
        # and report injected; both actions are serialized by state_lock.
        try:
            emit(session, "steering_queued", wire_text, message_id)
        finally:
            # A failed wire notification must not strand an admitted queue.
            session.steer_event.set()
    return True, "queued"


def clear_steers(session: Any, *, emit: Callable[..., Any], notify: bool = True) -> bool:
    """Clear only unconsumed steering, recording that it was NOT injected.

    Idempotent: a second call sees empty ledgers and emits nothing. Orphaned
    ids from a failed injection are folded into the single terminal notice so
    they are not silently dropped. Already-injected guidance is never touched.
    """
    with session.state_lock:
        pending = tuple(session.steer_pending_ids)
        orphans = tuple(_orphaned_cleared_ids(session))
        _orphaned_cleared_ids(session).clear()
        # De-duplicate while preserving admission order across both ledgers.
        message_ids = tuple(dict.fromkeys((*pending, *orphans)))
        had_pending = bool(session.steer_queue) or session.steer_event.is_set() or bool(message_ids)
        for message_id in pending:
            prior = session.steer_receipts.get(message_id)
            if prior is not None and prior[1] == "queued":
                session.steer_receipts[message_id] = (prior[0], "cleared")
        session.steer_pending_ids.clear()
        session.steer_queue.clear()
        session.steer_event.clear()
        session.steer_accepting = False
        session.steer_restart_pending = False
        if had_pending and notify:
            emit(session, "steering_cleared", message_ids=message_ids)
    return had_pending


def consume_queued_steers(
    session: Any, partial_assistant: str = "", *, close_if_empty: bool = False,
    persist: Callable[..., Any], apply_language: Callable[..., Any], emit_consumed: Callable[..., Any]
) -> bool:
    """Inject a batch at a model boundary with an atomic admission fence.

    Incoming steering races against provider completion. If no correction
    is pending at the final candidate, close admission while holding the
    same state lock as _queue_steer; Crew can then queue late messages for
    the next turn instead of receiving a false queued=True receipt.
    """
    with session.state_lock:
        if session.cancel_event.is_set():
            return False
        if not session.steer_queue:
            if close_if_empty:
                session.steer_accepting = False
            return False
        # Queue and id list are updated under the same state lock. A steer
        # can only be acknowledged after both entries have been created.
        # Legacy/in-process steering callers may have placed plain strings
        # in steer_queue without ACP message ids. Normal ACP requests always
        # provide matching IDs; fill missing IDs for compatibility only.
        while len(session.steer_pending_ids) < len(session.steer_queue):
            session.steer_pending_ids.append(_legacy_message_id(session))
        if len(session.steer_pending_ids) != len(session.steer_queue):
            raise RuntimeError("steering receipt ledger out of sync")
        withdrawn = [mid for mid in session.steer_pending_ids
                     if session.steer_receipts.get(mid, ("", "queued"))[1] == "cleared"]
        if withdrawn:
            # Fail closed, but leave no residual queue that would block every
            # later injection. The terminal clear still reports these ids.
            _orphaned_cleared_ids(session).extend(withdrawn)
            session.steer_pending_ids.clear()
            session.steer_queue.clear()
            session.steer_event.clear()
            session.steer_restart_pending = False
            # Keep anchors for steers injected at earlier boundaries this
            # turn; only these withdrawn ids are being discarded.
            anchors = _steer_anchors(session)
            for message_id in withdrawn:
                anchors.pop(message_id, None)
            raise DurableCheckpointError("steer_injection")
        steers = [
            (message_id, text, session.steer_receipts.get(message_id, (text, "queued"))[0])
            for message_id, text in zip(session.steer_pending_ids, session.steer_queue)
        ]
        # Snapshot the local projection before the transaction. A failure
        # must not leave an unconsumed correction visible to a later turn or
        # a best-effort terminal projection. If disk committed despite an
        # exception, the existing storage revision fence rejects a stale write.
        prior_messages = list(session.messages)
        prior_events = list(session.events)
        anchors_pending: list[tuple[str, tuple[int, str]]] = []
        try:
            if partial_assistant:
                append_message(session, {"role": "assistant", "content": partial_assistant})
            for message_id, steer_text, wire_text in steers:
                append_message(session, {"role": "user", "content": steer_text})
                # Remember where this exact steer landed so cancellation can
                # distinguish "still in history" from "transcript rolled back".
                anchors_pending.append((message_id, (len(session.messages) - 1, steer_text)))
                append_lifecycle(session, "turn/steer", {
                    "chars": len(steer_text), "message_id": message_id,
                })
            # Commit before promoting receipts or draining the queue.
            if persist(session) is False:
                raise DurableCheckpointError("steer_injection")
        except BaseException as exc:
            session.messages[:] = prior_messages
            session.events[:] = prior_events
            session.steer_accepting = False
            for message_id, _, wire_text in steers:
                session.steer_receipts[message_id] = (wire_text, "cleared")
            # No residual queue: these corrections never took effect. Their
            # ids are retained only for the terminal steering_cleared notice.
            orphans = _orphaned_cleared_ids(session)
            for message_id, _, _wire_text in steers:
                if message_id not in orphans:
                    orphans.append(message_id)
            session.steer_pending_ids.clear()
            session.steer_queue.clear()
            session.steer_event.clear()
            session.steer_restart_pending = False
            for message_id, _anchor in anchors_pending:
                _steer_anchors(session).pop(message_id, None)
            if isinstance(exc, Exception) and not isinstance(exc, DurableCheckpointError):
                raise DurableCheckpointError("steer_injection") from exc
            raise
        anchors = _steer_anchors(session)
        for message_id, _, wire_text in steers:
            session.steer_receipts[message_id] = (wire_text, "injected")
            session.turn_injected_steer_ids.append(message_id)
        for message_id, anchor in anchors_pending:
            anchors[message_id] = anchor
        session.steer_queue.clear()
        session.steer_pending_ids.clear()
        session.steer_event.clear()
        session.steer_restart_pending = False
        for message_id, steer_text, wire_text in steers:
            apply_language(
                session,
                str(getattr(session, "reasoning_language_preference", "auto") or "auto"),
                steer_text,
            )
            emit_consumed(session, wire_text, message_id)
    return True

def rollback_injected_steers(session: Any, *, emit: Callable[..., Any]) -> None:
    """Withdraw only this turn's injections that no longer exist in history.

    Official KiroCrew/kiro-cli report a steer consumed only when its turn
    ends cleanly; a cancelled turn hands the steer back to the caller. BYO
    consumes at a mid-turn model boundary, so a cancelled turn that truncated
    its transcript must roll the receipt back to "cleared".

    A cancelled turn may instead *preserve* its transcript (side effects were
    already admitted). In that case the injected steer is still part of the
    conversation and must stay "injected": retracting it would ask Crew to
    resend guidance the model already received. The per-turn anchor recorded
    at injection time is the evidence for which case applies.

    Idempotent: the turn ledger is cleared first, so a second cancellation
    settlement emits nothing and cannot withdraw a later turn's steer.
    """
    with session.state_lock:
        ids = list(session.turn_injected_steer_ids)
        session.turn_injected_steer_ids.clear()
        anchors = _steer_anchors(session)
        rolled: list[str] = []
        for message_id in ids:
            anchor = anchors.pop(message_id, None)
            prior = session.steer_receipts.get(message_id)
            if prior is None or prior[1] != "injected":
                continue
            if _steer_survives(session.messages, anchor):
                # Still in the (preserved) transcript: keep the receipt true.
                continue
            session.steer_receipts[message_id] = (prior[0], "cleared")
            rolled.append(message_id)
    for message_id in rolled:
        emit(session, "steering_cleared", message_id=message_id)

def confirm_injected_steers(session: Any) -> None:
    """Confirm this turn's injected steers after a clean turn end."""
    with session.state_lock:
        session.turn_injected_steer_ids.clear()
        _steer_anchors(session).clear()


def retract_queued_steers(session: Any, *, acknowledge: Callable[[], None], emit: Callable[..., Any]) -> None:
    """Idempotent Steering Retract: withdraw queued guidance only.

    Never touches a receipt already marked "injected" (that guidance is part
    of the transcript), never rewrites the live turn, and always acknowledges
    the RPC even when there is nothing to clear. Entries orphaned by a failed
    injection are folded into the same native clear notification.
    """
    with session.state_lock:
        pending = tuple(session.steer_pending_ids)
        orphans = tuple(_orphaned_cleared_ids(session))
        _orphaned_cleared_ids(session).clear()
        message_ids = tuple(dict.fromkeys((*pending, *orphans)))
        # A legacy/in-process caller can enqueue plain strings without ids.
        has_queued = bool(session.steer_queue)
        for message_id in pending:
            prior = session.steer_receipts.get(message_id)
            if prior is not None and prior[1] == "queued":
                session.steer_receipts[message_id] = (prior[0], "cleared")
        if pending or has_queued:
            session.steer_pending_ids.clear()
            session.steer_queue.clear()
            # A provider round may already have seen the interrupt. Its
            # empty-queue interruption must resume, not end the task.
            session.steer_restart_pending = session.steer_event.is_set()
            session.steer_event.clear()
        acknowledge()
        if message_ids:
            emit(session, "AgentExecutionUserMessageCleared", message_ids=message_ids)

