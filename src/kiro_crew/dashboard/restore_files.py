"""The startup restore's file reads, and what one of them may cost the other chats.

A file can stop answering while the rest of its folder is fine (:mod:`history_patience`), or
answer and then take very long. The restore reads one chat after another, so such a file would
hold every chat behind it and everything that waits for the last one. Two things keep it to its
own chat:

* :meth:`RestoreFiles.in_turn` runs the build of one chat and lets the next one begin after
  ``OTHERS_WAIT_S``. The slow one goes on beside the others.
* :meth:`RestoreFiles.read` gives a file up that has not answered after ``ANSWER_LIMIT_S``, and
  one that answers but is not read to its end after ``READ_LIMIT_S``. It raises
  :class:`NoAnswer` then, and the restore goes on without the chat.

After ``SILENT_MAX`` such *files* it is the folder that does not answer, and
:class:`FolderNotAnswering` fails the restore. A file is counted once, however many reads waited
for it, and only the one that was really in hand: three chats that wait behind the same file are
one. The time a read waits for a pass over every transcript is not its file's and is not
counted (``history_patience.Reader``). Nor does the fold of the session tree, which has a limit
of its own, cost a chat its place.

The reads have worker threads of their own, so many that a file which holds one takes none
from another chat. A read that is given up keeps its thread until the file answers, so in the
loop's shared pool it would take a place from everything else, and the process could not exit
before the file answered.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import math
from collections.abc import Callable, Collection, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, ParamSpec, TypeVar

from kiro_crew import history_patience
from kiro_crew.history_patience import (  # noqa: F401 - re-exported
    FolderNotAnswering,
    NoAnswer,
    Reader,
)

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: How often a read that takes longer than this is looked at: what it waits for can change.
_LOOK_S = 0.5
#: The most threads of one :class:`RestoreFiles`: more than there are open chats, because all
#: of them can need one file. One is started only when none is free, so a healthy start has one
#: or two.
_THREADS = 512


async def _wait(answer: asyncio.Future[_T], seconds: float | None) -> None:
    await asyncio.wait({answer}, timeout=seconds)


def _read_out(answer: asyncio.Future[_T]) -> None:
    """Take a late answer's error, so nothing logs it as one nobody looked at."""
    if not answer.cancelled():
        answer.exception()


class _Turn:
    """The reads of one chat, one after the other."""

    __slots__ = ("chat", "over", "waited")

    def __init__(self, chat: str) -> None:
        self.chat = chat
        #: Set once the next chat may have its turn.
        self.over = asyncio.Event()
        #: How long the reads before the present one waited for their files.
        self.waited = 0.0


class RestoreFiles:
    """The reads of one try of the restore, both passes together. Close it at the end.

    *limit_s* is all the time the files of one chat get, for a caller with a limit of its own:
    one that leaves the chat to a later try, or one that waits as long as it takes (``inf``).
    *slow* are the chats whose files have kept the others waiting before: they go on beside
    them from the start.
    """

    def __init__(
        self, *, limit_s: float | None = None, slow: Collection[str] = frozenset()
    ) -> None:
        self._limit_s = limit_s
        self._slow = slow
        self._held = history_patience.HeldWait()
        self._pool: ThreadPoolExecutor | None = None
        self._opening = asyncio.Lock()
        #: The builds :meth:`in_turn` began whose end nobody has seen.
        self._turns: dict[asyncio.Task[None], _Turn] = {}
        #: The files that have kept the others waiting for as long as they may.
        self._waited_for: set[str] = set()
        #: The files that cost their chat its place. A read that waited for something unnamed
        #: counts as a file of its own.
        self._silent: set[object] = set()
        #: The chats the restore went on without because a file they need was silent.
        self.unanswered: set[str] = set()

    @property
    def no_answers(self) -> int:
        """How many files gave no answer."""
        return len(self._silent)

    @property
    def beside(self) -> set[str]:
        """The chats whose build goes on beside the others."""
        return {turn.chat for turn in self._turns.values()}

    async def in_turn(self, chat: str, build: Coroutine[Any, Any, None]) -> None:
        """Run *build*, the build of *chat*, until the next chat may have its turn.

        That is at its end, or once its files have kept the others waiting for
        ``OTHERS_WAIT_S``: at once for a file that has done so before. Raises what it raises,
        and what one that went on beside has raised since. The caller waits for those
        (:meth:`one_ends`) or stops them (:meth:`stop`). Cancelled, it stops them all.
        """
        turn = _Turn(chat)
        task = asyncio.create_task(build, name=f"saved-chat: {chat}")
        self._turns[task] = turn
        task.add_done_callback(lambda _task: turn.over.set())
        if chat in self._slow:
            turn.over.set()
        try:
            await turn.over.wait()
            self._take_out_the_ended()
        except asyncio.CancelledError:
            await self.stop()
            raise

    def next_may_begin(self) -> None:
        """The build this is called in waits for something else than a file: the next chat may
        have its turn now."""
        turn = self._turn_of(asyncio.current_task())
        if turn is not None:
            turn.over.set()

    def holds_up_the_next(self) -> bool:
        """Whether the build this is called in still keeps the next chat waiting: it began in
        :meth:`in_turn`, and the next chat has not had its turn yet."""
        turn = self._turn_of(asyncio.current_task())
        return turn is not None and not turn.over.is_set()

    async def one_ends(self) -> None:
        """Return once a build that goes on beside has ended. Raises what it raised."""
        await asyncio.wait(self._turns, return_when=asyncio.FIRST_COMPLETED)
        self._take_out_the_ended()

    def _take_out_the_ended(self) -> None:
        for task in [task for task in self._turns if task.done()]:
            task.result()
            del self._turns[task]

    async def stop(self) -> None:
        """End every build that still goes on. Never raises what one of them raised. The
        chats stay in :attr:`beside`: none of them has come back."""
        for task in self._turns:
            task.cancel()
            task.add_done_callback(_read_out)
        if self._turns:
            await asyncio.wait(self._turns)

    async def read(self, read: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
        """*read* in a worker thread. :class:`NoAnswer` once a file it needs is over its limit,
        and at once when that file has cost another chat its place here."""
        async with self._opening:
            if self._pool is None:
                # Off the loop: building a pool starts its threads.
                self._pool = await asyncio.to_thread(_new_pool)
        reader = Reader()

        def _read() -> _T:
            with reader, history_patience.sharing_held_wait(self._held):
                return self._read_what_answers(functools.partial(read, *args, **kwargs))

        asked: Future[_T] = self._pool.submit(contextvars.copy_context().run, _read)
        answer = asyncio.wrap_future(asked)
        answer.add_done_callback(_read_out)
        turn = self._turn_of(asyncio.current_task()) or _Turn("")
        while not asked.done() and (left := self._left(reader, turn)) > 0:
            await _wait(answer, None if left == math.inf else min(left, _LOOK_S))
        turn.waited += reader.waited()
        if asked.done():
            try:
                return asked.result()
            except NoAnswer as silence:
                self._count(silence.path or silence)
                raise
        reason = "a file gives no answer" if reader.unanswered() else "a file is read too slowly"
        path = reader.give_up()
        self._count(path or asked)
        raise NoAnswer(reason, path)

    def _turn_of(self, task: asyncio.Task[Any] | None) -> _Turn | None:
        return None if task is None else self._turns.get(task)

    def _read_what_answers(self, read: Callable[[], _T]) -> _T:
        """*read*, and once more for each file it was refused that answers in time. BLOCKING.

        A file is refused as soon as somebody has gone on without it, which a pass does long
        before the chat of that file has to."""
        waited_for: set[str] = set()
        while True:
            try:
                return read()
            except NoAnswer as refused:
                path = refused.path
                if not path or path in self._silent or path in waited_for:
                    raise
                waited_for.add(path)
                if not history_patience.until_answered(path):
                    raise

    def _left(self, reader: Reader, turn: _Turn) -> float:
        """How long until somebody goes on without this read. 0 when its own chat does now."""
        path = reader.path
        if path in self._silent:
            return 0.0  # the chats that need one file go without it together
        waited, unanswered = turn.waited + reader.waited(), reader.unanswered()
        if self._limit_s is not None:
            left = self._limit_s - max(waited, unanswered)
        elif reader.has_its_own_limit:
            left = history_patience.READ_LIMIT_S
        else:
            left = reader.left(turn.waited)
        if turn.over.is_set():
            return left
        others = history_patience.OTHERS_WAIT_S - max(waited, unanswered)
        if others > 0 and path not in self._waited_for:
            return min(left, others)
        if left > 0 and turn.chat:
            logger.info(
                "The restore goes on beside saved chat %s, which waits for %s",
                turn.chat,
                path or "no file",
            )
        if path:
            self._waited_for.add(path)
        turn.over.set()
        return left

    def _count(self, silent: object) -> None:
        self._silent.add(silent)
        if len(self._silent) >= history_patience.SILENT_MAX:
            raise FolderNotAnswering(f"{len(self._silent)} saved chats' files did not answer")

    def close(self) -> None:
        """Let the threads go. One still in a read ends when its file answers."""
        if self._pool is not None:
            self._pool.shutdown(wait=False)


def _new_pool() -> ThreadPoolExecutor:
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    return EnqueueOnlyThreadPoolExecutor(
        max_workers=_THREADS, thread_name_prefix="mc-restore", join_at_exit=False
    )
