"""This process's own thread pool for Dev Fleet's blocking calls.

The built-in handed its blocking work (a ``git`` or service-manager probe, a pod
lookup, a directory walk, a process-tree kill) to Kiro Crew's shared
``kiro_crew.executors.subprocess_executor``, a private name. The app builds a pool of
its own instead, through the backend SDK's ``blocking_pool`` (App Kit level 68): a new
``EnqueueOnlyThreadPoolExecutor``, the class behind that shared pool, whose ``submit``
only enqueues the call and never waits on a thread start, so a call from the event
loop cannot stall it. It holds :data:`MAX_WORKERS` threads, as many as the shared pool
had at the pinned Kiro Crew, named ``dev-fleet_<n>``.

Dev Fleet runs in two processes, the gateway (its hook routes and agent verbs) and the
backend the gateway spawns, and each builds its own pool when it starts the app:
``gateway_hooks.on_startup`` and ``server.dev_fleet_startup`` call
:func:`start_blocking_executor`. Each shuts it down when the app stops:
``gateway_hooks.on_shutdown`` and ``server.dev_fleet_cleanup`` call
:func:`stop_blocking_executor`. A caller that runs before the start, as a test does,
builds the pool on its first call.

The pool only runs blocking callables handed to it from a coroutine with
``loop.run_in_executor``. None of them submits to this pool or waits on an event loop,
so a call never waits on another call queued behind it
(``test/test_dev_fleet_thread_pool.py`` pins both). Never make it a loop's default
executor: in the gateway that loop is the gateway's own.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.apps.builtins.dev_fleet._host import blocking_pool

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_WORKERS",
    "THREAD_NAME_PREFIX",
    "blocking_executor",
    "start_blocking_executor",
    "stop_blocking_executor",
]

#: The most threads the pool runs, as many as Kiro Crew's subprocess pool has at the
#: pinned commit (``executors._MAX_SUBPROCESS_WORKERS``, which the tests hold it equal
#: to), so as many blocking calls run at once as before and the rest queue behind them.
MAX_WORKERS = 8

#: The pool's thread names are ``dev-fleet_<n>``, its grower's ``dev-fleet_grow``.
THREAD_NAME_PREFIX = "dev-fleet"

_lock = threading.Lock()
_pool: ThreadPoolExecutor | None = None  # process-cache-ok: a worker pool, no per-test data


def blocking_executor() -> ThreadPoolExecutor:
    """This process's pool, built on the first call after a start or a stop.

    Building it starts its first worker and its grower thread on the calling thread;
    every ``submit`` after that only enqueues.
    """
    global _pool
    with _lock:
        if _pool is None:
            _pool = blocking_pool(MAX_WORKERS, THREAD_NAME_PREFIX)
        return _pool


def start_blocking_executor() -> None:
    """Build the pool when the app starts, so no request pays for its threads.

    Never raises: a host that refuses the threads now is asked again by the first
    blocking call, which fails where it would have failed on the shared pool, so the
    app's startup hooks keep running as before.
    """
    try:
        blocking_executor()
    except Exception:  # noqa: BLE001 - the first blocking call builds it again
        logger.warning("dev-fleet: the thread pool could not be built at start", exc_info=True)


def stop_blocking_executor() -> None:
    """Shut the pool down when the app stops; nothing to do when none was built.

    ``shutdown(wait=False)``: the loop never waits for a worker here. A call already
    handed to the pool still runs, queued or running, as it did on the shared pool, so
    a verb in flight when the app stops is not failed or cancelled midway. A call made
    after this builds a new pool, which the next stop shuts down.
    """
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False)
