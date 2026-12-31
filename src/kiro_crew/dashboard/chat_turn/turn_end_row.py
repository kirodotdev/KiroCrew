"""The mark that says a chat's turn ended: the boundary frame, the row that carries it and
the patch that shows it on open pages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import TURN_END_WIRE_CLS

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _ChatSlot, logger


def _turn_end_row(slot: _ChatSlot) -> "dict | None":
    """The row that says a turn ended there: the newest one the transcript keeps. A
    message that waits in the queue has a row too, which goes when it is sent."""
    from kiro_crew.dashboard.state import _TRANSIENT_ROLES

    return next((m for m in reversed(slot.messages) if m.get("role") not in _TRANSIENT_ROLES), None)


def _mark_turn_end(slot: _ChatSlot) -> None:
    """Mark on ``slot._pending`` that the turn that just ended is over.

    Pushed at a turn's end before the queue drain or the cycle's end writes
    anything (a held note, a drop notice, a successor's first row), never before
    a recovery the ending turn queued for itself. The end of the whole queue
    cycle is ``done``; this boundary is where an app's stream on a user's
    session stops (``chat_handlers.api_chat``), and every other reader skips it,
    so a repeated boundary is harmless.

    The newest row that stays takes the same mark (``meta.turn_end``, read by the page's live cards
    in ``endsRunTurn``). No row of the turn's own can say it: one of any kind, an error
    too, may be written while a turn goes on, and a reply's footer is also written on a
    turn whose own recovery then takes it up again. A turn that landed has the mark
    already (``turn_marker.land_turn_end``). A turn whose in-flight marker is kept did
    not end: the process is going away, and the next start says it was cut.
    """
    slot.push_wire_frame(TURN_END_WIRE_CLS, "")
    if slot._turn_in_flight_generation > 0 or _stamp_turn_end(slot) is None:
        return
    if slot._queue:
        _tell_turn_end(slot)


def _stamp_turn_end(slot: _ChatSlot) -> "dict | None":
    """Put the mark on the newest row that stays, and return that row."""
    row = _turn_end_row(slot)
    if row is None:
        return None
    meta = row.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    if not meta.get("turn_end"):
        row["meta"] = {**meta, "turn_end": True}
        slot._dirty = True
    return row


def _tell_turn_end(slot: _ChatSlot) -> None:
    """Patch the mark on that row of open pages, when another turn follows.

    They read it in the refresh that ``chat_done`` starts, but a turn with work behind it
    hands the slot on with no ``chat_done``. A repeated patch changes nothing.
    """
    row = _turn_end_row(slot)
    if row is not None and (row.get("meta") or {}).get("turn_end"):
        _patch_turn_end(slot, row, True)


def _patch_turn_end(slot: _ChatSlot, row: dict, ended: bool) -> None:
    mid = row["meta"].get("mid") or ""
    patch = {"slot": slot.key, "ts": str(row.get("ts") or ""), "mid": mid}
    state = getattr(getattr(slot, "_on_message", None), "__self__", None)
    if state is None or not (patch["ts"] or patch["mid"]):
        return
    try:
        state.broadcast_ws("chat_message_update", {**patch, "meta": {"turn_end": ended}})
    except Exception:
        # The stored row holds it; an open page reads it with its next refresh.
        logger.debug("a turn's end was not sent for slot %s", slot.key, exc_info=True)
