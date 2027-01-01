"""The chat row a turn shows while Kiro's request limit gate holds its prompt.

The gate (``acp.request_limit_gate``) calls the turn's listener once, when the prompt
has waited :data:`~kiro_crew.acp.request_limit_gate.NOTICE_AFTER_SECS`. The row is the
retry ladder's own pending throttle row (``transient_throttle_retrying``), so every
window already draws and translates it, and a turn the ladder re-sends after a
throttle shows one row for the whole wait, not one from each side.

A Stop during the hold ends the prompt with nothing sent, so no answer and no error
row follows the pending row. The turn's ``finally`` then appends the ladder's throttle
give-up row, as the ladder's own Stop arm does, and the pending row settles. A re-send
takes the ladder's pending row when its wait starts, so a Stop before the gate shows
its own row settles that row too.

The re-send of a ladder that the gate paced (a Kiro per-user throttle) binds the rest
of ``agent.request_limit_wait_secs`` as its wait expiry. When the hold reaches it, the
gate ends the prompt with nothing sent, and the turn's give-up row settles the pending
one. The ladder took the failed prompt out of the engine's history before that re-send,
so the row carries the unsent message for Resume (``slot._unsent_resends``), and the
notification bell rings, because the person did not end this turn. Resume can carry only
a message that a person typed in the dashboard. The re-send of any other message, such as
a fleet wake, binds no expiry and waits until the gate lets it go.

A prompt that Kiro limits can also wait inside the engine, with the gate on or off. The
engine says so (``acp.kas_wait_notices``), and the turn shows that as a notice row of its
own, unless it would add nothing (:func:`_on_engine_wait`).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import request_limit as request_limit_gate
from kiro_crew.agent_sdk.drivers.acp_vocab import NOTICE_KIND_ENGINE_WAIT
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
    from kiro_crew.dashboard.chat_turn.acp_recovery import (
        _append_transient_give_up,
        _ladder_started,
    )
    from kiro_crew.dashboard.chat_turn.session_events import (
        _arm_first_event_notice,
        _disarm_first_event_notice,
        _on_harness_notice,
        _segment_open,
    )
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_failures import _unsent_resend
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


@dataclass
class _RequestLimitBinding:
    """One chat turn's binding to the gate, and the pending row its hold settles.

    ``row`` is the row the hold showed, or the ladder's pending row that a re-send
    took when its wait started. ``notice_paused`` is True while a gate wait holds
    back the turn's first-event notice, ``waited_ms`` adds up the turn's waits at
    the gate, and ``expired`` is True when a wait reached its expiry.
    """

    turn: Any
    tokens: Any = None
    row: dict | None = None
    notice_paused: bool = False
    waited_ms: float = 0.0
    expired: bool = False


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


def _on_engine_wait(turn: _ChatTurn, event: Any) -> bool:
    """Whether *event* is an engine wait, shown as a notice row when that is news.

    True tells the stream loop to read nothing more into the event: the engine's request
    was refused, so the model has not answered, and the wait can be another chat's.

    No row when this turn already showed one for the same cause, when the newest row is
    the pending throttle row, which says the same, or while a reply is streaming, because
    that chat is not the one that waits.
    """
    notice = getattr(event, "harness_notice", None)
    if notice is None or notice.kind != NOTICE_KIND_ENGINE_WAIT:
        return False
    if (
        notice.cause not in turn._engine_waits_shown
        and not _segment_open(turn)
        and _pending_notice_tail(turn.slot, TRANSIENT_NOTICE_THROTTLE_RETRYING) is None
    ):
        turn._engine_waits_shown.add(notice.cause)
        _on_harness_notice(turn, event)
    return True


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
    """Append the throttle give-up row when a Stop or the expiry ended the hold unsent.

    After a Stop the session's own restore hands the next turn the stopped request. An
    expiry has no such restore, so its row records the message that Resume sends again.
    """
    turn, row = binding.turn, binding.row
    if row is None or turn._turn_emitted:
        return
    slot = turn.slot
    if not (binding.expired or _should_suppress_requeue(slot) or _stop_pressed(turn)):
        return
    if _hold_settled(slot.messages, row):
        return
    give_up = _append_transient_give_up(slot, True)
    if not binding.expired:
        return
    unsent = _unsent_resend(turn, refused=True)
    slot._unsent_resends = None if unsent is None else (give_up, *unsent)
    turn.died_notice = "chat_stopped_error"


def _bind_request_limit(turn: _ChatTurn) -> _RequestLimitBinding:
    """Bind *turn*'s gate priority and hold row to this task, until :func:`_unbind_request_limit`.

    Also what takes the worker reports in its prompt off the record just before the send.

    A turn the session's own person sent is interactive: the cap never holds it. The
    re-send of a ladder that the gate paced waits for no more than the rest of the
    ladder's wait (:func:`_wait_expiry`).
    """
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    level = (
        request_limit_gate.PRIORITY_INTERACTIVE
        if turn._directive_user_origin
        else request_limit_gate.PRIORITY_NORMAL
    )
    if runtime_fabric_on():
        from kiro_crew.request_limit_level_fabric import turn_level  # noqa: PLC0415 -- on only

        level = turn_level(turn)
    binding = _RequestLimitBinding(turn)

    def _held(expected_secs: float) -> None:
        row = _show_request_limit_hold(turn, expected_secs)
        if row is not None:
            binding.row = row

    from kiro_crew.dashboard import mate_limited_reports

    binding.tokens = request_limit_gate.bind(
        level,
        _held,
        (lambda: _wait_started(binding), lambda ms: _admitted(binding, ms)),
        _wait_expiry(binding),
        mate_limited_reports.before_send(turn),
    )
    return binding


def _wait_expiry(binding: _RequestLimitBinding) -> tuple[Any, Any] | None:
    """The ``(left, expired)`` pair for a paced ladder's re-send, else None.

    Only a top-level re-send of a ladder that the gate paced gets one, and only while
    the gate is active and the give-up row can record the message for Resume. Every
    other turn waits at the gate as before.
    """
    turn = binding.turn
    slot = turn.slot
    started = _ladder_started(slot)
    if turn._prompt_depth or started <= 0.0 or not slot._transient_ladder_paced:
        return None
    if not request_limit_gate.active():
        return None
    if _unsent_resend(turn, refused=True) is None:
        # The rewind took the prompt out of the engine's history, so ending it unsent
        # would lose it: Resume has no text to send, and the engine holds no request.
        return None

    def _expired() -> None:
        logger.info(
            "Slot %s: the request limit hold passed agent.request_limit_wait_secs; "
            "the re-send is not sent",
            slot.key,
        )
        binding.expired = True
        # The hold can end before it showed its own row: settle the ladder's row.
        binding.row = binding.row or _show_request_limit_hold(turn, 0.0)

    return (lambda: request_limit_gate.recovery_left(started), _expired)


def _pause_first_event(binding: _RequestLimitBinding) -> None:
    """Hold back the first-event notice while the gate holds the prompt.

    The notice says the model sent nothing after the message was sent, and a held
    prompt is not sent yet.
    """
    turn = binding.turn
    if turn._first_event_wait is not None:
        _disarm_first_event_notice(turn)
        binding.notice_paused = True


def _wait_started(binding: _RequestLimitBinding) -> None:
    """Pause the first-event notice, then take the ladder's pending row as the hold row.

    A re-send can wait less than ``NOTICE_AFTER_SECS``, so its hold shows no row of
    its own. The ladder's pending throttle row is then the row a Stop settles. The
    call appends nothing, and it runs only when a prompt waits, so a gate that is
    off never reaches it. The session health view reads the wait as a scheduled one,
    not as silence, until :func:`_admitted` ends it.
    """
    _pause_first_event(binding)
    turn = binding.turn
    turn.slot._retry_wait_until = math.inf
    if binding.row is None and not turn._prompt_depth:
        binding.row = _pending_notice_tail(turn.slot, TRANSIENT_NOTICE_THROTTLE_RETRYING)


def _admitted(binding: _RequestLimitBinding, waited_ms: float) -> None:
    """Start the first-event clock and wait again when the gate lets the prompt go.

    ``first_event_ms`` then starts at the send, and the opt-in turn timing line
    names the wait. A wait that ends without a send, such as a Stop, re-arms the
    notice too, and the stream's end disarms it again before the turn goes on.
    """
    turn = binding.turn
    turn.slot._retry_wait_until = time.monotonic()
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
