"""The startup restore's file reads, none of which can hold the start.

A file can stop answering while the rest of its folder is fine (:mod:`history_patience`).
The restore reads one chat after another, so such a file would hold every chat behind it and
everything that waits for the last one. :meth:`RestoreFiles.read` waits
:data:`ANSWER_LIMIT_S` for each read, and raises :class:`NoAnswer` after that: the restore
goes on without the chat. After :data:`NO_ANSWERS_MAX` silent *files* it is the folder that
does not answer, and :class:`FolderNotAnswering` fails the restore. A file is counted once,
however many reads waited for it, and only the one that was really being opened: three
chats that wait behind the same file are one silent file.

A read can also be busy with something that is no chat's file and that ends by itself: the
fold of the session tree (*meanwhile*), or a pass over every transcript, which goes on
without a silent one. The limit starts again until that is over.

The reads have worker threads of their own. A read that is given up keeps its thread until
the file answers, so in the loop's shared pool it would take a place from everything else,
and the process could not exit before the file answered.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import ParamSpec, TypeVar

from kiro_crew import history_patience
from kiro_crew.history_patience import FolderNotAnswering, NoAnswer  # noqa: F401 - re-exported

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: How long the restore waits for one read of one chat's file.
ANSWER_LIMIT_S = 15.0
#: After this many files without an answer the folder itself is not answering.
NO_ANSWERS_MAX = 3


async def _wait(answer: asyncio.Future[_T], seconds: float | None) -> None:
    await asyncio.wait({answer}, timeout=seconds)


def _read_out(answer: asyncio.Future[_T]) -> None:
    """Take a late answer's error, so nothing logs it as one nobody looked at."""
    if not answer.cancelled():
        answer.exception()


class RestoreFiles:
    """The reads of one try of the restore, both passes together. Close it at the end.

    Not *bounded*, a read waits for its file as long as that takes, still in a thread that
    holds nothing else up: for a chat read again after the restore. *limit_s* is another
    limit than :data:`ANSWER_LIMIT_S`. *meanwhile* says whether the read is busy with
    something that is no chat's file.
    """

    def __init__(
        self,
        *,
        bounded: bool = True,
        limit_s: float | None = None,
        meanwhile: Callable[[], bool] = lambda: False,
    ) -> None:
        self._bounded = bounded
        self._limit_s = limit_s
        self._meanwhile = meanwhile
        self._pool: ThreadPoolExecutor | None = None
        #: The files that gave no answer. A read that waited for something unnamed counts
        #: as a file of its own.
        self._silent: set[object] = set()
        #: The chats the restore went on without because a file they need was silent.
        self.unanswered: set[str] = set()

    @property
    def no_answers(self) -> int:
        """How many files gave no answer."""
        return len(self._silent)

    async def read(self, read: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
        """*read* in a worker thread, or :class:`NoAnswer` once the limit has passed, or at
        once when it needs a file that is known to be silent."""
        if self._pool is None:
            # Off the loop: building a pool starts its threads.
            self._pool = await asyncio.to_thread(_new_pool)
        thread: list[int] = []

        def _read() -> _T:
            thread.append(threading.get_ident())
            return read(*args, **kwargs)

        asked: Future[_T] = self._pool.submit(contextvars.copy_context().run, _read)
        answer = asyncio.wrap_future(asked)
        answer.add_done_callback(_read_out)
        limit = ANSWER_LIMIT_S if self._limit_s is None else self._limit_s
        await _wait(answer, limit if self._bounded else None)
        while not asked.done() and (self._meanwhile() or history_patience.passing()):
            await _wait(answer, limit)
        if asked.done():
            try:
                return asked.result()
            except NoAnswer as silence:
                self._count(silence.path or silence)
                raise
        path = history_patience.give_up(thread[0]) if thread else ""
        self._count(path or asked)
        raise NoAnswer(f"no answer within {limit:.0f}s", path)

    def _count(self, silent: object) -> None:
        self._silent.add(silent)
        if len(self._silent) >= NO_ANSWERS_MAX:
            raise FolderNotAnswering(f"{len(self._silent)} saved chats' files did not answer")

    def close(self) -> None:
        """Let the threads go. One still in a read ends when its file answers."""
        if self._pool is not None:
            self._pool.shutdown(wait=False)


def _new_pool() -> ThreadPoolExecutor:
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    # The last one never waits behind the reads that are stuck: with one more of those
    # the restore has failed.
    return EnqueueOnlyThreadPoolExecutor(
        max_workers=NO_ANSWERS_MAX, thread_name_prefix="mc-restore", join_at_exit=False
    )
