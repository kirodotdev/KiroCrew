"""The names that a shell line gives a value itself, filled in where the line uses them.

``U=http://localhost:3000; curl $U/a`` asks this machine, and ``curl $U/a`` alone can send
anything. So a name counts as its value only where the shell is sure to have it: one plain value,
given once in the whole line, by a command that ran before the use and in the same shell. A name
that ``read``, ``printf -v``, ``NAME+=`` or a file it loads can write too stays as it is. The name
of a loop counts as all the values that the loops of the line give it.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from typing import NamedTuple

from kiro_crew.security import shell_commands as _shell_commands

_SUBST = _shell_commands.SUBST
#: A name and its value, in quotes or not, with nothing in it that the shell fills in, but for the
#: folder of the person at its start (``$HOME/app``).
_PLAIN = re.compile(
    rf"([A-Za-z_]\w{{0,40}})=(?:\"((?:\$HOME(?=[\"/]))?[^\"$`\\\n{_SUBST}]{{0,200}})\""
    rf"|'([^'\"$`\\\n]{{0,200}})'|((?:\$HOME(?=[\s/]|\Z))?[^\s\"'$`\\{_SUBST}]{{0,200}}))"
)
_WRITES = re.compile(r"[\"']?([A-Za-z_]\w*)(?:\[[^\]]*\])?\+?=")
_LOOP_VALUE = re.compile(r"[\w./@:,+{}-]{1,200}")
_USE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})")
#: A write outside a word of its own: ``${N:=x}``, and in a sum (``((n=1))``, ``$((n++))``).
_WRITES_IF_EMPTY = re.compile(r"\$\{([A-Za-z_]\w*):?=")
_WRITES_IN_A_SUM = re.compile(
    r"(?<![\w$])([A-Za-z_]\w*)\s*(?:(?:[-+*/%&|^]|<<|>>)?=(?!=)|\+\+|--)|(?:\+\+|--)([A-Za-z_]\w*)"
)
#: What the shell would read as its own where the use stands in no quotes.
_BREAKS = re.compile(r"[;&|()<>#'!]")
_NAME = re.compile(r"[A-Za-z_]\w*")

_SETS = frozenset("declare export local readonly typeset".split())
#: Commands that write the names they are given, and those that run text or a file, which can
#: write any.
_WRITERS = frozenset("coproc getopts let mapfile read readarray unset vared wait".split())
_RUNS_TEXT = frozenset(". eval source trap".split())
_BEFORE = frozenset("! { builtin command do elif else if then time until while".split())
_HEADS = frozenset("case elif for if select until while".split())
#: Most names and most text, so that a long line stays cheap.
_MAX_NAMES, _MAX_CHARS = 50, 200_000


class _Frame(NamedTuple):
    """What was so where a group opened (``(``, ``{``, ``then``), to go back to at its end."""

    kind: str
    known: dict[str, str]
    given: set[str]
    perhaps: set[str]
    before: str


def filled(text: str, sure: bool = True) -> str:
    """*text* with each name replaced by the plain value that the line gives it, and by all of
    them for a loop (``react,vue``). Without *sure*, also where it may have another one: for a
    reader that looks for what a name can stand for."""
    if "$" not in text or "=" not in text and " in " not in text:
        return text
    commands = _shell_commands.read_commands(text, heredocs=True)
    once = _given_once(text, commands) if sure else None
    if once == {}:
        return text
    out: list[str] = []
    done = size = 0
    for start, end, value in sorted(_Walk(text, once).uses(commands)):
        out += (text[done:start], value)
        done = end
        size += len(value)
        if size > _MAX_CHARS:
            break
    return "".join([*out, text[done:]])


def _given_once(text: str, commands: "list[_shell_commands.ShellCommand]") -> dict[str, list[str]]:
    """The names with one write in the line, or with only loops that give them plain values, which
    come with it. None when the line can write names that do not show."""
    writes: Counter[str] = Counter(_WRITES_IF_EMPTY.findall(text))
    loops: dict[str, list[list[str]]] = {}
    seen = set()
    for cmd in commands:
        argv = cmd.argv
        words = [word.raw for word in argv]
        for word, raw in zip(argv, words):
            if m := _WRITES.match(raw):
                writes[m[1]] += 1
                seen.add(word.start + m.start(1))
        at = next(
            (i for i, w in enumerate(words) if w not in _BEFORE and not _WRITES.match(w)),
            len(words),
        )
        name = "".join(words[at : at + 1]).strip("\"'\\")
        options = [w for w in words[at + 1 :] if w[:1] == "-"]
        if name in _RUNS_TEXT or name in _SETS and _sets_any(words[at + 1 :], cmd.separator):
            return {}
        if name in ("for", "select"):
            writes.update(words[at + 1 : at + 2])
            if name == "for" and _is_a_list(words[at:]):
                loops.setdefault(words[at + 1], []).append(words[at + 3 :])
        elif name in _WRITERS or name in ("print", "printf") and any("v" in w for w in options):
            writes.update(_NAME.findall(" ".join(w.removeprefix("-v") for w in words[at + 1 :])))
    if "((" in text or "$[" in text:
        for m in _WRITES_IN_A_SUM.finditer(text):
            if m.start() not in seen:
                writes[m[1] or m[2]] += 1
    once: dict[str, list[str]] = {}
    for name, count in writes.items():
        lists = loops.get(name, [])
        if count in (1, len(lists)):
            once[name] = list(dict.fromkeys(value for values in lists for value in values))
    return once


def _sets_any(words: list[str], separator: str) -> bool:
    """Whether ``export`` or ``declare`` writes names that do not show: by another name
    (``declare -n``), or those of an answer (``export $(cat .env)``)."""
    answers = separator == "`" and "=" not in "".join(words[-1:])
    return answers or any(re.match(r"\"?\$|-\w*n", w) for w in words)


def _is_a_list(words: list[str]) -> bool:
    """``for x in a b``, with the values written out."""
    return words[2:3] == ["in"] and bool(words[3:]) and all(map(_LOOP_VALUE.fullmatch, words[3:]))


class _Walk:
    """One pass over the commands of a line, with the names that have a value at each of them."""

    def __init__(self, text: str, once: "dict[str, list[str]] | None") -> None:
        self.text = text
        #: The names it may fill in (:func:`_given_once`); ``None`` for any that had a value before.
        self.once = once
        self.known: dict[str, str] = {}
        #: Those given in this list (``a && b``), and those given only if what stood before ran.
        self.given: set[str] = set()
        self.perhaps: set[str] = set()
        self.before = ";"
        self.frames: list[_Frame] = []
        self.loop: "tuple[str, str] | None" = None

    def uses(self, commands: "list[_shell_commands.ShellCommand]") -> "list[tuple[int, int, str]]":
        """Where a name is used that has a value there."""
        found, inner = [], []
        for cmd, stands in zip(commands, _inner(self.text, commands)):
            if stands:
                # Read with the names of the command it stands in, and gives it none. The text of
                # a ``<<`` is filled in by a command that came before the ones listed here.
                inner += [cmd] if stands == "quote" else []
                continue
            words = [word.raw for word in cmd.argv]
            head = words[0] if words else ""
            words = self._groups(words)
            for one in (*inner, cmd):
                found += self._here(one)
            inner = []
            if words:
                self._gives(words, cmd.separator)
            self._ends_with(cmd, head)
        return found

    def _here(self, cmd: "_shell_commands.ShellCommand") -> "list[tuple[int, int, str]]":
        if not self.known:
            return []
        found = []
        for step in cmd.steps:
            if step.text != "$" or step.state == 1:
                continue
            m = _USE.match(self.text, step.start)
            value = self.known.get(m[1] or m[2]) if m else None
            if m is None or value is None:
                continue
            quoted = self.text[m.start() - 1 : m.start()] == '"' == self.text[m.end() : m.end() + 1]
            if quoted or not _BREAKS.search(value):
                found.append((m.start(), m.end(), value))
        return found

    def _open(self, kind: str) -> None:
        self.frames.append(
            _Frame(kind, dict(self.known), set(self.given), set(self.perhaps), self.before)
        )
        self.given, self.perhaps, self.before = set(), set(), ";"

    def _close(self) -> None:
        if self.once is None:
            self.frames = self.frames[:-1]
        elif self.frames:
            _, self.known, self.given, self.perhaps, self.before = self.frames.pop()
        else:
            self.known = {}  # a group that was not seen to open

    def _groups(self, words: list[str]) -> list[str]:
        """*words* without what opens or ends a group before its first command."""
        if words[:1] == ["function"] and "{" in words:
            words = words[words.index("{") :]
        while words and words[0] in ("{", "then", "do", "else"):
            if words[0] == "else":
                self._close()
            self._open(words[0])
            if words[0] == "do" and self.loop:
                self._set(*self.loop)
                self.loop = None
            words = words[1:]
        if words[:1] == ["case"]:
            self._open("case")
        elif words and words[0] in ("elif", "fi", "done", "esac", "}"):
            self._close()
            return [] if words[0] != "elif" else words
        return words

    def _set(self, name: str, value: str) -> None:
        if (self.once is None or name in self.once) and len(self.known) < _MAX_NAMES:
            self.known[name] = value
            self.given.add(name)

    def _gives(self, words: list[str], separator: str) -> None:
        words = [_USE.sub(lambda m: self.known.get(m[1] or m[2], m[0]), w) for w in words]
        if words[0] == "for":
            plain = _is_a_list(words) and separator in (";", "\n")
            values = (self.once or {}).get(words[1], []) or words[3:] if plain else []
            self.loop = (words[1], ",".join(values)) if values else None
            return
        if words[0] in _SETS:
            words = words[1:]
        plains = [_PLAIN.fullmatch(w) for w in words]
        if self.once is not None:
            # An argument of ``echo $(x) U=a``, a part of a pipe, a job, or a branch of a ``case``.
            elsewhere = self.before in (")", "|", "||") or separator in ("|", "&", "(", "`")
            if elsewhere or None in plains or self.frames and self.frames[-1].kind == "case":
                return
        for m in plains:
            if m is not None:
                self._set(m[1], m[2] or m[3] or m[4] or "")
                if self.before == "&&":
                    self.perhaps.add(m[1])

    def _forget(self, names: set[str]) -> None:
        if self.once is not None:
            for name in names:
                self.known.pop(name, None)

    def _ends_with(self, cmd: "_shell_commands.ShellCommand", head: str) -> None:
        sign, kind = cmd.separator, self.frames[-1].kind if self.frames else ""
        if sign == "(" or sign == "`" and kind != "`":
            self._open(sign)
        elif sign == ")" and kind == "case":
            self.before = ";"
        elif sign in (")", "`"):
            self._close()
            self.before = ")"
        elif not cmd.steps and self.before in ("&&", "||", "|") and sign in ("\n", "&"):
            pass  # a line break after the sign, or ``|&``
        elif sign in ("&&", "||", "|"):
            if sign == "||":
                self._forget(self.perhaps)
            self.before = sign
        else:
            if sign == "&":
                self._forget(self.given)
            elif head not in _HEADS:
                self._forget(self.perhaps)
            if sign == "&" or head not in _HEADS:
                self.given, self.perhaps = set(), set()
            self.before = ";"


def _inner(text: str, commands: "list[_shell_commands.ShellCommand]") -> list[str]:
    """Which commands stand in another one: in a ``"$(…)"`` (``quote``), which is listed before its
    own, or in the text of a ``<<``. One with no words has no place, so the signs between two
    commands say where it is."""
    starts = [cmd.steps[0].start if cmd.steps else None for cmd in commands]
    bodies = sorted((doc.start, doc.end) for cmd in commands for doc in cmd.heredocs)
    inner, outer = [""] * len(commands), [len(text)] * len(commands)
    low = len(text)
    for i in range(len(commands) - 1, -1, -1):
        outer[i] = low  # where the next one starts that stands in no other
        start = starts[i]
        if start is not None:
            body = bisect_right(bodies, (start, len(text))) - 1
            in_text = body >= 0 and start < bodies[body][1]
            inner[i] = "text" if in_text else "quote" if start > low else ""
            low = low if inner[i] else start
    gap = _signs(text[:low])
    for i, cmd in enumerate(commands):
        if starts[i] is not None:
            if not inner[i]:
                gap = _signs(text[cmd.steps[-1].end : outer[i]])[len(cmd.separator) :]
        elif cmd.separator and gap.startswith(cmd.separator):
            gap = gap[len(cmd.separator) :]
        else:
            inner[i] = "quote" if i < len(commands) - 1 else ""
    return inner


def _signs(gap: str) -> str:
    """What stands between two commands, without blanks and comments."""
    return re.sub(r"[ \t]+|#[^\n]*", "", gap)
