"""The list of notes in Apple Notes: only its rows in view are read when the others are slow.

Notes builds a list row when it is read. Hidden, a row out of view took 560 ms and one in view
6 ms, so a walk of every row spent all its time on the list and never reached the open note.

The first read of a window decides, and ``SnapshotRequest.rows`` keeps what it decided. A later
walk for one of its indices reads the same rows and measures nothing, so an index names the same
row however fast the app is by then and wherever the list was scrolled to.
"""

from __future__ import annotations

import time
from itertools import chain, islice
from typing import Any

from kiro_crew.computer_use import macos_ffi
from kiro_crew.computer_use.credential_fields import text_key
from kiro_crew.computer_use.types import (
    AX_CHILDREN,
    AX_DESCRIPTION,
    AX_ROLE,
    AX_ROWS,
    AX_SUBROLE,
    AX_TITLE,
    AX_VALUE,
    AX_VISIBLE_ROWS,
    AX_WINDOW,
    SECURE_SUBROLE,
    ListRows,
)

#: The app and the role of each list that can be read in view only. To add one, two things have
#: to be true of it. Every row is an item of its own, as a note is: its title, its date and its
#: first words. Lines of one text are not, since a key or a password can run over several of
#: them and a row that was not read could hold the line that tells. And its rows out of view
#: were measured to be slow.
ITEM_LISTS = frozenset({("com.apple.Notes", "AXTable")})

#: A row out of view is slow when it takes longer than this and :data:`SLOW_TIMES` as long as
#: one in view. The first read of an app that just woke up is slow for any row.
SLOW_SECS = 0.05
SLOW_TIMES = 10
#: How many rows out of view are looked at to tell, and how long a look at one goes on.
ROWS_LOOKED_AT = 3
LOOK_SECS = 1.0
#: How many elements above a list are asked for their role.
_MOST_ABOVE = 30


class ListChanged(Exception):
    """The list that an index was given in is another one now, or has more or fewer rows."""


class ItemList:
    """The one such list of a window, for one walk."""

    def __init__(self, app: str, known: "ListRows | None") -> None:
        """*app*: the bundle id. *known*: the rows that an earlier walk read."""
        self._app = known.app if known else app
        self._known = known
        self._found = False
        #: The rows that this walk reads, ``None`` when it reads every list whole.
        self.rows: "ListRows | None" = None

    @property
    def unread(self) -> int:
        return self.rows.total - (self.rows.stop - self.rows.start) if self.rows else 0

    def in_view(self, element: Any, role: str, title: str) -> "list[Any] | None":
        """The rows of the list *element* to walk, each a +1 reference, or ``None`` for all that
        it holds. Raises :class:`ListChanged`."""
        if self._found or (self._app, role) not in ITEM_LISTS or not _has_its_own_area(element):
            return None
        self._found = True
        who = text_key(f"{role}|{title}|{macos_ffi.ax_str(element, 'AXIdentifier')}")
        rows = self._known
        if rows is None:
            run = macos_ffi.ax_visible_run(element, AX_ROWS, AX_VISIBLE_ROWS)
            if run is None or not _is_slow(element, run):
                return None
            rows = ListRows(self._app, who, run.start, run.stop, run.total)
        total, taken = macos_ffi.ax_array_part(element, AX_ROWS, rows.start, rows.stop)
        if (who, total, len(taken)) != (rows.who, rows.total, rows.stop - rows.start):
            macos_ffi.release_all(taken)
            if self._known:
                raise ListChanged
            return None
        self.rows = rows
        return taken


def _has_its_own_area(element: Any) -> bool:
    """Is *element* alone in a scroll area, and no part of a text? A table in a note is one."""
    roles: list[str] = []
    above = macos_ffi.ax_parent(element)
    while above is not None:
        roles.append(macos_ffi.ax_str(above, AX_ROLE))
        ended = roles[-1] == AX_WINDOW or len(roles) == _MOST_ABOVE
        further = None if ended else macos_ffi.ax_parent(above)
        macos_ffi.release_all([above])
        above = further
    return roles[:1] == ["AXScrollArea"] and roles[-1] == AX_WINDOW and "AXTextArea" not in roles


def _is_slow(element: Any, run: "macos_ffi.AxRun") -> bool:
    """Do rows out of view take far longer to read than one in view?

    Two of :data:`ROWS_LOOKED_AT` have to. The row right beside the view is none of them: Notes
    builds that one ahead, and it is as quick as those in view. Any other can be too, when it
    was in view not long ago.
    """
    further = chain(range(run.stop + 1, run.total), range(run.start - 2, -1, -1))
    away = tuple(islice(further, ROWS_LOOKED_AT))
    shown = _secs(element, run.start) if len(away) >= 2 else 0.0
    took = (_secs(element, at) for at in away)
    slow = (secs > SLOW_SECS and secs >= SLOW_TIMES * shown for secs in took)
    return len(tuple(islice(filter(None, slow), 2))) == 2


def _secs(element: Any, at: int) -> float:
    """How long row *at* takes to be read to its end, up to :data:`LOOK_SECS`. The row itself
    can answer at once while every text below it is slow. A timeout here ends no other read."""
    _, rest = macos_ffi.ax_array_part(element, AX_ROWS, at, at + 1)
    started = time.monotonic()
    with macos_ffi.ax_read_scope() as scope:
        while rest and not scope.timed_out and time.monotonic() - started < LOOK_SECS:
            one = rest.pop()
            macos_ffi.ax_str(one, AX_ROLE)
            secure = macos_ffi.ax_str(one, AX_SUBROLE) == SECURE_SUBROLE
            for name in () if secure else (AX_TITLE, AX_VALUE, AX_DESCRIPTION):
                macos_ffi.ax_str(one, name)
            rest += macos_ffi.ax_retained_elements(one, AX_CHILDREN)
            macos_ffi.release_all([one])
    macos_ffi.release_all(rest)
    return time.monotonic() - started


__all__ = ["ITEM_LISTS", "ItemList", "ListChanged"]
