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
#: What stands before a program: the end of a command, or a word that opens a group or a test. A
#: brace, a ``!`` or a ``do`` inside another word is a part of that word, and ``>&`` and ``>|``
#: name a file.
_BEFORE_A_PROGRAM = re.compile(
    r"(?:[;()\n]|(?<![<>])&|(?<!>)\||(?<![^\s;&|()])(?:[{!]|do|elif|else|if|then|time|until|while)\s)"
    r"\s*\Z"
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
    line inside one is given only where it means the same on its own. A text in single quotes,
    which can be a line for another shell (``bash -c '…'``), is read the same way in its place.
    """
    if not has_span(command):
        return ()
    command = _shell._fold_line_continuations(command)
    found: dict[str, None] = {}
    for line, _reading in _readings(command) or ():
        filled = _one_reading(line, [], True, True) or ""
        for other in (line, *_with_quoted_lines(filled)):
            if other and (line == command or not _NEEDS_ITS_COMMAND.search(other)):
                found[other] = None
    return tuple(line for line in found if line != command and line.strip())


def _with_quoted_lines(line: str) -> "tuple[str, ...]":
    """*line* with each text in single quotes as its own :func:`other_lines`, one below the
    other. One line for all of them: a line for each would be judged at full length. *line*
    itself comes first only where such a text is not among them, since a span is its program."""
    if "'" not in line or not has_span(line):
        return (line,)
    seen = _without_bodies(line, [])
    out: list[str] = []
    pos = copied = start = 0
    lost = False
    while pos < len(seen):
        for step in _shell._iter_shell_chars(seen, 0, False, pos):
            at = step.offset
            if step.active and step.char == "#" and _shell._opens_comment(seen, at):
                pos = (seen.find("\n", at) + 1) or len(seen)
                break
            if step.char == "'" and not step.ansi:
                if step.state == 1:
                    start = at + 1
                elif step.state == 0 and start:
                    if others := other_lines(line[start:at]):
                        # Apart from each other and from the next text: a rule's blank also
                        # matches a newline.
                        end = " ;\n" if len(others) > 1 else ""
                        out += line[copied:start], " ;\n".join(others) + end
                        lost = lost or others[0].count(SPAN) == 0
                        copied = at
                    start = 0
        else:
            break
    read = "".join(out) + line[copied:]
    return (line, read) if lost else (read,)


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
            if (live or quoted) and not (
                but_programs and _starts_a_command("".join(out[-2:]) + line[copied:at], live)
            ):
                out += line[copied:at], SPAN
                copied = end
            pos, state = end, 0 if live else 2
            break
        else:
            return "".join(out) + line[copied:]


def _is_a_pid(line: str, at: int) -> bool:
    """Whether the ``$`` at *at* is the second one of a ``$$``."""
    first = len(line[:at].rstrip("$"))
    escapes = first - len(line[:first].rstrip("\\"))
    return (at - first - escapes % 2) % 2 == 1  # ``\$`` is a letter, and pairs with nothing


def _starts_a_command(before: str, live: bool) -> bool:
    """Whether what follows *before* is a program. Not *live* is in double quotes, which then
    have to open right there."""
    if not live:
        if before[-1:] != '"':
            return False
        before = before[:-1]
    return not before.strip() or _BEFORE_A_PROGRAM.search(before[-80:]) is not None


def _without_bodies(line: str, inner: "list[str]") -> str:
    """*line* with each here-document's text blanked, at the same offsets, since a quote in it
    opens nothing. The spans that the shell fills in there join *inner*."""
    for doc in _commands._flat_heredocs(line):
        if not doc.quoted:
            inner += [body for *_, body in _commands._heredoc_body_substitutions(doc.body)]
        line = line[: doc.start] + re.sub(r"[^\n]", " ", doc.body) + line[doc.end :]
    return line
