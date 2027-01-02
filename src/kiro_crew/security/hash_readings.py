"""Extra readings of a command line whose ``#`` may be a comment or part of a word.

A ``#`` right after an escaped break, a ``)`` or a backtick, or behind a
backslash-newline, cannot be told apart by the character before it. So the readers
keep their one reading, and a caller that refuses something judges these texts too.
An extra reading can only add a refusal: it grants, waives and records nothing.
"""

from __future__ import annotations

import functools
import re

from .deny_audit_rows import note_outside_read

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
        # Plain only at the start, or after an unescaped blank: ``ls \\`` then ``# note``.
        return not (j == 0 or (j > 1 and text[j - 1] in " \t" and text[j - 2] != "\\"))
    if j == opens:
        # ``echo "`# note``: the backtick can only open a body. A comment that
        # does not reach the next backtick or line is plain.
        line = text[at:].split("\n", 1)[0]
        if "`" not in line and not line.endswith("\\"):
            return False
    if j and text[j - 1] in ")`":
        return True
    return j > 1 and text[j - 1] in _BREAKS and text[j - 2] == "\\"


def _in_message_text(command: str, spots: "list[int]") -> bool:
    """Whether each ``#`` at *spots* is text in the quoted value of a message option.

    Only for one plain ``git commit|tag`` or ``gh pr|issue`` command that holds nothing a
    shell expands: there bash's own quotes decide, and the program stores that value and
    never runs it (``shell_normalizer_walk._message_flag_command_shape``). An escaped
    backtick or ``$`` in the value is text. Anything else, as a live one anywhere, an open
    quote, ``$'...'``, a comment, a carriage return or a value with a piece glued on, proves
    nothing.
    """
    from .shell_normalizer_walk import (
        _iter_shell_chars,
        _message_flag_command_shape,
        _split_shell_words,
    )

    flags = _message_flag_command_shape(command)
    if flags is None or "\r" in command:
        return False
    inside, state = set(), 0
    for step in _iter_shell_chars(command):
        state = step.state
        if step.ansi or step.trailing_escape or (state != 1 and step.text in "`$"):
            return False
        if step.active and step.char == "#":
            return False  # a comment: the quotes behind it are its text and quote nothing
        if state:
            inside.add(step.offset)
    at, takes_next = 0, False
    text: set[int] = set()
    for word in _split_shell_words(command):
        at = command.index(word, at)
        start, at = at, at + len(word)
        if takes_next:
            takes_next = False
        elif word == "--":
            break  # what follows is a path, not an option
        elif word in flags:
            takes_next = True
            continue
        else:
            glued = next((flag for flag in flags if word.startswith(flag)), None)
            if glued is None:
                continue
            start += len(glued) + glued.startswith("--")  # ``-mV`` and ``--message=V``
        # One quoted word to its end: a glued piece would be another reading of the value.
        value = range(start, at - 1)
        if command[start : start + 1] in ("'", '"') and inside.issuperset(
            i for i in value if command[i - 1] != "\\"
        ):
            text.update(value)
    return not state and text.issuperset(spots)


def extra_readings(command: str) -> tuple[str, ...]:
    """*command* with its doubtful ``#`` written as ``_``: all of them, then each alone.

    They come beside the command as written, which the caller always judges too. Empty for a
    command with none. Where each one is proven text (:func:`_in_message_text`), one extra
    reading, with all of them as text: none opens a comment, so a reading in which one does
    and another does not cannot be the right one.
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

    if len(spots) > 1 and _in_message_text(command, spots):
        return (as_text(spots),)
    singles = (as_text([i]) for i in spots[:_SINGLES])
    return tuple(dict.fromkeys([as_text(spots), *singles]))


def hard_keys() -> "tuple[set[str], tuple[str, ...]] | None":
    """What :func:`~.deny_waiver.waivable_keys` filters a waiver by, or ``None`` when unreadable.

    The ceiling's pins and the authority's own patterns, both held in memory, so
    this is safe on the event loop. A rule pinned only by a profile is not in it.
    """
    from kiro_crew.platform.context import current_context

    note_outside_read("the pins in force")
    try:
        from .denied_rules import pinned_builtin_command_ids

        return pinned_builtin_command_ids(), current_context().security.effective_patterns()
    except Exception:
        return None


def also_refused(judge):  # type: ignore[no-untyped-def]
    """*judge*, a command's refusal or None, asked about the extra readings too."""

    @functools.wraps(judge)
    def run(command: str, **kwargs):  # type: ignore[no-untyped-def]
        refused = judge(command, **kwargs)
        if refused is None and any(judge(x, **kwargs) for x in extra_readings(command)):
            return REFUSAL
        return refused

    return run
