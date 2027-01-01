"""An event loop on which hours of rest pass at once: its clock jumps to the next timer.

For code that waits minutes between two looks. Whatever such a test awaits must be a
timer or another coroutine of the same loop: the clock does not wait for a socket or a
thread, so neither may be pending while the loop rests.
"""

from __future__ import annotations

import asyncio
import selectors
from typing import Any, Awaitable, Callable, TypeVar

_T = TypeVar("_T")


class _JumpingSelector(selectors.DefaultSelector):
    """Where the loop would sleep until its next timer, move its clock there instead."""

    def __init__(self, loop: VirtualLoop) -> None:
        super().__init__()
        self._loop = loop

    def select(self, timeout: float | None = None) -> Any:
        ready = super().select(0)
        if ready or timeout == 0:
            return ready
        assert timeout is not None, "the loop sleeps with nothing due: the test hangs here"
        self._loop.now += timeout
        self._loop.wakes.append(self._loop.now)
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    """``now`` is the clock; ``wakes`` holds its reading at every sleep that ended."""

    def __init__(self) -> None:
        self.now = 0.0
        self.wakes: list[float] = []
        super().__init__(_JumpingSelector(self))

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
