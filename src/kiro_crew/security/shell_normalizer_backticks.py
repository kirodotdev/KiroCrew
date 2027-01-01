"""Backtick bodies as bash runs them, for :func:`.shell_normalizer_walk._substitution_bodies`."""

from __future__ import annotations

import re

from .shell_normalizer_walk import (
    _BACKTICK_BODY_ESCAPE_RE,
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

    Bash drops one backslash before ``\\``, a backtick or ``$`` on entering each body.
    These readings add to the as-written ones. Here-document bodies are read apart, line
    by line, so their quotes cannot mislead the reading of the command itself.
    """
    if "\\`" not in text:
        return []  # only a body holding a nested substitution needs this reading
    spans: list[str] = []
    masked = list(text)  # edited in place, so many here-documents copy the command once
    if "<<" in text:
        from .shell_commands import heredoc_text_spans  # it imports this module

        for start, end in heredoc_text_spans(text):
            body = text[start:end]
            # The command's own walk sees the body with quotes, ``#`` and backticks blanked.
            masked[start:end] = body.translate(_NO_QUOTES)
            # The body may be a script (``bash <<EOF``): read it as one, and by line.
            spans += _quoted_backtick_spans(body, body)
            for line in body.split("\n"):
                spans += _BACKTICK_PAIR_RE.findall(line)
    spans += _quoted_backtick_spans("".join(masked), text)
    run = (_BACKTICK_BODY_ESCAPE_RE.sub(r"\1", body) for body in spans if "\\`" in body)
    return [body for body in dict.fromkeys(run) if not _only_prints_quoted_text(body)]


def _only_prints_quoted_text(body: str) -> bool:
    """True for one ``echo``/``printf`` whose every substitution is single-quoted: bash
    prints it and runs nothing. Dropping this added reading leaves the as-written ones."""
    return (
        body.split(None, 1)[:1] in (["echo"], ["printf"])
        and _only_single_quoted_openers(body)
        and not any(step.active and step.char in ";&|<>\n" for step in _iter_shell_chars(body))
    )


def _quoted_backtick_spans(text: str, source: str) -> "list[str]":
    """Bodies of *source* whose opener in *text*, its same-length view, is outside single
    quotes and comments."""
    spans: list[str] = []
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
            if step.text == "`" and step.state != 1:
                end = _backtick_closer(text, off + 1)
                if end < 0:
                    return spans
                spans.append(source[off + 1 : end])
                at, state = end + 1, step.state
                break
        else:
            break
    return spans
