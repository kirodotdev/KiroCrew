"""The installed-skills gauge's loader, with the Runtime Fabric on.

The gauge reads every five minutes for as long as the gateway lives. Its list stays as long
as a walk would find the same files: each folder the last walk could enter, each link and
each ``SKILL.md`` still carries the mark it had just before that walk. The files are asked
and not the index's epoch: a skill copied in by hand moves no counter of Crew's.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable
from pathlib import Path
from time import time as wall_clock
from typing import Optional

from kiro_crew.security import is_sensitive_resolved_path
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills_discovery import _skippable_skill_dir, _trusted_skill_roots, _within_any

#: The coarsest step a file system's clock takes: two changes within one leave one mark.
_CLOCK_STEP_SECS = 2.0

_Mark = Optional[tuple[int, ...]]
_Rows = list[tuple[str, Path, Optional[str]]]


class WalkOnChangeSkillsLoader(SkillsLoader):
    """A loader whose expired list is walked again only when a file or a folder changed."""

    #: The rows of the last walk and the marks taken just before it, when those can vouch for it.
    _walked: tuple[_Rows, dict[str, _Mark]] | None = None

    def _iter_uncached(self, project_key: str | None = None) -> _Rows:
        newest = (wall_clock() - _CLOCK_STEP_SECS) * 1e9
        marks = _marks((self._dir, *self._extra_paths))
        rows = super()._iter_uncached(project_key)
        settled = all(mark is None or max(mark[:2]) < newest for mark in marks.values())
        self._walked = (rows, marks) if settled else None
        return rows

    def _request_catalog_refresh(self, project_key: str) -> threading.Event | None:
        walked = self._walked
        with self._catalog_lock:
            held = self._iter_cache.get(project_key)
        if (
            walked is not None
            and held is not None
            and held[1] is walked[0]  # a walk whose rows were thrown away vouches for no other list
            and not self._refresh_edition_paths()
            and all(_mark(path) == mark for path, mark in walked[1].items())
        ):
            return None
        return super()._request_catalog_refresh(project_key)


def _marks(roots: Iterable[Path]) -> dict[str, _Mark]:
    """The mark of every path a walk of *roots* looks at, entering the folders it enters."""
    marks: dict[str, _Mark] = {}
    for root in roots:
        allowed = (os.path.realpath(root), *_trusted_skill_roots())
        entered: set[str] = set()
        todo = [str(root)]
        while todo:
            path = todo.pop()
            marks[path] = _mark(path)
            real = os.path.realpath(path)
            if real in entered or not _within_any(real, allowed):
                continue
            if is_sensitive_resolved_path(real):
                continue
            entered.add(real)
            try:
                with os.scandir(path) as entries:
                    todo += [
                        entry.path
                        for entry in entries
                        if entry.name == "SKILL.md"
                        or not (
                            entry.is_file(follow_symlinks=False) or _skippable_skill_dir(entry.name)
                        )
                    ]
            except OSError:  # a file, or a folder the walk cannot read either
                continue
    return marks


def _mark(path: str) -> _Mark:
    """What tells that *path* changed, a link followed; ``None`` when nothing is there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev
