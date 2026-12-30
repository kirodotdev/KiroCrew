"""Embed a lesson after its save has answered, off the request path.

A ``learn_add`` on a private (V2) store needs no vector before it answers: that
store's ``write_lesson`` runs only the exact-rule pass, and the exact-rule pass
reads text. So the route writes the row with a NULL vector and hands its key
here. This module runs the standing repair sweep's own lesson step
(``_backfill_lesson_embeddings``) for that store, with the key queued first
(``queue_fresh_vectors``): one code path fills the vector, whether it comes from
here or from the gateway's paced repair visit.

- At most one job per store. A save that lands while its store's job runs is
  served by that job, instead of starting a second one.
- The jobs run one at a time on a thread of their own, never the event loop's
  default pool, so a slow inference queue cannot hold the threads other requests
  need.
- A job steps aside while a re-embed sweep runs: that sweep covers every row.
- The sweep embeds at ``PRIORITY_BULK``: a ``memory_recall`` waiting on the model
  goes first.
- :func:`stop` ends it with the gateway. A key it never reached keeps its NULL
  vector, which the repair visit fills on a later start; there is no second
  repair path.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

logger = logging.getLogger(__name__)

#: Rows one pass of a job embeds before it checks for more work and the stop.
_ROWS_PER_PASS = 8

_lock = threading.Lock()
_stopping = threading.Event()
_pool: ThreadPoolExecutor | None = None
#: ``id(store)`` -> (store, the job's own token), while that store's job runs.
_running: dict[int, tuple[Any, object]] = {}
#: Moves at every :func:`stop`, so a job a stop left running never runs again.
_generation = 0


def _executor() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-lesson-embed")
    return _pool


def schedule(store: Any, key: str) -> bool:
    """Queue *key*'s vector on *store*; True when a job will look at it.

    Called under no lock the caller holds. Never raises: a key that is not
    scheduled keeps its NULL vector for the repair visit.
    """
    from kiro_crew.vector_memory_runtime.embedding_repair import queue_fresh_vectors

    try:
        queue_fresh_vectors(store, "directive", [key])
        with _lock:
            if _stopping.is_set():
                return False
            # The key is queued before this lock is taken, and a job decides to
            # end under it: a running job either sees the key or has already
            # left, and then this starts the next one.
            if id(store) in _running:
                return True
            token = object()
            _running[id(store)] = (store, token)
            try:
                _executor().submit(_run, store, token, _generation)
            except Exception:
                _running.pop(id(store), None)
                raise
        return True
    except Exception:  # noqa: BLE001 - the repair visit still fills the row
        logger.debug("Lesson embed not scheduled; the repair visit fills it", exc_info=True)
        return False


def _fresh_lessons(store: Any) -> bool:
    fresh = getattr(store, "_fresh_vectors", None)
    return isinstance(fresh, dict) and bool(fresh.get("directive"))


def _end(store: Any, token: object) -> None:
    """Drop *store*'s entry when it is still this job's; the caller holds ``_lock``."""
    entry = _running.get(id(store))
    if entry is not None and entry[1] is token:
        del _running[id(store)]


def _run(store: Any, token: object, generation: int) -> None:
    # Each pass serves queued keys first. A pass whose queued keys all turned out
    # filled or deleted pages on into the backlog for at most ``_ROWS_PER_PASS``
    # rows: work the repair visit would do next anyway. The job stops once no key
    # is queued, so it never drains the backlog itself.
    from kiro_crew.embeddings import reembed_progress

    def should_stop() -> bool:
        return _stopping.is_set() or _generation != generation

    try:
        while not should_stop() and store.embed_fn is not None:
            if reembed_progress().is_active():
                break
            with _lock:
                if not _fresh_lessons(store):
                    _end(store, token)
                    return
            store._backfill_lesson_embeddings(
                None, pace=True, max_rows=_ROWS_PER_PASS, should_stop=should_stop
            )
    except Exception:  # noqa: BLE001 - a closed or failing store waits for the repair visit
        logger.debug("Lesson embed job ended early", exc_info=True)
    finally:
        with _lock:
            _end(store, token)


def stop(*, wait: bool = False) -> None:
    """End every job with the gateway; queued jobs that never started are dropped.

    *wait* blocks until a running job has returned; the gateway does not wait,
    since the job checks the stop between rows.
    """
    global _pool, _generation
    _stopping.set()
    with _lock:
        _generation += 1
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=True)
    with _lock:
        _running.clear()


def resume() -> None:
    """Accept jobs again, for a gateway started after :func:`stop` in this process."""
    _stopping.clear()
