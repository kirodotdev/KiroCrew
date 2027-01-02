"""Calls on the cron pools whose wait for a worker and whose run are bounded apart.

The pools, their sizes and the bounds live in :mod:`kiro_crew.executors`, which also serves
every name here: import them from there. This module reads the pools and the bounds through
that module at each call, so a value replaced on it is the one a call uses.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

_T = TypeVar("_T")


class CronQueueTimeout(asyncio.TimeoutError):
    """A cron job never got a worker slot before its queue budget ran out.

    Subclasses :class:`asyncio.TimeoutError` on purpose: a caller that has not
    been taught about the queue phase still lands in its existing timeout
    handling rather than raising something nothing catches.  Callers that DO
    distinguish the two must order ``except CronQueueTimeout`` first.
    """

    def __init__(self, waited: float) -> None:
        # Short waits get decimals: `:.0f` would show a 0.3s wait as "queued 0s",
        # which reads as "did not wait at all".
        shown = f"{waited:.2f}" if waited < 10 else f"{waited:.0f}"
        super().__init__(f"queued {shown}s, never ran")
        self.waited = waited


class CronGateTimeout(CronQueueTimeout):
    """A fire-time gate exhausted its own EXECUTION bound without a verdict.

    Subclasses :class:`CronQueueTimeout` deliberately.  The gate's two bounds
    mean the same thing to a caller -- no verdict was reached, so the run never
    got to its dispatch decision -- and the callers already translate
    ``CronQueueTimeout`` into the ``run_never_started`` retention marker.  Making
    this a subclass is what reaches that handler WITHOUT widening it to every
    :class:`asyncio.TimeoutError`, which would also swallow
    :class:`CronGateWorkTimeout` below and retain a job that did reach its
    decision.
    """

    def __init__(self, waited: float) -> None:
        shown = f"{waited:.2f}" if waited < 10 else f"{waited:.0f}"
        # Deliberately NOT the "queued ..., never ran" wording: this call DID get
        # a worker, so reporting it as queued would misdescribe the fault.
        Exception.__init__(self, f"ran {shown}s without a verdict")
        self.waited = waited


class CronGateWorkTimeout(asyncio.TimeoutError):
    """The gate's own work raised a timeout -- it reached its work and failed there.

    Still an :class:`asyncio.TimeoutError` so any caller that already handles
    timeouts is unaffected, but deliberately NOT a :class:`CronQueueTimeout`: the
    gate got a worker and ran, so this is a failed dispatch DECISION, not a run
    that never started.  Marking it never-started would retain a job whose gate
    did execute, which is the opposite error to the one
    :class:`CronGateTimeout` fixes.
    """


async def run_in_cron_pool(
    func: Callable[..., _T],
    /,
    *args: Any,
    timeout: float | None,
    queue_timeout: float | None = None,
    executor: ThreadPoolExecutor | None = None,
) -> _T:
    """Run *func* on :func:`cron_executor`, charging *timeout* to EXECUTION only.

    ``loop.run_in_executor`` only SUBMITS work.  The cron pool is bounded at
    ``_MAX_CRON_WORKERS``, so when every worker is busy the call sits in the
    pool's queue having run no code at all -- yet ``asyncio.wait_for`` starts
    its stopwatch the moment it is awaited.  Timing the whole await therefore
    spends the job's own budget on queue wait and kills jobs that never ran a
    line, reporting them as if the job itself had overrun.

    So wait for a worker to actually pick the call up FIRST, untimed by
    *timeout*, and only then apply *timeout* to the execution, so a job delayed
    by transient contention runs instead of dying.

    The two phases fail differently, which is the other half of the point: a
    pool starved for the whole *queue_timeout* raises
    :class:`CronQueueTimeout` (``queued Ns, never ran``) rather than
    masquerading as N separate jobs that each overran.

    A call a worker claims right AT the deadline is routed to the execution
    phase rather than reported as a queue timeout.  It really did get a worker,
    and a thread cannot be interrupted, so calling it "never ran" would both
    misreport it and free the caller to start an overlapping run beside the one
    still executing.

    *queue_timeout* defaults to :data:`_CRON_QUEUE_WAIT_SECS`.  It is
    deliberately NOT derived from *timeout*: a 30s job behind a wedged worker
    should wait well past 30s and then run, not be killed on its own clock for
    something it did not do.

    *timeout* ``None`` leaves the execution phase unbounded, for a caller whose
    work bounds itself (the tool gate, :func:`run_in_tool_gate_pool`).

    *executor* defaults to :func:`cron_executor`.  It exists so the fire-time
    gate can reuse this two-phase discipline on its own pool
    (:func:`run_in_cron_gate_pool`) rather than carry a second copy of it: only
    the CONCURRENT future's ``cancel()`` can tell queued from claimed, and that
    is the subtle part worth having in one place.
    """
    from kiro_crew import executors as pools

    loop = asyncio.get_running_loop()
    if queue_timeout is None:
        queue_timeout = pools._CRON_QUEUE_WAIT_SECS
    started: asyncio.Future[None] = loop.create_future()

    def _mark_started() -> None:
        # May already be cancelled if the queue budget expired in the meantime.
        if not started.done():
            started.set_result(None)

    def _signal_then_run() -> _T:
        loop.call_soon_threadsafe(_mark_started)
        return func(*args)

    # submit() + wrap_future() is precisely what run_in_executor does
    # internally; spelled out here to keep a reference to the CONCURRENT
    # future.  Only its cancel() reports whether a worker had already claimed
    # the call: the asyncio wrapper's cancel() returns True either way, because
    # it cancels the wrapper locally while the worker thread runs on.
    try:
        call = (executor or pools.cron_executor()).submit(_signal_then_run)
    except RuntimeError:
        if executor is not None:
            raise
        # A resize closed the pool read above after it installed the new one.
        call = pools.cron_executor().submit(_signal_then_run)
    fut = asyncio.wrap_future(call, loop=loop)
    queued_at = loop.time()
    deadline = queued_at + queue_timeout
    while not started.done():
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        try:
            # shield: a wait_for timeout cancels whatever it was waiting on,
            # and this future has to survive to be waited on again.
            await asyncio.wait_for(asyncio.shield(started), timeout=remaining)
        except asyncio.TimeoutError:
            # A wake is NOT proof the deadline passed.  BaseEventLoop._run_once
            # dispatches a timer once `handle._when < time() + _clock_resolution`,
            # so it may fire up to one clock resolution EARLY -- 15.6ms on
            # Windows, ~0 on Linux.  Re-check the deadline instead of trusting
            # it, which is what makes `waited >= queue_timeout` hold by
            # construction rather than by tolerance.
            pass
        except asyncio.CancelledError:
            # The shield above absorbs a cancel so `started` survives to be
            # re-waited, which also means a caller cancelling this coroutine
            # would otherwise escape with the call still sitting in the pool
            # queue -- it would then run long after the caller gave up.  Cancel
            # the submitted call before re-raising; that is a no-op once a
            # worker has claimed it, so a job already in flight is never killed.
            call.cancel()
            raise
    if not started.done() and call.cancel():
        # Raise only when the cancel WON.  On the concurrent future that means
        # no worker had claimed the call, which is the one case where "never
        # ran" is true.  `started` cannot decide it alone: _mark_started is
        # delivered by call_soon_threadsafe, so it trails the worker's real
        # claim and still reads False for a call that is already executing.
        raise CronQueueTimeout(loop.time() - queued_at)
    # Cancel lost, so a worker claimed the call and it IS running.  A thread
    # cannot be interrupted, so it will run to completion whatever we report --
    # and reporting a queue timeout here would release the caller's overlap
    # guard while the command runs, letting the next fire duplicate its side
    # effects.  It got a worker, so it belongs in the execution phase, bounded
    # by `timeout` exactly as a call claimed a millisecond earlier would be.
    return await asyncio.wait_for(fut, timeout=timeout)


def cron_gate_budget(wake_budget: float) -> float:
    """Total seconds a fire-time gate may spend queued, given the job's wake budget.

    Capped against the wake budget on purpose, and this is the one place the
    codebase derives a queue bound from the caller's own clock -- the opposite of
    :func:`run_in_cron_pool`'s default, for a stated reason.  There, waiting past
    the budget and then running is the outcome you want.  Here the gate is
    awaited INSIDE the already-armed wake deadline, so a gate that outlives that
    deadline cannot help: the deadline kills the run either way, and the caller
    is then left unable to distinguish starvation from a genuine overrun -- which
    is exactly the state in which a ``delete_after_run`` job is consumed by a run
    that never dispatched.  Bounding below the wake budget makes the gate's own
    bound fire first, so the run is reported as never-started and retained.

    A quarter of the budget leaves the remaining three quarters for the dispatch
    the gate is a precondition for.

    The result is STRICTLY below *wake_budget* for every positive budget: the
    :data:`_CRON_GATE_MIN_SECS` floor is clamped by :data:`_CRON_GATE_HEADROOM`,
    so a 1s budget cannot get a gate that expires with the wake deadline.
    """
    from kiro_crew import executors as pools

    if wake_budget <= 0:
        return 0.0
    preferred = min(
        float(pools._CRON_GATE_WAIT_SECS), max(pools._CRON_GATE_MIN_SECS, wake_budget / 4.0)
    )
    return min(preferred, wake_budget * pools._CRON_GATE_HEADROOM)


async def run_in_cron_gate_pool(func: Callable[..., _T], /, *args: Any, timeout: float) -> _T:
    """Run a cron fire-time gate on :func:`cron_gate_executor`, bounded both ways.

    Two differences from awaiting ``run_in_executor`` directly:

    * the gate does not share a pool with externally-paced inbound traffic, so
      an inbound burst cannot put a FIFO backlog ahead of it; and
    * the wait is BOUNDED, raising :class:`CronQueueTimeout` when the gate never
      got a worker, which is the signal the callers translate into a
      retention marker so an undispatched one-shot is not consumed.

    *timeout* is the gate's TOTAL, split across the two phases by
    :data:`_CRON_GATE_QUEUE_SHARE` rather than handed to each of them: for a
    policy check there is no equivalent of "wait a long time, then run" -- a
    verdict that arrives after the wake deadline is worthless either way -- and
    ``run_in_cron_pool`` charges *timeout* to EXECUTION alone, so giving it to
    both bounds spent the budget twice and let the gate outlive the very deadline
    it was sized to stay inside.  Abandoning a CLAIMED gate is safe in a way
    abandoning a claimed command is not: the gate dispatches no job work, so
    nothing duplicates.  The residual is audit noise only -- a gate thread that
    completes after we stopped waiting may still emit its SEL
    ``governance_decision`` for a run that then did not dispatch.

    Which exception surfaces matters, because the callers key the retention
    marker off it.  ``run_in_cron_pool`` raises :class:`CronQueueTimeout` for the
    queue phase but a PLAIN :class:`asyncio.TimeoutError` for the execution
    phase, so a gate that got a worker and then overran its bound bypassed the
    callers' ``except CronQueueTimeout`` entirely and its one-shot was consumed.
    The execution bound is therefore re-raised as :class:`CronGateTimeout`, a
    subclass, so it reaches that handler.  A timeout raised from INSIDE the
    gate's own work is wrapped as :class:`CronGateWorkTimeout` in the worker
    thread first, so it can never be mistaken for this bound -- that one is a
    failed dispatch decision, not a run that never started.
    """
    from kiro_crew import executors as pools

    def _guard_gate_work(*args: Any) -> _T:
        try:
            return func(*args)
        except CronGateWorkTimeout:
            raise
        except asyncio.TimeoutError as exc:
            # Wrapped in the WORKER THREAD, before the bound below can see it:
            # asyncio.TimeoutError is builtins.TimeoutError on 3.11+, so a socket
            # or subprocess timeout inside a governance check is otherwise
            # type-identical to our own bound expiring.
            raise CronGateWorkTimeout(str(exc) or repr(exc)) from exc
        except TimeoutError as exc:
            # The SAME wrapping for 3.10 (in the CI matrix), where
            # asyncio.TimeoutError is a DISTINCT class from builtins.TimeoutError,
            # so the clause above misses the plain TimeoutError a store or socket
            # read raises. Unreachable on 3.11+, where the two classes are one.
            #
            # A separate clause rather than `except (asyncio.TimeoutError,
            # TimeoutError)`: under --target-version py314 black rewrites
            # `except (A, B):` into PEP 758's `except A, B:`, a SyntaxError on
            # <=3.13 -- that is, on the exact interpreter this clause exists for.
            raise CronGateWorkTimeout(str(exc) or repr(exc)) from exc

    queued_at = asyncio.get_running_loop().time()
    # Split, not duplicated -- see :data:`_CRON_GATE_QUEUE_SHARE`.  The two bounds
    # sum to exactly *timeout*, so the gate's TOTAL stays inside the budget that
    # was sized to land below the wake deadline; subtracting rather than scaling
    # the second share is what keeps that sum exact.
    queue_bound = timeout * pools._CRON_GATE_QUEUE_SHARE
    try:
        return await pools.run_in_cron_pool(
            _guard_gate_work,
            *args,
            timeout=timeout - queue_bound,
            queue_timeout=queue_bound,
            executor=pools.cron_gate_executor(),
        )
    except CronQueueTimeout:
        # Queue starvation already carries the right type and wording.
        raise
    except CronGateWorkTimeout:
        # The gate's own work failing must stay distinguishable from the bound.
        # Kept as a separate clause rather than a tuple: under --target-version
        # py314 black rewrites `except (A, B):` to PEP 758's `except A, B:`, which
        # the interpreters this still runs on cannot parse.
        raise
    except asyncio.TimeoutError as exc:
        raise CronGateTimeout(asyncio.get_running_loop().time() - queued_at) from exc
