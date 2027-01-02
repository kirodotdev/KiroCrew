"""The in-panel pair renderer's budget, as the gateway reads it.

The browser renders a whole old/new pair itself only inside the budget that
``website/src/pierre/renderBudget.ts`` ``isPierreFilePairWithinBudget`` applies
(constants in ``website/src/pierre/config.ts``). The gateway hands both texts to
the panel only inside the same budget, so it never ships a pair the panel would
refuse to draw; past it the panel pages hunks instead.
"""

from __future__ import annotations

#: ``PIERRE_FILE_PAIR_MAX_LINES_PER_SIDE``.
PAIR_MAX_LINES_PER_SIDE = 400
#: ``PIERRE_FILE_PAIR_MAX_TOTAL_CODE_UNITS``: UTF-16 code units, both sides together.
PAIR_MAX_TOTAL_CODE_UNITS = 128 * 1024
#: The most UTF-8 bytes one UTF-16 code unit can stand for. A pair whose bytes
#: exceed the code-unit budget this many times over is over it, unread.
_MAX_BYTES_PER_CODE_UNIT = 3


def code_units(text: str) -> int:
    """The length of *text* in UTF-16 code units, the unit JavaScript's ``length`` counts."""
    return len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF)


def _has_at_most_lines(text: str, limit: int) -> bool:
    """``hasAtMostLines``: an empty text has no lines, any other one more than its LFs."""
    return not text or text.count("\n") + 1 <= limit


def within_pair_budget(old: str, new: str) -> bool:
    """Whether the panel renders *old* against *new* itself."""
    if len(old) + len(new) > PAIR_MAX_TOTAL_CODE_UNITS:
        return False
    if code_units(old) + code_units(new) > PAIR_MAX_TOTAL_CODE_UNITS:
        return False
    return _has_at_most_lines(old, PAIR_MAX_LINES_PER_SIDE) and _has_at_most_lines(
        new, PAIR_MAX_LINES_PER_SIDE
    )


def bytes_bound() -> int:
    """The most UTF-8 bytes a pair inside the budget can hold.

    Decoding never yields fewer code units than a third of its bytes, so past
    three times the budget the pair needs no read to be judged.
    """
    return _MAX_BYTES_PER_CODE_UNIT * PAIR_MAX_TOTAL_CODE_UNITS


def bytes_over_budget(total_bytes: int) -> bool:
    """Whether a pair of *total_bytes* UTF-8 bytes is over the budget whatever it holds."""
    return total_bytes > bytes_bound()
