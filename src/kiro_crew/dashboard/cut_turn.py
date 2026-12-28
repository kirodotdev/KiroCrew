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
    dropped connection) is rewound with it, so the next attempt gets the same text. The
    caller puts it in front of the finished prompt, after the egress scrub, which would
    otherwise neutralize the block's own (registered) frame.
    """
    if resumed:
        # circular import: the dashboard state and the context builder import the turn code.
        from kiro_crew.context import build_interrupted_turn_preamble
        from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

        built = build_interrupted_turn_preamble(
            rows, current=resume_row, opener_inject_kinds=TURN_OPENING_INJECT_KINDS
        )
        slot._owed_cut_turn = built or slot._owed_cut_turn
    if slot._owed_cut_turn:
        logger.info("Restoring the interrupted turn of slot %s", slot.key)
    return slot._owed_cut_turn


def settle_cut_turn(slot: _ChatSlot, *, carried: bool, landed: bool) -> None:
    """Drop the owed block once a prompt that *carried* it *landed*.

    A newer turn that landed drops it too, unless a retry still waits behind it: a
    message sent into the refused turn runs before that turn's retry.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import is_synthetic_recovery_item

    if landed and (carried or not any(map(is_synthetic_recovery_item, slot._queue))):
        slot._owed_cut_turn = ""
