"""A refuse-only read of the submitted text: can an extglob word in it name an ssh program?

bash with extglob on (``shopt -s extglob``, ``bash -O extglob``, ksh93 by default, an rc file)
expands ``@(ss|x)h`` to ``ssh``, so a word with an extglob opener (``@( ?( *( +( !(``) can be
the ssh program however the rest of the line reads. This check runs before every other ssh
reading and only ever refuses. It does not tokenize the command and tests neither the word's
position nor any host: a word that could name an ssh-family program (``ssh scp sftp rsync``,
bare or ``.exe``, whole or as the base name after a ``/``) refuses the line.

Each modelling choice only widens what it refuses, so a spelling it does not model refuses
rather than passes:

- Views. The text is lowered, ANSI-C decoded (``$'\\x40'``), ``\\<newline>``-folded, and has
  every quote and backslash removed. No ssh-family name holds a blank, a separator,
  ``= : / ( ) $ ` { } [ ] , ~ #`` or a quote, so reading a removed quote's neighbours as syntax
  only widens. The one narrowing case is a group's ``)``: a stripped ``\\)`` or quoted ``)``
  would end the group early, so a group is read only when the text from its opener to its
  ``)`` held no quote or backslash; otherwise the rest of the word is "anything".
- Before the opener. Name characters are literal, ``?`` is one character, ``*`` anything, a
  plain ``[..]`` one character of its class. A blank or ``; & | < > ( = /`` starts the word
  (``/`` starts the base name). Any other character (``$ ` ) } { , : ~ #``) may end an
  expansion, so everything before it is "anything".
- The group. ``!(..)`` is anything. ``@( ?( +( *(`` are read alternative by alternative with
  the same glob reading; an alternative holding ``( ) $ ` { } ~ /`` or a nested opener, or an
  unclosed group, is anything.
- After the group. The same reading, another group chained the same way; a blank or
  ``; & | < > ( = : /`` ends the word, and any other character makes the rest anything.
- A word glued to an opener's word by a ``<`` / ``>`` (``s?h>ou@(t)``) is read as a program
  name with the same glob reading: the opener changes how the floor's walk cuts that word.
- A ``(`` right after an expansion (``$x(``, ``}(``, a backquote) is read as a group too: the
  expansion may supply the ``@``.

What it cannot see is an opener only spelled at run time (``printf -v``, an opener character
in a variable), the class main already does not cover for the ``s?h`` glob twin.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .shell_normalizer import _decode_shell_quoted_literals

_FAMILY = ("ssh", "scp", "sftp", "rsync")
_TARGETS = _FAMILY + tuple(verb + ".exe" for verb in _FAMILY)
_OPENER = re.compile(r"[@!?*+]\(")
_ASSEMBLED = re.compile(r"(?:\$\w+|\}|`)\(")
_QUOTES = frozenset("\"'\\")
_FOLD = re.compile(r"\\\r?\n")
_LITERAL = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-+%^@!")
_WORD_START = frozenset(" \t\r\n;&|<>(=/")
_WORD_END = frozenset(" \t\r\n;&|<>(=:/")
_GROUP_ANY = frozenset("()$`{}~/")
_QUANTIFIER = {"@": "", "?": "?", "+": "+", "*": "*"}
_BRACKET = re.compile(r"\[(!|\^)?([a-z0-9_.-]+)\]")
#: Past this many chained groups or word pieces the rest of a word is read as anything (wider),
#: which keeps the regex a fixed size whatever the input.
_GROUP_CAP = 6
_WORD_CAP = 64


def _strip(text: str) -> "tuple[str, list[int]]":
    """*text* without quotes and backslashes, and the raw index of each kept character."""
    out: "list[str]" = []
    index: "list[int]" = []
    for k, ch in enumerate(text):
        if ch not in _QUOTES:
            out.append(ch)
            index.append(k)
    return "".join(out), index


def _views(text: str) -> "list[tuple[str, str, list[int]]]":
    """``(view, form, index map)`` per distinct view: *form* is the text before its quotes and
    backslashes were removed, and the map gives each view character's place in it, so a
    group's ``)`` is proven clean against the text that view came from."""
    low = text.lower()
    seen: "dict[str, tuple[str, str, list[int]]]" = {}
    for form in (low, _decode_shell_quoted_literals(low)):
        for folded in (form, _FOLD.sub("", form)):
            view, index = _strip(folded)
            seen.setdefault(view, (view, folded, index))
    return list(seen.values())


def _clean(form: str, index: "list[int]", start: int, end: int) -> bool:
    """Whether the view span *start*..*end* (an opener to its ``)``) held no quote or
    backslash, and the opener was not escaped: only then is that ``)`` the group's end. A
    stripped ``\\)`` or quoted ``)`` would end the group early."""
    a, b = index[start], index[end]
    return not set(form[a : b + 1]) & _QUOTES and (a == 0 or form[a - 1] != "\\")


def _glob_rx(text: str) -> "str | None":
    """A regex for literal-and-glob *text*, or None when it holds a character not modelled."""
    out: "list[str]" = []
    j = 0
    while j < len(text):
        ch = text[j]
        if ch == "[":
            m = _BRACKET.match(text, j)
            if not m:
                return None
            out.append("[" + ("^" if m.group(1) else "") + re.escape(m.group(2)) + "]")
            j = m.end()
            continue
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        elif ch in _GROUP_ANY or ch == "]":
            return None
        else:
            out.append(re.escape(ch))
        j += 1
    return "".join(out)


def _prefix_rx(view: str, i: int) -> str:
    j = i - 1
    while j >= 0 and view[j] not in _WORD_START:
        if i - j > _WORD_CAP:
            return ".*"
        ch = view[j]
        if ch in _LITERAL or ch in "*?":
            j -= 1
            continue
        if ch == "]":
            k = view.rfind("[", 0, j)
            if k >= 0 and _BRACKET.fullmatch(view, k, j + 1):
                j = k - 1
                continue
        if ch == ")" and _closes_a_group_no_name_holds(view, j, i):
            return _NO_NAME
        return ".*"
    rx = _glob_rx(view[j + 1 : i])
    return ".*" if rx is None else rx


#: The prefix of an opener that no ssh-family name can have (see
#: :func:`_closes_a_group_no_name_holds`).
_NO_NAME = "(?!)"


def _closes_a_group_no_name_holds(view: str, j: int, i: int) -> bool:
    """Whether the ``)`` at *j*, in the word before the opener at *i*, closes a ``(`` that
    leaves no ssh name for that opener. An extglob group (``*(3)*(4)``): the earlier opener
    already read the whole chained word. A ``(`` after a name character or at a word start
    (``a(b)?(c)``, ``(a|b)?(c)``): quoted, it is a literal ``(`` in the name, and unquoted,
    bash refuses the word as a syntax error. A ``(`` after an expansion (``$(..)``, a
    backquote, ``}``) may hide anything, so it does not count."""
    depth = 0
    k = j
    while k >= 0 and j - k <= _WORD_CAP:
        ch = view[k]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                before = view[k - 1] if k else " "
                return before in "@!?*+" or before in _LITERAL or before in _WORD_START
        elif ch == "\n":
            return False
        k -= 1
    return False


def _glued_redirect_word_rx(view: str, i: int) -> "str | None":
    """When the opener's word at *i* starts right after a ``<`` / ``>`` glued to an earlier
    word (``s?h>ou@(t)``), a regex for that earlier word's base name; else None. The opener
    makes the line's words read differently, so that word is read as a program name too."""
    j = i - 1
    while j >= 0 and view[j] not in _WORD_START:
        if i - j > _WORD_CAP:
            return None
        j -= 1
    k = j
    while k >= 0 and view[k] in "<>&0123456789":
        k -= 1
    if j < 0 or view[j] not in "<>" or k < 0 or view[k] in _WORD_START:
        return None
    start = k
    while start >= 0 and view[start] not in _WORD_START:
        if k - start > _WORD_CAP:
            return ".*"
        start -= 1
    return _glob_rx(view[start + 1 : k + 1]) or ".*"


def _group_end(view: str, k: int) -> int:
    """The index of the ``)`` closing the ``(`` at *k*, or -1 (unclosed, or a line break)."""
    depth = 0
    for j in range(k, len(view)):
        ch = view[j]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return j
        elif ch == "\n":
            return -1
    return -1


def _group_rx(op: str, content: str) -> str:
    if op == "!" or _OPENER.search(content):
        return ".*"
    alternatives = []
    for alternative in content.split("|"):
        rx = _glob_rx(alternative)
        if rx is None:
            return ".*"
        alternatives.append(rx)
    return "(?:" + "|".join(alternatives) + ")" + _QUANTIFIER[op]


def _suffix_rx(view: str, j: int, close_clean: bool, form: str, index: "list[int]") -> str:
    out: "list[str]" = []
    n = len(view)
    groups = 0
    while j < n:
        ch = view[j]
        if ch in _WORD_END or (ch == ")" and close_clean):
            return "".join(out)
        if len(out) > _WORD_CAP:
            return "".join(out) + ".*"
        if ch in "@!?*+" and j + 1 < n and view[j + 1] == "(":
            end = _group_end(view, j + 1)
            groups += 1
            if end < 0 or groups > _GROUP_CAP or not _clean(form, index, j, end):
                return "".join(out) + ".*"
            out.append(_group_rx(ch, view[j + 2 : end]))
            j = end + 1
            continue
        if ch == "[":
            m = _BRACKET.match(view, j)
            if m:
                out.append(_glob_rx(m.group(0)) or ".")
                j = m.end()
                continue
        if ch in _LITERAL or ch in "*?":
            out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
            j += 1
            continue
        return "".join(out) + ".*"
    return "".join(out)


@lru_cache(maxsize=16384)
def _rx_can_name(rx: str) -> bool:
    pattern = re.compile(rx, re.S)
    return any(pattern.fullmatch(target) for target in _TARGETS)


def extglob_could_name_ssh_verb(text: str) -> bool:
    """True when some view of *text* holds an extglob word that could name an ssh program."""
    if "(" not in text and "\\" not in text:  # a ``(`` can only come from an ANSI-C escape
        return False
    for view, form, index in _views(text):
        for m in _OPENER.finditer(view):
            i = m.start()
            glued = _glued_redirect_word_rx(view, i)
            if glued is not None and _rx_can_name(glued):
                return True
            end = _group_end(view, i + 1)
            if end < 0 or not _clean(form, index, i, end):
                # Unclosed, or a ``)`` that may not be the group's end: the rest of the word
                # is anything.
                rx = _prefix_rx(view, i) + ".*"
            else:
                rx = (
                    _prefix_rx(view, i)
                    + _group_rx(view[i], view[i + 2 : end])
                    + _suffix_rx(view, end + 1, True, form, index)
                )
            if _rx_can_name(rx):
                return True
        for m in _ASSEMBLED.finditer(view):
            k = m.end() - 1
            end = _group_end(view, k)
            if end < 0 or not _clean(form, index, k, end):
                return True
            rx = (
                ".*"
                + _group_rx("@", view[k + 1 : end])
                + _suffix_rx(view, end + 1, False, form, index)
            )
            if _rx_can_name(rx):
                return True
    return False
