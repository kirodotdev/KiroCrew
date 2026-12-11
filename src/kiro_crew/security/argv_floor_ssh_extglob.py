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
  plain ``[..]`` one character of its class (a range only between two letters or two digits
  in order, such as ``[r-t]``; any other range is any one character). A class whose span held
  a quote or backslash, a ``[`` that starts no plain class or a stray ``]`` makes
  the rest of the word anything, and the whole word when it comes before the opener.
  Such a bracket stays open across a separator as bash's lexer keeps it in one word: inside a
  ``name[..]`` subscript read (a ``[`` right after a run of name characters that starts the
  token, ended by its matching ``]``), and after any of bash's in-word constructs (a
  backquote, ``$( ${ $[ <( >(``), past which no separator is trusted to end the word.
  A blank or ``; & | < > ( = /`` starts the word (``/`` starts the base name). Any other character (``$ ` ) } { , : ~ #``) may end an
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
in a variable), the class main already does not cover for the ``s?h`` glob twin. Out of scope
for the same reason: a subscript glob with no opener (main's glob twin), and a class whose
``[`` an expansion supplies at run time.

The reading is linear in the text: each view's ``(`` / ``)`` pairs are matched once with a
stack, quote characters and openers are counted once into prefix sums, and a word is matched
against the eight fixed names by a position-set walk over its pieces, never by a regex that
can backtrack.
"""

from __future__ import annotations

import re
from typing import Any, Tuple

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
_BLANK_OR_BREAK = frozenset(" \t\r\n;&|<>")
_BRACKET = re.compile(r"\[(!|\^)?([a-z0-9_.-]+)\]")
#: bash's in-word constructs (read_token_word's shellexp list plus the backquote): a separator
#: after one of them, once an unplain ``[`` came earlier, may not end the word.
_IN_WORD = re.compile(r"`|\$[({\[]|[<>]\(")
_TOKEN_START = frozenset(" \t\r\n;&|<>()`")


def _subscript_start(text: str, j: int) -> bool:
    """Whether the ``[`` at *j* may open bash's ``name[..]`` subscript read, inside which no
    separator ends the word: it follows a run of name characters that starts the token. Any
    character past ASCII counts as a name character (wider)."""
    k = j - 1
    while k >= 0 and (text[k].isalnum() or text[k] == "_" or ord(text[k]) > 127):
        k -= 1
    return k < j - 1 and (k < 0 or text[k] in _TOKEN_START)


#: Past this many chained groups or word pieces the rest of a word is read as anything (wider).
_GROUP_CAP = 6
_WORD_CAP = 64

#: A word is a tuple of pieces, each matched against a name by :func:`_advance`:
#: ``("L", ch)`` one literal character, ``("Q",)`` any one character, ``("S",)`` any run,
#: ``("C", chars, negated)`` one character of a class, ``("G", alternatives, quantifier)``
#: an extglob group, ``("N",)`` nothing (no ssh name can hold the word), ``("X",)`` a ``!(..)``
#: group, matched as any run.
_Piece = Tuple[Any, ...]
_Word = Tuple[_Piece, ...]
_ANY: _Word = (("S",),)
_NO_NAME: _Word = (("N",),)


class _View:
    """One view of the text and the indexes read once over it."""

    __slots__ = ("text", "form", "index", "close", "quotes", "openers", "bad", "unsure")

    def __init__(self, text: str, form: str, index: "list[int]") -> None:
        self.text = text
        self.form = form
        self.index = index
        # The ``)`` matching each ``(``, or -1 when a line break or the end comes first.
        self.close: "dict[int, int]" = {}
        stack: "list[int]" = []
        for j, ch in enumerate(text):
            if ch == "(":
                stack.append(j)
            elif ch == ")" and stack:
                self.close[stack.pop()] = j
            elif ch == "\n":
                for k in stack:
                    self.close[k] = -1
                stack.clear()
        for k in stack:
            self.close[k] = -1
        # Quote characters in *form* before each offset, and openers in *text* before each.
        self.quotes = [0]
        for ch in form:
            self.quotes.append(self.quotes[-1] + (ch in _QUOTES))
        self.openers = [0] * (len(text) + 1)
        starts = {m.start() for m in _OPENER.finditer(text)}
        for j in range(len(text)):
            self.openers[j + 1] = self.openers[j] + (j in starts)
        # ``[`` that do not start a plain class (no ``]``, a character not modelled, or a quote
        # or backslash from the ``[`` to its ``]``, which may move the ``]`` or make a ``-``
        # literal), counted before each offset; and, at each offset, whether such a ``[`` or a
        # stray ``]`` came earlier in the same word. A separator ends the word only when no
        # quote or backslash lies between that bracket and it, no ``name[`` subscript is open
        # (bash reads one to its matching ``]`` as one word: ``s[s;@(q|z)]h``), and none of
        # bash's in-word constructs (:data:`_IN_WORD`) opened after the bracket; after one the
        # word stays unsure to the end of the text.
        self.bad = [0] * (len(text) + 1)
        self.unsure = [False] * (len(text) + 1)
        since = -1
        sticky = False
        depth = 0
        j = 0
        while j < len(text):
            ch = text[j]
            self.unsure[j] = since >= 0
            self.bad[j + 1] = self.bad[j]
            if since >= 0 and _IN_WORD.match(text, j):
                sticky = True
            elif ch in _BLANK_OR_BREAK and since >= 0 and not sticky and not depth:
                if self._plain(since, j):
                    since = -1
            elif ch == "[":
                m = _BRACKET.match(text, j)
                if m and self._plain(j, m.end() - 1):
                    for k in range(j + 1, m.end()):
                        self.unsure[k] = since >= 0
                        self.bad[k + 1] = self.bad[k]
                    j = m.end()
                    continue
                self.bad[j + 1] += 1
                since = j if since < 0 else since
                if depth or _subscript_start(text, j):
                    depth += 1
            elif ch == "]":
                if since < 0:
                    since = j
                elif depth:
                    depth -= 1
            j += 1
        self.unsure[len(text)] = since >= 0

    def _plain(self, start: int, end: int) -> bool:
        """Whether the form span of *start*..*end* holds no quote or backslash."""
        a, b = self.index[start], self.index[end]
        return self.quotes[b + 1] == self.quotes[a]

    def bad_between(self, start: int, end: int) -> bool:
        """Whether a ``[`` that starts no plain class lies in *start*..*end*."""
        return self.bad[end] - self.bad[start] > 0

    def group_end(self, k: int) -> int:
        return self.close.get(k, -1)

    def clean(self, start: int, end: int) -> bool:
        """Whether the span *start*..*end* (an opener to its ``)``) held no quote or
        backslash or ``[`` that starts no plain class, and the opener was not escaped: only
        then is that ``)`` the group's end. A stripped ``\\)`` or quoted ``)`` would end the
        group early, and a ``)`` inside a class (``@(h|[|)a)``) is a class member."""
        a, b = self.index[start], self.index[end]
        if self.bad_between(start, end):
            return False
        return self.quotes[b + 1] == self.quotes[a] and (a == 0 or self.form[a - 1] != "\\")

    def nested(self, start: int, end: int) -> bool:
        """Whether an opener starts strictly inside the group *start*..*end*."""
        return self.openers[end] - self.openers[start + 1] > 0


def _strip(text: str) -> "tuple[str, list[int]]":
    """*text* without quotes and backslashes, and the raw index of each kept character."""
    out: "list[str]" = []
    index: "list[int]" = []
    for k, ch in enumerate(text):
        if ch not in _QUOTES:
            out.append(ch)
            index.append(k)
    return "".join(out), index


def _views(text: str) -> "list[_View]":
    """One :class:`_View` per distinct view: lowered, ANSI-C decoded, line continuations
    folded, each with quotes and backslashes removed and an index back into its own form."""
    low = text.lower()
    seen: "dict[str, _View]" = {}
    for form in (low, _decode_shell_quoted_literals(low)):
        for folded in (form, _FOLD.sub("", form)):
            view, index = _strip(folded)
            if view not in seen:
                seen[view] = _View(view, folded, index)
    return list(seen.values())


def _class_chars(body: str, negated: bool) -> "frozenset[str] | None":
    """The name characters a bracket class body can match (*negated* False) or surely
    excludes (*negated* True). A range is read only between two letters or two digits in
    order (``r-t``, ``0-9``); any other range, whose meaning hangs on the locale, gives None,
    read as any one character.

    The view is lowered, so each lower-case letter of *body* may have been upper case: a
    plain class takes the union over those spellings, lowered (``[T-z]`` names every
    lower-case letter); a negated class keeps only what every spelling excludes (``[!S]``
    excludes no lower-case letter)."""
    chars: "set[str]" = set()
    j = 0
    while j < len(body):
        first = body[j]
        if j + 2 < len(body) and body[j + 1] == "-":
            last = body[j + 2]
            pair = first + last
            if not (pair.isascii() and (pair.isalpha() or pair.isdigit()) and first <= last):
                return None
            spellings = [
                frozenset(chr(c) for c in range(ord(low), ord(high) + 1))
                for low in {first, first.upper()}
                for high in {last, last.upper()}
            ]
            j += 3
        else:
            spellings = [frozenset({first}), frozenset({first.upper()})]
            j += 1
        if negated:
            chars |= frozenset.intersection(*spellings)
        else:
            chars.update(c.lower() for spelling in spellings for c in spelling)
    return frozenset(chars)


def _glob_word(text: str) -> "_Word | None":
    """The pieces of literal-and-glob *text*, or None when it holds a character not modelled."""
    out: "list[_Piece]" = []
    j = 0
    while j < len(text):
        ch = text[j]
        if ch == "[":
            m = _BRACKET.match(text, j)
            if not m:
                return None
            negated = bool(m.group(1))
            chars = _class_chars(m.group(2), negated)
            out.append(("Q",) if chars is None else ("C", chars, negated))
            j = m.end()
            continue
        if ch == "*":
            out.append(("S",))
        elif ch == "?":
            out.append(("Q",))
        elif ch in _GROUP_ANY or ch == "]":
            return None
        else:
            out.append(("L", ch))
        j += 1
    return tuple(out)


def _prefix(view: _View, i: int) -> "_Word":
    text = view.text
    j = i - 1
    while j >= 0 and text[j] not in _WORD_START:
        if i - j > _WORD_CAP:
            return _ANY
        ch = text[j]
        if ch in _LITERAL or ch in "*?":
            j -= 1
            continue
        if ch == "]":
            k = text.rfind("[", max(0, j - _WORD_CAP), j)
            if k >= 0 and _BRACKET.fullmatch(text, k, j + 1):
                j = k - 1
                continue
        if ch == ")" and _closes_a_group_no_name_holds(text, j):
            return _NO_NAME
        return _ANY
    word = _glob_word(text[j + 1 : i])
    return _ANY if word is None else word


def _closes_a_group_no_name_holds(text: str, j: int) -> bool:
    """Whether the ``)`` at *j*, in the word before an opener, closes a ``(`` that leaves no
    ssh name for that opener. An extglob group (``*(3)*(4)``): the earlier opener already read
    the whole chained word. A ``(`` after a name character or at a word start (``a(b)?(c)``,
    ``(a|b)?(c)``): quoted, it is a literal ``(`` in the name, and unquoted, bash refuses the
    word as a syntax error. A ``(`` after an expansion (``$(..)``, a backquote, ``}``) may
    hide anything, so it does not count."""
    depth = 0
    k = j
    while k >= 0 and j - k <= _WORD_CAP:
        ch = text[k]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                before = text[k - 1] if k else " "
                return before in "@!?*+" or before in _LITERAL or before in _WORD_START
        elif ch == "\n":
            return False
        k -= 1
    return False


def _glued_redirect_word(view: _View, i: int) -> "_Word | None":
    """When the opener's word at *i* starts right after a ``<`` / ``>`` glued to an earlier
    word (``s?h>ou@(t)``), that earlier word's base name; else None. The opener makes the
    line's words read differently, so that word is read as a program name too."""
    text = view.text
    j = i - 1
    while j >= 0 and text[j] not in _WORD_START:
        if i - j > _WORD_CAP:
            return None
        j -= 1
    k = j
    while k >= 0 and text[k] in "<>&0123456789":
        k -= 1
    if j < 0 or text[j] not in "<>" or k < 0 or text[k] in _WORD_START:
        return None
    start = k
    while start >= 0 and text[start] not in _WORD_START:
        if k - start > _WORD_CAP:
            return _ANY
        start -= 1
    if view.bad_between(start + 1, k + 1):
        return _ANY
    return _glob_word(text[start + 1 : k + 1]) or _ANY


def _group(view: _View, op: str, start: int, end: int) -> "_Word":
    """The group whose opener is at *start* and whose ``)`` is at *end*."""
    if op == "!":
        return (("X",),)
    if view.nested(start, end) or view.bad_between(start, end):
        return _ANY
    alternatives = []
    for alternative in view.text[start + 2 : end].split("|"):
        word = _glob_word(alternative)
        if word is None:
            return _ANY
        alternatives.append(word)
    return (("G", tuple(alternatives), "" if op == "@" else op),)


def _suffix(view: _View, j: int, close_clean: bool) -> "_Word":
    text = view.text
    out: "list[_Piece]" = []
    n = len(text)
    groups = 0
    while j < n:
        ch = text[j]
        if ch in _WORD_END or (ch == ")" and close_clean):
            return tuple(out)
        if len(out) > _WORD_CAP:
            return tuple(out) + _ANY
        if ch in "@!?*+" and j + 1 < n and text[j + 1] == "(":
            end = view.group_end(j + 1)
            groups += 1
            if end < 0 or groups > _GROUP_CAP or not view.clean(j, end):
                return tuple(out) + _ANY
            out.extend(_group(view, ch, j, end))
            j = end + 1
            continue
        if ch == "[" and not view.bad_between(j, j + 1):
            m = _BRACKET.match(text, j)
            if m:
                out.extend(_glob_word(m.group(0)) or (("Q",),))
                j = m.end()
                continue
        if ch in _LITERAL or ch in "*?":
            out.append(("S",) if ch == "*" else ("Q",) if ch == "?" else ("L", ch))
            j += 1
            continue
        return tuple(out) + _ANY
    return tuple(out)


def _advance(word: "_Word", name: str, at: "frozenset[int]") -> "frozenset[int]":
    """The positions in *name* reachable after matching *word* from the positions *at*.
    Each piece maps a set of at most ``len(name) + 1`` positions to another, so the walk is
    linear in the word's pieces and never backtracks."""
    n = len(name)
    cur = at
    for piece in word:
        if not cur:
            return cur
        kind = piece[0]
        if kind == "L":
            cur = frozenset(p + 1 for p in cur if p < n and name[p] == piece[1])
        elif kind == "Q":
            cur = frozenset(p + 1 for p in cur if p < n)
        elif kind == "C":
            cur = frozenset(p + 1 for p in cur if p < n and (name[p] in piece[1]) != piece[2])
        elif kind in "SX":
            cur = frozenset(range(min(cur), n + 1))
        elif kind == "N":
            return frozenset()
        else:
            alternatives, quantifier = piece[1], piece[2]

            def once(start: "frozenset[int]") -> "frozenset[int]":
                return frozenset().union(*(_advance(alt, name, start) for alt in alternatives))

            if quantifier == "":
                cur = once(cur)
            elif quantifier == "?":
                cur = cur | once(cur)
            else:
                reached = once(cur)
                frontier = reached
                while frontier:
                    frontier = once(frontier) - reached
                    reached = reached | frontier
                cur = reached | cur if quantifier == "*" else reached
    return cur


def _can_name(word: "_Word") -> bool:
    # Bash 5.2 matches a word whose name ends at a ``*`` and whose next element is a ``!(..)``
    # group, whatever follows the group (``ssh*!(x)q`` names ssh): after a run, the rest of the
    # word from a ``!(..)`` group is read as anything.
    run = False
    for k, piece in enumerate(word):
        if piece[0] == "X" and run:
            word = word[:k] + _ANY
            break
        run = run or piece[0] == "S"
    start = frozenset((0,))
    return any(len(name) in _advance(word, name, start) for name in _TARGETS)


def extglob_could_name_ssh_verb(text: str) -> bool:
    """True when some view of *text* holds an extglob word that could name an ssh program."""
    if "(" not in text and "\\" not in text:  # a ``(`` can only come from an ANSI-C escape
        return False
    for view in _views(text):
        for m in _OPENER.finditer(view.text):
            i = m.start()
            if view.unsure[i]:
                # A ``[`` or ``]`` earlier in the word that is no plain class: the opener may
                # sit inside a class, so the whole word is anything.
                return True
            glued = _glued_redirect_word(view, i)
            if glued is not None and _can_name(glued):
                return True
            end = view.group_end(i + 1)
            if end < 0 or not view.clean(i, end):
                # Unclosed, or a ``)`` that may not be the group's end: the rest of the word
                # is anything.
                word = _prefix(view, i) + _ANY
            else:
                word = (
                    _prefix(view, i)
                    + _group(view, view.text[i], i, end)
                    + _suffix(view, end + 1, True)
                )
            if _can_name(word):
                return True
        for m in _ASSEMBLED.finditer(view.text):
            k = m.end() - 1
            end = view.group_end(k)
            if end < 0 or not view.clean(k, end):
                return True
            word = _ANY + _group(view, "@", k - 1, end) + _suffix(view, end + 1, False)
            if _can_name(word):
                return True
    return False
