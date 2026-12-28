"""The running total of what the engine billed a chat slot's turns."""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.llm_helpers import TurnUsage, _sum_usage, usage_has_billing


def _note_turn_billed(turn: Any, usage: TurnUsage) -> None:
    """Add what the engine billed *turn* to its slot's total (``slot._billed_usage``), once,
    and keep it as the turn's own (``turn_exit.billed``).

    Called where the turn's usage row is written, with the figures the row gets, so a
    recovery turn on the same slot adds its own and no turn is counted twice.
    """
    if turn._turn_usage_noted or not usage_has_billing(usage):
        return
    turn._turn_usage_noted = True
    turn.turn_exit.billed = usage
    turn_credit_cap.note_billed(turn, usage.credits)
    billed = turn.slot._billed_usage
    turn.slot._billed_usage = usage if billed is None else _sum_usage(billed, usage)
