"""Shell text reader: the variable-value spellings the local-assignment resolver reads.

A ``$VAR`` whose value the command computes or transforms has no literal to carry
forward, so :func:`kiro_crew.security.shell_normalizer._resolve_local_assignments`
reads it through the helpers here: the protected program name a substitution could
produce, and the parameter-transform and indirect-use spellings that expand to a
tracked value. The credential-mint floor's second read also reads computed assignments
here on the text as written, with the shared quote machine and span reader: where each
``NAME=`` value starts, its first substitution, where its value word ends, and the
newlines the shared command reader ends a command on. ``shell_normalizer`` reads them
and re-exports every name; this module imports only the layers below it.
"""

from __future__ import annotations

import re
from typing import Callable

from .shell_normalizer_walk import (
    _SHELL_WORD_BREAK,
    _iter_shell_chars,
    _matching_close_backtick,
    _matching_close_paren,
    _opens_comment,
    _shell_quote_walk,
    _split_shell_words,
)
from .vocabulary import _KILL_BY_NAME_PROGRAMS, _SELF_NAME_RE


def _protected_name_in_substitution(tokens: "list[str]", start: int) -> str:
    """The protected program name a substitution starting at *start* could produce.

    Scans forward until the substitution closes (``shlex`` splits it across tokens
    because it splits on whitespace only) and returns the product name, or a
    by-name kill program, if either appears inside it.  Returns "" when neither does.

    The depth is read from the shared quote-aware walk, with the quote state
    carried ACROSS tokens because ``shlex`` splits on whitespace and a quoted word
    can span one. A private ``str.count`` walk closed the substitution at a QUOTED
    ``)`` and stopped scanning there, so a name hidden after it was never seen --
    an UNDER-deny for this rule, not the over-deny a previous audit of this line
    recorded.
    """
    return _protected_name_scan(tokens, start)[0]


def _protected_name_scan(tokens: "list[str]", start: int) -> "tuple[str, bool]":
    """:func:`_protected_name_in_substitution`'s name, and whether it was found only
    after an earlier token of the scan left a quote open: on DEQUOTED tokens a lone
    ``'`` from inside double quotes reads as one, so the name may sit past the
    substitution's end."""
    depth = 0
    state = 0
    ansi = False
    opened = False
    for token in tokens[start:]:
        walk = _shell_quote_walk(token, state=state, ansi=ansi)
        depth += walk.paren_delta
        m = _SELF_NAME_RE.search(token)
        found = (m.group(0), m.start()) if m else None
        for verb in _KILL_BY_NAME_PROGRAMS:
            if not found and verb in token:
                found = (verb, token.index(verb))
        if found:
            # A quote the token opens before the name counts as well: with a glued
            # separator (``…)";<name>``) the name shares the token that opened it.
            before = _shell_quote_walk(token[: found[1]], state=state, ansi=ansi)
            return found[0], opened or before.end_state != 0
        state, ansi = walk.end_state, walk.end_ansi
        opened = opened or state != 0
        if depth <= 0 and state == 0 and token is not tokens[start]:
            break
    return "", opened


# ``${VAR:0}`` / ``${VAR^^}`` / ``${VAR/x/y}`` and friends TRANSFORM a variable's own
# value.  The ``:-``/``:+``/``:=``/``:?`` default forms are deliberately NOT matched here --
# those carry a literal of their own and are handled by ``_resolve_param_defaults``.
_PARAM_TRANSFORM_RE = re.compile(r"\$\{([A-Za-z_]\w*)(?::(?![-+=?])[^}]*|[#%^,/@][^}]*)\}")


# ``${!VAR}`` expands to the value of the variable NAMED by ``VAR`` -- one more hop
# than ``${VAR}``, through the same table.
_INDIRECT_VAR_USE_RE = re.compile(r"\$\{!([A-Za-z_][A-Za-z0-9_]*)\}")


_QUOTING_OFF = str.maketrans("", "", "\"'\\")

_ASSIGN_WORD_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
_VALUE_WORD_END = frozenset(" \t\n;&|<>()")
# A value's text with quoting and substitution marks taken off, so the words left are
# the words it expands to: ``"$(echo <verb>)-x"`` is one word, ``"$(echo <verb>) x"`` two.
_VALUE_MARKS_OFF = str.maketrans("", "", "\"'`$(){};")


def _written_assignments(text: str) -> "dict[str, tuple[int, ...]]":
    """Where each ``NAME=`` word's value starts on *text*, in order, read with the shared
    quote machine: unquoted, at a word start, and outside ``#`` comments. A comment ends
    at its newline, where the walk starts again unquoted."""
    found: dict[str, list[int]] = {}
    pos = 0
    while pos >= 0:
        resume = -1
        for step in _iter_shell_chars(text, start=pos):
            i = step.offset
            if not step.active:
                continue
            if step.char == "#" and _opens_comment(text, i):
                resume = text.find("\n", i)
                break
            if i == 0 or text[i - 1] in _SHELL_WORD_BREAK:
                match = _ASSIGN_WORD_RE.match(text, i)
                if match:
                    found.setdefault(match.group(1), []).append(match.end())
        pos = resume
    return {name: tuple(starts) for name, starts in found.items()}


def _first_opener(text: str, at: int) -> int:
    """Offset of the first ``$(`` or backtick in the value word starting at *at*, read
    with the shared quote machine (outside single quotes, before the word ends), or -1.

    The quote machine does not nest quotes inside a ``${...}`` word the way bash does
    (``"${U:+"'"}$(printf <verb>)"``), so for a value that opens with one, the first
    ``$(`` or backtick after it as written is taken instead when the machine finds none.
    """
    state = 0
    for step in _iter_shell_chars(text, start=at):
        if state != 1 and (
            step.text == "`" or (step.text == "$" and text.startswith("$(", step.offset))
        ):
            return step.offset
        if step.active and step.char in _VALUE_WORD_END:
            break
        state = step.state
    if not text.startswith(("${", '"${'), at):
        return -1
    found = [i for i in (text.find("$(", at), text.find("`", at)) if i >= 0]
    return min(found, default=-1)


def _value_word_end(text: str, at: int) -> int:
    """Where the value word that starts at *at* ends on *text*: the first live blank or
    operator, with each ``$(...)`` or backtick substitution in it stepped over whole and
    the walk resumed in the quoting it had before the substitution, so a blank inside a
    double-quoted value (``"$(date) <word>"``) is part of the word. An unproven close
    runs the word to the end of *text*."""
    pos, state, ansi = at, 0, False
    while True:
        for step in _iter_shell_chars(text, state, ansi, pos):
            i = step.offset
            if state != 1 and step.text == "`":
                close, proven = _matching_close_backtick(text, i + 1)
            elif state != 1 and step.text == "$" and text.startswith("$(", i):
                close, proven = _matching_close_paren(text, i + 2, (0, False))
            elif step.active and step.char in _VALUE_WORD_END:
                return i
            else:
                state, ansi = step.state, step.ansi
                continue
            if not proven:
                return len(text)
            pos = close
            break
        else:
            return len(text)


def _past_its_close(
    text: str,
    at: int,
    name_len: int,
    product: str,
    unproven_from: "list[int]",
    read_to: "list[int]",
    is_verb: "Callable[[str], bool]",
) -> bool:
    """Whether the ``NAME=`` value starting at *at* on *text* gives positive evidence
    that a binding to *product* came from past the value: its first substitution's body
    is proven closed, *product* is named past the value word, and either the value
    word does not hold *product* or main's token scan, run on the assignment's
    own words as written, does not find it there; or the close is not proven. A value
    with no substitution is no evidence. *unproven_from* holds the first opener whose
    body ran to the end; a later opener is taken as unproven without another walk.
    *read_to* holds where the last proven value of this name ended: an assignment inside
    it runs in that substitution's subshell, binds nothing here and is not read again."""
    if at < read_to[0]:
        return False
    opener = _first_opener(text, at)
    if opener < 0:
        return False
    if 0 <= unproven_from[0] < opener:
        return True
    if text.startswith("`", opener):
        end, proven = _matching_close_backtick(text, opener + 1)
    else:
        end, proven = _matching_close_paren(text, opener + 2, (0, False))
    if not proven:
        if unproven_from[0] < 0:
            unproven_from[0] = opener
        return True
    read_to[0] = end
    first_body = text[opener:end]
    # The value word runs on past that close (``$(date)-<product>.log``): read to its end,
    # stepping over each further substitution in it with the same span reader.
    end = max(end, _value_word_end(text, at))
    # A product the value word names past its first body, with a verb word in the word
    # as well, can expand next to that verb (``"$(echo <verb>) <product>"``), so that
    # binding is not confirmed.
    word = text[at:end]
    if product in word.replace(first_body, "", 1) and any(
        is_verb(w) for w in word.translate(_VALUE_MARKS_OFF).split()
    ):
        return True
    if text.rfind(product) < end:
        return False
    assignment = text[at - name_len - 1 : end]
    return not (
        product in assignment.translate(_QUOTING_OFF)
        and _protected_name_in_substitution(_split_shell_words(assignment), 0) == product
    )


def _reader_separated_lines(text: str) -> str:
    """*text* with each newline the shared command reader ends a command on written as
    `` ; ``, the way :func:`_self_command` writes the newlines the flat walk finds."""
    from .shell_commands import read_commands  # the reader imports shell_normalizer

    out: list[str] = []
    pos = 0
    for cmd in read_commands(text, nested=False):
        if cmd.separator != "\n" or not cmd.steps:
            continue
        at = text.find("\n", cmd.steps[-1].end)
        if at < pos:
            continue
        out.append(text[pos:at] + " ; ")
        pos = at + 1
    return "".join(out) + text[pos:]
