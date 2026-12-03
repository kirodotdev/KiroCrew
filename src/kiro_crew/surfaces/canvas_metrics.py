"""How wide the editor draws text, so a box can be sized to the words it holds.

The advance of each printable ASCII character in the board's font (Space Grotesk, at
weights 400 and 700), in ems, measured in a real browser by
``website/scripts/measure-canvas-font.mjs``; run it again if the board's font changes.
Summing the advances of a string comes within about two percent of what the browser
sets once kerning is counted, and the sums here are padded by that much, so a box sized
from them is never narrower than its text.
"""

from __future__ import annotations

import math

ADVANCE_REGULAR: dict[int, float] = {
    32: 0.2568,
    33: 0.2526,
    34: 0.355,
    35: 0.6282,
    36: 0.6131,
    37: 0.7722,
    38: 0.6045,
    39: 0.1909,
    40: 0.3788,
    41: 0.3765,
    42: 0.5201,
    43: 0.62,
    44: 0.2514,
    45: 0.4547,
    46: 0.2526,
    47: 0.3702,
    48: 0.6409,
    49: 0.4179,
    50: 0.6025,
    51: 0.6044,
    52: 0.6246,
    53: 0.5986,
    54: 0.6123,
    55: 0.5639,
    56: 0.6227,
    57: 0.6123,
    58: 0.2526,
    59: 0.2526,
    60: 0.62,
    61: 0.62,
    62: 0.62,
    63: 0.5801,
    64: 1.0261,
    65: 0.6297,
    66: 0.6612,
    67: 0.6419,
    68: 0.6632,
    69: 0.5632,
    70: 0.5397,
    71: 0.6599,
    72: 0.656,
    73: 0.2441,
    74: 0.5944,
    75: 0.6104,
    76: 0.5456,
    77: 0.865,
    78: 0.6636,
    79: 0.6689,
    80: 0.6012,
    81: 0.6689,
    82: 0.6313,
    83: 0.6131,
    84: 0.588,
    85: 0.6663,
    86: 0.6194,
    87: 0.8753,
    88: 0.6376,
    89: 0.6098,
    90: 0.5774,
    91: 0.3353,
    92: 0.3702,
    93: 0.3353,
    94: 0.62,
    95: 0.62,
    96: 0.2804,
    97: 0.5752,
    98: 0.6437,
    99: 0.5981,
    100: 0.6437,
    101: 0.5919,
    102: 0.4417,
    103: 0.6423,
    104: 0.6132,
    105: 0.2447,
    106: 0.2467,
    107: 0.5377,
    108: 0.2447,
    109: 0.8597,
    110: 0.6132,
    111: 0.6177,
    112: 0.6437,
    113: 0.6437,
    114: 0.3768,
    115: 0.5268,
    116: 0.4603,
    117: 0.6124,
    118: 0.5395,
    119: 0.801,
    120: 0.5934,
    121: 0.6124,
    122: 0.5208,
    123: 0.4319,
    124: 0.2395,
    125: 0.4319,
    126: 0.62,
}
ADVANCE_BOLD: dict[int, float] = {
    32: 0.254,
    33: 0.298,
    34: 0.355,
    35: 0.636,
    36: 0.606,
    37: 0.758,
    38: 0.591,
    39: 0.1909,
    40: 0.398,
    41: 0.39,
    42: 0.54,
    43: 0.62,
    44: 0.294,
    45: 0.432,
    46: 0.298,
    47: 0.388,
    48: 0.648,
    49: 0.452,
    50: 0.594,
    51: 0.608,
    52: 0.636,
    53: 0.6,
    54: 0.618,
    55: 0.554,
    56: 0.6,
    57: 0.618,
    58: 0.298,
    59: 0.298,
    60: 0.62,
    61: 0.62,
    62: 0.62,
    63: 0.578,
    64: 1.014,
    65: 0.634,
    66: 0.664,
    67: 0.644,
    68: 0.666,
    69: 0.554,
    70: 0.534,
    71: 0.662,
    72: 0.656,
    73: 0.264,
    74: 0.61,
    75: 0.626,
    76: 0.542,
    77: 0.882,
    78: 0.67,
    79: 0.676,
    80: 0.604,
    81: 0.676,
    82: 0.632,
    83: 0.606,
    84: 0.588,
    85: 0.672,
    86: 0.618,
    87: 0.898,
    88: 0.644,
    89: 0.624,
    90: 0.576,
    91: 0.358,
    92: 0.388,
    93: 0.358,
    94: 0.62,
    95: 0.62,
    96: 0.296,
    97: 0.578,
    98: 0.638,
    99: 0.586,
    100: 0.638,
    101: 0.577,
    102: 0.436,
    103: 0.638,
    104: 0.616,
    105: 0.266,
    106: 0.268,
    107: 0.564,
    108: 0.266,
    109: 0.854,
    110: 0.616,
    111: 0.612,
    112: 0.638,
    113: 0.638,
    114: 0.396,
    115: 0.524,
    116: 0.456,
    117: 0.616,
    118: 0.548,
    119: 0.784,
    120: 0.592,
    121: 0.616,
    122: 0.518,
    123: 0.466,
    124: 0.258,
    125: 0.466,
    126: 0.62,
}

#: Padding for the kerning the sums leave out, and the width of a character the table
#: lacks: a letter's worth, or a full em for a wide script.
EPS = 0.5
KERN_PAD = 1.02
OTHER_EM = 0.6
WIDE_EM = 1.0
WIDE_FROM = 0x2E80


#: Inline code is set in a monospace 0.9em wide: 0.6 em a character at 0.9 em. A
#: character of a code span is marked by moving it into this private-use block, so a
#: string can carry both kinds of text through :func:`wrap_count`.
MONO_BASE = 0xE000
MONO_EM = 0.54


def mono(text: str) -> str:
    """*text* marked as inline code."""
    return "".join(chr(MONO_BASE + ord(c)) if ord(c) < 0x100 else c for c in text)


def advance(ch: str, bold: bool = False) -> float:
    """The width of *ch* in ems."""
    code = ord(ch)
    if MONO_BASE <= code < MONO_BASE + 0x100:
        return MONO_EM
    table = ADVANCE_BOLD if bold else ADVANCE_REGULAR
    if code in table:
        return table[code]
    return WIDE_EM if code >= WIDE_FROM else OTHER_EM


def text_width(text: str, px: float, bold: bool = False) -> float:
    """The width of one line of *text* at *px*, padded for kerning."""
    return sum(advance(c, bold) for c in text) * px * KERN_PAD


def wrap_count(text: str, px: float, width: float, bold: bool = False) -> int:
    """How many lines *text* sets in *width*: words kept whole, a word longer than the
    line broken where it must be, and a newline starting a new line."""
    lines = 0
    for para in (text or " ").split("\n"):
        used, rows = 0.0, 1
        space = advance(" ", bold) * px * KERN_PAD
        for word in para.split(" "):
            w = text_width(word, px, bold)
            # A hair of slack: a box sized to its text must not count the text as too wide.
            if used and used + space + w > width + EPS:
                rows, used = rows + 1, 0.0
            elif used:
                used += space
            if w > width + EPS:
                # Broken across lines: the whole lines it fills, and the remainder.
                extra = math.ceil(w / max(width, 1.0)) - 1
                rows += extra
                used = w - extra * width
            else:
                used += w
        lines += rows
    return max(1, lines)
