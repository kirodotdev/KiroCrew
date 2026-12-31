"""The names one shell line gives to a command, for :mod:`.soft_confirm`.

An agent often names its command once and uses the name after that, to log each call
or to write a region once::

    run() { echo "+ $*"; "$@"; }; run aws s3 rb s3://bucket
    A="aws --region us-west-2"; $A s3 rb s3://bucket

Read one command at a time, no command there holds both the program and its verb.
:class:`LineNames` keeps the functions and the plain variables the line itself sets,
and gives back the words the shell may run where it uses them. It does not follow
which branch, call or subshell sets a name: a name keeps every value the line gave it
so far, and a command that uses it is read as typed and once with each. So a value adds
a reading and never takes one away. It evaluates nothing: a value the text does not hold
(``$(...)``, the environment, a sourced file) stays as written.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import chain, product
from typing import Any

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_ASSIGN_RE = re.compile(rf"\A({_NAME})=(.*)\Z", re.DOTALL)
#: A word that is one variable: ``$A``, ``${A}``, ``"$A"``, ``"${A[@]}"``.
_USE_RE = re.compile(rf'\A("?)\$(?:({_NAME})|\{{({_NAME})(\[[@*]\])?\}})\1\Z')
#: An argument of the function: ``$1``, ``${1}``, ``$@``, ``$*``.
_ARGUMENT_RE = re.compile(r"\$(?:([1-9@*])|\{([1-9@*])\})")
#: All arguments as one word (``bash -c "$*"``), kept quoted until they are known.
_JOINED = ('"$*"', '"${*}"')
_FUNCTION_NAME_RE = re.compile(r"\A[^\s$=\"'`\\(){}]+\Z")
#: A program written as itself: no path, name, quote or assignment.
_PLAIN_RE = re.compile(r"\A(?:[a-z][a-z0-9_-]*|\[\[?|:)\Z")
_SETTERS = frozenset({"export", "local", "readonly", "declare", "typeset"})
#: Shell words a command may follow with no separator between them.
_LEADS = frozenset({"{", "then", "do", "else", "if", "elif", "while", "until", "!"})
#: Characters one read may put in place of names, so a line of names stays linear.
_MAX_CHARS = 400_000
#: Functions of the line that may call one another, one inside the other.
_MAX_CALLS = 32


def _size(words: list[str]) -> int:
    return sum(len(word) + 1 for word in words)


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return [text]


@dataclass(frozen=True)
class _Value:
    """What a name holds, or what one word of a command stands for."""

    words: tuple[str, ...]
    size: int = 0
    is_list: bool = False
    held: bool = False


class LineNames:
    """The functions and variables of one line, fed its commands in order."""

    def __init__(self, may_hit: Callable[[str], bool], parent: LineNames | None = None) -> None:
        #: Whether a program may be, or may start, a command of the catalog.
        self._may_hit = may_hit
        #: Each name's values, the latest last.
        self._values: dict[str, dict[_Value, None]] = {}
        #: Per function, its body in order: how far a ``shift`` moves, a command that
        #: uses an argument or a name, or a name set from an argument.
        self._functions: dict[str, list[int | list[str] | tuple[str, _Value]]] = {}
        self._open = ""
        self._depth = 0
        #: The list being read, and where its words start.
        self._array = ""
        self._array_at = 0
        self._running: list[str] = []
        #: One budget for a line and every payload in it.
        self._left: list[int] = parent._left if parent else [_MAX_CHARS]

    def payload(self) -> LineNames:
        """The names of a shell payload in this line, on the line's budget."""
        return LineNames(self._may_hit, self)

    def _spend(self, size: int) -> bool:
        if size > self._left[0]:
            return False  # a later, shorter use still fits
        self._left[0] -= size
        return True

    def words(self, cmd: Any) -> Iterable[list[str]]:
        """The unquoted words *cmd* may run, one list per reading."""
        raws = [word.raw for word in cmd.argv]
        if raws[:1] == ["function"] and len(raws) > 1:
            self._begin(raws[1])
            raws = raws[2:]
        elif len(raws) == 1 and cmd.separator == "(" and _FUNCTION_NAME_RE.match(raws[0]):
            self._begin(raws[0])
            return []
        if self._array:
            name, self._array = self._array, ""
            if cmd.steps and cmd.steps[0].start == self._array_at:
                self._keep(name, self._readings(raws), is_list=True)
                return []  # a list is kept, not run
            # A command in a quoted word of the list comes before the list's own words.
            self._array = name if cmd.separator == ")" else ""
        if self._open and raws:
            self._read_body(raws)
        pending = self._array
        self._assign(raws, cmd.separator)
        if self._array and not pending and cmd.steps:
            self._array_at = cmd.steps[-1].end + 1
        return self._readings(raws, runs=True)

    def runs(self, name: str, args: list[str]) -> Iterator[list[str]]:
        """The commands a call of the line's function *name* with *args* may run."""
        steps = self._functions.get(name, [])
        if name in self._running or len(self._running) >= _MAX_CALLS:
            return
        self._running.append(name)
        at = 0
        for step in steps:
            read = _size(step) if isinstance(step, list) else 1
            if not self._spend(read + len(args)):
                break
            if isinstance(step, int):  # a ``shift`` past the last argument moves nothing
                at += step if at + step <= len(args) else 0
            elif isinstance(step, tuple):
                bound = self._bound(list(step[1].words), args[at:])
                self._keep(step[0], [bound] if bound else [], step[1].is_list)
            else:
                for words in self._readings(step, runs=True):
                    bound = self._bound(words, args[at:])
                    if bound is not None:
                        yield bound
        self._running.pop()

    def _begin(self, name: str) -> None:
        self._open, self._depth = name.lower(), 0
        self._functions[self._open] = []

    def _read_body(self, raws: list[str]) -> None:
        self._depth += (raws[0] == "{") - (raws[0] == "}")
        if raws[0] == "{":
            raws = raws[1:]
        if self._depth <= 0:
            self._open = ""
        elif raws[:1] == ["shift"]:
            count = (raws[1].lstrip("0") or "0") if raws[1:] else "1"
            # Six digits are more arguments than any call has.
            self._functions[self._open].append(int(count[:6]) if count.isdecimal() else 1)
        elif any(_ARGUMENT_RE.search(raw) or _USE_RE.match(raw) for raw in raws):
            self._functions[self._open].append(raws)

    def _keep(self, name: str, readings: Iterable[list[str]], is_list: bool = False) -> None:
        """Add *readings*, the latest first, to what *name* may hold."""
        made = list(readings)  # they may read *name* itself
        held = self._values.setdefault(name, {})
        for words in reversed(made):
            value = _Value(tuple(words), _size(words), is_list, held=True)
            held.pop(value, None)
            held[value] = None
            if self._open and not self._running and any(map(_ARGUMENT_RE.search, words)):
                self._functions[self._open].append((name, value))

    def _assign(self, raws: list[str], separator: str) -> None:
        while raws and raws[0] in _LEADS:
            raws = raws[1:]
        if raws[:1] == ["for"] and raws[2:3] == ["in"]:
            for raw in raws[3:]:
                self._keep(raws[1], [" ".join(w).split() for w in self._readings([raw])])
            return
        if raws[:1] == ["unset"]:
            for raw in raws[1:]:
                self._keep(raw, [[]])
            return
        pairs = raws[1:] if raws and raws[0] in _SETTERS else raws
        found = [_ASSIGN_RE.match(raw) for raw in pairs]
        if pairs is raws and not all(found):
            return  # ``A=x cmd``: the value is the command's own
        for at, match in enumerate(found):
            if match is None:
                continue
            name, value = match.group(1), match.group(2)
            if at == len(found) - 1 and separator in ("(", "`"):
                if not value and separator == "(":
                    self._array = name  # ``A=(aws --region x)``: its words come next
            elif "`" not in value and "$(" not in value:
                self._keep(name, self._readings(" ".join(_split(value)).split()))

    def _readings(self, raws: list[str], runs: bool = False) -> Iterator[list[str]]:
        """*raws* unquoted, with each value of the variables among them, the latest first.

        A command that *runs* is read as typed first, and with each name as typed: a
        branch may leave the name unset. One reading is enough when no reading of its
        program makes a hit.
        """
        choices = [self._choices(raw) for raw in raws]
        named = [at for at, held in enumerate(choices) if held[0].held] if runs else []
        typed = [_Value(tuple(_typed(raw))) for raw in raws] if named else []
        if named:
            words = [word for value in typed for word in value.words]
            yield words
            if self._is_plain(raws, words):
                return
        latest = [held[0] for held in choices]
        without = ([*latest[:at], typed[at], *latest[at + 1 :]] for at in named)
        made = 0
        for choice in chain(without if len(named) > 1 else (), product(*choices)):
            # The words as typed are free once, and what stands for a name never is.
            if not self._spend(sum(value.size for value in choice) + (_size(raws) if made else 0)):
                break
            words = [word for raw, value in zip(raws, choice) for word in _written(raw, value)]
            yield words
            made += 1
            if runs and self._is_plain(raws, words):
                break
        if not made:
            yield [word for raw in raws for word in _typed(raw)]

    def _is_plain(self, raws: list[str], words: list[str]) -> bool:
        lead = next((raw for raw in raws if raw not in _LEADS), "")
        if not _PLAIN_RE.match(lead) or lead not in words[: len(raws)]:
            return False
        return lead not in self._functions and not self._may_hit(lead)

    def _choices(self, raw: str) -> list[_Value]:
        use = None if raw in _JOINED else _USE_RE.match(raw)
        held = self._values.get(use.group(2) or use.group(3)) if use else None
        if not held or not self._spend(len(held)):
            return [_Value(tuple(_typed(raw)))]
        return list(reversed(held))  # joined and copied once the reading is paid for

    def _bound(self, words: list[str], given: list[str]) -> list[str] | None:
        """*words* of a function's body with the arguments *given* in their place, or
        None when they are too long to write out."""
        whole = _size(given)

        def value(which: str) -> str:
            if which in "@*":
                return " ".join(given)
            return given[int(which) - 1] if int(which) <= len(given) else ""

        uses = [m.group(1) or m.group(2) for word in words for m in _ARGUMENT_RE.finditer(word)]
        size = sum(whole if use in "@*" else len(value(use)) for use in uses)
        if not self._spend(_size(words) + size):
            return None
        made: list[str] = []
        for word in words:
            if word in _JOINED:
                made.append(" ".join(given))
            elif word in ("$@", "$*", "${@}", "${*}"):
                made.extend(given)
            else:
                made.append(_ARGUMENT_RE.sub(lambda m: value(m.group(1) or m.group(2)), word))
        return made


def _typed(raw: str) -> list[str]:
    """*raw* unquoted, as one word."""
    if raw in _JOINED:
        return [raw]
    parts = _split(raw)
    return parts if len(parts) == 1 else [raw]


def _written(raw: str, value: _Value) -> tuple[str, ...]:
    """The words *raw* becomes when the name in it holds *value*."""
    use = _USE_RE.match(raw)
    if use is None or not value.held or use.group(4):
        return value.words
    # ``$A`` of a list is its first word.
    words = value.words[:1] if value.is_list else value.words
    return (" ".join(words),) if use.group(1) else words
