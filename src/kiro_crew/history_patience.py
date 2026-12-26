"""A transcript that never answers costs one thread, and holds nobody else up.

A file can stop answering while its folder is fine: one a virus scanner or another program
holds, one only the cloud has, one on a mount that went away. ``open``, or the first read
after it, then never returns, and nothing can interrupt it. Two rules keep that to the one
thread that asked:

* :func:`asked` goes around the open and the first read of a transcript. Once somebody has
  waited :data:`SILENT_AFTER_S` for a file it is *silent*: every other read of it is refused
  at once with :class:`NoAnswer`, an ``OSError``, so it reads as a file that cannot be read
  now. When the first read gets its answer the file is readable again.
* :func:`read_each` is for a pass over many transcripts, which often holds a lock that every
  other reader waits for. It reads on a thread of its own and goes on without a silent file,
  so the pass always ends.

A folder that answers for none of its files is :class:`FolderNotAnswering`.
"""

from __future__ import annotations

import contextvars
import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from types import TracebackType
from typing import IO, Any, Generic, TypeVar

logger = logging.getLogger(__name__)

K = TypeVar("K")
T = TypeVar("T")

#: How long somebody has waited for a file before it counts as silent.
SILENT_AFTER_S = 3.0
#: The same once a pass has met a silent file and others have answered it since.
_NEXT_SILENT_AFTER_S = 0.5
#: This many silent files in a row, with no answer in between, are the folder.
SILENT_IN_A_ROW_MAX = 3
#: This many silent files in one pass are the folder too: each one costs a thread.
_SILENT_IN_A_PASS_MAX = 32
#: The name of the threads :func:`read_each` reads on.
THREAD_NAME = "mc-transcripts"


class NoAnswer(OSError):
    """A file did not answer in time. *path* is the file, where it is known."""

    def __init__(self, message: str, path: str = "") -> None:
        super().__init__(message)
        self.path = path


class FolderNotAnswering(OSError):
    """Too many files did not answer: it is their folder that does not."""


class _Asked:
    """One thread's wait for the first answer of one file. Built by :func:`asked`."""

    __slots__ = ("_outer", "given_up", "path", "since")

    def __init__(self, path: str) -> None:
        self.path = path
        self.since = 0.0
        #: Whoever waited for this read went on without it (:func:`give_up`).
        self.given_up = False
        self._outer: _Asked | None = None

    def __enter__(self) -> _Asked:
        if is_silent(self.path):
            raise NoAnswer("the file gives no answer", self.path)
        self.since = time.monotonic()
        me = threading.get_ident()
        self._outer = _asking.get(me)
        _asking[me] = self
        _first.setdefault(self.path, self)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._answered()

    def heard_from(self, handle: IO[Any]) -> None:
        """Wait for the first bytes *handle* gives from here. What follows is not a wait for
        the file's answer: a long transcript may take as long as it takes."""
        peek = getattr(getattr(handle, "buffer", handle), "peek", None)
        if peek is not None:
            peek(1)
        self._answered()

    def _answered(self) -> None:
        if _first.get(self.path) is self:
            del _first[self.path]
        me = threading.get_ident()
        if _asking.get(me) is self:
            if self._outer is None:
                del _asking[me]
            else:
                _asking[me] = self._outer


#: Per file, the oldest wait for its answer. Single dict operations, so no lock.
_first: dict[str, _Asked] = {}  # process-cache-ok: a read takes its own entry out when it ends
#: Per thread, what it waits for.
_asking: dict[int, _Asked] = {}  # process-cache-ok: a read takes its own entry out when it ends
#: How many :func:`read_each` are under way.
_passes: set[object] = set()  # process-cache-ok: a pass takes its own mark out when it ends


def is_silent(path: str | os.PathLike[str]) -> bool:
    """Whether the transcript *path* gives no answer now, for a caller that was only told
    "unreadable" and must know why."""
    first = _first.get(os.fspath(path))
    return first is not None and (
        first.given_up or time.monotonic() - first.since >= SILENT_AFTER_S
    )


def asked(path: str | os.PathLike[str]) -> _Asked:
    """Around the open and the first read of the transcript *path*.

    Raises :class:`NoAnswer` on entry for a silent file. A read that goes on past the first
    line says so with :meth:`_Asked.heard_from`.
    """
    return _Asked(os.fspath(path))


def refuse_silent(path: str | os.PathLike[str]) -> None:
    """Raise :class:`NoAnswer` when *path* is silent."""
    if is_silent(path):
        raise NoAnswer("the file gives no answer", os.fspath(path))


def give_up(thread: int) -> str:
    """Whoever waits for *thread* goes on without it: the file it asked for is silent from
    now on. Returns that file, ``""`` when the thread waits for no file's answer."""
    ask = _asking.get(thread)
    if ask is None:
        return ""
    ask.given_up = True
    return ask.path


def passing() -> bool:
    """Whether a pass (:func:`read_each`) is under way: it ends whatever its files do, so a
    reader that waits for its result is not stuck."""
    return bool(_passes)


def _wait(ended: threading.Event, seconds: float) -> None:
    ended.wait(seconds)


class _Pass(Generic[K, T]):
    """One :func:`read_each`: the item in hand, and the thread that reads it."""

    def __init__(
        self,
        read: Callable[[K], T],
        items: Sequence[K],
        name: Callable[[K], str],
        late: Callable[[], None] | None,
    ) -> None:
        self._read = read
        self._items = items
        self._name = name
        self._late = late
        self._lock = threading.Lock()
        self._ended = threading.Event()
        #: The thread in charge. One that is given up on finds another here.
        self._reader: object = None
        #: Its id once it has an item in hand, else None.
        self._thread: int | None = None
        self._at = -1
        self._since = 0.0
        self._error: BaseException | None = None
        self._got: list[tuple[K, T]] = []
        self._silent = 0
        self._in_a_row = 0

    def run(self) -> list[tuple[K, T]]:
        self._start()
        while not self._ended.is_set():
            with self._lock:
                left = max(0.0, self._left())
            _wait(self._ended, left)
            self._go_on_without_a_silent_one()
        if self._error is not None:
            raise self._error
        return self._got

    def _left(self) -> float:
        """How much longer the item in hand may take. Under the lock."""
        others_answer = self._silent and not self._in_a_row
        limit = _NEXT_SILENT_AFTER_S if others_answer else SILENT_AFTER_S
        return self._since + limit - time.monotonic()

    def _start(self) -> None:
        reader = object()
        with self._lock:
            self._reader = reader
            self._thread = None
            self._since = time.monotonic()
        run = contextvars.copy_context().run
        thread = threading.Thread(
            target=run, args=(self._work, reader), name=THREAD_NAME, daemon=True
        )
        try:
            thread.start()
        except RuntimeError:
            # The host has no thread left: read here, as slow as the files are.
            self._work(reader)

    def _work(self, reader: object) -> None:
        while True:
            with self._lock:
                if self._reader is not reader:
                    return
                self._at += 1
                if self._at >= len(self._items):
                    self._ended.set()
                    return
                item = self._items[self._at]
                self._thread = threading.get_ident()
                self._since = time.monotonic()
            try:
                got = self._read(item)
            except BaseException as error:  # noqa: B036 - raised by the caller's run()
                with self._lock:
                    if self._reader is reader:
                        self._error = error
                        self._ended.set()
                        return
            else:
                with self._lock:
                    if self._reader is reader:
                        self._got.append((item, got))
                        self._in_a_row = 0
                        continue
            # The pass went on without this file, which has answered now.
            if self._late is not None:
                self._late()
            return

    def _go_on_without_a_silent_one(self) -> None:
        with self._lock:
            if self._ended.is_set() or self._left() > 0:
                return
            if self._thread is None:
                # The host has not let the thread run yet: no file was asked.
                self._since = time.monotonic()
                return
            self._silent += 1
            self._in_a_row += 1
            self._reader = None
            give_up(self._thread)
            silent = self._name(self._items[self._at])
            whole_folder = (
                self._in_a_row >= SILENT_IN_A_ROW_MAX or self._silent >= _SILENT_IN_A_PASS_MAX
            )
        logger.warning("Session file %s gives no answer; going on without it", silent)
        if whole_folder:
            raise FolderNotAnswering(f"{self._silent} session files gave no answer")
        self._start()


def read_each(
    read: Callable[[K], T],
    items: Sequence[K],
    *,
    name: Callable[[K], str] = str,
    late: Callable[[], None] | None = None,
) -> list[tuple[K, T]]:
    """*read* of each of *items* in order, without the ones that give no answer. BLOCKING.

    *read* runs on another thread, one item at a time, and must be free to: it may not count
    on a lock the caller holds. What it raises ends the pass and is raised here. *name* says
    which file an item is, for the log. *late* is called, on that thread, when an item the
    pass went on without has been read after all.

    Raises :class:`FolderNotAnswering` when :data:`SILENT_IN_A_ROW_MAX` items in a row give
    no answer.
    """
    if not items:
        return []
    mark = object()
    _passes.add(mark)
    try:
        return _Pass(read, items, name, late).run()
    finally:
        _passes.discard(mark)
