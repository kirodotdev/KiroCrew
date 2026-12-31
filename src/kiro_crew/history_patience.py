"""A transcript that never answers costs one thread, and holds nobody else up.

A file can stop answering while its folder is fine: one a virus scanner or another program
holds, one only the cloud has, one on a mount that went away. ``open``, or the first read
after it, then never returns, and nothing can interrupt it. Two rules keep that to the one
thread that asked:

* :func:`asked` goes around the open and the first read of a transcript. Once somebody has
  waited :data:`SILENT_AFTER_S` for a file it is *silent*: every other read of it is refused
  at once with :class:`NoAnswer`, an ``OSError``, so it reads as a file that cannot be read
  now. When the first read gets its answer the file is readable again, and whoever can wait
  for that does so in :func:`until_answered`.
* :func:`read_each` is for a pass over many transcripts, which often holds a lock that every
  other reader waits for. It reads on a thread of its own and goes on without a silent file,
  so the pass always ends.

Whoever waits for another thread's reads has that thread inside a :class:`Reader`, which says
which file it has in hand and how long it has waited. The start does so for each saved chat
(:mod:`kiro_crew.dashboard.restore_files`). A file that has answered and is still being read
is slow, not silent: nobody is refused it.

Every limit on a file is one of the numbers below. Which of them applies when is said once, in
history.md, "No file can hold the restore".

A folder that answers for none of its files is :class:`FolderNotAnswering`.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from types import TracebackType
from typing import IO, Any, Generic, TypeVar

logger = logging.getLogger(__name__)

K = TypeVar("K")
T = TypeVar("T")

#: How long a pass waits for one file. It counts as silent from then on.
SILENT_AFTER_S = 3.0
#: The same once a pass has met a silent file and others have answered it since.
_NEXT_SILENT_AFTER_S = 0.5
#: How long the chats behind one chat wait for its files.
OTHERS_WAIT_S = 5.0
#: How long a file may take to answer before its own chat goes without it. From the first
#: read that asked for it, whoever that was. A pass gives a file as long once it has answered.
ANSWER_LIMIT_S = 15.0
#: How long the files of one chat may take in all, when they do answer.
READ_LIMIT_S = 60.0
#: This many files without an answer are their folder: in a row in one pass, or in one try of
#: the start's restore.
SILENT_MAX = 3
#: This many silent files in one pass are the folder too: each one costs a thread.
SILENT_IN_A_PASS_MAX = 32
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

    __slots__ = ("_outer", "_reader", "answered", "given_up", "heard", "path", "since")

    def __init__(self, path: str) -> None:
        self.path = path
        self.since = 0.0
        #: Whoever waited for this read went on without it (:meth:`Reader.give_up`).
        self.given_up = False
        #: Set once the file has answered this read.
        self.answered = threading.Event()
        #: The file has answered, and the thread reads the rest of it.
        self.heard = False
        self._reader: Reader | None = None
        self._outer: _Asked | None = None

    def __enter__(self) -> _Asked:
        if is_silent(self.path):
            raise NoAnswer("the file gives no answer", self.path)
        self.since = time.monotonic()
        self._reader = _readers.get(threading.get_ident())
        if self._reader is not None:
            self._outer = self._reader._take(self)
        _first.setdefault(self.path, self)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._answered()
        if self._reader is not None:
            self._reader._put_back(self._outer)

    def heard_from(self, handle: IO[Any]) -> None:
        """Wait for the first bytes *handle* gives from here. What follows is not a wait for
        the file's answer: a long transcript may take as long as it takes."""
        peek = getattr(getattr(handle, "buffer", handle), "peek", None)
        if peek is not None:
            peek(1)
        self.heard = True
        self._answered()

    def _answered(self) -> None:
        if _first.get(self.path) is self:
            del _first[self.path]
        self.answered.set()


class HeldWait:
    """The one wait for files other programs hold (``history_metadata_line.wait_out_hold``)
    that every read of a pass, or of the start's restore, takes its part of: many held files
    must not add their waits together."""

    __slots__ = ("spent",)

    def __init__(self) -> None:
        self.spent = 0.0


_held_wait: contextvars.ContextVar[HeldWait | None] = contextvars.ContextVar(
    "transcript_held_wait", default=None
)


def shared_held_wait() -> HeldWait | None:
    """The wait this read shares with others, None for a read of its own, as a turn's is."""
    return _held_wait.get()


@contextlib.contextmanager
def sharing_held_wait(held: HeldWait) -> Iterator[None]:
    """Have the reads in here share *held*."""
    token = _held_wait.set(held)
    try:
        yield
    finally:
        _held_wait.reset(token)


class Reader:
    """A thread that reads for somebody else, and how long it has waited for that so far.

    The thread is inside it (``with``). Whoever waits for the thread asks it from outside.
    The clock stands still while the thread waits for a pass (:func:`read_each`), its own or
    one whose lock it needs: a pass ends whatever its files do.
    """

    __slots__ = ("_file", "_outer", "_since", "_spent", "has_its_own_limit")

    def __init__(self) -> None:
        #: What the thread waits for now ends at a limit of its own (:func:`its_own_limit`).
        self.has_its_own_limit = False
        #: The file in hand: the thread waits for its answer, or reads it.
        self._file: _Asked | None = None
        #: Since when it has had that one in hand, or none.
        self._since = time.monotonic()
        #: How long it had waited until then.
        self._spent = 0.0
        self._outer: Reader | None = None

    def __enter__(self) -> Reader:
        me = threading.get_ident()
        self._outer = _readers.get(me)
        _readers[me] = self
        self._since = time.monotonic()
        return self

    def __exit__(self, *_error: object) -> None:
        me = threading.get_ident()
        if self._outer is None:
            _readers.pop(me, None)
        else:
            _readers[me] = self._outer

    def _take(self, file: _Asked) -> _Asked | None:
        """*file* is in hand from now on. Returns the one it is read inside of."""
        outer = self._file
        if outer is None:
            self._note(self._without_a_file())
        self._file = file
        return outer

    def _put_back(self, outer: _Asked | None) -> None:
        if outer is None:
            self._note(time.monotonic() - self._since)
        self._file = outer

    def _note(self, waited: float) -> None:
        # In this order: somebody else reads both, and must not count the time twice.
        self._since = time.monotonic()
        self._spent += waited

    @property
    def path(self) -> str:
        """The file in hand, ``""`` when there is none."""
        file = self._file
        return "" if file is None else file.path

    def has_heard(self) -> bool:
        """Whether the file in hand has answered, and is being read."""
        file = self._file
        return file is not None and file.heard

    def waited(self) -> float:
        """How long the thread has been at it."""
        if self._file is None:
            return self._spent + self._without_a_file()
        return self._spent + time.monotonic() - self._since

    def unanswered(self) -> float:
        """How long what the thread waits for has given no sign: a file since the first read
        that asked for it. 0 for a file that has answered and is being read."""
        file = self._file
        if file is None:
            return self._without_a_file()
        if file.heard:
            return 0.0
        return time.monotonic() - _first.get(file.path, file).since

    def _without_a_file(self) -> float:
        return 0.0 if _passes else time.monotonic() - self._since

    def _waited_for_what_has_ended(self) -> None:
        """What it waited for without a file in hand is over, and was none of its files."""
        if self._file is None:
            self._since = time.monotonic()

    def left(self, before: float = 0.0) -> float:
        """How long the chat this is read for still waits for the thread. *before* is what
        other reads of the same chat have waited."""
        return min(ANSWER_LIMIT_S - self.unanswered(), READ_LIMIT_S - before - self.waited())

    def give_up(self) -> str:
        """Whoever waits for the thread goes on without it. Returns the file in hand, ``""``
        when there is none. One that has not answered is silent from now on."""
        file = self._file
        if file is None:
            return ""
        if not file.heard:
            _first.get(file.path, file).given_up = True
        return file.path


#: Per file, the oldest wait for its answer. Single dict operations, so no lock.
_first: dict[str, _Asked] = {}  # process-cache-ok: a read takes its own entry out when it ends
#: Per thread, who reads on it.
_readers: dict[int, Reader] = {}  # process-cache-ok: a reader takes its own entry out
#: How many :func:`read_each` are under way.
_passes: set[object] = set()  # process-cache-ok: a pass takes its own mark out when it ends


@contextlib.contextmanager
def its_own_limit() -> Iterator[None]:
    """Around a wait of this thread for something that is no chat's file and has a limit of
    its own: whoever waits for the thread does not give it up for that."""
    reader = _readers.get(threading.get_ident()) or Reader()
    reader.has_its_own_limit = True
    try:
        yield
    finally:
        reader._waited_for_what_has_ended()
        reader.has_its_own_limit = False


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


def until_answered(path: str | os.PathLike[str]) -> bool:
    """Wait for the first answer of *path*, until it has been asked for
    :data:`ANSWER_LIMIT_S`, and return whether it came. BLOCKING. True at once when nobody
    waits for the file.

    For what one chat cannot come back without: a pass goes on without a file much earlier.
    """
    first = _first.get(os.fspath(path))
    if first is None:
        return True
    reader = _readers.get(threading.get_ident())
    outer = None if reader is None else reader._take(first)
    try:
        _wait(first.answered, max(0.0, first.since + ANSWER_LIMIT_S - time.monotonic()))
    finally:
        if reader is not None:
            reader._put_back(outer)
    return first.answered.is_set()


def until_all_answered() -> None:
    """:func:`until_answered` for every file somebody waits for now. BLOCKING."""
    for path in list(_first):
        until_answered(path)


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
        patient: bool,
    ) -> None:
        self._patient = patient
        self._held = shared_held_wait() or HeldWait()
        self._read = read
        self._items = items
        self._name = name
        self._late = late
        self._lock = threading.Lock()
        self._ended = threading.Event()
        #: The thread in charge. One that is given up on finds another here.
        self._reader: object = None
        #: That thread once it has an item in hand, else None.
        self._reading: Reader | None = None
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
            # Never longer than the next file may be silent: this one may end meanwhile. The
            # files of one chat may all be silent for as long as this one.
            _wait(self._ended, left if self._patient else min(left, SILENT_AFTER_S))
            self._go_on_without_a_silent_one()
        if self._error is not None:
            raise self._error
        return self._got

    def _left(self) -> float:
        """How much longer the item in hand may take. Under the lock."""
        if self._patient:
            return ANSWER_LIMIT_S if self._reading is None else self._reading.left()
        if self._reading is not None and self._reading.has_heard():
            return self._since + ANSWER_LIMIT_S - time.monotonic()  # slow, not silent
        others_answer = self._silent and not self._in_a_row
        limit = _NEXT_SILENT_AFTER_S if others_answer else SILENT_AFTER_S
        return self._since + limit - time.monotonic()

    def _start(self) -> None:
        reader = object()
        with self._lock:
            self._reader = reader
            self._reading = None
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
        with sharing_held_wait(self._held), Reader() as reading:
            while True:
                with self._lock:
                    if self._reader is not reader:
                        return
                    self._at += 1
                    if self._at >= len(self._items):
                        self._ended.set()
                        return
                    item = self._items[self._at]
                    self._reading = reading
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
            if self._reading is None:
                # The host has not let the thread run yet: no file was asked.
                self._since = time.monotonic()
                return
            self._silent += 1
            self._in_a_row += 1
            self._reader = None
            self._reading.give_up()
            silent = self._name(self._items[self._at])
            whole_folder = self._in_a_row >= SILENT_MAX or self._silent >= SILENT_IN_A_PASS_MAX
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
    patient: bool = False,
) -> list[tuple[K, T]]:
    """*read* of each of *items* in order, without the ones that give no answer. BLOCKING.

    *read* runs on another thread, one item at a time, and must be free to: it may not count
    on a lock the caller holds. What it raises ends the pass and is raised here. *name* says
    which file an item is, for the log. *late* is called, on that thread, when an item the
    pass went on without has been read after all. *patient*, the items are the files of one
    chat, and get the time those get.

    Raises :class:`FolderNotAnswering` when :data:`SILENT_MAX` items in a row give
    no answer.
    """
    if not items:
        return []
    if patient:  # nobody else waits for the files of one chat
        return _Pass(read, items, name, late, patient).run()
    mark = object()
    _passes.add(mark)
    try:
        return _Pass(read, items, name, late, patient).run()
    finally:
        for reader in list(_readers.values()):
            reader._waited_for_what_has_ended()
        _passes.discard(mark)
