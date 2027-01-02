"""The deny gate's second look at a command with a word the shell fills in.

Each such word is one word of its command here (``shell_outer_words.other_lines``), and
every rule that is on reads those lines beside the command as written.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from . import denied_rules as _rules
from .deny_gate_nesting import _nested_past_cap
from .shell_outer_words import SPAN, other_lines

#: A plain word in the place of a filled-in one. A rule that only one of the two meets rests on
#: the placeholder and not on the words of the line.
_PLAIN = "x1"


def _but_the_ssh_floor(rules: "list[str] | None") -> "list[str]":
    """*rules* without the connection of this machine to itself: its floor reads the words a
    shell fills in by itself, so a second reading adds only text that names such a command."""
    rules = _rules.catalog_effective_denied() if rules is None else rules
    own = _rules._SELF_PROTECTION_FLOOR_BY_ID.get("sandbox-escape-ssh-self")
    left = [rule for rule in rules if rule != own]
    return _rules.EffectiveDenied(left, rules.shipped) if hasattr(rules, "shipped") else left


def judged(
    judge: "Callable[..., str | None]",
    command: str,
    args: "tuple[Any, ...]",
    kwargs: "dict[str, Any]",
    muted: "ContextVar[bool]",
    reading: "ContextVar[Any]",
) -> "str | None":
    """*judge*'s answer for *command*, which has a mark of a filled-in word, or the refusal of a
    rule that matches one of its :func:`~.shell_outer_words.other_lines`.

    Those are judged first, silently and with no waiver. Only when one is refused and the
    command as written is not, that line is judged as the call: with its rule's own reason and
    the caller's waivers, and its rows name the command as submitted. *muted* and *reading*
    are the gate's ``_AUDIT_MUTED`` and ``_READING``.
    """
    # Past the cap it is refused before a floor walks it.
    lines = () if _nested_past_cap(command) else other_lines(command)
    if not lines:
        return judge(command, *args, **kwargs)
    second = {**kwargs, "denied_regexes": _but_the_ssh_floor(kwargs.get("denied_regexes"))}
    bare = {**second, "waived": frozenset()}

    def refuses(line: str) -> bool:
        return judge(line, *args, **bare) is not None

    silent = muted.set(True)
    try:
        lines = tuple(x for x in lines if refuses(x) and refuses(x.replace(SPAN, _PLAIN)))
        if lines and judge(command, *args, **kwargs) is not None:
            lines = ()  # it keeps its own reason
    finally:
        muted.reset(silent)
    if not lines:
        return judge(command, *args, **kwargs)
    named = reading.set((command, {}, "filled_words"))
    try:
        for line in lines:
            if (refused := judge(line, *args, **second)) is not None:
                return refused
        return judge(command, *args, **kwargs)
    finally:
        reading.reset(named)
