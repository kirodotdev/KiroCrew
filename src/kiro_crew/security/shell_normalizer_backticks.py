"""Backtick bodies as bash runs them, for :func:`.shell_normalizer_walk._substitution_bodies`."""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from .shell_normalizer_walk import (
    _backtick_body_readings,
    _backtick_closer,
    _iter_shell_chars,
    _only_single_quoted_openers,
    _opens_comment,
)

# An escaped character, or a body between two unescaped backticks (the group).
_BACKTICK_PAIR_RE = re.compile(r"\\.|`((?:\\.|[^`\\])*)`")
_NO_QUOTES = str.maketrans("'\"#`", "    ")


def _unescaped_backtick_bodies(text: str) -> "list[str]":
    """Backtick bodies as bash RUNS them, where that differs from the text as written.

    Each body is read as :func:`_backtick_body_readings` says bash enters it. These
    readings add to the as-written ones. Here-document bodies are read apart, line by
    line, so their quotes cannot mislead the reading of the command itself; there only a
    body holding a nested substitution is read, since the text is mostly notes.
    """
    if "`" not in text or "\\" not in text:
        return []
    from .shell_commands import _proven_body_spans, heredoc_text_spans  # it imports this module

    kept: list[str] = []  # read only where it holds a nested substitution, quotes as written
    masked = list(text)  # edited in place, so many here-documents copy the command once
    if "<<" in text:
        for start, end in heredoc_text_spans(text):
            body = text[start:end]
            # The command's own walk sees the body with quotes, ``#`` and backticks blanked.
            masked[start:end] = body.translate(_NO_QUOTES)
            # The body may be a script (``bash <<EOF``): read it as one, and by line.
            kept += [span for span, _ in _quoted_backtick_spans(body, body)]
            for line in body.split("\n"):
                kept += _BACKTICK_PAIR_RE.findall(line)
    view = "".join(masked)
    nested = _proven_body_spans(view) if '"' in view else {}
    if nested:
        # Inside a quoted ``$( )`` this scan can take literal text for a live backtick.
        kept += [span for span, _ in _quoted_backtick_spans(view, text)]
    spans = [(span, False) for span in kept if "\\`" in span]
    spans += _quoted_backtick_spans(view, text, nested)
    run = (reading for span in spans for reading in _backtick_body_readings(*span))
    return [body for body in dict.fromkeys(run) if not _only_prints_quoted_text(body)]


def _only_prints_quoted_text(body: str) -> bool:
    """True for one ``echo``/``printf`` whose every substitution is single-quoted: bash
    prints it and runs nothing. Dropping this added reading leaves the as-written ones."""
    return (
        body.split(None, 1)[:1] in (["echo"], ["printf"])
        and _only_single_quoted_openers(body)
        and not any(step.active and step.char in ";&|<>\n" for step in _iter_shell_chars(body))
    )


def _quoted_backtick_spans(
    text: str, source: str, nested: "Mapping[int, int]" = MappingProxyType({})
) -> "list[tuple[str, bool]]":
    """Bodies of *source* whose opener in *text*, its same-length view, is outside single
    quotes and comments, each with whether that opener sits inside double quotes.

    *nested* holds the start and end of each ``$( )`` inside double quotes. Bash reads one
    in a new quote context, and the walk reads its body as a command line of its own, so
    the scan steps over it and keeps the outer quote state right.
    """
    spans: "list[tuple[str, bool]]" = []
    at, state = 0, 0
    while at < len(text):
        for step in _iter_shell_chars(text, state, start=at):
            off = step.offset
            if step.active and step.char == "#" and _opens_comment(text, off):
                line = text.rfind("\n", 0, off) + 1
                if text.rfind("${", line, off) <= text.rfind("}", line, off):  # not ``${x:- #}``
                    end = text.find("\n", off)
                    at, state = (len(text) if end < 0 else end), 0
                    break
            if off in nested:
                at, state = nested[off], step.state
                break
            if step.text == "`" and step.state != 1:
                end = _backtick_closer(text, off + 1)
                if end < 0:
                    return spans
                spans.append((source[off + 1 : end], step.state == 2))
                at, state = end + 1, step.state
                break
        else:
            break
    return spans
