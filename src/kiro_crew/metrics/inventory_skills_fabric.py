"""The installed-skills gauge's loader, with the Runtime Fabric on.

The gauge reads every five minutes for as long as the gateway lives. Its list stays as long
as a walk would find the same files: each folder the last walk could enter, each link and
each ``SKILL.md`` still carries the mark it had just before that walk. The files are asked
and not the index's epoch: a skill copied in by hand moves no counter of Crew's.

Nothing that could not be read for a moment is kept. The marks and the walk each list every
folder, and a walk is kept only when both found the same files.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable
from pathlib import Path
from time import time as wall_clock
from typing import Optional

from kiro_crew.platform.context import current_context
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
        marks, files = _marks((self._dir, *self._extra_paths))
        rows = super()._iter_uncached(project_key)
        settled = all(mark is None or max(mark[:2]) < newest for mark in marks.values())
        found = {_leads_to(path)[0] for _name, path, _within in rows}
        self._walked = (rows, marks) if settled and files == found else None
        return rows

    def _request_catalog_refresh(self, project_key: str) -> threading.Event | None:
        # Which skills an app hides is kept per list: read anew, as it is for a new walk's list.
        self._visible_memo = {}
        return super()._request_catalog_refresh(project_key)

    def _run_catalog_build(self, project_key: str, generation: int) -> None:
        """The base loader's build, left out while a walk would find what the held list names.

        On the loader's worker like the walk, so a folder on a mount that hangs holds up no
        reading.
        """
        walked = self._walked
        with self._catalog_lock:
            held = self._iter_cache.get(project_key)
        if (
            walked is None
            or held is None
            or held[1] is not walked[0]  # the rows of that walk were thrown away
            or self._edition_moved()
            or any(_mark(path) != mark for path, mark in walked[1].items())
        ):
            return super()._run_catalog_build(project_key, generation)
        with self._catalog_lock:
            entry = self._catalog_refreshes.pop(project_key, None)
        if entry is not None:
            entry[0].set()

    def _edition_moved(self) -> bool:
        """Whether the edition names other skill folders than this loader walks.

        The build that follows screens them. This does not: the screening asks the path
        resolver, and one question at each reading starts all its children anew.
        """
        try:
            named = current_context().mcp_tooling.extra_skills()
            folders = dict.fromkeys(Path(path).expanduser().resolve() for path in named)
            found = [p for p in folders if p not in self._configured_extra_paths and p.is_dir()]
        except Exception:  # noqa: BLE001 -- the build asks again, and tells what is wrong
            return True
        return found != self._edition_extra_paths


def _marks(roots: Iterable[Path]) -> tuple[dict[str, _Mark], set[str]]:
    """The mark of every path a walk of *roots* looks at, and the skill files it lists."""
    marks: dict[str, _Mark] = {}
    files: set[str] = set()
    for root in roots:
        allowed = (os.path.realpath(root), *_trusted_skill_roots())
        entered: set[str] = set()
        todo = [str(root)]
        while todo:
            path = todo.pop()
            real, followed = _leads_to(path)
            # As if nothing were there, where that could not be read: the next reading
            # sees that there is.
            marks[path] = _mark(path) if followed else None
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
            except OSError as err:
                if os.path.basename(path) == "SKILL.md":
                    files.add(real)
                if not isinstance(err, (NotADirectoryError, FileNotFoundError)):
                    marks[path] = None
    return marks, files


def _leads_to(path: str | Path) -> tuple[str, bool]:
    """Where *path* leads, and whether every link on its way could be read.

    Python takes a name it cannot look at for a folder of that place, or raises when it
    cannot read the link itself.
    """
    try:
        return os.path.realpath(path, strict=True), True
    except OSError:
        pass
    try:
        return os.path.realpath(path), False
    except OSError:
        return str(path), False


def _mark(path: str) -> _Mark:
    """What tells that *path* changed, a link followed; ``None`` when nothing is there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev
