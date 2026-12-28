"""Credit amounts added and compared as the decimals the engine reports.

A credit amount arrives as a float, and floats add with binary rounding: 0.7 + 0.1 is
0.7999999999999999, below a cap of 0.8. Each float is read here as its shortest text
(``repr``) and summed in decimal. The sum is a float again, which can move its last
digit, so a comparison with a cap is made to nine decimal places. Standard library only,
so the ACP readers and :mod:`kiro_crew.llm_helpers` both import it without a cycle.
"""

from __future__ import annotations

import math
from decimal import Decimal

#: Half a unit in the ninth decimal place. Engines bill amounts of up to 17 decimals, so a
#: running total keeps an error in about its 16th significant digit, far below this.
_HALF_NINTH_PLACE = Decimal("5e-10")


def add_credits(total: float, more: float) -> float:
    """``total + more`` summed in decimal, or *total* unchanged when the sum is not finite."""
    try:
        added = float(Decimal(repr(total)) + Decimal(repr(more)))
    except ArithmeticError:  # inf + -inf
        return total
    return added if math.isfinite(added) else total


def credits_reached(spent: float, cap: float) -> bool:
    """Whether *spent* is at *cap* or over it, to nine decimal places.

    Every comparison of billed credits with ``crew.max_credits`` is made here. The difference
    is what is held to nine places: rounding each side alone would part two amounts that
    fall on either side of a rounding step. Nothing spent is below any cap, however small.
    """
    try:
        billed = Decimal(repr(spent))
        return billed > 0 and billed + _HALF_NINTH_PLACE >= Decimal(repr(cap))
    except ArithmeticError:  # a NaN is never at a cap
        return False
