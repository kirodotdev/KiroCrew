"""``ConversationLog.list_sessions_indexed`` for code on the event loop.

``asyncio.to_thread(log.list_sessions_indexed)`` holds a default-executor worker for the
whole call, and on a cold index the call waits on the listing index's lock while one
thread builds (``history_listing_index.SessionListingIndex._listing``). A burst of
listings then holds one worker per caller, behind one build. Moving the build elsewhere
would not free them: the callers still wait.

:func:`list_sessions_indexed` is single-flight per log and runs on the chat listing pool
(``chat_list_pool``, ``mc-chatlist``), so a burst holds at most one pool worker and no
default worker. :func:`run_on_listing_pool` runs the route's other listing reads there too.

* A call that arrives while a listing runs joins the NEXT one, not the running one: a
  listing that began before the call could miss a write the caller made just before it
  (the sync method shows a write through the log at once).
* Each caller gets its own copies of the rows, as the sync method returns them.
* A caller that is cancelled leaves the shared listing running for the others.
* A listing that raises raises to everyone who joined it, and the next call starts afresh.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from concurrent.futures import Future
from typing import Any, Callable, TypeVar

from kiro_crew.chat_list_pool import chat_list_executor, chat_list_pool_off_loop

_T = TypeVar("_T")

_lock = threading.Lock()
# Per log (by id: a flight holds its log, so the id cannot be reused while it is listed).
_running: dict[int, Future[list[Any]]] = {}  # process-cache-ok: flights end, no test data
_queued: dict[int, Future[list[Any]]] = {}  # process-cache-ok: flights end, no test data


def _launch(log: Any, key: int, flight: Future[list[Any]]) -> None:
    try:
        chat_list_executor().submit(_run, log, key, flight)
    except Exception as exc:  # noqa: BLE001 - a pool shutting down refuses work
        flight.set_exception(exc)
        _advance(log, key)


def _run(log: Any, key: int, flight: Future[list[Any]]) -> None:
    try:
        rows = log.list_sessions_indexed()
    except BaseException as exc:  # noqa: BLE001 - every joiner gets it
        flight.set_exception(exc)
    else:
        flight.set_result(rows)
    finally:
        _advance(log, key)


def _advance(log: Any, key: int) -> None:
    """The running flight ended: start the queued one, if any joined it."""
    with _lock:
        following = _queued.pop(key, None)
        if following is None:
            _running.pop(key, None)
        else:
            _running[key] = following
    if following is not None:
        _launch(log, key, following)


def _join(log: Any) -> Future[list[Any]]:
    key = id(log)
    with _lock:
        if key not in _running:
            flight: Future[list[Any]] = Future()
            _running[key] = flight
            start = True
        else:
            flight = _queued.get(key) or _queued.setdefault(key, Future())
            start = False
    if start:
        _launch(log, key, flight)
    return flight


async def list_sessions_indexed(log: Any) -> list[dict]:
    """``log.list_sessions_indexed()``, awaited with no default-executor worker held."""
    await chat_list_pool_off_loop()  # built off the loop; _join only submits
    rows = await asyncio.shield(asyncio.wrap_future(_join(log)))
    return [dict(row) if isinstance(row, dict) else row for row in rows]


async def run_on_listing_pool(func: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """``asyncio.to_thread`` on the listing pool, for a listing read that is not the indexed one.

    The direct scan and the per-row ownership check of an app-scoped listing, which read
    transcripts and must not fill the default executor either.
    """
    pool = await chat_list_pool_off_loop()
    call = functools.partial(contextvars.copy_context().run, func, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(pool, call)
