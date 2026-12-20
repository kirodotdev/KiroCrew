"""The chat row a turn shows while Kiro's request limit gate holds its prompt.

The gate (``acp.request_limit_gate``) calls the turn's listener once, when the prompt
has waited :data:`~kiro_crew.acp.request_limit_gate.NOTICE_AFTER_SECS`. The row is the
retry ladder's own pending throttle row (``transient_throttle_retrying``), so every
window already draws and translates it, and a turn the ladder re-sends after a
throttle shows one row for the whole wait, not one from each side.

A Stop during the hold ends the prompt with nothing sent, so no answer and no error
row follows the pending row. The turn's ``finally`` then appends the ladder's throttle
give-up row, as the ladder's own Stop arm does, and the pending row settles.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import request_limit as request_limit_gate
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
    TRANSIENT_RETRY_KIND,
    TRANSIENT_THROTTLE_RETRYING_TEXT,
)
from kiro_crew.dashboard.state import _TURN_CONTINUING_INJECT_KINDS

if TYPE_CHECKING:
    from kiro_crew import turn_timing
    from kiro_crew.dashboard.chat_runner import _should_suppress_requeue, logger
    from kiro_crew.dashboard.chat_turn.acp_recovery import _append_transient_give_up
    from kiro_crew.dashboard.chat_turn.session_events import (
        _arm_first_event_notice,
        _disarm_first_event_notice,
    )
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


@dataclass
class _RequestLimitBinding:
    """One chat turn's binding to the gate, and the pending row its hold showed.

    ``notice_paused`` is True while a gate wait holds back the turn's first-event
    notice, and ``waited_ms`` adds up the turn's waits at the gate.
    """

    turn: Any
    tokens: tuple[Any, Any, Any] | None = None
    row: dict | None = None
    notice_paused: bool = False
    waited_ms: float = 0.0


def _pending_notice_tail(slot: Any, notice: str) -> dict | None:
    """The newest row when it is a pending *notice* row, else None.

    A continuing inject is a replay of the same turn, so it is skipped. The gate's
    hold and the retry ladder both read the tail here, and a turn that the gate held
    and Kiro then throttled shows one pending row.
    """
    for row in reversed(getattr(slot, "messages", None) or []):
        meta = row.get("meta") or {}
        if row.get("role") == "inject" and meta.get("injectKind") in _TURN_CONTINUING_INJECT_KINDS:
            continue
        if row.get("role") == "error" and meta.get(TRANSIENT_NOTICE_META_KEY) == notice:
            return row
        return None
    return None


def _show_request_limit_hold(turn: _ChatTurn, expected_secs: float) -> dict | None:
    """Show the pending throttle row for *turn* and return it; None for a nested prompt.

    The newest row is reused when it already is one.
    """
    slot = turn.slot
    if turn._prompt_depth:
        return None
    tail = _pending_notice_tail(slot, TRANSIENT_NOTICE_THROTTLE_RETRYING)
    if tail is not None:
        return tail
    logger.info(
        "Slot %s waits for Kiro's request limit (about %.0fs of cool-down left)",
        slot.key,
        expected_secs,
    )
    return slot.append(
        "error",
        TRANSIENT_THROTTLE_RETRYING_TEXT,
        "msg msg-err",
        meta={
            "kind": TRANSIENT_RETRY_KIND,
            TRANSIENT_NOTICE_META_KEY: TRANSIENT_NOTICE_THROTTLE_RETRYING,
        },
    )


def _hold_settled(messages: list[dict], row: dict) -> bool:
    """True when a row after *row* already ends its wait, or *row* is gone.

    It reads the rows as ``outcomeAfter`` in ``gatewayNotice.ts`` does: an answer
    settles the row, and so does an error row that is not a link of the retry ladder.
    """
    index = next((i for i in range(len(messages) - 1, -1, -1) if messages[i] is row), None)
    if index is None:
        return True
    for later in messages[index + 1 :]:
        role = later.get("role")
        if role in ("assistant", "streaming"):
            return True
        if role == "error" and (later.get("meta") or {}).get("kind") != TRANSIENT_RETRY_KIND:
            return True
    return False


def _settle_request_limit_hold(binding: _RequestLimitBinding) -> None:
    """Append the throttle give-up row when a Stop ended the hold with nothing sent."""
    turn, row = binding.turn, binding.row
    if row is None or turn._turn_emitted:
        return
    slot = turn.slot
    if not (_should_suppress_requeue(slot) or _stop_pressed(turn)):
        return
    if _hold_settled(slot.messages, row):
        return
    _append_transient_give_up(slot, True)


def _bind_request_limit(turn: _ChatTurn) -> _RequestLimitBinding:
    """Bind *turn*'s gate priority and hold row to this task, until :func:`_unbind_request_limit`.

    A turn the session's own person sent is interactive: the cap never holds it.
    """
    level = (
        request_limit_gate.PRIORITY_INTERACTIVE
        if turn._directive_user_origin
        else request_limit_gate.PRIORITY_NORMAL
    )
    binding = _RequestLimitBinding(turn)

    def _held(expected_secs: float) -> None:
        row = _show_request_limit_hold(turn, expected_secs)
        if row is not None:
            binding.row = row

    binding.tokens = request_limit_gate.bind(
        level, _held, (lambda: _pause_first_event(binding), lambda ms: _admitted(binding, ms))
    )
    return binding


def _pause_first_event(binding: _RequestLimitBinding) -> None:
    """Hold back the first-event notice while the gate holds the prompt.

    The notice says the model sent nothing after the message was sent, and a held
    prompt is not sent yet.
    """
    turn = binding.turn
    if turn._first_event_wait is not None:
        _disarm_first_event_notice(turn)
        binding.notice_paused = True


def _admitted(binding: _RequestLimitBinding, waited_ms: float) -> None:
    """Start the first-event clock and wait again when the gate lets the prompt go.

    ``first_event_ms`` then starts at the send, and the opt-in turn timing line
    names the wait. A wait that ends without a send, such as a Stop, re-arms the
    notice too, and the stream's end disarms it again before the turn goes on.
    """
    turn = binding.turn
    binding.waited_ms += waited_ms
    turn_timing.note(request_limit_wait_ms=round(binding.waited_ms, 1))
    turn._first_event.restart()
    if binding.notice_paused:
        binding.notice_paused = False
        _arm_first_event_notice(turn)


def _unbind_request_limit(binding: _RequestLimitBinding | None) -> None:
    """Settle *binding*'s hold row after a Stop, then undo :func:`_bind_request_limit`."""
    if binding is None:
        return
    try:
        _settle_request_limit_hold(binding)
    except Exception:
        logger.warning("The request limit hold row did not settle", exc_info=True)
    finally:
        if binding.tokens is not None:
            request_limit_gate.unbind(binding.tokens)
