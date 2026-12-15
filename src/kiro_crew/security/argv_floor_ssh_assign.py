"""The same-line variable-assignment reader of the ssh and git/tar self-target floors.

Split out of ``argv_floor_ssh`` to keep that file under the 2,000-line cap. This module
holds the one definition of a shell variable name and of the literal value the floors
read, the resolver that substitutes ``$name`` / ``${name}`` from same-line assignments
(case-exact when the caller passes the submitted-case text, lowered otherwise), and the
line check the exact-case reading uses. A change to how a variable name or its value is
read goes here.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads only the standard
library and the gate call's substitution budget (:mod:`kiro_crew.security.call_views`);
``argv_floor_ssh`` re-exports these names, so every caller keeps importing them from there.
"""

from __future__ import annotations

import re

from .call_views import substitution_budget

# Same-line literal shell assignments.  bash substitutes ``$a`` /
# ``${a}`` from an assignment earlier on the SAME line before exec, so
# ``a=s; ${a}sh localhost`` runs ``ssh``. Only literal, separator-free values are
# modeled (optionally quoted); a value carrying ``$``, a backtick, spaces or a
# command separator stays unresolved -- the run-time residual. Resolution is
# position-aware: a reference takes the LATEST assignment whose text precedes it,
# like bash, so ``${a}sh; a=s`` does not resolve. The ONE definition of a shell
# variable name and of the literal value this resolver reads is shared by the
# assignment parser AND the flat-sequence grammar below, so they cannot drift: were
# the grammar to accept a value the parser cannot read, it would call a line flat
# while the parser skipped an assignment and a reference would resolve stale.
_SHELL_NAME_CLASS = "[a-z_][a-z0-9_]*"  # a shell variable name, on lowercased text
_SHELL_VALUE_CHARS = "a-z0-9._:@/-"  # a literal value; '-' stays LAST so it is literal in [...]
_SHELL_VALUE_CLASS = "[" + _SHELL_VALUE_CHARS + "]"
_LINE_ASSIGNMENT_RE = re.compile(
    r"(?:\A|[;&|`(\s])("
    + _SHELL_NAME_CLASS
    + r")=([\"']?)("
    + _SHELL_VALUE_CLASS
    + r"*)\2(?=\Z|[)\s;&|])"
)


_VAR_REFERENCE_RE = re.compile(r"\$\{(" + _SHELL_NAME_CLASS + r")\}|\$(" + _SHELL_NAME_CLASS + r")")

#: A FLAT SIMPLE SEQUENCE: plain ``name=value`` assignments and at most one
#: ordinary command, ASCII tokens split by spaces/tabs and segments by
#: ``;``/newline, ``name`` non-special, ``value`` only the assignment parser's
#: chars. Gates ONLY the exact-case reading; the lowered (main) read always runs,
#: so the exact read can only add a refusal.
_FLAT_ASSIGN_RE = re.compile(_SHELL_NAME_CLASS + "=" + _SHELL_VALUE_CLASS + "*")
_FLAT_WORD_RE = re.compile(_SHELL_VALUE_CLASS + "+")
#: A command argument: value chars plus the ``$ { } "`` a ``${name}`` or
#: ``"$name"`` reference carries, so the exact read reaches those spellings too.
_FLAT_ARG_RE = re.compile('[$"{}' + _SHELL_VALUE_CHARS + "]+")
_FLAT_SPECIAL_NAMES = frozenset(
    ("ifs", "path", "env", "cdpath", "globignore", "shellopts", "bashopts", "ps4")
)


def _flat_name_is_special(name: str) -> bool:
    return name in _FLAT_SPECIAL_NAMES or name.startswith("bash_")


def _flat_segment_is_assignments(tokens: "list[str]") -> bool:
    # Every token a plain name=value assignment to a non-special name.
    for token in tokens:
        if _FLAT_ASSIGN_RE.fullmatch(token) is None:
            return False
        if _flat_name_is_special(token[: token.index("=")]):
            return False
    return True


def _flat_segment_is_command(tokens: "list[str]") -> bool:
    # One command: a program word, then args that carry no name=value word.
    if _FLAT_WORD_RE.fullmatch(tokens[0]) is None:
        return False
    return all(_FLAT_ARG_RE.fullmatch(arg) is not None for arg in tokens[1:])


def _is_flat_simple_sequence(text: str) -> bool:
    # Split on ASCII spaces/tabs only; other whitespace stays in a token and fails.
    if any(ord(c) > 127 for c in text):
        return False
    seen_command = False
    for segment in re.split(r"[;\n]", text):
        tokens = [t for t in re.split(r"[ \t]+", segment) if t]
        if not tokens:
            continue
        if seen_command:
            return False  # nothing may follow the single final command
        if _flat_segment_is_assignments(tokens):
            continue
        if _flat_segment_is_command(tokens):
            seen_command = True
            continue
        return False
    return True


def _exact_read_may_add_refusal(text_lower: str, cased: "str | None") -> bool:
    """Whether the exact-case read can refuse where main's lowered read does not:
    only when *cased* has upper case AND *text_lower* has a ``name=value`` to resolve
    against. With no assignment, or all-lower *cased*, the two reads match."""
    return (
        cased is not None
        and cased != cased.lower()
        and _LINE_ASSIGNMENT_RE.search(text_lower) is not None
    )


def _resolve_line_assignments(
    text: str, cased: "str | None" = None, written: "str | None" = None
) -> str:
    """Substitute ``$var``/``${var}`` from literal same-line assignments.

    With aligned *cased* (same length, same transforms) a name is matched
    case-exactly, so ``H`` and ``h`` are two names; without it names fall back to
    the lowered match, exactly as on main. The caller judges BOTH readings and
    refuses on either, so this resolves one reading at a time: the exact-case
    reading only ever ADDS a refusal to main's. *written*, when given, is *text* as
    typed (it lowers to *text* character for character; *cased* is then unused):
    the result is the lowered reading in the typed case where each use it fills is
    of a name the line assigns once, in any case, to nothing, and is spelt as that
    assignment spells it (``S=""; ... $S``): the line shows no other value for such
    a use whether or not bash applies the assignment. Otherwise it is *written* read
    on its own, as on main, so no use takes a value bash may not give it: one with a
    case (``(G=-C) && sudo $G``), a host bash does not keep (``S=x; (S=github.com);
    ... $S``) or one another assignment of the name set (``O=-H; o=-h; sudo $O``).
    """
    aligned = cased if written is None and cased is not None and len(cased) == len(text) else None
    source = text if written is None else written
    assignments: "list[tuple[int, str, str]]" = []
    # Each name's spelling as typed when the line assigns it once, to nothing.
    borrowed: "dict[str, str | None]" = {}
    for m in _LINE_ASSIGNMENT_RE.finditer(text):
        name = aligned[m.start(1) : m.end(1)] if aligned is not None else m.group(1)
        assignments.append((m.end(), name, m.group(3)))
        once = name not in borrowed and not m.group(3)
        borrowed[name] = source[m.start(1) : m.end(1)] if once else None
    if not assignments:
        return source
    charge = substitution_budget(("line", text, aligned))

    # bash resolves a reference to the LAST same-line assignment of that name, so
    # one forward pointer over the assignments gives each reference its value as
    # the references are read in increasing match order.
    last_value: "dict[str, str]" = {}
    swept = 0
    pieces: "list[str]" = []
    read = 0
    for match in _VAR_REFERENCE_RE.finditer(text):
        while swept < len(assignments) and assignments[swept][0] <= match.start():
            _, a_name, a_value = assignments[swept]
            swept += 1
            last_value[a_name] = a_value
        start = match.start(1) if match.group(1) is not None else match.start(2)
        end = match.end(1) if match.group(1) is not None else match.end(2)
        name = aligned[start:end] if aligned is not None else (match.group(1) or match.group(2))
        value = last_value.get(name)
        if value is not None and written is not None and borrowed[name] != written[start:end]:
            return _resolve_line_assignments(written)
        reference = source[match.start() : match.end()]
        if value is not None and charge(len(value) - len(reference)):
            reference = value
        pieces += (source[read : match.start()], reference)
        read = match.end()
    return "".join(pieces) + source[read:]
