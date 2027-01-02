"""A Bot's capability read, bounded and logged, for the GET routes that wait on it.

The Abilities pane, its worker-kit read and the ``get_member_capabilities`` guide
tool each wait on a read that can outlast them: it stats, resolves and matches
files, so a hung mount or a large catalog holds it for as long as they take. The
route gives up at :data:`GET_TIMEOUT_SECS` and answers 503
``capabilities_unavailable``; the read is left to its thread, since a GET writes
nothing. That thread is one of :func:`capability_read_executor`'s, so reads a
hung folder holds fill only that pool, never the loop's default executor the
rest of the gateway shares, and a Bot with :data:`_MAX_READS_PER_BOT` reads not
yet done is answered without another, so one hung Bot cannot fill that pool.
Both outcomes are logged with the Bot and the time spent, so the gateway log
says which Bot was slow and by how much.
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Callable, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# The module's own clock binding, so a test can move it without moving the
# event loop's.
_monotonic = time.monotonic

# How long a capability GET waits for its read. Shorter than the dashboard's own
# deadline on the same read (``ABILITIES_READ_TIMEOUT_MS``), so the coded 503 is
# what the pane normally shows.
GET_TIMEOUT_SECS = 20.0

#: The ``reason`` a 503 carries when the read did not finish in time, so the
#: pane can say why instead of only that it failed.
TIMED_OUT = "timed_out"

# A started read cannot be stopped, so this caps how many reads hung folders
# hold at once. Sized like the default executor, so this pool is never fuller
# than that one would be with the same reads on it. A read that finds every
# worker held waits its deadline in the queue and answers the same 503.
_MAX_READ_WORKERS = min(32, (os.cpu_count() or 1) + 4)
_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()

# The Bot of each read submitted and not yet done. A Bot with this many is
# answered without another read, so one hung Bot holds at most this many
# workers; an open of the Abilities pane sends two.
_MAX_READS_PER_BOT = 3
_in_flight: dict[object, str] = {}
_in_flight_lock = threading.Lock()


def capability_read_executor() -> ThreadPoolExecutor:
    """Return the pool capability reads run on, creating it on first use.

    Threads are named ``mc-capread``.
    """
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_READ_WORKERS, thread_name_prefix="mc-capread"
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


def _forget(key: object) -> None:
    with _in_flight_lock:
        _in_flight.pop(key, None)


async def bounded_read(
    read: Callable[[str], _T], member: str, *, what: str, timeout: float | None = None
) -> _T:
    """``read(member)`` off the event loop; ``TimeoutError`` after *timeout* seconds.

    *timeout* defaults to :data:`GET_TIMEOUT_SECS`, read at call time. A read
    past the deadline is logged when the route gives up, and again with its
    real duration when it finishes. While :data:`_MAX_READS_PER_BOT` of
    *member*'s reads are not yet done, ``TimeoutError`` comes at once and
    *read* is not called.
    """
    limit = GET_TIMEOUT_SECS if timeout is None else timeout
    started = _monotonic()
    pool = capability_read_executor()
    key = object()
    with _in_flight_lock:
        full = sum(m == member for m in _in_flight.values()) >= _MAX_READS_PER_BOT
        if not full:
            _in_flight[key] = member
    if full:
        logger.warning(
            "%s read for Bot %r not started: %d earlier reads of it have not finished; "
            "answered 503 capabilities_unavailable",
            what,
            member,
            _MAX_READS_PER_BOT,
        )
        raise TimeoutError

    def _run() -> _T:
        try:
            return read(member)
        finally:
            elapsed = _monotonic() - started
            if elapsed > limit:
                logger.warning(
                    "%s read for Bot %r finished after %.1f s, past the %.0f s limit",
                    what,
                    member,
                    elapsed,
                    limit,
                )

    future = pool.submit(functools.partial(copy_context().run, _run))
    # Added before ``wrap_future``'s own callback, so the read is forgotten before
    # its caller resumes; a read cancelled in the queue is forgotten too.
    future.add_done_callback(lambda _: _forget(key))
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), limit)
    except TimeoutError:
        logger.warning(
            "%s read for Bot %r did not finish in %.0f s; answered 503 capabilities_unavailable",
            what,
            member,
            limit,
        )
        raise


def timed_out_for_model(member: str) -> str:
    """The ``error`` a model-facing route answers when the read timed out.

    The ``get_member_capabilities`` tool hands ``error`` to the model as is, so
    it says what happened and what to tell the user: a bare code invites a
    retry loop on a read that will time out the same way.
    """
    return (
        f"capabilities_unavailable: reading the abilities of Bot {member!r} did not "
        f"finish in {GET_TIMEOUT_SECS:.0f} s. A Bot with many added abilities, or a "
        "folder on a slow or unreachable drive, can take this long. Do not retry in "
        "a loop. Tell the user the read timed out, that the Bot editor's Abilities "
        "pane has a Try again button, and that the gateway log names the Bot and "
        "how long the read took."
    )


async def shown_bot_file(member: str) -> str:
    """Where *member*'s own file is, as a refusal shows it, or ``""``.

    Worked out off the event loop and within the read deadline: it loads the
    config and stats the file. Past the deadline the refusal names no file.
    """
    from kiro_crew.agent_capabilities_fields import shown_file

    try:
        return await bounded_read(shown_file, member, what="Bot file location")
    except TimeoutError:
        return ""
