"""Source text as the card draws it: comments left out, lines, and tappable parts.

A reading never loses text: a step owns a slice of the source, the slices cover it
end to end, and only spans a language's own reader calls a comment are dropped.
"""

from __future__ import annotations

import io
import re
import tokenize
from typing import Any, NamedTuple

from kiro_crew.security.shell_commands import ShellCommand, read_commands

from .python_code import recoded

_WORD_BREAK = frozenset(" \t\n;&|()")
_OPERATORS = frozenset(";&|()<> \t")
_TOKEN = re.compile(r"(?<!\S)(&&|\|\||\|&|\||;|&|>>|>|<<-?|<)(?!\S)")


class Part(NamedTuple):
    """A span of the source drawn as one piece: its class and, if known, its meaning."""

    start: int
    end: int
    cls: str = ""
    tip: str = ""
    args: dict[str, str] | None = None
    path: str = ""  # a file the card may preview
    wrote: bool = False  # the command writes this path


def _starts_word(source: str, at: int) -> bool:
    """Whether the character before *at* really ends a word (it is not escaped)."""
    if at == 0:
        return True
    if source[at - 1] not in _WORD_BREAK:
        return False
    slashes = len(source[: at - 1]) - len(source[: at - 1].rstrip("\\"))
    return slashes % 2 == 0


def _scan(source: str, commands: "list[ShellCommand]") -> tuple[list[tuple[int, int]], bool]:
    """The comment spans of *source*, and whether the shell reader accounted for the rest.

    Every character must be in a word, a redirect or a here-document, be an operator or
    space, or sit in a comment that starts a word. Anything else was read by nobody.
    """
    covered = bytearray(len(source))

    def cover(start: int, end: int) -> None:
        covered[start:end] = b"\1" * (end - start)

    for command in commands:
        for step in command.steps:
            cover(step.start, step.end)
        for operator, target in command.redirects:
            for word in (operator, target):
                if word is not None:
                    cover(word.start, word.end)
        for doc in command.heredocs:
            cover(doc.start, max(doc.tail, doc.end))
    spans: list[tuple[int, int]] = []
    whole = True
    at = 0
    while at < len(source):
        if covered[at]:
            at += 1
        elif source[at] == "#" and _starts_word(source, at):
            newline = source.find("\n", at)
            end = len(source) if newline < 0 else newline
            if not (at == 0 and source.startswith("#!")):
                spans.append((at, end))
            at = end
        elif source.startswith("\\\n", at):
            at += 2
        else:
            whole = whole and (
                source[at] in _OPERATORS or source[at] == "`" or source[at].isspace()
            )
            at += 1
    return spans, whole


def shell_comments(
    source: str, commands: "list[ShellCommand] | None" = None
) -> list[tuple[int, int]]:
    """The spans of *source* to leave out as comments; none unless all of it was read."""
    if commands is None:
        commands = list(read_commands(source, heredocs=True, nested=False))
    spans, whole = _scan(source, commands)
    return spans if whole else []


def read_in_full(source: str, commands: "list[ShellCommand]") -> bool:
    """Whether the reader's *commands* account for all of *source*."""
    return _scan(source, commands)[1]


def python_comments(source: str) -> list[tuple[int, int]]:
    """The comment spans Python's own tokenizer finds; none when it cannot read *source*."""
    offsets = [0]
    for line in source.split("\n"):
        offsets.append(offsets[-1] + len(line) + 1)
    spans: list[tuple[int, int]] = []
    if recoded(source):
        return []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT:
                continue
            row, column = token.start
            if row == 1 and column == 0 and token.string.startswith("#!"):
                continue
            start = offsets[row - 1] + column
            spans.append((start, start + len(token.string)))
    except (tokenize.TokenError, SyntaxError, IndexError):
        return []
    return spans


class Numbering:
    """Line numbers over the lines shown, continuous across a command's steps."""

    def __init__(self) -> None:
        self.last = 0

    def take(self) -> int:
        self.last += 1
        return self.last


def lines_of(
    source: str,
    start: int,
    end: int,
    parts: list[Part],
    skip: list[tuple[int, int]],
    numbering: Numbering,
    indented: list[tuple[int, int]] | None = None,
    literal: bytearray | None = None,
) -> list[dict[str, Any]]:
    """``source[start:end]`` as numbered lines of segments, without the *skip* spans.

    Blank lines and lines that held only a comment are left out. *indented* spans
    (here-document bodies) draw one level in. *literal* marks the characters of
    *source* that are quoted, escaped or a here-document's: none is an operator, and
    none is trimmed.
    """
    hidden = bytearray(end - start)
    for a, b in skip:
        a, b = max(a, start), min(b, end)
        if a < b:
            hidden[a - start : b - start] = b"\1" * (b - a)

    def kept(i: int) -> bool:
        return literal is not None and 0 <= i < len(literal) and bool(literal[i])

    inside = sorted((p for p in parts if p.end > start and p.start < end), key=lambda p: p.start)
    lines: list[dict[str, Any]] = []
    at = start
    index = 0
    while at < end:
        newline = source.find("\n", at, end)
        stop = end if newline < 0 else newline
        segments: list[dict[str, Any]] = []
        cursor = at

        def plain(a: int, b: int) -> None:
            at_source = [i for i in range(a, b) if not hidden[i - start]]
            text = "".join(source[i] for i in at_source)
            if not text:
                return
            if all(ch in _OPERATORS for ch in text) and not any(map(kept, at_source)):
                segments.append({"t": text, "c": "op"})
                return
            # An operator standing alone among plain words is one too.
            done = 0
            for match in _TOKEN.finditer(text):
                if kept(at_source[match.start()]):
                    continue
                if match.start() > done:
                    segments.append({"t": text[done : match.start()]})
                segments.append({"t": match.group(), "c": "op"})
                done = match.end()
            if done < len(text):
                segments.append({"t": text[done:]})

        while index < len(inside) and inside[index].start < stop:
            part = inside[index]
            a, b = max(part.start, cursor), min(part.end, stop)
            if a < b:
                plain(cursor, a)
                seg: dict[str, Any] = {"t": source[a:b]}
                if part.cls:
                    seg["c"] = part.cls
                if part.tip:
                    seg["k"] = part.tip
                    if part.args:
                        seg["a"] = part.args
                if part.path:
                    seg["p"] = part.path
                    if part.wrote:
                        seg["w"] = True
                segments.append(seg)
                cursor = b
            if part.end > stop:
                break
            index += 1
        plain(cursor, stop)
        # Spaces at the end of a quoted or here-document line are part of the text.
        trailing = kept(stop - 1)
        while not trailing and segments and not segments[-1]["t"].strip():
            segments.pop()
        if at > 0 and source[at - 1] != "\n":
            # A step that starts mid-line: the space after ``&&`` is not indentation.
            while segments and not segments[0].get("k") and not segments[0]["t"].strip():
                segments.pop(0)
            if segments and not segments[0].get("k"):
                segments[0]["t"] = segments[0]["t"].lstrip()
        if not segments and kept(at) and not any(hidden[at - start : stop - start]):
            # A blank line inside quoted text or a here-document is part of it.
            segments.append({"t": source[at:stop]})
        if segments:
            if not segments[-1].get("k") and not trailing:
                segments[-1]["t"] = segments[-1]["t"].rstrip()
            line: dict[str, Any] = {"n": numbering.take(), "segs": segments}
            if any(a <= at < b for a, b in indented or ()):
                line["indent"] = 1
            lines.append(line)
        at = stop + 1
    return lines
