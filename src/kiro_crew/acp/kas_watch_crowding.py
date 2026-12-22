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
from collections.abc import Callable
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
#: Files, across every watched directory, from which the directories are named. The
#: limit is 10,240 per process and the engine watches all of them at once, so half of
#: it is already close enough to matter.
CROWDED_FILE_COUNT: Final = 5_000
#: Entries read, files and directories together, across the whole scan. It bounds the
#: walk of a tree far past :data:`CROWDED_FILE_COUNT`; a scan that reaches it reports
#: ``truncated`` and its counts are "at least".
SCAN_ENTRY_CAP: Final = 50_000
#: Directories named when the total is crowded, largest first.
NAMED_DIRECTORIES: Final = 3


@dataclass(frozen=True)
class CrowdedDirectory:
    """A watched directory counted while the watched total is :data:`CROWDED_FILE_COUNT` or more."""

    path: Path
    #: Files found; a lower bound when *truncated*.
    files: int
    #: The subdirectory of *path* holding the most of them, or *path* itself.
    heaviest: Path
    #: The scan reached :data:`SCAN_ENTRY_CAP` before it finished.
    truncated: bool = False


def _is_real_directory(path: Path) -> bool:
    """*path* is a directory and not a link, so the walk never leaves the watched tree."""
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def _count_tree(root: Path, budget: list[int]) -> int:
    """Files under *root*, never following a link, spending one *budget* entry per entry read."""
    files = 0
    pending = [root]
    while pending and budget[0] > 0:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if budget[0] <= 0:
                        break
                    budget[0] -= 1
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


def _measure(watched: Path, budget: list[int]) -> tuple[int, Path]:
    """Files under *watched* and the child directory holding most of them (or *watched*)."""
    loose = 0
    children: list[Path] = []
    try:
        with os.scandir(watched) as entries:
            for entry in entries:
                if budget[0] <= 0:
                    break
                budget[0] -= 1
                try:
                    if entry.is_dir(follow_symlinks=False):
                        children.append(Path(entry.path))
                    else:
                        loose += 1
                except OSError:
                    continue
    except OSError:
        return 0, watched
    by_child = {child: _count_tree(child, budget) for child in children}
    heaviest = max(by_child, key=lambda child: by_child[child], default=watched)
    if by_child.get(heaviest, 0) <= loose:
        heaviest = watched
    return loose + sum(by_child.values()), heaviest


def crowded_directories(work_dir: Path | str | None = None) -> list[CrowdedDirectory]:
    """The watched directories under the kiro home and *work_dir*, when together they hold too many files.

    The descriptor limit is per process, so the files of every watched directory are
    added up and compared with :data:`CROWDED_FILE_COUNT`; the largest
    :data:`NAMED_DIRECTORIES` are returned, largest first, and the list is empty below
    it. A linked ``.kiro`` or watched directory is not entered, and a ``.kiro`` that is
    the kiro home is read once. Reads the file system: call it off the event loop. A
    directory that cannot be read says nothing.
    """
    roots = [kiro_home()]
    if work_dir:
        roots.append(Path(work_dir) / ".kiro")
    budget = [SCAN_ENTRY_CAP]
    measured: list[tuple[Path, int, Path]] = []
    seen: set[Path] = set()
    for root in roots:
        if not _is_real_directory(root):
            continue
        try:
            real = root.resolve()
        except OSError:
            continue
        if real in seen:
            continue
        seen.add(real)
        for name in WATCHED_SUBDIRS:
            watched = root / name
            if _is_real_directory(watched):
                files, heaviest = _measure(watched, budget)
                measured.append((watched, files, heaviest))
    if sum(files for _, files, _ in measured) < CROWDED_FILE_COUNT:
        return []
    truncated = budget[0] <= 0
    measured.sort(key=lambda row: row[1], reverse=True)
    return [
        CrowdedDirectory(path=path, files=files, heaviest=heaviest, truncated=truncated)
        for path, files, heaviest in measured[:NAMED_DIRECTORIES]
        if files
    ]


def describe(crowded: CrowdedDirectory, show: Callable[[Path], str] = str) -> str:
    """One line naming *crowded*, its file count and the subdirectory holding most of it.

    *show* renders each path; pass an escaping renderer where the line reaches a terminal.
    """
    count = f"at least {crowded.files}" if crowded.truncated else f"{crowded.files}"
    where = (
        "" if crowded.heaviest == crowded.path else f", most of them in {show(crowded.heaviest)}"
    )
    return f"{show(crowded.path)} holds {count} files{where}"
