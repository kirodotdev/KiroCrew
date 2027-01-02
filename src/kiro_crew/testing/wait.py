"""Bounded waits on a signal, for tests: rules D1, D7 and D8 of the Determinism contract.

``docs/system-specs/common/testing-conventions.md`` § Determinism contract asks
a test to wait on the state it is about to assert, under a deadline that RAISES
quoting the last state it read. Every helper here does that and never returns
``False``: a barrier that returns on a state that never happened hands the next
assertion a consequence to fail on, and the failure then names the wrong thing.

The deadline is a lost-run bound, not the barrier. By default it is half of the
running test's timeout (:func:`default_timeout`), so a wait that never succeeds
fails by name before pytest-timeout kills the worker and costs the whole run.

The helpers read the REAL clock: they capture ``time.monotonic`` and the sleeps
at import, so a test that installs a fake clock on its subject does not reach
the deadline that bounds its own wait. Import this module at module level: a
test that patches the stdlib clock and then imports it for the first time
captures the fake (the rootdir conftest puts the session's originals back at
each test's setup, which covers this repository's suites). Besides the standard library the module
imports only ``kiro_crew.loop_lock``; it never imports pytest.

Wait on signals, not clocks. A test that waits a fixed short time for something
the code signals -- ``wait_for(..., timeout=5)``, ``.result(timeout=5)``, a poll of
200 five-millisecond turns, a 50 ms module constant -- is betting that the runner is
as fast as the machine it was written on, and that bet is the single commonest
cause of a flaky backend test in this repository. :func:`await_until` awaits the
event or future itself under the lost-run bound; :class:`LoopHop` does the same for
a hook that must run a coroutine on the loop from an executor thread.
``test/test_wait_discipline_ratchet.py`` holds every test file to the number of
short fixed waits it already has.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import math
import sys
import time
from typing import Any, Awaitable, Callable, TypeVar

from kiro_crew.loop_lock import LoopBoundLock

__all__ = [
    "DEFAULT_INTERVAL_SECS",
    "DEFAULT_PROGRESS_WINDOW_SECS",
    "FALLBACK_TIMEOUT_SECS",
    "LoopHop",
    "async_wait_until",
    "await_until",
    "default_timeout",
    "drained_progress",
    "finished",
    "runner_timeout_secs",
    "until_parked",
    "wait_until",
]

#: Half the suite's per-test ``--timeout=120``: the deadline used when no runner
#: has published a timeout for the running test.
FALLBACK_TIMEOUT_SECS = 60.0

#: How often a condition is re-read: the ``_await_parked`` poll in
#: ``test/test_runloop_integration.py``.
DEFAULT_INTERVAL_SECS = 0.01

#: How long :func:`drained_progress` lets a counter stand still before it calls
#: the producer stuck. The same role as ``NO_PROGRESS_SECONDS`` in
#: ``test/crew_log_drain.py``, which keeps its own, longer window.
DEFAULT_PROGRESS_WINDOW_SECS = 10.0

#: Share of a wait's timeout that one evaluation still gets once the deadline has
#: passed, and that ``describe()`` gets off the loop. The read at the deadline must
#: be a real read, not one cut to the poll interval; a predicate that never returns
#: still fails by name, at most half the timeout late.
_EVALUATION_FLOOR_SHARE = 0.25

#: Share of a helper's timeout that ending its own task may take once the wait is over:
#: the cancelled task's cleanup gets a slice of the same lost-run budget, never a
#: second whole bound, so the wait plus its cleanup stays inside the test's timeout.
_SETTLE_SHARE = 0.125

#: The running test's timeout in seconds, published by the runner's glue (the
#: rootdir ``conftest.py`` sets it at each test's setup and clears it after
#: teardown). ``None`` means no timeout is known. A downstream suite without
#: that glue may set it through ``monkeypatch``.
runner_timeout_secs: float | None = None

#: Whether a ``PermissionError`` the predicate raises means "not yet". On Windows a
#: read of a file loses to the ``os.replace`` that is putting a new copy in place,
#: for a moment, with ``[Errno 13]``; a product reader that runs on the loop (or a
#: test's plain ``read_text``) makes one attempt, so a poll of such a file fails
#: the test on a state that was about to be true. On POSIX the same error is a real
#: access fault and still propagates at once.
_SHARING_WINDOW_IS_NOT_YET = sys.platform == "win32"

_monotonic = time.monotonic
_sleep = time.sleep
_asyncio_sleep = asyncio.sleep

_T = TypeVar("_T")


def default_timeout() -> float:
    """Half the running test's timeout, else :data:`FALLBACK_TIMEOUT_SECS`.

    Half, so the wait fails as a readable assertion with time left for teardown
    and the message, rather than at the runner's kill.
    """
    budget = runner_timeout_secs
    if budget is None or not (isinstance(budget, (int, float)) and math.isfinite(budget)):
        return FALLBACK_TIMEOUT_SECS
    if budget <= 0:
        return FALLBACK_TIMEOUT_SECS
    return budget / 2


def _resolve_timeout(timeout: float | None) -> float:
    if timeout is None:
        return default_timeout()
    _check_seconds(timeout, "timeout")
    return float(timeout)


def _check_seconds(value: float, what: str, *, positive: bool = False) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"{what} must be a number of seconds, not {type(value).__name__}")
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        bound = "positive" if positive else "non-negative"
        raise ValueError(f"{what} must be {bound} and finite, got {value!r}")


def _check_ignoring(ignoring: tuple[type[BaseException], ...]) -> None:
    for kind in ignoring:
        if not (isinstance(kind, type) and issubclass(kind, Exception)):
            raise TypeError(
                f"ignoring takes Exception subclasses only, got {kind!r}: a cancellation "
                "or a runner interrupt must always propagate"
            )


def _lost_the_sharing_window(exc: Exception) -> bool:
    """Whether *exc* is, or was raised from, a Windows ``[Errno 13]`` ``PermissionError``.

    The ``__cause__`` chain is walked because a product reader wraps the refused
    read in its own error (``raise WebhookStoreUnreadable(...) from exc``) before
    the poll sees it. ``__context__`` is not: an error raised while handling a
    ``PermissionError`` is a failure of its own and propagates, and so is a refusal the
    code raises itself (``PermissionError("... must be under ...")`` carries no errno).
    """
    if not _SHARING_WINDOW_IS_NOT_YET:
        return False
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, PermissionError) and current.errno == errno.EACCES:
            return True
        seen.add(id(current))
        current = current.__cause__
    return False


def _refuse_running_loop(helper: str) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(
        f"{helper}() blocks, and it was called on a thread running an event loop, so "
        "the producer it waits for could never run. Await async_wait_until() instead."
    )


def _name(predicate: Callable[..., Any]) -> str:
    return getattr(predicate, "__qualname__", None) or repr(predicate)


def _read_describe(describe: Callable[[], object]) -> str:
    try:
        return str(describe())
    except Exception as exc:  # the timeout is the failure; never mask it
        return f"describe() raised {exc!r}"


def _refuse_awaitable(value: object, predicate: Callable[..., Any], helper: str) -> None:
    """A blocking helper handed something that returns an awaitable would pass at once."""
    if inspect.isawaitable(value):
        if inspect.iscoroutine(value):
            value.close()
        raise TypeError(
            f"{_name(predicate)} returned an awaitable, which {helper}() would read as true "
            "at once; await async_wait_until() instead"
        )


def _failure(
    helper: str,
    predicate: Callable[..., Any],
    elapsed: float,
    timeout: float,
    polls: int,
    state: str,
) -> AssertionError:
    message = (
        f"{helper}({_name(predicate)}) still false after {elapsed:.2f}s "
        f"(timeout {timeout:.2f}s, {polls} polls)"
    )
    if state:
        message += f"; last state: {state}"
    return AssertionError(message)


def wait_until(
    predicate: Callable[[], _T],
    *,
    timeout: float | None = None,
    interval: float = DEFAULT_INTERVAL_SECS,
    describe: Callable[[], object] = lambda: "",
    ignoring: tuple[type[Exception], ...] = (),
) -> _T:
    """Poll ``predicate`` until it returns a truthy value, and return that value.

    The predicate is read once more at or after the deadline, so a condition
    true exactly at the deadline passes. On timeout it raises ``AssertionError``
    naming the predicate, elapsed time, poll count and ``describe()``. An
    exception in ``ignoring`` means "not yet" (the last one is ``__cause__``);
    so does, on Windows only, one that is or was raised from a ``PermissionError``
    (a read that lost to a concurrent ``os.replace``). Anything else propagates.
    A falsy-but-valid result keeps it waiting: use
    ``lambda: f() is not None``.

    Refused on a thread running an event loop (``RuntimeError``: it would block
    its own producer) and for a predicate returning an awaitable (``TypeError``:
    it would read as true at once). A blocking read is not interrupted, so keep
    each read short (D8).
    """
    _refuse_running_loop("wait_until")
    if inspect.iscoroutinefunction(predicate):
        raise TypeError(f"{_name(predicate)} is a coroutine function; await async_wait_until()")
    budget = _resolve_timeout(timeout)
    _check_seconds(interval, "interval", positive=True)
    _check_ignoring(ignoring)
    start = _monotonic()
    deadline = start + budget
    polls = 0
    cause: Exception | None = None
    while True:
        polls += 1
        try:
            value = predicate()
        except ignoring as exc:
            cause = exc
        except Exception as exc:
            if not _lost_the_sharing_window(exc):
                raise
            cause = exc
        else:
            _refuse_awaitable(value, predicate, "wait_until")
            if value:
                return value
        now = _monotonic()
        if now >= deadline:
            break
        _sleep(min(interval, deadline - now))
    error = _failure(
        "wait_until", predicate, _monotonic() - start, budget, polls, _read_describe(describe)
    )
    raise error from cause


async def async_wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float | None = None,
    interval: float = DEFAULT_INTERVAL_SECS,
    describe: Callable[[], object] = lambda: "",
    ignoring: tuple[type[Exception], ...] = (),
    off_loop: bool = False,
) -> Any:
    """The awaitable form of :func:`wait_until`, with the same contract.

    A predicate that returns an awaitable is awaited. ``off_loop=True`` runs the
    predicate and ``describe`` through ``asyncio.to_thread``: use it for a
    predicate that touches a store, a file or a lock, which must never run on
    the loop, and pass a plain function (one that returns an awaitable is a
    ``TypeError``). Leave it ``False`` for loop-confined state (asyncio
    primitives are not thread-safe). Each evaluation is bounded by the remaining
    deadline (``max(interval, timeout / 4)`` for the read at it); one still
    running fails the test by name, though its thread is not killed. Worst case:
    ``timeout + 2 * max(interval, timeout / 4)``, which the default timeout keeps
    at three quarters of the test's timeout; an awaitable evaluation that also
    ignores its cancellation holds it ``timeout / 8`` more, after which it is left
    running. A predicate that blocks ON the loop cannot be bounded, so never pass
    one (D8).
    """
    budget = _resolve_timeout(timeout)
    _check_seconds(interval, "interval", positive=True)
    _check_ignoring(ignoring)
    if off_loop and inspect.iscoroutinefunction(predicate):
        raise TypeError("off_loop=True runs the predicate on a thread; pass a plain function")
    start = _monotonic()
    deadline = start + budget
    floor = max(interval, budget * _EVALUATION_FLOOR_SHARE)
    settle = budget * _SETTLE_SHARE
    polls = 0
    cause: Exception | None = None
    still_running = False
    while True:
        polls += 1
        bound = max(deadline - _monotonic(), floor)
        try:
            value = await _evaluate(predicate, off_loop, bound, settle)
        except _StillRunning:
            still_running = True
            break
        except ignoring as exc:
            cause = exc
        except Exception as exc:
            if not _lost_the_sharing_window(exc):
                raise
            cause = exc
        else:
            if value:
                return value
        now = _monotonic()
        if now >= deadline:
            break
        await _asyncio_sleep(min(interval, deadline - now))
    if off_loop:
        try:
            state = await _bounded(asyncio.to_thread(_read_describe, describe), floor, settle)
        except _StillRunning:
            state = f"describe() was still running after {floor:.2f}s"
    else:
        state = _read_describe(describe)
    elapsed = _monotonic() - start
    if still_running:
        raise AssertionError(
            f"async_wait_until({_name(predicate)}): an evaluation was still running after "
            f"{elapsed:.2f}s (timeout {budget:.2f}s, {polls} polls); a wait's own reads must "
            f"return so it can fail by name; last state: {state}"
        )
    error = _failure("async_wait_until", predicate, elapsed, budget, polls, state)
    raise error from cause


async def _evaluate(
    predicate: Callable[[], Any], off_loop: bool, bound: float, settle: float
) -> Any:
    if off_loop:
        value = await _bounded(asyncio.to_thread(predicate), bound, settle, predicate)
        if inspect.isawaitable(value):
            if inspect.iscoroutine(value):
                value.close()
            raise TypeError(
                f"{_name(predicate)} returned an awaitable on a worker thread; with "
                "off_loop=True pass a plain function that returns the condition"
            )
        return value
    value = predicate()
    if inspect.isawaitable(value):
        return await _bounded(value, bound, settle, predicate)
    return value


class _StillRunning(Exception):
    """An evaluation outlived its bound; the caller reports it with the wait's state."""


async def _bounded(
    awaitable: Awaitable[_T],
    bound: float,
    settle: float,
    predicate: Callable[..., Any] | None = None,
) -> _T:
    """Await ``awaitable`` for at most ``bound`` seconds, raising ``_StillRunning`` past it.

    Waits on the task rather than through ``wait_for``, so a ``TimeoutError``
    the predicate itself raises reaches the caller (and its ``ignoring``) as
    the predicate's own error, never as this bound expiring.
    """
    task = asyncio.ensure_future(awaitable)
    if await _await_own_task(task, bound, settle):
        return task.result()
    raise _StillRunning()


async def _await_own_task(task: asyncio.Future[Any], bound: float, settle: float) -> bool:
    """Wait up to ``bound`` for a task the helper started; say whether it finished.

    On every way out -- the task finishing, the bound expiring, or the caller
    being cancelled -- the task is cancelled if it is still running and given
    ``settle`` more seconds to run its cleanup, because cancelling the caller
    cancels ``asyncio.wait``, never the task it waits on. The caller's own
    cancellation is re-raised after that. Validate the budget before starting the
    task: a helper that raises before reaching here leaves its task running.
    """
    try:
        done, _ = await asyncio.wait({task}, timeout=bound)
    finally:
        await _settle(task, settle)
    return task in done


async def _settle(task: asyncio.Future[Any], settle: float) -> None:
    """Cancel ``task`` if it is running and wait up to ``settle`` for it to end.

    A task that ignores its cancellation is left running instead of hanging the
    caller, with a callback that reads its eventual exception, so asyncio never
    reports it as never retrieved; so is one whose settling is itself cancelled.
    """
    try:
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=settle)
    finally:
        if task.done():
            _retrieve_exception(task)
        else:
            task.add_done_callback(_retrieve_exception)


def _retrieve_exception(task: asyncio.Future[Any]) -> None:
    if not task.cancelled():
        task.exception()


def _waiters_of(primitive: object, loop: asyncio.AbstractEventLoop) -> int:
    """How many waiters are parked on ``primitive`` right now, not counting woken ones."""
    if isinstance(primitive, asyncio.Barrier):
        return int(primitive.n_waiting)
    if isinstance(primitive, (asyncio.Lock, asyncio.Semaphore, asyncio.Event, asyncio.Condition)):
        if not hasattr(primitive, "_waiters"):
            raise TypeError(
                f"{type(primitive).__name__} has no _waiters on this Python, so its parked "
                "waiters cannot be read; until_parked needs updating for this version"
            )
        return _pending(getattr(primitive, "_waiters"))
    if isinstance(primitive, LoopBoundLock):
        # Read the loop's lock without creating one: _bound() would create it
        # and can warn on a second live loop.
        with primitive._guard:
            bound_lock = primitive._locks.get(loop)
        if bound_lock is None:
            return 0
        return _pending(bound_lock._waiters)
    raise TypeError(
        "until_parked() reads asyncio.Lock, Semaphore, BoundedSemaphore, Event, Condition, "
        f"Barrier and kiro_crew.loop_lock.LoopBoundLock, not {type(primitive).__name__}"
    )


def _pending(waiters: Any) -> int:
    # A woken or cancelled waiter stays in the deque until its own ``finally``
    # removes it, so only a future that is not done is still parked.
    return sum(1 for fut in (waiters or ()) if not fut.done())


async def until_parked(
    primitive: object,
    *,
    count: int = 1,
    timeout: float | None = None,
    interval: float = DEFAULT_INTERVAL_SECS,
    describe: Callable[[], object] = lambda: "",
) -> int:
    """Wait until at least ``count`` tasks are parked on ``primitive``; return how many.

    This is the barrier before an absence assertion ("the second caller is
    still waiting"): the waiter is observed parked first, so the negative
    cannot pass because the racer never got there. Reads ``asyncio.Lock``,
    ``Semaphore`` / ``BoundedSemaphore``, ``Event``, ``Condition`` (tasks inside
    ``wait()``; a task still acquiring the condition's lock is not counted),
    ``Barrier`` and ``kiro_crew.loop_lock.LoopBoundLock``. Anything else is a
    ``TypeError``.

    Await it on the loop that owns the primitive (``RuntimeError`` otherwise).
    For a loop on another thread, run it there with
    ``asyncio.run_coroutine_threadsafe(until_parked(p), loop).result(timeout)``.
    """
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError(f"count must be a positive int, got {count!r}")
    loop = asyncio.get_running_loop()
    owner = getattr(primitive, "_loop", None)
    if owner is not None and owner is not loop:
        raise RuntimeError(
            "until_parked() was awaited on a different loop than the one the primitive is "
            "bound to; run it on the owning loop"
        )
    _waiters_of(primitive, loop)  # an unsupported primitive fails before any wait
    seen = 0

    def parked() -> bool:
        nonlocal seen
        seen = _waiters_of(primitive, loop)
        return seen >= count

    def state() -> str:
        extra = _read_describe(describe)
        return f"{seen} waiter(s) parked on {type(primitive).__name__}, want {count}" + (
            f"; {extra}" if extra else ""
        )

    await async_wait_until(parked, timeout=timeout, interval=interval, describe=state)
    return seen


def drained_progress(
    read_size: Callable[[], int],
    *,
    done: Callable[[float], object],
    window: float = DEFAULT_PROGRESS_WINDOW_SECS,
    cap: float | None = None,
    interval: float = DEFAULT_INTERVAL_SECS,
    describe: Callable[[], object] = lambda: "",
) -> int:
    """Wait for a producer to finish, failing only when it stops making progress.

    For a batch of work whose speed the host owns (an ``fsync`` per append),
    where a fixed ceiling would assert a rate. ``done(budget)`` reports whether
    the work is finished and may block for up to ``budget`` seconds (as
    ``emit.flush(timeout=budget)`` does); ``budget`` never exceeds the rest of
    the current window or of the cap. ``read_size()`` is a counter that only
    grows, such as the bytes on disk.

    Raises ``AssertionError`` when ``read_size()`` did not grow for a whole
    ``window`` -- measured from before the first ``done()`` call, so a producer
    wedged from the start is reported one window in -- or when the producer is
    still going at ``cap`` (by default :func:`default_timeout`). Returns the
    final ``read_size()``.
    """
    _refuse_running_loop("drained_progress")
    if inspect.iscoroutinefunction(done):
        raise TypeError(f"{_name(done)} is a coroutine function; drained_progress() blocks")
    _check_seconds(window, "window", positive=True)
    limit = _resolve_timeout(cap)
    _check_seconds(interval, "interval", positive=True)
    start = _monotonic()
    cap_at = start + limit
    window_end = start + window
    landed = read_size()
    while True:
        now = _monotonic()
        finished = done(max(0.0, min(window_end, cap_at) - now))
        _refuse_awaitable(finished, done, "drained_progress")
        if finished:
            return read_size()
        now = _monotonic()
        if now >= cap_at:
            raise AssertionError(
                f"drained_progress: still not done at the {limit:.2f}s cap "
                f"(size {read_size()}); last state: {_read_describe(describe)}"
            )
        if now >= window_end:
            size = read_size()
            if size <= landed:
                raise AssertionError(
                    f"drained_progress: no progress for {window:.2f}s (size stayed {size}); "
                    f"last state: {_read_describe(describe)}"
                )
            landed = size
            window_end = now + window
            continue
        _sleep(min(interval, window_end - now))


# ── signals: await the thing itself, under a lost-run bound ─────────────


def _signal_failure(what: str, elapsed: float, budget: float, state: str) -> AssertionError:
    return AssertionError(
        f"{what} had not happened after {elapsed:.2f}s (lost-run bound {budget:.2f}s); {state}"
    )


async def await_until(
    signal: asyncio.Event | asyncio.Future[Any],
    *,
    timeout: float | None = None,
    what: str = "",
) -> Any:
    """Await the signal the code under test emits, under a lost-run bound only.

    The replacement for ``asyncio.wait_for(signal, <short number>)`` in a test:

    * an :class:`asyncio.Event`: returns ``True`` once it is set;
    * an :class:`asyncio.Future` -- a task, a ``gather``: returns its result. Its
      own exception propagates as itself, and an expired bound never cancels it,
      because the test owns it.

    A state with no event or future behind it is :func:`async_wait_until`.

    ``timeout`` is a lost-run bound, not the barrier: by default half the running
    test's timeout (:func:`default_timeout`), never tuned to the host. On expiry the
    ``AssertionError`` names ``what`` and the elapsed time, so a hang fails by name.
    """
    budget = _resolve_timeout(timeout)
    if isinstance(signal, asyncio.Event):
        if signal.is_set():
            return True
        waiter = asyncio.ensure_future(signal.wait())
        start = _monotonic()
        if await _await_own_task(waiter, budget, budget * _SETTLE_SHARE):
            return waiter.result()
        raise _signal_failure(
            what or "the event", _monotonic() - start, budget, "it is still clear"
        )
    if not asyncio.isfuture(signal):
        raise TypeError(
            "await_until() takes an asyncio.Event or an asyncio future, not "
            f"{type(signal).__name__}; a state with neither behind it is async_wait_until()"
        )
    start = _monotonic()
    done, _ = await asyncio.wait({signal}, timeout=budget)
    if signal in done:
        return signal.result()
    raise _signal_failure(what or "the future", _monotonic() - start, budget, "it is still pending")


async def finished(coro: Awaitable[_T], what: str, *, timeout: float | None = None) -> _T:
    """Run *coro* to its end under the lost-run bound, failing by name (D8).

    :func:`await_until` takes a future the test already holds; a coroutine the test
    itself calls is wrapped in a task here so a hang is a named failure instead of
    the runner's kill. The task is cancelled on every early exit -- the bound
    expiring, or an enclosing wait cancelling this one -- and waited for, as
    ``wait_for`` did. An invalid ``timeout`` raises before *coro* starts, and closes it.
    """
    try:
        budget = _resolve_timeout(timeout)
    except (TypeError, ValueError):
        if inspect.iscoroutine(coro):
            coro.close()
        raise
    task = asyncio.ensure_future(coro)
    start = _monotonic()
    if await _await_own_task(task, budget, budget * _SETTLE_SHARE):
        return task.result()
    raise _signal_failure(what or "the future", _monotonic() - start, budget, "it is still pending")


class LoopHop:
    """Run loop-side coroutines from an off-loop hook, and fail the TEST on a hang.

    An exception raised inside the hook reaches its caller (aiohttp, an executor),
    not pytest, and turns into a 504 or 500 with no cause. So an expired bound is
    recorded here with the elapsed time and the last noted step, the hook still
    raises (the handler must not continue as if the hop landed), and the test
    calls :meth:`check` right after its request to fail on that record.

    The bound is a lost-run ceiling, not a race to tune: half the running test's
    timeout (:func:`default_timeout`). The hop waits for real durable work (a
    session delete commits SQLite, checkpoints the WAL, fsyncs), which takes
    0.03 s on a quiet Linux host and over 5 s on the Windows runner.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._timeout = default_timeout()
        self.steps: list[str] = []
        self.failure = ""

    def note(self, step: str) -> None:
        """Record progress from inside the coroutine, for the failure message."""
        self.steps.append(step)

    def run(self, coro: Awaitable[_T], what: str) -> _T:
        """Run ``coro`` on the loop from this (off-loop) thread and return its result."""
        started = _monotonic()
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)  # type: ignore[arg-type]
        try:
            return future.result(timeout=self._timeout)
        except TimeoutError:
            future.cancel()
            last = self.steps[-1] if self.steps else "nothing noted yet"
            self.failure = (
                f"{what} was still pending on the loop after "
                f"{_monotonic() - started:.1f}s (lost-run ceiling "
                f"{self._timeout:.0f}s); last step: {last}"
            )
            raise AssertionError(self.failure) from None

    def check(self) -> None:
        """Fail by name if a hop expired; call it before reading the response."""
        assert not self.failure, self.failure
