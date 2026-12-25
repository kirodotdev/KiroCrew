"""How the store-art prewarm waits on its batch of owner-credentialed clones.

The listing that missed the index cache waits :data:`_PREWARM_LISTING_WAIT`; a batch
still running then goes on in a task held in :data:`_PREWARM_BACKGROUND` until
:data:`_PREWARM_BATCH_BUDGET`. :mod:`store_art` builds the rows and the workers; this
module owns the waits, the budget cancel and the bounded cleanup.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.apps.registry_pipeline import _FACADE
from kiro_crew.apps.registry_pipeline.checkout import _KILL_GRACE_PERIOD
from kiro_crew.pre_exec_stops import register_pre_exec_stop

logger = logging.getLogger(_FACADE)

#: Seconds the listing that missed the index cache waits for the prewarm batch. A
#: batch still running then goes on in a background task (:data:`_PREWARM_BACKGROUND`)
#: with the same workers until :data:`_PREWARM_BATCH_BUDGET`: a remote-forge clone can
#: take ten seconds, so a batch that had to end here warmed a handful of rows per
#: fresh fetch. Past this wait no stale row (art cached, manifest aged) is started, so
#: a refresh, which ages every manifest, does not re-clone the index in the background.
_PREWARM_LISTING_WAIT = 20.0

#: Seconds the whole prewarm batch may take, from its start: the CANCELLATION deadline
#: for its clones, not a ceiling on the wait. At the deadline the batch is cancelled
#: and its cleanup (process-group kill, scratch-dir removal) is settled in a SEPARATE
#: phase bounded by :data:`_PREWARM_CLEANUP_BUDGET`, then DETACHED if still running: a
#: single ``asyncio.wait_for`` over the gather would await that unbounded cleanup
#: inside the same call. Ten minutes covers a :data:`_PREWARM_MAX_ROWS` window of cold
#: rows at ~10 s a clone and :data:`_PREWARM_CONCURRENCY` width. Rows still cold then
#: wait for the next fresh fetch; cancelling a clone is safe because ``checkout``'s git
#: runner kills the process group and the fetch removes its scratch clone in ``finally``.
_PREWARM_BATCH_BUDGET = 600.0

#: Registry name -> the task finishing its batch after the listing stopped waiting.
#: Held so the loop keeps it alive and so the registry's next batch cancels it first:
#: one registry never has more than :data:`_PREWARM_CONCURRENCY` clones in flight.
_PREWARM_BACKGROUND: dict[str, asyncio.Task[Any]] = {}

#: Registry name -> every owner of that registry not yet finished, the replaced ones
#: still settling their clones included. A new owner waits on all of them, not only on
#: the one it replaced, so no chain of replacements lets two pools overlap.
_PREWARM_OWNERS: dict[str, set[asyncio.Task[Any]]] = {}

#: Set by the pre-exec stop: once the gateway is exiting or restarting, no new owner
#: is created, so no clone can start after the stop took its snapshot.
_PREWARM_CLOSED: set[str] = set()

#: The pre-exec stop's name in the gateway's exit and restart logs.
_PREWARM_STOP_NAME = "Store art prewarm"


#: Seconds the batch's post-budget CANCELLATION and cleanup phase may take before the
#: listing request stops waiting for it. Once :data:`_PREWARM_BATCH_BUDGET` fires, the
#: in-flight clones are cancelled and each ``_fetch_owner_tier_store_assets`` runs its
#: ``finally`` -> :func:`_rmtree_force_settled`: a process-group kill (whose own grace
#: is ``checkout._KILL_GRACE_PERIOD``, currently 5 s) followed by a scratch-dir
#: ``rmtree``. That settle is otherwise UNBOUNDED, so a hanging forge plus a slow
#: filesystem turns a cold App Store load into a multi-tens-of-seconds stall on top of
#: the batch budget. This bounds it: the cleanup phase gets its own budget, and on
#: expiry the still-running cleanup is DETACHED into a background task so the request
#: returns. Set to twice the process-kill grace -- the floor is ``_KILL_GRACE_PERIOD``
#: (a single kill grace), and one clone's kill-then-rmtree can legitimately take a bit
#: more than one grace, so a value below it would abandon cleanups that were about to
#: finish; well above it just delays the return with nothing left to wait on.
_PREWARM_CLEANUP_BUDGET = float(2 * _KILL_GRACE_PERIOD)


#: Cleanup tasks detached when :data:`_PREWARM_CLEANUP_BUDGET` expires, held so the
#: event loop does not garbage-collect a still-running task (``asyncio`` keeps only a
#: weak reference to a bare ``create_task`` result). Each task removes itself on
#: completion. The detached work is idempotent -- ``_rmtree_force_settled`` tolerates
#: an already-removed scratch dir under the system tempdir -- so a detached cleanup
#: finishing after the request returned is safe, and a test can await this set to
#: observe the finish.
_PENDING_PREWARM_CLEANUPS: set[asyncio.Task[Any]] = set()


def _retrieve_batch_cancellation(batch: asyncio.Future[Any]) -> None:
    """Mark a cancelled prewarm batch's outcome as retrieved.

    ``asyncio.gather`` records a requested cancellation with
    ``set_exception(CancelledError())``, not ``cancel()``, so a batch the budget or an
    outer cancel stopped finishes holding an exception nobody reads. At GC the loop
    handler then logs ``_GatheringFuture exception was never retrieved`` and
    ``crash_guard`` writes an ``ASYNCIO UNHANDLED`` record to ``crash.log`` for an
    outcome this module expects and handles. That cancellation is consumed silently;
    any other exception (only a programming error can
    reach the gather, since ``_worker`` swallows per-row failures) is logged here,
    because reading it to check its type clears the never-retrieved report. On the
    in-budget path ``batch.result()`` re-raises the same error to the caller, so such
    an error is reported twice; that is accepted, because only a programming error
    reaches the gather and a cancel path has no other reader.
    """
    if batch.cancelled():
        return
    exc = batch.exception()
    if exc is not None and not isinstance(exc, asyncio.CancelledError):
        logger.error("store art prewarm batch failed: %r", exc, exc_info=exc)


def _detach_prewarm_cleanup(unfinished: asyncio.Future[Any]) -> None:
    """Move a still-running post-budget cleanup off the request path.

    *unfinished* is the gather of the batch's workers, cancelled at the batch budget
    and still settling its clones' cleanup when :data:`_PREWARM_CLEANUP_BUDGET`
    expired. Wrapping it in a background task, retained in :data:`_PENDING_PREWARM_CLEANUPS`
    until it completes, lets the listing request return while the cleanup finishes on
    its own. Logged once so a persistently slow cleanup is visible.
    """

    async def _finish() -> None:
        try:
            await unfinished
        except (asyncio.CancelledError, Exception):
            # The workers were already cancelled; this only drains their cleanup.
            # Any residue (a cancellation re-raise, an OSError from a torn-down
            # scratch dir) is nothing the returned request can act on.
            pass

    task = asyncio.ensure_future(_finish())
    _PENDING_PREWARM_CLEANUPS.add(task)
    task.add_done_callback(_PENDING_PREWARM_CLEANUPS.discard)
    logger.warning(
        "store art prewarm: cleanup exceeded its %.0fs budget; detached to finish in the "
        "background so the listing request returns",
        _PREWARM_CLEANUP_BUDGET,
    )


async def _settle_cancelled_prewarm_batch(batch: asyncio.Future[Any]) -> None:
    """Cancel *batch* and wait at most :data:`_PREWARM_CLEANUP_BUDGET` for its cleanup.

    ``asyncio.wait`` -- not ``wait_for(shield(batch))`` -- reports the batch's own
    unwinding ``CancelledError`` by its absence from ``done``, so it is never mistaken
    for a cancellation of the caller, which still propagates. A cleanup still running
    at the deadline is DETACHED.
    """
    batch.cancel()
    done, _pending = await asyncio.wait({batch}, timeout=_PREWARM_CLEANUP_BUDGET)
    if batch not in done:
        _detach_prewarm_cleanup(batch)


async def _cancel_prewarm_batch_at_budget(
    registry_name: str,
    batch: asyncio.Future[Any],
    budget_spent: list[bool],
    landed: list[str],
    total: int,
) -> None:
    """Stop *batch* at its budget; each row cancelled mid-clone gets its budget mark."""
    budget_spent.append(True)
    await _settle_cancelled_prewarm_batch(batch)
    logger.warning(
        "store art prewarm: registry %r exceeded its %.0fs batch budget; "
        "%d row(s) fetched, %d left cold until the next fresh fetch",
        registry_name,
        _PREWARM_BATCH_BUDGET,
        len(landed),
        total - len(landed),
    )


class _PrewarmBatchState:
    """What one prewarm batch shares between its listing, its owner and its workers.

    Lists, not rebound flags: the registry facade forbids ``nonlocal`` rebinds.
    """

    def __init__(self) -> None:
        self.landed: list[str] = []
        # Set once the batch budget runs out, before the workers are cancelled.
        self.budget_spent: list[bool] = []
        # Set once the listing stopped waiting.
        self.listing_gone: list[bool] = []
        # Loop time the whole prewarm, scan included, must end by.
        self.deadline = asyncio.get_running_loop().time() + _PREWARM_BATCH_BUDGET


async def _finish_prewarm_batch(
    registry_name: str, batch: asyncio.Future[Any], state: _PrewarmBatchState, total: int
) -> int:
    """Let *batch* run until its budget; a cancel of the owner marks no row.

    Called by the owner right after it creates *batch*, with no ``await`` between, so
    a cancel of the owner always reaches this handler. A crash of the gather itself
    (only a programming error reaches it, since each worker swallows its row's failure)
    is raised from here.
    """
    try:
        left = max(0.0, state.deadline - asyncio.get_running_loop().time())
        await asyncio.wait({batch}, timeout=left)
        if not batch.done():
            await _cancel_prewarm_batch_at_budget(
                registry_name, batch, state.budget_spent, state.landed, total
            )
            return len(state.landed)
    except asyncio.CancelledError:
        await _settle_cancelled_prewarm_batch(batch)
        raise
    for outcome in batch.result():
        if isinstance(outcome, BaseException):
            raise outcome
    logger.info(
        "store art prewarm: registry %r fetched %d of %d row(s)",
        registry_name,
        len(state.landed),
        total,
    )
    return len(state.landed)


def _forget_background(registry_name: str, task: asyncio.Task[Any]) -> None:
    """Drop *task* from :data:`_PREWARM_BACKGROUND` once it ends, unless replaced."""
    if _PREWARM_BACKGROUND.get(registry_name) is task:
        del _PREWARM_BACKGROUND[registry_name]
    owners = _PREWARM_OWNERS.get(registry_name)
    if owners is not None:
        owners.discard(task)
        if not owners:
            del _PREWARM_OWNERS[registry_name]
    if not task.cancelled() and task.exception() is not None:
        logger.error("store art prewarm owner failed: %r", task.exception())


async def _owned_prewarm(
    older: set[asyncio.Task[Any]],
    run: Any,
    state: _PrewarmBatchState,
) -> int:
    """The owner's body: let every *older* owner settle, then run the batch.

    Each older owner was cancelled and settles its clones' kill and cleanup within
    :data:`_PREWARM_CLEANUP_BUDGET` (a cleanup still running then is detached), so its
    clones and this owner's do not overlap.
    """
    if older:
        await asyncio.wait(older, timeout=_PREWARM_CLEANUP_BUDGET)
    # The deadline bounds the scan too: one that outlives it is cancelled, which
    # releases the index and starts no further reads.
    left = max(0.0, state.deadline - asyncio.get_running_loop().time())
    try:
        job = await asyncio.wait_for(run(state), timeout=left)
    except asyncio.TimeoutError:
        return 0
    # Drop the scan callable, which holds the full index, before the workers run.
    del run
    return 0 if job is None else int(await job())


async def _run_prewarm_owner(registry_name: str, run: Any) -> int:
    """Run one prewarm of *registry_name* in an owner task; wait for it as the listing does.

    The owner is created, registered in :data:`_PREWARM_BACKGROUND` and the previous
    owner cancelled in one step with no ``await``, BEFORE the row scan or any worker
    exists: every fresh fetch supersedes the older one, a cancelled owner that never ran
    leaves no worker behind, and the scan, the workers and the budget all run inside the
    owner, so a cancel of the owner always reaches them. A budget at most as long as the
    listing wait is waited out here, in one bounded call. Returns the rows landed when
    the listing stops waiting.
    """
    if _PREWARM_CLOSED:
        return 0
    state = _PrewarmBatchState()
    _stop_background_prewarm(registry_name)
    owners = _PREWARM_OWNERS.setdefault(registry_name, set())
    older = {task for task in owners if not task.done()}
    owner = asyncio.ensure_future(_owned_prewarm(older, run, state))
    owners.add(owner)
    _PREWARM_BACKGROUND[registry_name] = owner
    # Registered at import too (end of this module); registering again here keeps it
    # in place if the registry was reset. It replaces the same stop, safe to repeat.
    register_pre_exec_stop(_PREWARM_STOP_NAME, _stop_all_prewarms)
    owner.add_done_callback(lambda done: _forget_background(registry_name, done))
    wait = _PREWARM_LISTING_WAIT if _PREWARM_LISTING_WAIT < _PREWARM_BATCH_BUDGET else None
    try:
        await asyncio.wait({owner}, timeout=wait)
    except asyncio.CancelledError:
        # Cancelled from OUTSIDE (a gateway shutdown mid cold load): stop the owner and
        # give its cleanup its bounded settle before the original cancel propagates.
        _cancel_once(owner)
        await asyncio.wait({owner}, timeout=_PREWARM_CLEANUP_BUDGET)
        raise
    if owner.done():
        return len(state.landed) if owner.cancelled() else int(owner.result())
    state.listing_gone.append(True)
    logger.info(
        "store art prewarm: registry %r fetched %d row(s); the rest go on in the background",
        registry_name,
        len(state.landed),
    )
    return len(state.landed)


async def _stop_all_prewarms() -> None:
    """Cancel every unfinished prewarm owner and wait for their clones to settle.

    Each owner's cancel runs its workers' handlers: the clone's process-group kill and
    the scratch checkout's removal. The wait is bounded by
    :data:`_PREWARM_CLEANUP_BUDGET`; a cleanup still running then is the detached one
    :func:`_detach_prewarm_cleanup` already holds.
    """
    _PREWARM_CLOSED.add("stopping")
    _PREWARM_BACKGROUND.clear()
    owners = {task for tasks in _PREWARM_OWNERS.values() for task in tasks if not task.done()}
    for task in owners:
        _cancel_once(task)
    if owners:
        await asyncio.wait(owners, timeout=_PREWARM_CLEANUP_BUDGET)


def _stop_background_prewarm(registry_name: str) -> None:
    """Cancel *registry_name*'s background batch, if one runs on this event loop."""
    task = _PREWARM_BACKGROUND.pop(registry_name, None)
    # A task left by another (closed) event loop cannot be cancelled from this one.
    if task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop():
        _cancel_once(task)


def _cancel_once(task: asyncio.Task[Any]) -> None:
    """Cancel *task* unless a cancel is already in flight.

    A second cancel would interrupt the owner's bounded wait on its workers' cleanup,
    so the owner would end while a clone is still being killed; every stopper waits on
    the owner instead.
    """
    if not task.cancelling():
        task.cancel()


# A background owner outlives the listing, so the gateway's exit and in-place restart
# stop it, as they stop every owner of a child the exec would orphan. Registered when
# the registry is imported, at gateway start, so the stop closes admission even when
# a restart begins before the first owner exists.
register_pre_exec_stop(_PREWARM_STOP_NAME, _stop_all_prewarms)
