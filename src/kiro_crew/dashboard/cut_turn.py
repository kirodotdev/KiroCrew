"""The turn a crash cut, put back into the prompt that goes on with it.

The harness stores a prompt only once its turn is under way, so a turn cut by the
process dying can be missing from the conversation ``session/load`` restores, and a
natively resumed session gets no Kiro Crew replay. The prompt of a Resume then carries
that turn, or the model answers the message before it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot

logger = logging.getLogger(__name__)

#: On a retry's queue entry, and so on its row: the opener of the turn the refused prompt
#: carried (:func:`retry_meta`).
RETRY_META_KEY = "cutTurn"


def retry_meta(slot: _ChatSlot, *, carried: bool) -> dict[str, str]:
    """What the retry of a prompt that *carried* the owed block takes along."""
    return {RETRY_META_KEY: slot._owed_cut_turn[0]} if carried and slot._owed_cut_turn[0] else {}


def rows_above(rows: list[dict[str, Any]], row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """*rows* above *row*, the Resume's own, found by identity; all of them without one."""
    for i in range(len(rows) - 1, -1, -1):
        if rows[i] is row:
            return rows[:i]
    return rows


def _owed_turn(rows: list[dict[str, Any]], retry_of: object) -> tuple[int, int] | None:
    """The turn a continuation owes, as its opener and its end in *rows*.

    The turn *retry_of* names when a retry asks: other turns can have run in front of it.
    Else the newest one that got no answer. What a later recovery row wrote is that
    recovery's own, so it says nothing about the turn right above it.
    """
    # circular import: the dashboard state and the context builder import the turn code.
    from kiro_crew.context_assembly.replay import opens_turn
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    end, last = len(rows), ""
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i]
        role = row.get("role")
        if opens_turn(row, TURN_OPENING_INJECT_KINDS):
            if _row_key(row) == retry_of if retry_of else last != "assistant":
                return i, end
            end, last = i, ""
        elif role == "inject":
            last = ""
        elif not last and role in ("assistant", "error") and row.get("content"):
            last = str(role)
    return None


def _row_key(row: dict[str, Any]) -> str:
    # circular import: as above.
    from kiro_crew.dashboard.state import row_mid

    return row_mid(row) or str(row.get("ts") or "")


def cut_turn_preamble(
    slot: _ChatSlot,
    rows: list[dict[str, Any]],
    *,
    resume_row: dict[str, Any] | None,
    resumed: bool,
) -> str:
    """The ``[INTERRUPTED TURN]`` block of the turn above *resume_row* in *rows*, or ``""``.

    Built when this turn *resumed* the session natively. It is owed until a prompt that
    carried it lands (:func:`settle_cut_turn`): an attempt the model refused (a throttle, a
    dropped connection) is rewound with it, so the next attempt gets the same text. A
    request that came later and failed too is the one the next Resume goes on with, so
    the block is then built from that one. The caller puts it in front of the finished
    prompt, after the egress scrub, which would otherwise neutralize the block's own
    (registered) frame.
    """
    above = rows_above(rows, resume_row)
    owed_by, owed = slot._owed_cut_turn
    if owed:
        meta = (resume_row or {}).get("meta")
        turn = _owed_turn(above, meta.get(RETRY_META_KEY) if isinstance(meta, dict) else None)
        # Not in the window any more: keep the text.
        resumed = turn is not None and (resumed or _row_key(above[turn[0]]) != owed_by)
        above = above[: turn[1]] if turn else above
    if resumed:
        # circular import: the dashboard state and the context builder import the turn code.
        from kiro_crew.context import build_interrupted_turn_preamble
        from kiro_crew.context_assembly.replay import opens_turn
        from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

        built = build_interrupted_turn_preamble(
            above, opener_inject_kinds=TURN_OPENING_INJECT_KINDS
        )
        if built:
            opener = next(r for r in reversed(above) if opens_turn(r, TURN_OPENING_INJECT_KINDS))
            owed_by, owed = slot._owed_cut_turn = (_row_key(opener), built)
    if owed:
        logger.info("Restoring the interrupted turn of slot %s", slot.key)
    return owed


def settle_cut_turn(slot: _ChatSlot, *, carried: bool, landed: bool) -> None:
    """Drop the owed block once a prompt that *carried* it *landed*.

    A newer turn that landed drops it too, unless a retry still waits behind it: a
    message sent into the refused turn runs before that turn's retry.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import is_synthetic_recovery_item

    if landed and (carried or not any(map(is_synthetic_recovery_item, slot._queue))):
        slot._owed_cut_turn = ("", "")
