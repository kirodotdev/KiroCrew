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

#: On the queue entry of a retry, and so on its row: the opener of the turn it goes on with.
RETRY_META_KEY = "cutTurn"


def _row_key(row: dict[str, Any]) -> str:
    # circular import: the dashboard state imports the turn code.
    from kiro_crew.dashboard.state import row_mid

    return row_mid(row) or str(row.get("ts") or "")


def _goes_on_with(slot: _ChatSlot, row: dict[str, Any] | None) -> str:
    """The key of the owed turn the continuation *row* goes on with, or ``""``.

    A retry goes on with the turn it is marked with. The retry of another request carries
    no mark and owes nothing here. A Resume a person or a restart sent goes on with the
    turn the slot still owes.
    """
    # circular import: the runner imports this module.
    from kiro_crew.dashboard import chat_runner

    runner: Any = chat_runner  # it binds its owners' names at runtime
    meta = (row or {}).get("meta")
    meta = meta if isinstance(meta, dict) else {}
    if isinstance(marked := meta.get(RETRY_META_KEY), str) and marked:
        return marked
    return "" if runner._RECOVERY_TURN_META_KEY in meta else slot._owed_cut_turn[0]


def _ran_for(
    slot: _ChatSlot, row: dict[str, Any] | None, *, continuation: bool, carried: bool
) -> str:
    """The key of the owed turn that a turn ran for; ``""`` for a newer request.

    One whose prompt *carried* the block ran for it, also the automatic recovery of a
    lost connection, whose own row has no mark.
    """
    if carried:
        return slot._owed_cut_turn[0]
    return _goes_on_with(slot, row) if continuation else ""


def retry_meta(
    slot: _ChatSlot, row: dict[str, Any] | None, *, continuation: bool, carried: bool = False
) -> dict[str, str]:
    """The mark the retry of a *continuation* turn takes along; nothing for another turn."""
    key = _ran_for(slot, row, continuation=continuation, carried=carried)
    return {RETRY_META_KEY: key} if key else {}


def rows_above(rows: list[dict[str, Any]], row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """*rows* above *row*, the Resume's own, found by identity; all of them without one."""
    for i in range(len(rows) - 1, -1, -1):
        if rows[i] is row:
            return rows[:i]
    return rows


def _through_turn(rows: list[dict[str, Any]], key: str) -> tuple[str, list[dict[str, Any]]]:
    """*rows* up to the end of the turn *key* opened, or of the newest turn for no *key*.

    With the key of that turn's opener; ``("", [])`` when the window does not hold it.
    """
    # circular import: the dashboard state and the context builder import the turn code.
    from kiro_crew.context_assembly.replay import opens_turn
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    end = len(rows)
    for i in range(len(rows) - 1, -1, -1):
        if opens_turn(rows[i], TURN_OPENING_INJECT_KINDS):
            if not key or _row_key(rows[i]) == key:
                return _row_key(rows[i]), rows[:end]
            end = i
    return "", []


def cut_turn_preamble(
    slot: _ChatSlot,
    rows: list[dict[str, Any]],
    *,
    resume_row: dict[str, Any] | None,
    resumed: bool,
) -> str:
    """The ``[INTERRUPTED TURN]`` block of the turn *resume_row* goes on with, or ``""``.

    Built when this turn *resumed* the session natively, and owed until a prompt that
    carried it lands (:func:`settle_cut_turn`): an attempt the model refused (a throttle, a
    dropped connection) is rewound with it, so the next attempt needs it again. The caller
    puts it in front of the finished prompt, after the egress scrub, which would otherwise
    neutralize the block's own (registered) frame.
    """
    key = _goes_on_with(slot, resume_row)
    if not key and not resumed:
        return ""
    if resumed or key != slot._owed_cut_turn[0]:
        # circular import: as above.
        from kiro_crew.context import build_interrupted_turn_preamble
        from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

        opener, turn = _through_turn(rows_above(rows, resume_row), key)
        built = build_interrupted_turn_preamble(turn, opener_inject_kinds=TURN_OPENING_INJECT_KINDS)
        if built:
            slot._owed_cut_turn = (opener, built)
        elif key != slot._owed_cut_turn[0]:
            return ""
    if slot._owed_cut_turn[1]:
        logger.info("Restoring the interrupted turn of slot %s", slot.key)
    return slot._owed_cut_turn[1]


def settle_cut_turn(
    slot: _ChatSlot,
    row: dict[str, Any] | None,
    *,
    continuation: bool,
    landed: bool,
    carried: bool = False,
) -> None:
    """Drop what the slot owes, unless the turn that ended goes on with it and did not land.

    A newer request drops it whatever its own end: the next Resume is about that one. A
    retry that still waits behind it is marked, and builds its block again.
    """
    key = _ran_for(slot, row, continuation=continuation, carried=carried)
    if landed or key != slot._owed_cut_turn[0]:
        slot._owed_cut_turn = ("", "")
