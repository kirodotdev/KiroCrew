"""Which skills Kiro Crew shipped, asked for a whole catalog walk or a whole index at once.

Every index build ranks each row by who wrote it (``skills_selection._is_user_authored``).
Asked of the disk row by row, that is one ``lstat`` per skill for the builtin sync's marker, in
every message, and one more per folder on the way for a skill not resolved before. Each of
those calls gives up the interpreter lock, so a message beside a busy thread waits for it once
per call. A catalog walk runs on its own thread and has just read these folders, so it asks for
all of its rows, each shared folder once, and its loader keeps the answers until the next walk.

Validity. An answer belongs to one path at one stat fingerprint, and it is as old as the list
it came with: :class:`WalkedOrigins` is replaced whole by each published walk and emptied with
the walk's fingerprints. The writers, and how each is seen:

* Kiro Crew in this process (a skill created, edited or removed, an app linked or unlinked, a
  built-in restored) ends its change in ``catalog._invalidate_iter_cache``, which empties it;
* the builtin sync, in this process or another, and a person's own hand (a marker written or
  removed, a folder moved across a link) are seen by the next walk, like a skill added by hand;
* a changed ``SKILL.md`` has another fingerprint, so its row is asked of the disk again.

The rows no walk of this process listed (the stored list a restart serves, a mapped file) are
asked together by the first index build that ranks them (:func:`ask_together`) and kept beside
the walk's answers, until the next walk replaces both. What was asked before an invalidation or
a walk never lands after it. A late answer moves a row's place in the index, its tag on the
Context Budget screen and whether a remote crew is told its name among the user's own skills.
Who may read a skill is never decided here.

Size: one entry for each skill file listed or ranked since the last walk, at most
:data:`_ROWS_KEPT_MAX`; past it only the newest build's rows stay.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader


class WalkedOrigins(NamedTuple):
    """The stat fingerprint of each file a walk listed, and those of them that are shipped."""

    fingerprints: Mapping[str, str]
    shipped: frozenset[str]

    def is_shipped(self, path: str, fingerprint: str) -> bool | None:
        """Whether *path* is shipped, or ``None`` if the walk did not list it at *fingerprint*."""
        if not fingerprint or self.fingerprints.get(path) != fingerprint:
            return None
        return path in self.shipped

    def joined(self, newer: WalkedOrigins) -> WalkedOrigins:
        """These answers and *newer*'s, which win where both name a path."""
        fingerprints = {**self.fingerprints, **newer.fingerprints}
        if len(fingerprints) > _ROWS_KEPT_MAX:
            return newer
        return WalkedOrigins(
            fingerprints, self.shipped.difference(newer.fingerprints) | newer.shipped
        )


#: How many rows a loader keeps answers for.
_ROWS_KEPT_MAX = 32_768

#: What a loader holds before its first walk and after an invalidation.
NOTHING_WALKED = WalkedOrigins({}, frozenset())


def shipped_files(paths: Iterable[str]) -> frozenset[str]:
    """Those of *paths* that carry the sync's marker or resolve into a provider root."""
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.security._child_realpath import realpaths_sharing_folders

    shipped: set[str] = set()
    unmarked: list[str] = []
    marker = sk._PROVENANCE_MARKER
    for path in paths:
        if os.path.lexists(os.path.join(os.path.dirname(path), marker)):
            shipped.add(path)
        else:
            unmarked.append(path)
    if unmarked:
        roots = sk._trusted_skill_roots()
        for path, resolved in zip(unmarked, realpaths_sharing_folders(unmarked)):
            if resolved is not None and sk._within_any(resolved, roots):
                shipped.add(path)
    return frozenset(shipped)


def walked_origins(
    loader: SkillsLoader, fingerprints: Mapping[str, str], shipped: frozenset[str]
) -> WalkedOrigins:
    """What *loader* keeps of a walk: its *shipped* files and those under its edition roots.

    Loaders of one root set share a walk, but which of those roots an edition named is each
    loader's own.
    """
    for root in loader._edition_extra_paths:
        shipped |= {path for path in fingerprints if Path(path).is_relative_to(root)}
    return WalkedOrigins(fingerprints, shipped)


def told_shipped(loader: SkillsLoader, path: str, fingerprint: str) -> bool | None:
    """Whether *path* at *fingerprint* is shipped, as the newest walk or an index build since
    learnt it. ``None``: neither asked. No file call."""
    return loader._walked_origins.is_shipped(path, fingerprint)


def ask_together(loader: SkillsLoader, rows: Iterable[dict]) -> None:
    """Learn who shipped each of *rows* nobody has told of yet. FILE I/O."""
    generation = loader._catalog_generation
    told = loader._walked_origins
    untold: dict[str, str] = {}
    for row in rows:
        path, fingerprint = str(row["path"]), str(row.get("fingerprint") or "")
        # A confined row is the user's own by rule, and its path is never probed.
        if row.get("confine_root") or not fingerprint:
            continue
        if told.is_shipped(path, fingerprint) is None:
            untold[path] = fingerprint
    if not untold:
        return
    asked = walked_origins(loader, untold, shipped_files(untold))
    with loader._catalog_lock:
        if loader._catalog_generation == generation and loader._walked_origins is told:
            loader._walked_origins = told.joined(asked)
