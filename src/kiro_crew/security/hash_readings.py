"""Extra readings of a command line whose ``#`` may be a comment or part of a word.

A ``#`` right after an escaped break, a ``)`` or a backtick, or behind a
backslash-newline, cannot be told apart by the character before it. So the readers
keep their one reading, and a caller that decides something judges these texts too.
An extra reading may only make a decision stricter, never replace the first one.
"""

from __future__ import annotations

import functools
import re
from typing import Callable

#: What a shell breaks words on.
_BREAKS = " \t\n;&|()<>`"
#: Doubtful ``#`` that also get a text of their own, which bounds the readings.
_SINGLES = 4
#: Plain words, then one backtick, with at most a double quote before it.
_OPENS_BODY = re.compile(r'[\w ]*"?`')

#: Not ``DENY_REASON_PREFIX``: it names no rule key, so no card offers to waive it.
REFUSAL = (
    "Blocked: a '#' in this command can be read as a comment or as text,"
    " and one reading is refused. Rewrite the command without that '#'."
)


def _doubtful(text: str, at: int, opens: int) -> bool:
    """Whether the character before the ``#`` at *at* leaves its reading open."""
    j = at
    while text.endswith("\\\n", 0, j):
        j -= 2
    if j != at:
        return True
    if j == opens:
        # ``echo "`# note``: the backtick can only open a body. A comment that
        # does not reach the next backtick or line is plain.
        line = text[at:].split("\n", 1)[0]
        if "`" not in line and not line.endswith("\\"):
            return False
    if j and text[j - 1] in ")`":
        return True
    return j > 1 and text[j - 1] in _BREAKS and text[j - 2] == "\\"


def extra_readings(command: str) -> tuple[str, ...]:
    """*command* with its doubtful ``#`` written as ``_``: all of them, then each alone.

    Empty for a command with none, which is then read once, as written.
    """
    # Matched once: a match per ``#`` rereads the whole prefix each time.
    body = _OPENS_BODY.match(command)
    opens = body.end() if body else -1
    spots = [i for i, ch in enumerate(command) if ch == "#" and _doubtful(command, i, opens)]
    if not spots:
        return ()

    def as_text(chosen: "list[int]") -> str:
        chars = list(command)
        for i in chosen:
            chars[i] = "_"
        return "".join(chars)

    singles = (as_text([i]) for i in spots[:_SINGLES])
    return tuple(dict.fromkeys([as_text(spots), *singles]))


def also_refused(judge):  # type: ignore[no-untyped-def]
    """*judge*, a command's refusal or None, asked about the extra readings too."""

    @functools.wraps(judge)
    def run(command: str, **kwargs):  # type: ignore[no-untyped-def]
        refused = judge(command, **kwargs)
        if refused is None and any(judge(x, **kwargs) for x in extra_readings(command)):
            return REFUSAL
        return refused

    return run


def also_true(judge: "Callable[[str], bool]") -> "Callable[[str], bool]":
    """*judge*, a command's yes to the stricter path, asked about the extra readings too."""

    @functools.wraps(judge)
    def run(command: str) -> bool:
        return judge(command) or any(judge(x) for x in extra_readings(command))

    return run
