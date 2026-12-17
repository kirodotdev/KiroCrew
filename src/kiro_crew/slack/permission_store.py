"""The permission store: the lines that say what a guest may ask for.

A line is one saved sentence that allows one thing. Each listed person may have a
few, kept under their key (``slack.people.person_key``), and the ``everyone`` lines
apply to every listed person. The store lives beside the people record
(``slack.people``) in the gateway's ``routing`` directory and knows nothing of
roles: a role change never rewrites a line. Whose lines a sender has is asked of
``slack.people.resolve``, the one look-up, so a sender whose entry says they are the
same person as another key has that key's lines.

A list loads whole or not at all. A list over a size limit, or holding a line that
may not be stored, is never cut to fit: it gives no lines, and the sender it was
for is told their permissions cannot be checked (:class:`SenderLines`). The same
holds for every sender while the file cannot be read. A missing file is an empty
store.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from kiro_crew.slack.people import (
    EVERYONE,
    INVALID,
    OK,
    STALE,
    load_record,
    resolve,
    split_key,
    text_problem,
    update_record,
)

#: The permission store, under the data home.
PERMISSIONS_RELPATH = "routing/slack-permissions.json"

LINE_MAX = 120
PERSON_LINES_MAX = 5
PERSON_CHARS_MAX = 500
EVERYONE_LINES_MAX = 5
EVERYONE_CHARS_MAX = 400


class SenderLines(NamedTuple):
    """The lines for one sender: their own, then the ``everyone`` lines.

    ``checkable`` is ``False`` when the store cannot be read or one of the two lists
    does not load. Both lists are then empty, and the sender must be told their
    permissions cannot be checked, not that nothing covers the ask.
    """

    own: tuple[str, ...]
    everyone: tuple[str, ...]
    checkable: bool


def line_problem(line: object) -> str:
    """Why *line* may not be stored, or ``""``: see ``slack.people.text_problem``."""
    return text_problem(line, LINE_MAX)


def list_problem(lines: object, *, everyone: bool) -> str:
    """Why *lines* may not be stored as one list, or ``""`` when it may.

    ``"too_many_lines"`` or ``"too_many_chars"`` when the list is over its limit
    (*everyone* picks which), else the first line's :func:`line_problem`. Anything
    but a list or tuple is ``"unsafe"``.
    """
    if not isinstance(lines, (list, tuple)):
        return "unsafe"
    for line in lines:
        problem = line_problem(line)
        if problem:
            return problem
    if len(lines) > (EVERYONE_LINES_MAX if everyone else PERSON_LINES_MAX):
        return "too_many_lines"
    if sum(map(len, lines)) > (EVERYONE_CHARS_MAX if everyone else PERSON_CHARS_MAX):
        return "too_many_chars"
    return ""


def _loaded(raw: object, *, everyone: bool) -> tuple[str, ...] | None:
    """A stored list, whole, or ``None`` when it may not load."""
    if not isinstance(raw, list) or list_problem(raw, everyone=everyone):
        return None
    return tuple(raw)


def everyone_lines() -> tuple[str, ...] | None:
    """The ``everyone`` lines, or ``None`` when the store or that list does not load."""
    data = load_record(PERMISSIONS_RELPATH)
    return None if data is None else _loaded(data.get("everyone", []), everyone=True)


def lines_for(cfg: Any, key: str) -> SenderLines:
    """The lines that hold for the sender *key* now.

    Anyone not on the live list has none. The caller leaves a member's lines out:
    this store does not know roles.
    """
    person = resolve(cfg, key)
    if person is None:
        return SenderLines((), (), True)
    data = load_record(PERMISSIONS_RELPATH)
    if data is None:
        return SenderLines((), (), False)
    own = _loaded(data.get("people", {}).get(person.key, []), everyone=False)
    everyone = _loaded(data.get("everyone", []), everyone=True)
    if own is None or everyone is None:
        return SenderLines((), (), False)
    return SenderLines(own, everyone, True)


def set_lines(target: str, lines: Sequence[str], *, expect: Sequence[str] | None = None) -> str:
    """Store *lines* as the whole list of *target*: a person's key or ``everyone``.

    Answers ``slack.people.OK`` or why nothing was written. A list that fails
    :func:`list_problem` answers ``INVALID``. *expect* is the list the caller showed
    as stored: a different stored list answers ``STALE``. An empty list drops a
    person's entry. For a person, *target* is the key ``slack.people.resolve`` gave,
    which is where :func:`lines_for` reads.
    """
    everyone = target == EVERYONE
    if not (everyone or split_key(target)) or list_problem(lines, everyone=everyone):
        return INVALID
    new = list(lines)

    def change(data: dict[str, Any]) -> str:
        stored = data.get("everyone", []) if everyone else data.get("people", {}).get(target, [])
        if expect is not None and stored != list(expect):
            return STALE
        if stored == new:
            return OK
        data.setdefault("everyone", [])
        people = data.setdefault("people", {})
        if everyone:
            data["everyone"] = new
        elif new:
            people[target] = new
        else:
            people.pop(target, None)
        return OK

    return update_record(PERMISSIONS_RELPATH, change)
