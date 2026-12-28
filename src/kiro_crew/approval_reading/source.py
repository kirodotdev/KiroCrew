"""Source text as the card draws it: comments left out, lines, and tappable parts.

A reading never loses text: a step owns a slice of the source, the slices cover it
end to end, and only spans a language's own reader calls a comment are dropped.
"""

from __future__ import annotations

import io
import tokenize
from typing import Any, NamedTuple

from kiro_crew.security.shell_commands import ShellCommand, read_commands

_WORD_BREAK = frozenset(" \t\n;&|()")
_OPERATORS = frozenset(";&|()<> \t")


class Part(NamedTuple):
    """A span of the source drawn as one piece: its class and, if known, its meaning."""

    start: int
    end: int
    cls: str = ""
    tip: str = ""
    args: dict[str, str] | None = None


def shell_comments(
    source: str, commands: "list[ShellCommand] | None" = None
) -> list[tuple[int, int]]:
    """The spans of *source* the shell reader skips as comments."""
    covered = bytearray(len(source))
    for command in commands if commands is not None else read_commands(source, heredocs=True):
        for step in command.steps:
            covered[step.start : step.end] = b"\1" * (step.end - step.start)
        for doc in command.heredocs:
            end = max(doc.tail, doc.end)
            covered[doc.start : end] = b"\1" * (end - doc.start)
    spans: list[tuple[int, int]] = []
    at = 0
    while at < len(source):
        opens = (
            source[at] == "#"
            and not covered[at]
            and (at == 0 or source[at - 1] in _WORD_BREAK)
            and not (at == 0 and source.startswith("#!"))
        )
        if opens:
            newline = source.find("\n", at)
            end = len(source) if newline < 0 else newline
            spans.append((at, end))
            at = end
        else:
            at += 1
    return spans


def python_comments(source: str) -> list[tuple[int, int]]:
    """The comment spans Python's own tokenizer finds; none when it cannot read *source*."""
    offsets = [0]
    for line in source.split("\n"):
        offsets.append(offsets[-1] + len(line) + 1)
    spans: list[tuple[int, int]] = []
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
) -> list[dict[str, Any]]:
    """``source[start:end]`` as numbered lines of segments, without the *skip* spans.

    Blank lines and lines that held only a comment are left out. *indented* spans
    (here-document bodies) draw one level in.
    """
    hidden = bytearray(end - start)
    for a, b in skip:
        a, b = max(a, start), min(b, end)
        if a < b:
            hidden[a - start : b - start] = b"\1" * (b - a)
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
            text = "".join(source[i] for i in range(a, b) if not hidden[i - start])
            if text:
                seg: dict[str, Any] = {"t": text}
                if all(ch in _OPERATORS for ch in text):
                    seg["c"] = "op"
                segments.append(seg)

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
                segments.append(seg)
                cursor = b
            if part.end > stop:
                break
            index += 1
        plain(cursor, stop)
        while segments and not segments[-1]["t"].strip():
            segments.pop()
        if segments:
            if not segments[-1].get("k"):
                segments[-1]["t"] = segments[-1]["t"].rstrip()
            line: dict[str, Any] = {"n": numbering.take(), "segs": segments}
            if any(a <= at < b for a, b in indented or ()):
                line["indent"] = 1
                lead = segments[0]["t"]
                if not segments[0].get("k"):
                    segments[0]["t"] = lead.lstrip() or lead
            lines.append(line)
        at = stop + 1
    return lines
