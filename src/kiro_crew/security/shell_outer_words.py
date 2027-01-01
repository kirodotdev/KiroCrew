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
#: What a backslash keeps as it is inside a backtick span.
_ESCAPED = re.compile(r"\\([$`\\])")


def outer_readings(command: str) -> "list[str] | None":
    """*command*, and each command line inside a span of it, with every unquoted span as
    :data:`SPAN`: only those that have one. ``None`` when that cannot be read: spans nest too
    deep, or nothing closes one.

    ``git -C $(pwd) status`` gives ``git -C SPAN status``. A double-quoted span is one word
    for the reader already, so it stays, and only the line inside it is read here.
    """
    readings: list[str] = []
    lines = [command]
    for _ in range(_MAX_DEPTH + 1):
        inner: list[str] = []
        for line in lines:
            reading = _one_reading(line, inner)
            if reading is None:
                return None
            if reading != line:
                readings.append(reading)
        if not inner:
            return readings
        lines = inner
    return None


def _one_reading(line: str, inner: "list[str]") -> "str | None":
    """*line* with its own unquoted spans as :data:`SPAN`; the text of each span joins *inner*.
    ``None`` when nothing closes one."""
    if "$(" not in line and "`" not in line and "<(" not in line and ">(" not in line:
        return line
    seen = _without_bodies(line, inner)
    out: list[str] = []
    pos = copied = state = 0
    while True:
        for step in _shell._iter_shell_chars(seen, state, False, pos):
            at, live = step.offset, step.active
            if live and step.char == "#" and _shell._opens_comment(seen, at):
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
            elif seen.startswith("(", at + 1) and (step.char == "$" or live and step.char in "<>"):
                # bash reads the inside from an unquoted start, also within double quotes
                size, proven, _read = _commands._reader_close(seen[at + 2 :])
                if not proven:
                    return None
                end = at + 2 + size
                inner.append(line[at + 2 : end - 1])
            else:
                continue
            if live:
                out += line[copied:at], SPAN
                copied = end
            pos, state = end, 0 if live else 2
            break
        else:
            return "".join(out) + line[copied:]


def _without_bodies(line: str, inner: "list[str]") -> str:
    """*line* with each here-document's text blanked, at the same offsets, since a quote in it
    opens nothing. The spans that the shell fills in there join *inner*."""
    for doc in _commands._flat_heredocs(line):
        if not doc.quoted:
            inner += [body for *_, body in _commands._heredoc_body_substitutions(doc.body)]
        line = line[: doc.start] + re.sub(r"[^\n]", " ", doc.body) + line[doc.end :]
    return line
