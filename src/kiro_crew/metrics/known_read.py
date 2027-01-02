"""What a read the app-event drain trusts found: a value, or that it could not tell.

The drain (:mod:`kiro_crew.metrics.app_events`) deletes files, so a read that fails must
never pass for "absent", "empty" or "private". Every file-system read it acts on goes
through this module and returns :class:`Known` with what it found, or :data:`UNKNOWN`
when the read failed for a reason that may pass (a lock, an access fault, an I/O error).
The caller then says, at its own site, what unknown means there: the files wait.
``test_app_events_raw_reads.py`` fails a raw existence check or stat, and an
``except OSError`` that returns or sets an empty value, in the drain's modules.
"""

from __future__ import annotations

import errno
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar, Union

T = TypeVar("T")


@dataclass(frozen=True)
class Known(Generic[T]):
    """A read that answered: *value* is what it found."""

    value: T


class _Unknown:
    """A read that could not tell. It has no truth value, so it cannot be read as one."""

    def __repr__(self) -> str:
        return "UNKNOWN"

    def __bool__(self) -> bool:
        raise TypeError("an unknown read has no truth value: say what unknown means here")


UNKNOWN = _Unknown()

Read = Union[Known[T], _Unknown]

#: The errors that answer "nothing usable is at this name": it is missing, or a part of
#: the path is not a folder.
_NOTHING_THERE = (errno.ENOENT, errno.ENOTDIR)


def stat(
    path: Path, *, follow: bool = True, loop_is_nothing: bool = False
) -> Read["os.stat_result | None"]:
    """*path*'s status (through a link when *follow*), ``Known(None)`` when nothing usable
    is there, :data:`UNKNOWN` when that cannot be told. A link that loops (``ELOOP``) is
    nothing on the way to the name, and, followed at the name, unknown (it may be one being
    replaced) unless *loop_is_nothing* says the caller's answer for it is none."""
    try:
        return Known(os.stat(path) if follow else os.lstat(path))
    except OSError as exc:
        nothing = exc.errno in _NOTHING_THERE or (
            exc.errno == errno.ELOOP and (loop_is_nothing or not follow)
        )
        return Known(None) if nothing else UNKNOWN


def anything_at(path: Path) -> Read[bool]:
    """Whether anything (a link included) is at *path*; :data:`UNKNOWN` when that cannot be
    told. Unlike ``os.path.lexists``, which answers false for any error."""
    found = stat(path, follow=False)
    return found if isinstance(found, _Unknown) else Known(found.value is not None)


def gone(path: Path) -> bool:
    """Whether *path* is known to hold nothing: false when anything is there or that
    cannot be told, so a read that fails never reads as gone."""
    return anything_at(path) == Known(False)


def maybe_there(path: Path) -> bool:
    """Whether something is at *path* or that cannot be told: the reading that keeps files."""
    return not gone(path)
