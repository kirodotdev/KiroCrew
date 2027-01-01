"""Find the one file a typed path means when only its spaces differ.

macOS names a screenshot ``Screenshot ... at 4.58.49\u202fPM.png``: the space
before ``AM``/``PM`` is a narrow no-break space (U+202F). An agent that retypes the
path writes a plain space, and the dashboard then asks for a name that does not
exist. :func:`space_variant_sibling` looks in the typed path's own folder for the
one entry whose name is equal once U+202F and U+00A0 read as a plain space.

It only names a candidate. The caller runs that candidate through every check a
typed path gets, from the start, and answers a missing file as before when there
is none.
"""

from __future__ import annotations

import os

#: The spaces a retyped name loses: U+202F (macOS's AM/PM space) and U+00A0.
_SPACE_LIKE = ("\u202f", "\u00a0")

#: How many folder entries one lookup reads at most. It bounds the time one
#: missing-file request can spend listing a huge folder on its worker thread; a
#: folder past it answers a missing file as before.
SPACE_VARIANT_MAX_ENTRIES = 10_000


def _plain(name: str) -> str:
    for ch in _SPACE_LIKE:
        name = name.replace(ch, " ")
    return name


def space_variant_sibling(path: str, *, max_entries: int = SPACE_VARIANT_MAX_ENTRIES) -> str | None:
    """The one entry beside *path* whose name matches it once spaces are plain, or ``None``.

    Only the last path part is compared; the folder must exist as typed. ``None``
    when the name holds none of those spaces, when nothing or more than one entry
    matches, when the folder cannot be listed, or when it holds more than
    *max_entries* entries. Blocking: callers run it on a worker thread.
    """
    folder, name = os.path.split(path)
    # shortcut: only a name that holds U+202F, U+00A0 or a space before AM/PM is
    # looked up, the shape macOS writes, so an ordinary missing name with a space
    # lists no folder on the probe pool; widen it when another shape is reported.
    if not name or not (any(ch in name for ch in _SPACE_LIKE) or " AM" in name or " PM" in name):
        return None
    want = _plain(name)
    found: str | None = None
    try:
        with os.scandir(folder or ".") as entries:
            for count, entry in enumerate(entries, 1):
                if count > max_entries:
                    return None
                if entry.name != name and _plain(entry.name) == want:
                    if found is not None:
                        return None
                    found = entry.name
    except OSError:
        return None
    return None if found is None else os.path.join(folder, found)
