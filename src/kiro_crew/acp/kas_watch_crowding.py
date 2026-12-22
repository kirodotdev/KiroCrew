"""The ``.kiro`` directories the KAS engine watches that hold too many files to spawn from.

The engine watches ``.kiro/prompts``, ``skills``, ``steering``, ``workflows``,
``hooks``, ``powers``, ``agents`` and ``settings`` under the home directory and under
each workspace, recursively, with no depth limit and no skipped ``node_modules``. On
macOS each watched file keeps one descriptor open, and a process past 10,240
(``OPEN_MAX``) gets pipe descriptors for a child's stdio above that limit, so every
``spawn`` fails with ``EBADF``. A restart starts the same watch again. The files can
belong to the person, so this module only finds the directory and counts; it deletes
and moves nothing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from kiro_crew.config.paths import kiro_home

#: The subdirectories of a ``.kiro`` directory the engine watches.
WATCHED_SUBDIRS: Final = (
    "prompts",
    "skills",
    "steering",
    "workflows",
    "hooks",
    "powers",
    "agents",
    "settings",
)
#: Files in one watched directory from which it is named. The limit is 10,240 per
#: process and a process watches every directory and workspace at once, so half of it
#: held by one directory is already close enough to matter.
CROWDED_FILE_COUNT: Final = 5_000
#: Entries read in one watched directory before the count stops, which bounds the walk
#: of a tree far past :data:`CROWDED_FILE_COUNT` (a count that reaches it says "at least").
SCAN_ENTRY_CAP: Final = 50_000


@dataclass(frozen=True)
class CrowdedDirectory:
    """A watched directory holding :data:`CROWDED_FILE_COUNT` files or more."""

    path: Path
    #: Files found; a lower bound when the walk reached :data:`SCAN_ENTRY_CAP`.
    files: int
    #: The subdirectory of *path* holding the most of them, or *path* itself.
    heaviest: Path


def _count_tree(root: Path, budget: int) -> int:
    """Files under *root*, never following a link, reading at most *budget* entries."""
    files = 0
    pending = [root]
    while pending and budget > 0:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    budget -= 1
                    if budget <= 0:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        else:
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return files


def _crowded(watched: Path) -> CrowdedDirectory | None:
    """*watched* as a :class:`CrowdedDirectory` when it holds enough files, else ``None``."""
    loose = 0
    by_child: dict[Path, int] = {}
    budget = SCAN_ENTRY_CAP
    try:
        with os.scandir(watched) as entries:
            children: list[Path] = []
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        children.append(Path(entry.path))
                    else:
                        loose += 1
                except OSError:
                    continue
    except OSError:
        return None
    for child in children:
        found = _count_tree(child, budget)
        by_child[child] = found
        budget -= found
        if budget <= 0:
            break
    total = loose + sum(by_child.values())
    if total < CROWDED_FILE_COUNT:
        return None
    heaviest = max(by_child, key=lambda child: by_child[child], default=watched)
    if by_child.get(heaviest, 0) <= loose:
        heaviest = watched
    return CrowdedDirectory(path=watched, files=total, heaviest=heaviest)


def crowded_directories(work_dir: Path | str | None = None) -> list[CrowdedDirectory]:
    """The watched directories under the kiro home and *work_dir* that hold too many files.

    Reads the file system: call it off the event loop. A directory that cannot be
    read says nothing.
    """
    roots = [kiro_home()]
    if work_dir:
        roots.append(Path(work_dir) / ".kiro")
    found: list[CrowdedDirectory] = []
    for root in roots:
        for name in WATCHED_SUBDIRS:
            crowded = _crowded(root / name)
            if crowded is not None:
                found.append(crowded)
    return found


def describe(crowded: CrowdedDirectory) -> str:
    """One line naming *crowded*, its file count and the subdirectory holding most of it."""
    where = "" if crowded.heaviest == crowded.path else f", most of them in {crowded.heaviest}"
    return f"{crowded.path} holds {crowded.files} files{where}"
