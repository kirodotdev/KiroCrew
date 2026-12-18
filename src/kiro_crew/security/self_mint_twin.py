"""The credential-mint floor judges a quote-literal twin beside the text.

A quote character bash reads as a literal (a ``'`` inside double quotes, a ``"`` inside
single quotes, an escaped quote, any quote in a comment, at any substitution, expansion
or here-document depth) cannot change what the shell runs. Swapped for a plain letter it
leaves every command, word boundary and expansion where it was, and the flat readers no
longer mistake it for an open quote. The floor refuses when it refuses the text as
written OR that twin, so it keeps every refusal it makes today and refuses a lone-quote
mint exactly as it refuses the same command without the quote.
"""

from __future__ import annotations

import re
from typing import Callable

from .call_views import own_substitution_budget

_NEUTRAL = "x"
# shortcut: here-document bodies are twinned to this depth; deeper bodies keep their quotes,
# which is the floor's own reading of them. Raise it if a deeper chain is seen.
_BODY_DEPTH = 3
_HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|<>()]+))")
_WORD_BREAK = " \t\n;&|()<>"


def _may_hold_literal_quote(text: str) -> bool:
    """Whether *text* can hold a quote bash reads as a literal: an escaped quote, both
    kinds of quote, or a quote or backtick with a ``#`` that may start a comment."""
    if "\\" in text and ("'" in text or '"' in text):
        return True
    if "'" in text and '"' in text:
        return True
    return "#" in text and ("'" in text or '"' in text or "`" in text)


def _single_quote(text: str, at: int) -> str:
    """The context a ``'`` at *at* opens: ANSI-C quoting after an odd run of ``$``
    (``$'...'``), where a backslash escapes, else plain single quoting."""
    run = 0
    while at - run - 1 >= 0 and text[at - run - 1] == "$":
        run += 1
    slashes = 0
    while at - run - slashes - 1 >= 0 and text[at - run - slashes - 1] == "\\":
        slashes += 1
    if run and slashes % 2:  # ``\$``: the first ``$`` is a literal, not an expansion
        run -= 1
    return "ansi" if run % 2 else "sq"


def _paren_closes(text: str) -> "dict[int, int]":
    """Each ``(`` of *text* mapped to its matching ``)``, in one pass. A ``(`` still open
    at a quote, a backslash or the end has no entry: its reading is in doubt."""
    closes: dict[int, int] = {}
    open_at: list[int] = []
    for j, c in enumerate(text):
        if c in "'\"`\\":
            open_at.clear()
        elif c == "(":
            open_at.append(j)
        elif c == ")" and open_at:
            closes[open_at.pop()] = j
    return closes


def _opens_arithmetic(text: str, at: int, closes: "dict[int, int]") -> bool:
    """Whether the ``((`` ending just before *at* opens arithmetic, as bash reads it: only
    when the inner ``(``'s matching close is followed by the outer one's, ``))``.
    Otherwise bash reads ``(`` and a ``(`` subshell. A quote, a backslash or no close
    leaves it open to doubt, and the subshell reading, which twins the quotes inside,
    is taken. *closes* is :func:`_paren_closes` of *text*."""
    j = closes.get(at - 1)
    return j is not None and text.startswith("))", j)


def _starts_word(text: str, at: int, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether bash starts a new word at *at*: after a blank or an operator that no
    backslash escapes, past any removed backslash-newline, and not after the close of
    an expansion (*word_ends*), which the word goes on past."""
    j = at - 1
    while j >= 1 and text[j] == "\n" and j in escaped:  # a line continuation
        j -= 2
    if j < 0:
        return True
    return j not in escaped and j not in word_ends and text[j] in _WORD_BREAK


def literal_quotes_off(text: str, _depth: int = 0) -> str:
    """*text* with each quote character bash reads as a literal replaced by a letter.

    Same length, so every offset stays valid."""
    if not _may_hold_literal_quote(text):
        return text
    out = list(text)
    n = len(text)
    # Each context: "code", "paren", "subst", "arith", "arith$", "bt", "sq", "ansi", "dq",
    # "param", "param-dq". "subst" and "arith$" are expansions: a word goes on past them.
    stack = ["code"]
    pending: list[tuple[str, bool]] = []  # here-document tags the next newline starts
    closes = _paren_closes(text) if "((" in text else {}
    escaped: set[int] = set()  # characters a backslash makes literal
    word_ends: set[int] = set()  # closes of an expansion, which do not end a word
    i = 0
    while i < n:
        c = text[i]
        top = stack[-1]
        if top == "ansi":  # ``$'...'``: a backslash escapes the next character
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                i += 2
                continue
            if c == "'":
                stack.pop()
            elif c in '"`':
                out[i] = _NEUTRAL
            i += 1
            continue
        if top == "sq":
            if c == "'":
                stack.pop()
            elif c in '"`':
                out[i] = _NEUTRAL
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if text[i + 1] in "'\"`":  # escaped, or ``"\'"``: a backslash and a literal
                out[i + 1] = _NEUTRAL
            escaped.add(i + 1)
            i += 2
            continue
        if top in ("dq",):
            if c == '"':
                stack.pop()
            elif c == "'":
                out[i] = _NEUTRAL
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param-dq")
                i += 2
                continue
            elif c == "`":
                stack.append("bt")
            i += 1
            continue
        if top in ("param", "param-dq"):
            if c == "}":
                stack.pop()
            elif c == '"':
                stack.append("dq")
            elif c == "'":
                if top == "param-dq":
                    out[i] = _NEUTRAL  # bash keeps it: ``"${U:+"'"}"`` passes ``'``
                else:
                    stack.append(_single_quote(text, i))
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append(top)
                i += 2
                continue
            elif c == "`":
                stack.append("bt")
            i += 1
            continue
        if top in ("arith", "arith$"):
            if text.startswith("))", i):
                if stack.pop() == "arith$":
                    word_ends.add(i + 1)
                i += 2
                continue
            if c == "(":
                stack.append("paren")
            i += 1
            continue
        # code, paren or backtick: shell syntax
        if c == "'":
            stack.append(_single_quote(text, i))
        elif c == '"':
            stack.append("dq")
        elif c == "`":
            if top == "bt":
                stack.pop()
            else:
                stack.append("bt")
        elif (
            text.startswith("$((", i)
            or (text.startswith("((", i) and (i == 0 or text[i - 1] in _WORD_BREAK))
        ) and _opens_arithmetic(text, i + (3 if c == "$" else 2), closes):
            stack.append("arith$" if c == "$" else "arith")
            i += 3 if c == "$" else 2
            continue
        elif text.startswith("$(", i):
            stack.append("subst")
            i += 2
            continue
        elif text.startswith("${", i):
            stack.append("param")
            i += 2
            continue
        elif c == "(":
            process = i > 0 and text[i - 1] in "<>" and i - 1 not in escaped
            stack.append("subst" if process else "paren")  # ``<(...)`` is a word
        elif c == ")":
            if top in ("paren", "subst") and stack.pop() == "subst":
                word_ends.add(i)
        elif c == "#" and _starts_word(text, i, escaped, word_ends):
            stop = text.find("\n", i)
            stop = n if stop == -1 else stop
            for j in range(i, stop):
                if out[j] in "'\"`":
                    out[j] = _NEUTRAL
            i = stop
            continue
        elif c == "<" and text.startswith("<<", i) and not text.startswith("<<<", i):
            m = _HEREDOC_RE.match(text, i)
            if m:
                tag = m.group(2) if m.group(2) is not None else m.group(3)
                if tag is None:
                    tag = m.group(4)
                pending.append((tag, bool(m.group(1))))
                i = m.end()
                continue
        elif c == "\n" and pending:
            at = i + 1
            for tag, strip in pending:
                body_start = at
                while at <= n:
                    end = text.find("\n", at)
                    end = n if end == -1 else end
                    line = text[at:end]
                    if (line.lstrip("\t") if strip else line) == tag:
                        body = text[body_start:at]
                        if _depth < _BODY_DEPTH:
                            out[body_start:at] = literal_quotes_off(body, _depth + 1)
                        at = end
                        break
                    at = end + 1
                else:
                    body = text[body_start:]
                    if _depth < _BODY_DEPTH:
                        out[body_start:] = literal_quotes_off(body, _depth + 1)
                    at = n
            pending = []
            i = at
            continue
        i += 1
    return "".join(out)


def _data_bodies_kept(raw: str, raw_twin: str) -> str:
    """*raw_twin* with each here-document body the mint floor's data view blanks in
    *raw* put back as written: a body the command as written reads as data stays data
    (a Python ``\\'`` is not a shell quote). Every other body stays twinned."""
    if raw_twin == raw or "<<" not in raw:
        return raw_twin
    lower = raw.lower()
    # The mint floor's own guard: it takes no data view of such a text.
    if "\r" in lower or any("<<" in line and line.endswith("\\") for line in lower.split("\n")):
        return raw_twin
    from .argv_floor_self import _heredoc_data_view  # imports this module

    view = _heredoc_data_view(raw)
    if len(view) != len(raw):
        return raw_twin
    return "".join(r if v != r else t for r, v, t in zip(raw, view, raw_twin))


def twinned(predicate: "Callable[..., bool]") -> "Callable[..., bool]":
    """*predicate* over the text, then over its quote-literal twin when that differs."""

    def judged(text_lower: str, *args: object, raw_text: "str | None" = None, **kw: object) -> bool:
        if predicate(text_lower, *args, raw_text=raw_text, **kw):
            return True
        raw_twin = None
        if raw_text is not None and raw_text.lower() == text_lower:
            # Twin the submitted text, then lower it: lowering can change the length
            # (``İ`` is two code points lowered), so the two strings need no offset map.
            raw_twin = _data_bodies_kept(raw_text, literal_quotes_off(raw_text))
            twin = raw_twin.lower()
        else:
            twin = literal_quotes_off(text_lower)
            if raw_text is not None and len(raw_text) == len(text_lower):
                raw_twin = literal_quotes_off(raw_text)
        if twin == text_lower:
            return False
        return own_substitution_budget(lambda: predicate(twin, *args, raw_text=raw_twin, **kw))

    judged.__wrapped__ = predicate  # type: ignore[attr-defined]
    return judged
