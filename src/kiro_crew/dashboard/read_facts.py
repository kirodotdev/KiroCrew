"""What one build read, written down so a later request can ask whether it all still holds.

``dashboard.prepared_view`` sends a built answer again only while nothing its build read
has changed. A build notes each input here BEFORE it uses it, and :meth:`ReadFacts.hold`
asks every one of them again. An input changed while the build ran was noted in its old
state, so the next check finds it.

**Why equal notes prove an equal input.**

* :meth:`stat` notes the followed ``stat`` of a file: kind, device, inode, size, change and
  modification time. Every write, rename, link and permission change of a file moves its
  change time, and no POSIX call sets that time back. Two writes inside one clock tick
  leave it equal, so a file changed less than :data:`SETTLE_NS` before the build began
  proves nothing and the facts never hold (git's rule for a racy index).
* :meth:`names` notes the same stamp of a folder. Adding, removing, renaming or relinking
  an entry moves it, so it covers the name and the link text of every direct child.
* :meth:`component` notes one step of a path resolution: that the name is no link, or which
  link it is. A link's text is fixed for the life of its inode. A folder that many steps
  pass through is noted with :meth:`names` instead, which covers all of them in one stamp.
  A file :meth:`stat` noted needs no step: taking its name away from it, for a link or for
  anything else, moves its change time.
* :meth:`value` notes a small reading a worker thread can take again, compared with ``==``.
  :meth:`awaited` is the same for a reading that is a coroutine of the event loop.
* :meth:`live` notes an in-memory reading of this process, such as the count every writer of
  a store moves before its own answer is sent. It is asked on the event loop before the files,
  so after such a write no file is asked about, and once more after them.

A path whose ``stat`` fails is noted by the error number, so its appearance is a change. A
*read* that fails on a file or folder that is there is no such fact: another program may hold
it, or this process may be out of descriptors, and no stamp moves when that ends. The build
calls :meth:`unprovable` for it.

A path looked at twice keeps its first note; a second look that differs is a change the build
may have read half of, so those facts prove nothing.

An input found changed ends the facts for good, also when it later reads the same again. So a
part that several answers share is asked about once after a change, not by each of them.

On Windows ``st_ctime_ns`` is the creation time, so there only the size, the identity and the
modification time speak for a file, and a rewrite that restores all three is not seen. So
there facts end :data:`UNSEEN_REWRITE_AGE_S` after the oldest reading behind them
(:attr:`ReadFacts.read_at`), however many answers were built one from another since.

A build that read something it could not note calls :meth:`unprovable`. Facts also prove
nothing until :meth:`seal` says the build noted all it read, so a stand-in for a build, which
never calls it, is never kept.

Facts belong to one build on one thread; after :meth:`seal` they only answer.
"""

from __future__ import annotations

import os
import stat as stat_module
import time
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.history_cache import retained_bytes
from kiro_crew.history_settled import SETTLED_NS

#: A file or folder changed this recently may change again without its stamp moving.
SETTLE_NS = SETTLED_NS
#: Direct children of one folder noted one by one before the folder's own stamp covers the
#: rest. A folder such as ``$HOME`` moves its stamp for files no build reads, so the stamp
#: stands in only where it saves many questions.
_CHILDREN_BEFORE_FOLDER = 32
_WINDOWS = os.name == "nt"
#: How long a reading is used where no stamp shows a rewrite that restores size and
#: modification time (Windows). ``None``: for as long as its facts hold.
UNSEEN_REWRITE_AGE_S = 60.0 if _WINDOWS else None

_Stamp = tuple[int, ...]


def _stamp(st: os.stat_result) -> _Stamp:
    return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _step_stamp(st: os.stat_result) -> _Stamp:
    """One path step: a folder's contents may change, a link's identity may not."""
    kind = stat_module.S_IFMT(st.st_mode)
    if kind == stat_module.S_IFDIR:
        return (kind, st.st_dev, st.st_ino)
    return (kind, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)


def _errno(exc: OSError | ValueError) -> _Stamp:
    return (-1, getattr(exc, "errno", None) or 0)


def _now(path: str, look: Callable[[str], os.stat_result], shape: Callable[..., _Stamp]) -> _Stamp:
    try:
        return shape(look(path))
    except (OSError, ValueError) as exc:
        return _errno(exc)


def _used_up(read_at: float, share: float) -> bool:
    """Whether *share* of the time a reading taken at *read_at* may be used is over."""
    limit = UNSEEN_REWRITE_AGE_S
    return limit is not None and time.monotonic() - read_at > limit * share


def used_up(read_at: float) -> bool:
    """Whether a reading taken at *read_at* has to be taken again (:data:`UNSEEN_REWRITE_AGE_S`)."""
    return _used_up(read_at, 1)


def half_used(read_at: float) -> bool:
    """Whether a new build reads again instead of resting on a reading taken at *read_at*.

    An answer ends with its oldest reading. Were readings taken over until their last moment,
    each would end at a time of its own, and every end would be one more build.
    """
    return _used_up(read_at, 0.5)


class ReadFacts:
    """The inputs of one build. See the module docstring for what each note proves."""

    __slots__ = (
        "_awaited",
        "_began_ns",
        "_children",
        "_files",
        "_folders",
        "_held",
        "_identities",
        "_live",
        "_parts",
        "_proven",
        "_sealed",
        "_steps",
        "_values",
        "_weight",
        "read_at",
    )

    def __init__(self) -> None:
        self._began_ns = time.time_ns()
        #: When the oldest reading behind these facts was taken, on the monotonic clock.
        self.read_at = time.monotonic()
        self._files: dict[str, _Stamp] = {}
        #: The device and inode of every file :meth:`stat` noted.
        self._identities: set[tuple[int, int]] = set()
        self._folders: dict[str, _Stamp] = {}
        self._steps: dict[str, _Stamp] = {}
        self._children: dict[str, int] = {}
        self._values: list[tuple[Callable[[], Any], Any]] = []
        self._live: list[tuple[Callable[[], Any], Any]] = []
        self._awaited: list[tuple[Callable[[], Awaitable[Any]], Any]] = []
        self._parts: list[ReadFacts] = []
        self._proven = True
        self._sealed = False
        self._held: tuple[object, ...] = ()
        self._weight: int | None = None

    def _settled(self, st: os.stat_result) -> None:
        changed = max(st.st_mtime_ns, st.st_ctime_ns) if _WINDOWS else st.st_ctime_ns
        if changed > self._began_ns - SETTLE_NS:
            self._proven = False

    def _note(self, notes: dict[str, _Stamp], path: str, stamp: _Stamp) -> None:
        if notes.setdefault(path, stamp) != stamp:
            self._proven = False

    def stat(self, path: str) -> os.stat_result:
        """``os.stat(path)``, noted. Raises what ``os.stat`` raises, with the error noted."""
        try:
            st = os.stat(path)
        except (OSError, ValueError) as exc:
            self._note(self._files, path, _errno(exc))
            raise
        self._note(self._files, path, _stamp(st))
        if st.st_ino:  # some filesystems report 0 for every file
            self._identities.add((st.st_dev, st.st_ino))
        self._settled(st)
        return st

    def names(self, folder: str) -> None:
        """Note the names in *folder*. Call it before listing the folder."""
        if folder in self._folders:
            return
        try:
            st = os.stat(folder)
        except (OSError, ValueError) as exc:
            self._folders[folder] = _errno(exc)
            return
        self._folders[folder] = _stamp(st)
        self._settled(st)

    def component(self, folder: str, path: str, st: os.stat_result | OSError | ValueError) -> None:
        """Note the step *path*, a direct child of *folder*, as ``lstat`` just answered it."""
        file: tuple[int, int] | None = None
        if isinstance(st, os.stat_result):
            if stat_module.S_ISREG(st.st_mode):
                file = (st.st_dev, st.st_ino)
            stamp = _step_stamp(st)
        else:
            stamp = _errno(st)
        if self._covers(folder, path, stamp, file):
            return
        if isinstance(st, os.stat_result) and stat_module.S_ISLNK(st.st_mode):
            self._settled(st)
        self._note(self._steps, path, stamp)
        seen = self._children[folder] = self._children.get(folder, 0) + 1
        if seen >= _CHILDREN_BEFORE_FOLDER:
            # Steps through this folder from here on are read after its stamp.
            self.names(folder)

    def _covers(self, folder: str, path: str, stamp: _Stamp, file: tuple[int, int] | None) -> bool:
        """Whether a change of the step *path*, seen as *stamp*, already ends these facts.

        A part was noted earlier. Had the step changed since, the part would not hold.
        """
        return (
            folder in self._folders
            or file in self._identities
            or self._steps.get(path) == stamp
            or any(part._covers(folder, path, stamp, file) for part in self._parts)
        )

    def value(self, ask: Callable[[], Any], seen: Any) -> None:
        """Note *seen*, what *ask* answers now. *ask* may block; it runs on a worker thread."""
        self._values.append((ask, seen))

    def awaited(self, ask: Callable[[], Awaitable[Any]], seen: Any) -> None:
        """Note *seen*, what awaiting *ask* answers now."""
        self._awaited.append((ask, seen))

    def live(self, ask: Callable[[], Any], seen: Any) -> None:
        """Note *seen*, what *ask* answers now from this process's memory, without blocking."""
        self._live.append((ask, seen))

    def include(self, part: ReadFacts) -> None:
        """This build used the result *part* stands for, so it holds only while *part* does."""
        self._parts.append(part)
        self.as_old_as(part.read_at)

    def as_old_as(self, read_at: float) -> None:
        """The build used a reading taken at *read_at*, so its facts are no younger."""
        self.read_at = min(self.read_at, read_at)

    def was_there(self, path: str) -> bool:
        """Whether :meth:`stat` found *path* when it noted it."""
        return self._files.get(path, (-1,))[0] != -1

    def unprovable(self) -> None:
        """The build read something no note can vouch for; its answer is used once."""
        self._proven = False

    def seal(self, *held: object) -> None:
        """The build noted everything it read. *held* is what its questions hold beside it."""
        self._held = held
        self._sealed = True

    @property
    def provable(self) -> bool:
        """Whether a later :meth:`hold` can ever say yes."""
        return self._sealed and self._proven and all(part.provable for part in self._parts)

    def count(self) -> int:
        """How many questions :meth:`hold` asks when nothing changed. None: it needs no thread."""
        own = len(self._files) + len(self._folders) + len(self._steps) + len(self._values)
        return own + sum(part.count() for part in self._parts)

    def weight(self, counted: set[int]) -> int:
        """The bytes of the sealed notes. Facts in *counted* weigh nothing and the others join
        it, so answers that share facts are weighed once. The first call counts them, which takes
        milliseconds for a long list: not on the event loop."""
        if id(self) in counted:
            return 0
        counted.add(id(self))
        if self._weight is None:
            self._weight = retained_bytes(*(getattr(self, name) for name in self.__slots__))
            self._held = ()
        return self._weight + sum(part.weight(counted) for part in self._parts)

    def hold_live(self) -> bool:
        """Whether every in-memory fact still reads the same. Never blocks."""
        if not self._proven:
            return False
        if _used_up(self.read_at, 1):
            return self._same(False)
        try:
            return self._same(
                all(part.hold_live() for part in self._parts)
                and all(ask() == seen for ask, seen in self._live)
            )
        except Exception:  # noqa: BLE001 - a reading that fails is a reading that changed
            return self._same(False)

    async def hold_awaited(self) -> bool:
        """Whether every awaited fact still reads the same."""
        if not self._proven:
            return False
        try:
            for ask, seen in self._awaited:
                if await ask() != seen:
                    return self._same(False)
        except Exception:  # noqa: BLE001 - a reading that fails is a reading that changed
            return self._same(False)
        for part in self._parts:
            if not await part.hold_awaited():
                return self._same(False)
        return True

    def hold(self) -> bool:
        """Whether every blocking fact still reads the same. Run it on a worker thread."""
        if not self.provable:
            return False
        if _used_up(self.read_at, 1):
            return self._same(False)
        try:
            return self._same(
                all(ask() == seen for ask, seen in self._values)
                and all(_now(p, os.stat, _stamp) == seen for p, seen in self._folders.items())
                and all(_now(p, os.lstat, _step_stamp) == seen for p, seen in self._steps.items())
                and all(_now(p, os.stat, _stamp) == seen for p, seen in self._files.items())
                and all(part.hold() for part in self._parts)
            )
        except Exception:  # noqa: BLE001 - a reading that fails is a reading that changed
            return self._same(False)

    def _same(self, answer: bool) -> bool:
        """*answer*, and the end of these facts when it is no."""
        if not answer:
            self._proven = False
        return answer
