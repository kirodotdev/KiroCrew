"""A second reading of a shell line, with each word the shell fills in kept in its command.

:func:`shell_commands.read_commands` ends a command's words at an unquoted ``$(…)``,
``<(…)``, ``>(…)`` or backtick span, and its readers depend on that. This gives the
line again with each such span as one plain word, so a check can read the words after it
beside the program they belong to. It is for a check that says yes when either reading
does: it adds to what the first reading finds and takes nothing away.
"""

from __future__ import annotations

import re

from . import shell_commands as _commands
from . import shell_normalizer as _shell

#: What stands for a span: a character that no command line holds, so a word with one is told
#: from a word that was written.
SPAN = "\ue000"
#: How deep one span may stand in another. No everyday line comes near it.
_MAX_DEPTH = 8
#: What a line inside a span must not hold to mean the same on its own: behind an escape, or in
#: the text of a here-document, it can be a part of a message.
_NEEDS_ITS_COMMAND = re.compile(r"[\\`]|\$\(|<<")
#: What stands before a program: nothing, the end of a command, or a word that opens a group.
_BEFORE_A_PROGRAM = re.compile(
    r"(?:\A|[;&|(){}\n!]|\b(?:do|elif|else|if|then|time|until|while))[\"']?\Z"
)
#: What a backslash keeps as it is inside a backtick span.
_ESCAPED = re.compile(r"\\([$`\\])")


def outer_readings(command: str) -> "list[str] | None":
    """*command*, and each command line inside a span of it, with every unquoted span as
    :data:`SPAN`: only those that have one. ``None`` when that cannot be read: spans nest too
    deep, or nothing closes one.

    ``git -C $(pwd) status`` gives ``git -C SPAN status``. A double-quoted span is one word
    for the reader already, so it stays, and only the line inside it is read here.
    """
    read = _readings(command)
    return read if read is None else [reading for line, reading in read if reading != line]


def other_lines(command: str) -> "tuple[str, ...]":
    """What a check of *command* also has to read: the line with every span as :data:`SPAN`, those
    in double quotes too, and the line inside each span. Empty when nothing is filled in, or when
    it cannot be read. None is half filled in: a check that refuses what it cannot read would
    refuse that line for the words left.

    A span that is the program stays, so that what comes after it is a command of its own, and a
    line inside one is given only where it means the same on its own.
    """
    if not has_span(command):
        return ()
    found: dict[str, None] = {}
    for line, _reading in _readings(command) or ():
        for other in (line, _one_reading(line, [], True, True)):
            if other and (line == command or not _NEEDS_ITS_COMMAND.search(other)):
                found[other] = None
    return tuple(line for line in found if line != command and line.strip())


def has_span(command: str) -> bool:
    return any(mark in command for mark in ("$(", "`", "<(", ">("))


def _readings(command: str) -> "list[tuple[str, str]] | None":
    """*command* and the line inside each span, each with its own reading, or ``None``."""
    found: list[tuple[str, str]] = []
    lines = [command]
    for _ in range(_MAX_DEPTH + 1):
        inner: list[str] = []
        for line in lines:
            reading = _one_reading(line, inner)
            if reading is None:
                return None
            found.append((line, reading))
        if not inner:
            return found
        lines = inner
    return None


def _one_reading(
    line: str, inner: "list[str]", quoted: bool = False, but_programs: bool = False
) -> "str | None":
    """*line* with its own unquoted spans as :data:`SPAN`, with *quoted* those in double quotes
    too, and with *but_programs* none that is the program of a command; the text of each span
    joins *inner*. ``None`` when nothing closes one."""
    if not has_span(line):
        return line
    seen = _without_bodies(line, inner)
    out: list[str] = []
    pos = copied = state = 0
    end = -1
    while True:
        for step in _shell._iter_shell_chars(seen, state, False, pos):
            at, live = step.offset, step.active
            # Right behind a span a ``#`` is a letter of the same word.
            if live and step.char == "#" and at != end and _shell._opens_comment(seen, at):
                newline = seen.find("\n", at)  # the quotes of a comment open nothing
                if newline < 0:
                    return "".join(out) + line[copied:]
                pos, state = newline, 0
                break
            if len(step.text) > 1 or not (live or step.state == 2):
                continue  # escaped, or in single quotes
            if step.char == "`":
                close = _shell._backtick_closer(seen, at + 1)
                if close < 0:
                    return None
                end = close + 1
                inner.append(_ESCAPED.sub(r"\1", line[at + 1 : close]))
            elif seen.startswith("(", at + 1) and (
                step.char == "$" and not _is_a_pid(seen, at) or live and step.char in "<>"
            ):
                # bash reads the inside from an unquoted start, also within double quotes
                size, proven, _read = _commands._reader_close(seen[at + 2 :])
                if not proven:
                    return None
                end = at + 2 + size
                text = line[at + 2 : end - 1]
                if step.char == "$" and text[:1] == "(" and text[-1:] == ")":
                    # A sum is no command, but a span in it holds one.
                    if _one_reading(text, inner) is None:
                        return None
                else:
                    inner.append(text)
            else:
                continue
            before = ("".join(out[-2:]) + line[copied:at]).rstrip(" \t")[-10:]
            kept = but_programs and _BEFORE_A_PROGRAM.search(before)
            if (live or quoted) and not kept:
                out += line[copied:at], SPAN
                copied = end
            pos, state = end, 0 if live else 2
            break
        else:
            return "".join(out) + line[copied:]


def _is_a_pid(line: str, at: int) -> bool:
    """Whether the ``$`` at *at* is the second one of a ``$$``."""
    return (at - len(line[:at].rstrip("$"))) % 2 == 1


def _without_bodies(line: str, inner: "list[str]") -> str:
    """*line* with each here-document's text blanked, at the same offsets, since a quote in it
    opens nothing. The spans that the shell fills in there join *inner*."""
    for doc in _commands._flat_heredocs(line):
        if not doc.quoted:
            inner += [body for *_, body in _commands._heredoc_body_substitutions(doc.body)]
        line = line[: doc.start] + re.sub(r"[^\n]", " ", doc.body) + line[doc.end :]
    return line
