"""The placeholder line a windowed file change carries for the lines it leaves out.

A large edit's recorded sides can be windows around each change, with one in-band
line standing for every run of lines left out. The turn runner writes that line
(``chat_turn/file_change_excerpts.py``) and the Files tab reads it to tell windows
from whole sides (``session_files.pair_is_excerpt``); both take its shape from
here, so the two cannot drift apart.
"""

from __future__ import annotations

import re

#: The placeholder for a run of left-out lines, newline excluded.
EXCERPT_GAP_LINE = re.compile(r"\.\.\. \(([1-9][0-9]*) lines not shown\)")


def excerpt_gap_line(hidden: int) -> str:
    """The placeholder line for *hidden* left-out lines, newline included. Pure."""
    return f"... ({hidden} lines not shown)\n"


def has_excerpt_gap_line(text: str) -> bool:
    """True when some whole line of *text* is the excerpt placeholder. Pure."""
    return any(EXCERPT_GAP_LINE.fullmatch(line) for line in text.splitlines())
