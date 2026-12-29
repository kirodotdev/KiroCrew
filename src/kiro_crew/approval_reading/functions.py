"""Functions that only run the command they are given, such as ``q() { "$@" >/dev/null; }``.

A call of one is read as that command. The shape is narrow on purpose: a wrong
match would show a command as something else, so anything outside it is left to
the ordinary reading, which says it cannot tell.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

_GAP = r"(?:[ \t\r\n]|(?<![^ \t\r\n;])#[^\n]*\n)*"
_REDIRECT = r"(?:[ \t]*(?:&>|[12]?>)[ \t]*/dev/null|[ \t]*(?:2>&1|1?>&2))"
_DEFINITION = re.compile(
    rf"(?:function[ \t]+(?=[\w-]+[ \t]*\())?(?P<name>[A-Za-z_][\w-]*)[ \t]*\([ \t]*\)"
    rf'{_GAP}\{{[ \t\r\n]+"\$@"(?P<redirects>{_REDIRECT}*)[ \t]*(?:;[ \t\r\n]*|\n[ \t\r\n]*)\}}'
    # Piped or put in the background, the definition would be made in another shell.
    r"(?=[ \t]*(?:$|;|\n|&&))"
)
#: What may stand before a definition without making it conditional.
_BEFORE = re.compile(rf"(?:{_GAP}(?:set[ \t]+-[a-zA-Z]+(?:[ \t]+pipefail)?[ \t]*[;\n])?)*{_GAP}")
#: Commands that may change what a name means.
_REBINDS = frozenset({"eval", "source", ".", "unset", "alias", "enable", "trap", "autoload", "hash"})


@dataclass(frozen=True)
class PassThrough:
    name: str
    start: int
    end: int
    #: What the call keeps off the screen: "all", "output", "errors" or "".
    hides: str


def _hides(redirects: str) -> str:
    output = errors = False
    # Order decides where a duplicated stream ends up.
    to = {1: False, 2: False}
    for found in re.finditer(_REDIRECT, redirects):
        text = found.group().strip()
        if text.startswith("&>"):
            to = {1: True, 2: True}
        elif text == "2>&1":
            to[2] = to[1]
        elif text.endswith(">&2"):
            to[1] = to[2]
        else:
            to[2 if text.startswith("2") else 1] = True
    output, errors = to[1], to[2]
    return "all" if output and errors else "output" if output else "errors" if errors else ""


def pass_throughs(source: str, heads: Sequence[str], skip: Sequence[tuple[int, int]]) -> dict[str, PassThrough]:
    """The pass-through functions of *source*, by name.

    *heads* is the first word of every top command, *skip* holds the comment spans.
    A name counts only when each place it is written is its definition or a call
    that was read, so no other use of it can hide.
    """
    if _REBINDS & set(heads):
        return {}
    code = source
    for start, end in skip:
        code = code[:start] + " " * (end - start) + code[end:]
    found: dict[str, PassThrough] = {}
    position = 0
    while True:
        before = _BEFORE.match(source, position)
        match = _DEFINITION.match(source, before.end() if before else position)
        if not match:
            break
        name = match["name"]
        found[name] = PassThrough(name, match.start(), match.end(), _hides(match["redirects"]))
        position = match.end()
        while position < len(source) and source[position] in " \t;&":
            position += 1
    for name in list(found):
        written = len(re.findall(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", code))
        word = rf"(?<![\w.-]){re.escape(name)}(?![\w.-])"
        # zsh defines several names at once: "a b () {...}" and "function a b {...}".
        defined = (
            rf"{word}[^;\n&|(){{}}$<>`]*\([ \t]*\)|(?<![\w.-])function[ \t]+[^;\n{{(]*{word}"
        )
        # The definition's own name is one of the heads. A second definition would
        # change what a later call runs.
        if written != heads.count(name) or len(re.findall(defined, code)) != 1:
            del found[name]
    # The same commands reached past their first word.
    wrappers = "|".join(map(re.escape, ("builtin", "command", "exec", *found)))
    rebinds = "|".join(map(re.escape, sorted(_REBINDS)))
    if re.search(rf"(?<![\w.-])(?:{wrappers})[ \t]+(?:{rebinds})(?![\w.-])", code):
        return {}
    return found
