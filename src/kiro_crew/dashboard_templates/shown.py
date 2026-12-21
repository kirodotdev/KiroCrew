"""How a refusal quotes a value it took from a template, a page or a stored record.

A template's manifest and page are operator text, and a record is a file on disk, so
any value either carries may be any length. A refusal or diagnostic that quotes one
is kept in the catalog, logged and sent to the Bot, so every such quote goes through
here and stays bounded however long the value is.
"""

from __future__ import annotations

from typing import Any, Final, Iterable

#: How much of one value a refusal quotes.
NAME_SHOWN: Final[int] = 80
#: How many values one refusal lists before it says how many more.
ITEMS_SHOWN: Final[int] = 5
#: How many problem lines one refusal keeps before it says how many more.
PROBLEMS_SHOWN: Final[int] = 20


def shown(value: Any) -> str:
    """``repr(value)``, cut to :data:`NAME_SHOWN` characters with the cut marked."""
    if isinstance(value, str):
        if len(value) <= NAME_SHOWN:
            return repr(value)
        return f"{value[:NAME_SHOWN]!r}… (cut from {len(value)} characters)"
    text = repr(value)
    if len(text) <= NAME_SHOWN:
        return text
    return f"{text[:NAME_SHOWN]}… (cut from {len(text)} characters)"


def shown_tag(tag: str) -> str:
    """A tag name as written in a page, cut like :func:`shown` but unquoted."""
    if len(tag) <= NAME_SHOWN:
        return tag
    return f"{tag[:NAME_SHOWN]}… (cut from {len(tag)} characters)"


def shown_list(values: Iterable[Any]) -> str:
    """The first :data:`ITEMS_SHOWN` values, each :func:`shown`, then how many more."""
    items = list(values)
    text = "[" + ", ".join(shown(v) for v in items[:ITEMS_SHOWN])
    if len(items) > ITEMS_SHOWN:
        text += f", and {len(items) - ITEMS_SHOWN} more"
    return text + "]"


def shown_lines(lines: list[str], sep: str = "; ") -> str:
    """The first :data:`ITEMS_SHOWN` already-bounded lines, then how many more."""
    text = sep.join(lines[:ITEMS_SHOWN])
    if len(lines) > ITEMS_SHOWN:
        text += f"{sep}and {len(lines) - ITEMS_SHOWN} more"
    return text


def kept_problems(problems: list[str]) -> list[str]:
    """The first :data:`PROBLEMS_SHOWN` problem lines, then one line counting the rest."""
    if len(problems) <= PROBLEMS_SHOWN:
        return list(problems)
    return problems[:PROBLEMS_SHOWN] + [f"and {len(problems) - PROBLEMS_SHOWN} more problems"]
