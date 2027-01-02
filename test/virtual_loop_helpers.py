"""An event loop on which hours of rest pass at once: its clock jumps to the next timer.

For code that waits minutes between two looks. Whatever such a test awaits must be a
timer or another coroutine of the same loop: the clock does not wait for a socket or a
thread, so neither may be pending while the loop rests. ``asyncio.to_thread`` is fine: its
call runs at once, on the loop's own thread.
"""

from __future__ import annotations

import asyncio
import selectors
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Awaitable, Callable, TypeVar

_T = TypeVar("_T")

#: The passes of the loop at one reading of its clock past which a coroutine spins: it waits
#: for a pause of no length over and over, and no later timer would ever come.
_MAX_PASSES = 10_000


class _JumpingSelector(selectors.DefaultSelector):
    """Where the loop would sleep until its next timer, move its clock there instead."""

    def __init__(self, loop: VirtualLoop) -> None:
        super().__init__()
        self._loop = loop
        self._passes = 0

    def select(self, timeout: float | None = None) -> Any:
        ready = super().select(0)
        if ready or timeout == 0:
            self._passes += 1
            assert self._passes < _MAX_PASSES, "the clock stands still: a coroutine spins"
            return ready
        self._passes = 0
        assert timeout is not None, "the loop sleeps with nothing due: the test hangs here"
        self._loop.now += timeout
        self._loop.wakes.append(self._loop.now)
        return ready


class _Inline(ThreadPoolExecutor):
    """The default executor of such a loop: a pool that starts no thread."""

    def submit(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> Future[_T]:
        future: Future[_T] = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:  # noqa: B036 - delivered to the caller
            future.set_exception(exc)
        return future


class VirtualLoop(asyncio.SelectorEventLoop):
    """``now`` is the clock; ``wakes`` holds its reading at every sleep that ended."""

    def __init__(self) -> None:
        self.now = 0.0
        self.wakes: list[float] = []
        super().__init__(_JumpingSelector(self))
        self.set_default_executor(_Inline())

    def time(self) -> float:
        return self.now


def run_in_virtual_time(main: Callable[[VirtualLoop], Awaitable[_T]]) -> _T:
    """Run ``main(loop)`` to its end on a new :class:`VirtualLoop`.

    Times that are multiples of a power of two (0.25, 1.5) stay exact on its clock.
    """
    loop = VirtualLoop()
    try:
        return loop.run_until_complete(main(loop))
    finally:
        loop.close()
