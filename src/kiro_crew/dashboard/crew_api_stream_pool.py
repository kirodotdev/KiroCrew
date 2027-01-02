"""How the Crew API runs work that takes ``RETENTION_LOCK``.

A write to an event stream or a kept record holds that lock until the disk answers, and a
disk can stop answering. Work that waits for the lock on the default executor would hold
its threads meanwhile, and with all of them held the whole gateway stops. So work that
takes the lock runs on the small pool for it
(:func:`kiro_crew.executors.crew_stream_executor`), through one of two functions:

* :func:`stream_ask` for what a request asks for. It has :data:`ASK_SECS` to start, the
  wait for a free thread included. After that it is given up and raises
  :class:`StreamBusy`, an ``OSError``, which the routes answer with
  ``503 instance_unavailable``. What was given up never runs, so the client can ask again.
  At most :data:`ASKS_MAX` asks are held at a time; one more is given up at once.
* :func:`stream_write` for what nobody can be told to ask again, such as the end of a turn
  or a step of a scheduled run. It is never given up: it waits its turn, also when the task
  that asked for it is cancelled.

An ask that started is waited for however long it takes: a 503 then would say that nothing
was done, which may be false.

An ask holds the lock for all of its work, so any other lock it takes comes second. Code
that takes both takes ``RETENTION_LOCK`` first, or the two can wait for each other.

shortcut: an ask that reads every record of a directory (the conversation list, a create)
or every turn of a conversation holds the lock for all of those reads. Past
:data:`ASK_SECS` of reading, others are answered 503 meanwhile; read in parts if stores
grow to that.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from typing import TYPE_CHECKING, Any, Final, ParamSpec, TypeVar

from kiro_crew.dashboard import crew_api_response_records as records
from kiro_crew.executors import submit_crew_stream

if TYPE_CHECKING:
    from aiohttp import web

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: How long an ask may wait to start. A chosen number, not a measured one.
ASK_SECS: Final = 5.0
#: Where a request keeps how much of :data:`ASK_SECS` its asks have left.
_LEFT_KEY: Final = "crew_api_stream_ask_left"
#: How many asks the pool holds, those given up that no thread has reached yet included.
#: What one of them asked for is let go as it is given up. A chosen number, not a measured one.
ASKS_MAX: Final = 1000

_asks = threading.BoundedSemaphore(ASKS_MAX)


class StreamBusy(OSError):
    """The work did not start in time, and never will: nothing of it was done."""


class _Start:
    """Whether a piece of work starts or is given up: the first to say so decides."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: When it was decided, on the ``time.monotonic`` clock.
        self.at: float | None = None

    def first(self) -> bool:
        with self._lock:
            if self.at is not None:
                return False
            self.at = time.monotonic()
            return True


def _heard(work: asyncio.Future[Any]) -> None:
    """Take the outcome of *work*, which nobody may be waiting for any more."""
    if not work.cancelled():
        work.exception()


def _submit_ask(run: Callable[[], _T]) -> asyncio.Future[_T]:
    """*run* on the pool, or :class:`StreamBusy` when it holds :data:`ASKS_MAX` asks. Never
    cancel the future: a cancelled one stays in the pool's queue and is not counted."""
    if not _asks.acquire(blocking=False):
        raise StreamBusy("too many requests wait for the event streams")
    try:
        queued = submit_crew_stream(run)
    except BaseException:
        _asks.release()
        raise
    queued.add_done_callback(lambda _done: _asks.release())
    work = asyncio.wrap_future(queued)
    work.add_done_callback(_heard)
    return work


async def stream_ask(
    request: web.Request | None, fn: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs
) -> _T:
    """Run *fn* under ``RETENTION_LOCK`` on the streams' pool, or raise :class:`StreamBusy`
    when it has not started within :data:`ASK_SECS`. The asks of one *request* share that
    time, so one that needs several is answered as soon as one that needs one. ``None``
    for a read that comes after a wait the client asked for, which has a time of its own."""
    left = ASK_SECS if request is None else request.get(_LEFT_KEY, ASK_SECS)
    until = time.monotonic() + left
    start = _Start()
    # Emptied when the ask is given up, so what stays in the queue holds nothing of it.
    asked = [functools.partial(copy_context().run, fn, *args, **kwargs)]

    def run() -> _T:
        if start.at is not None:  # given up in the queue: no wait for the lock either
            raise StreamBusy("given up before it started")
        if not records.RETENTION_LOCK.acquire(timeout=max(0.0, until - time.monotonic())):
            raise StreamBusy("the event streams are busy")
        try:
            if not start.first():
                raise StreamBusy("given up before it started")
            return asked[0]()
        finally:
            records.RETENTION_LOCK.release()

    work = _submit_ask(run)
    given_up = False
    try:
        await asyncio.wait({work}, timeout=left)
    finally:
        # Also on a cancel: a client that went away leaves nothing queued.
        given_up = not work.done() and start.first()
        if given_up:
            asked.clear()
        if request is not None:
            request[_LEFT_KEY] = max(0.0, until - (start.at or until))
    if given_up:
        raise StreamBusy("the event streams are busy")
    return await asyncio.shield(work)


async def stream_write(fn: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Run *fn*, which takes ``RETENTION_LOCK`` itself, on the streams' pool, however long
    that takes. A cancel ends the wait and not the work."""
    write = functools.partial(copy_context().run, fn, *args, **kwargs)
    work = asyncio.wrap_future(submit_crew_stream(write))
    work.add_done_callback(_heard)
    return await asyncio.shield(work)


__all__ = ["ASKS_MAX", "ASK_SECS", "StreamBusy", "stream_ask", "stream_write"]
